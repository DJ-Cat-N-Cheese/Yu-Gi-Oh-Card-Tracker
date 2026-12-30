"""What a printing or a sealed product is worth: today, on an earlier day, and as a line over time.

``PriceBook`` joins three things: the product links (:mod:`market_links`), the collected prices
(:mod:`price_series`) and the one value rule (:mod:`price_rule`). Screens, the ledger and collection totals all ask
here, so they never disagree. Results are not stored as truth: a chart is calculated from the collected prices when it
is asked for, and ``current.json.gz`` is a cache of the newest day for the whole catalog.

Items are written ``card:<card id>/<variant id>`` or ``sealed:<product id>``. A sealed product id is Cardmarket's
number with the prefix ``cm-``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import statistics
import sys
import threading
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta, timezone
from types import MappingProxyType
from typing import Any, Callable, Container, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.core import rarities
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core import field_log
from src.services import market_links, price_rule, set_products
from src.services.art_sources import code_key, same_print
from src.services.market_links import OPEN, RECORDED, Link, Printing
from src.services.offload import Check, never
from src.services.price_collection import PriceArchive
from src.services.price_history import PURCHASE_SOURCES, PriceHistoryStore
from src.services.price_rule import Combined
from src.services.price_series import EDITIONS, PriceSeries, tcg_key
from src.services.sources import SourceStore, iso, now, read_original, write_atomic, write_json

logger = logging.getLogger(__name__)

LINKS_VERSION = 4
UNDO_LINKS = 5  # so many earlier links of one item can be taken again
CURRENT_VERSION = 2
LISTED = ("products", "idProduct", "name", "idExpansion", "categoryName")
PRICE_AGE = 7  # a collected price is used for this many days when a later day is missing
RECORDED_AGE = 30  # and one that a person or an assistant recorded for this many
HISTORY_DAYS = 30
MAX_POINTS = 400
# Why a value is less than an exact match of a European price. Several can apply. New ones go at the end: the bulk file
# stores them as bits.
UNPROVEN, BY_PRICE, OTHER_LANGUAGE, LINK_BY_HAND, LINK_BY_AGENT, PRICE_BY_HAND, PRICE_BY_AGENT, CONVERTED, DERIVED, FAR = MARKS = (
    "unconfirmed", "proven_by_price", "other_language", "link_by_hand", "link_by_agent", "price_by_hand", "price_by_agent",
    "converted", "from_contents", "far_from_reference")
ITEM = re.compile(r"^(?:card:(?P<card>\d{1,12})/(?P<variant>[A-Za-z0-9_-]{1,64})|sealed:(?P<sealed>[A-Za-z0-9_-]{1,64}))$")


@dataclass(frozen=True)
class CardRef:
    card_id: int
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    variant_id: str = ""

    @property
    def printing(self) -> Printing:
        return self.card_id, self.set_code, self.rarity

    @property
    def key(self) -> str:
        return f"card:{self.card_id}|{self.set_code.upper()}|{rarities.key(self.rarity)}|{self.image_id or ''}"


@dataclass(frozen=True)
class Products:
    """The products an item can be. ``contains``: a box id and how many of it a case holds."""

    link: Link
    tcgplayer: Optional[int] = None
    sealed: bool = False
    contains: Optional[Tuple[int, int]] = None
    other_language: bool = False  # found through a printing with the same number in another region
    other_print: bool = False  # ... which is not the same print in another language: good for a price, not for a page
    stated_by: str = ""  # who stated the link


@dataclass(frozen=True)
class Value:
    price: Combined
    price_date: Optional[str]
    confirmed: bool
    link: Optional[str]
    source: str = "cardmarket"
    raw: Optional[float] = None
    us_market: Optional[float] = None
    us_date: Optional[str] = None
    rate: Optional[float] = None
    marks: Tuple[str, ...] = ()


NOTHING = Combined(None, None, None, None, price_rule.NONE, ("no product found",), None)


class ChosenSince(Exception):
    """An undo came too late: it would take back what somebody else chose."""


def set_of(code: str) -> str:
    return code.split("-")[0].upper()


class PriceBook:
    """``sealed_number``: hook for other sealed product ids (the ledger's ``sp-...``) -> Cardmarket's number, or -1."""

    def __init__(self, archive: PriceArchive, sources: SourceStore, history: Callable[[], PriceHistoryStore],
                 today: Callable[[], date] = date.today, sealed_number: Optional[Callable[[str], int]] = None):
        self.archive, self.sources, self.history, self.today = archive, sources, history, today
        self.sealed_number = sealed_number or product_number
        self.series = PriceSeries(archive)
        self._lock = threading.RLock()
        self._links: Optional[Tuple[Any, Dict[str, Any]]] = None
        self._current: Optional[Tuple[Any, Dict[str, Any]]] = None
        self._recorded: Optional[Tuple[Any, Dict[str, Dict[str, Any]]]] = None
        self._recorded_index: Optional[Tuple[Any, Dict[str, List[Dict[str, Any]]]]] = None

    # files ---------------------------------------------------------------

    @property
    def links_path(self) -> str:
        """The version before cannot read this form, so it has a name of its own; that one finds its own file or builds it."""
        return os.path.join(self.archive.directory, "product_links.json.gz")

    @property
    def old_links_path(self) -> str:
        """The links of the version before, used until the first ones are built. Only read."""
        return os.path.join(self.archive.directory, "links.json.gz")

    @property
    def recorded_path(self) -> str:
        return os.path.join(self.archive.directory, "recorded_links.json")

    @property
    def current_path(self) -> str:
        return os.path.join(self.archive.directory, "current.json.gz")

    @staticmethod
    def changed_at(path: str) -> Optional[int]:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return None

    @staticmethod
    def _load(path: str) -> Optional[Dict[str, Any]]:
        try:
            with gzip.open(path, "rb") as handle:
                return json.loads(handle.read())
        except FileNotFoundError:
            return None
        except (OSError, EOFError, ValueError) as exc:
            logger.error("%s is damaged and will be built again: %s", path, exc)
            try:
                os.remove(path)  # so that the job sees that it is missing
            except OSError:
                pass
            return None

    def recorded(self) -> Dict[str, Dict[str, Any]]:
        """Links a person or an assistant stated, by item key."""
        return (read_original(self.recorded_path) or {}).get("links") or {}

    def record_link(self, key: str, link: Optional[Mapping[str, Any]], summary: str, is_chosen: bool = True) -> Optional[Dict[str, Any]]:
        """Store or (None) forget a link. Returns the previous one, which :meth:`restore_link` can bring back. Not
        ``is_chosen``: nobody says that it was chosen for this very printing, so a product that came here with a
        correction stays marked."""
        with lock_for(self.recorded_path):
            document = read_original(self.recorded_path) or {}
            if link is None:
                return self._store_link(document, key, None, summary)
            at = now().astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")  # tells two choices in one second apart
            # A page that only sends the product again says nothing new about it: it is what it was the last time.
            earlier = [*(document.get("before") or {}).get(key, ()), (document.get("links") or {}).get(key)]
            last = next((one for one in reversed(earlier) if one and one.get("cardmarket") == link.get("cardmarket")), None)
            has_come = not is_chosen and bool(last and last.get("moved"))
            return self._store_link(document, key, {**link, "recorded_at": at, **({"moved": True} if has_come else {})}, summary)

    @staticmethod
    def _known(document: Mapping[str, Any], key: str) -> List[Dict[str, Any]]:
        """The earlier stated links of an item, newest first, and the one of now."""
        return [*reversed((document.get("before") or {}).get(key, ())), *filter(None, [(document.get("links") or {}).get(key)])]

    def restore_link(self, key: str, recorded_at: Optional[str], summary: str, made: Optional[str] = None) -> None:
        """Take a link again that was replaced or forgotten, exactly as it was (None: there was none). The caller only says
        when it was recorded: what else is known of it, as that it came with a correction (``moved``), is remembered here.
        ``made``: when the choice was recorded that is being taken back, "" for a forgetting. Nothing is changed if
        something else was chosen since (:class:`ChosenSince`)."""
        with lock_for(self.recorded_path):
            document = read_original(self.recorded_path) or {}
            current = ((document.get("links") or {}).get(key) or {}).get("recorded_at") or ""
            if made is not None and current != made:
                if current != (recorded_at or ""):
                    raise ChosenSince("The version was chosen again since. That choice stays.")
                return  # it is as before already
            link = next((one for one in self._known(document, key) if one.get("recorded_at") == recorded_at), None)
            if recorded_at is not None and link is None:
                raise LookupError("This choice is not known any more")
            self._store_link(document, key, link if recorded_at is not None else None, summary)

    def _store_link(self, document: Dict[str, Any], key: str, link: Optional[Dict[str, Any]], summary: str) -> Optional[Dict[str, Any]]:
        links, earlier = dict(document.get("links") or {}), dict(document.get("before") or {})
        before = links.pop(key, None)
        if link == before:
            return before
        if link is not None:
            links[key] = link
        if before is not None:
            known = [*(one for one in earlier.get(key, ()) if one != before), before]
            last = {one.get("cardmarket"): one for one in known}
            # Older ones can go, but not the one that says of its product that it came with a correction.
            earlier[key] = [one for one in known[:-UNDO_LINKS] if one.get("moved") and last[one.get("cardmarket")] is one] + known[-UNDO_LINKS:]
        write_json(self.recorded_path, {**document, "schema_version": 1, "links": links, "before": earlier})
        audit.record("price_link", key, "update" if before and link else "create" if link else "delete",
                     before=before, after=link, summary=summary)
        return before

    def link_key(self, item: Any) -> str:
        return item.key if isinstance(item, CardRef) else f"sealed:cm-{self.sealed_number(str(item))}"

    def known_product(self, product: int) -> bool:
        day = max(self.series.days("cardmarket"), default=None)
        return bool(day and self.series.read("cardmarket", product, day, day))

    def product_values(self, products: Sequence[int], sealed: bool) -> Dict[int, Combined]:
        """Today's value of single products, to choose between them."""
        wanted = [Products(Link((i,), market_links.EXACT), sealed=sealed) for i in products]
        context = self._context(self.today().isoformat(), wanted)
        return {i: self._market(p, context).price for i, p in zip(products, wanted)}

    # building ------------------------------------------------------------

    def signature(self, catalog: Any) -> str:
        """Changes when the values have to be calculated again."""
        days = {source: self.archive.collected(source) for source in ("cardmarket", "tcgplayer")}
        parts = [price_rule.RULE, LINKS_VERSION, CURRENT_VERSION, catalog, self.changed_at(self.recorded_path),
                 self.changed_at(self.history().path), self.today().isoformat(),  # prices grow too old without any new file
                 *([len(d), self.changed_at(self.archive.path(source, d[-1]))] for source, d in days.items() if d),
                 self.changed_at(self.archive.rates_path), self.changed_at(self.archive.exchange.hand_path),
                 *(self.changed_at(self.sources.document_path(n)) for n in ("cardmarket_singles", "cardmarket_sealed", "tcgplayer_products"))]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]

    def build(self, cards: Iterable[Any], signature: str, owned: Iterable[CardRef] = (),
              source_names: Mapping[Tuple[str, str], str] = MappingProxyType({}), check: Check = never,
              registry: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
        """Links and today's values for the whole catalog. ``cards``: the English catalog as the app shows it,
        ``owned``: printings of other languages that should have a value too, ``registry``: all sets, to say which
        sealed products are theirs."""
        self.recorded()  # raises if it cannot be read: better yesterday's values than values without the stated links
        self.series.catch_up(check)
        self._build_links(cards, source_names, registry, check)  # its product lists are gone from memory before the values are calculated
        return self._build_current(signature, owned, self._recorded_printings([
            ref for ref in (*references(cards), *owned) if not rarities.is_junk(ref.rarity)]), check)

    def _build_links(self, cards: Iterable[Any], source_names: Mapping[Tuple[str, str], str],
                     registry: Sequence[Mapping[str, Any]], check: Check) -> None:
        # One list after the other: each is large as Python objects and only needed for its own step.
        day, us_day = (max(self.series.days(s), default=None) for s in ("cardmarket", "tcgplayer"))
        sets = market_links.sets_of(cards, source_names)
        check()
        theirs = self.sources.read("tcgplayer_products") or {"products": [], "sets": {}}
        tcg = market_links.tcgplayer_links(sets, theirs["products"], theirs["sets"])
        american = market_links.tcgplayer_rarities(theirs["products"])
        only = {p: ids[0] for p, ids in tcg.items() if len(ids) == 1}
        check()
        sealed = self._listed("cardmarket_sealed")
        sealed_rows = market_links.sealed_rows(sealed, theirs["products"])
        del theirs, tcg
        us = self._us_day(us_day) if us_day else {}
        us_price = {p: us[product] for p, product in only.items() if product in us}
        del us
        check()
        singles = self._listed("cardmarket_singles")
        expansions = market_links.match_expansions(singles, sealed, sets)
        if registry:
            of_sets: Optional[Dict[int, List[str]]] = set_products.products_of_sets(sealed, singles, sets, expansions, registry,
                                                                                     before=self._sets_before())
        else:  # the list of sets could not be read: what was known stays, and "none" is never made of it
            before = self._link_index()
            of_sets = None if before["of_set"] is None else {i: row["sets"] for i, row in before["sealed"].items()}
        for row in sealed_rows if of_sets is not None else ():
            row["sets"] = of_sets.get(row["id"], [])
        check()
        guide = self.series.table("cardmarket", day) if day else {}
        europe = {i: g["avg30"] or g["trend"] or 0.0 for i, g in guide.items()}
        typed = [getattr(p, "cardmarket_url", None) for card in cards for p in card.card_sets or []]
        stated = self._stated_by_people(cards)
        versions = market_links.typed_versions(typed)
        links = market_links.cardmarket_links(sets, singles, expansions, europe, us_price, stated, versions, american,
                                              self._proven_before(stated, versions), check)
        pages = market_links.page_paths(sets, singles, sealed, expansions, links, typed)
        del singles, sealed, europe, sets, american, typed
        check()
        nothing = Link((), OPEN)
        rows = [[*p, found.products, found.method, only.get(p), int(found.guess),
                 *([found.settles, int(found.disputed)] if any(found.settles) or found.disputed else ())] for p in sorted({*links, *only})
                for found in (links.get(p, nothing),)]
        document = {"schema_version": LINKS_VERSION, "made_at": iso(now()), "printings": rows, "sealed": sealed_rows, "pages": pages,
                    "stated": [[*printing, product] for printing, product in sorted(stated.items())], "typed": sorted(versions)}
        write_atomic(self.links_path, gzip.compress(json.dumps(document, separators=(",", ":")).encode(), 6, mtime=0))

    def _sets_before(self) -> Optional[Dict[int, List[str]]]:
        """What the last run said, only to log what changed."""
        if not field_log.active():
            return None
        try:
            return {i: row["sets"] for i, row in self._link_index()["sealed"].items() if "sets" in row}
        except Exception:  # logging never makes the values fail
            return None

    def _proven_before(self, stated: Mapping[Printing, int], typed: Container[Tuple[str, str, int, str]] = ()) -> Dict[Printing, int]:
        """The products that the order of their set proved last time, by the same rules. Nothing of a card set in which
        a statement was taken back since: the proof may have rested on it. Nothing at all after a typed-in page address was
        removed, or from links that do not say what was stated when they were made."""
        document = self._load(self.links_path) or {}
        if document.get("schema_version") != LINKS_VERSION or "stated" not in document or any(
                tuple(version) not in typed for version in document.get("typed", ())):
            return {}
        gone = {set_of(code) for card, code, rarity, product in document["stated"] if stated.get((card, code, rarity)) != product}
        return {(row[0], row[1], row[2]): row[3][0] for row in document["printings"]
                if row[4] == market_links.ORDERED and set_of(row[1]) not in gone}

    def _stated_by_people(self, cards: Iterable[Any]) -> Dict[Printing, int]:
        """The products that people, not assistants, recorded. They also show the order of the versions in their set. One that
        came from another rarity with a correction shows nothing about the others."""
        recorded = {key: link["cardmarket"] for key, link in self._recorded_links().items()
                    if link.get("cardmarket") and not link.get("moved") and not _agent(link.get("source") or "")}
        return {ref.printing: product for ref in (references(cards) if recorded else ())
                if (product := recorded.get(ref.key) or recorded.get(CardRef(*ref.printing).key))}

    def _listed(self, name: str) -> List[Dict[str, Any]]:
        """Cardmarket's product list, only with the fields that are used; the same words are kept once."""
        def slim(entry: Dict[str, Any]) -> Dict[str, Any]:
            return {k: sys.intern(v) if isinstance(v, str) else v for k, v in entry.items() if k in LISTED}
        return (self.sources.read(name, slim) or {}).get("products") or []

    def _build_current(self, signature: str, owned: Iterable[CardRef], recorded: Mapping[Printing, CardRef], check: Check) -> Dict[str, Any]:
        links = self._link_index()
        day = self.today().isoformat()
        context = self._context(day, None)
        columns: Dict[str, List[Any]] = defaultdict(list)
        count: Dict[str, int] = defaultdict(int)
        sealed_columns: Dict[str, List[Any]] = defaultdict(list)

        def put(target: Dict[str, List[Any]], value: Value) -> None:
            price = value.price
            for name, number in (("value", price.value), ("low", price.low), ("high", price.high), ("offer", price.lowest_offer)):
                target[name].append(None if number is None else max(1, round(number * 100)))
            target["state"].append(price.state)
            target["date"].append(value.price_date)
            target["confirmed"].append(value.confirmed)
            target["link"].append(value.link)
            target["marks"].append(sum(1 << MARKS.index(mark) for mark in value.marks))

        linked = [(card_id, code, rarity) for card_id, rows in links["cards"].items() for code, rarity, _ in rows]
        for card_id, code, rarity in [*linked, *sorted({ref.printing for ref in owned}.difference(linked))]:
            check()
            value = self._market(self._products(CardRef(card_id, code, rarity)), context)
            if (card_id, code, rarity) in recorded:
                value = self._or_stated(value, recorded[card_id, code, rarity], day)
            columns["card_id"].append(card_id)
            columns["set_code"].append(code)
            columns["rarity"].append(rarity)
            put(columns, value)
            count[value.price.state] += 1
        names = self._recorded_items()
        for product in links["sealed"].values():
            check()
            value = self._market(self._sealed(f"cm-{product['id']}"), context)
            if product["name"].lower() in names:
                value = self._or_stated(value, f"cm-{product['id']}", day)
            for name in ("id", "name", "category"):
                sealed_columns[name].append(f"cm-{product['id']}" if name == "id" else product[name])
            put(sealed_columns, value)
        document = {"schema_version": CURRENT_VERSION, "mark_names": MARKS, "signature": signature, "day": day, "currency": "EUR", "rule_version": price_rule.RULE,
                    "price_date": context.guide_day, "rate": context.rate, "printings": columns, "sealed": sealed_columns}
        check()
        body = json.dumps(document, separators=(",", ":")).encode()
        document["version"] = hashlib.sha256(body).hexdigest()[:16]
        write_atomic(self.current_path, gzip.compress(json.dumps(document, separators=(",", ":")).encode(), 6, mtime=0))
        return {"day": day, "price_date": context.guide_day, "printings": len(columns["card_id"]), "states": dict(count),
                "sealed": len(sealed_columns["id"])}

    def current(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            stamp = self.changed_at(self.current_path)
            if stamp is None:
                return None
            if self._current is None or self._current[0] != stamp:
                document = self._load(self.current_path)
                if document is None:
                    return None
                self._current = (stamp, document)
            return self._current[1]

    def current_file(self, version: str) -> Optional[bytes]:
        """The compressed document if it is this version."""
        with self._lock:
            document = self.current()
            if document is None or document["version"] != version:
                return None
            with open(self.current_path, "rb") as handle:
                return handle.read()

    # daily files ---------------------------------------------------------

    def _us_day(self, day: str) -> Dict[int, float]:
        """TCGplayer market price per product; the middle one if editions differ."""
        found: Dict[int, List[float]] = defaultdict(list)
        for key, prices in self.series.table("tcgplayer", day).items():
            if prices["market"]:
                found[key // 16].append(prices["market"])
        return {product: statistics.median(prices) for product, prices in found.items()}

    @dataclass
    class Context:
        """Everything known on one day."""

        guide_day: Optional[str]
        us_day: Optional[str]
        guide: Mapping[int, Mapping[str, Optional[float]]]
        us: Dict[int, float]
        rate: Optional[float]
        trends: Mapping[int, Sequence[float]]

    def _context(self, day: str, wanted: Optional[Sequence[Optional[Products]]]) -> "PriceBook.Context":
        """``wanted`` None: every product. Else only these."""
        guide_day = _last(sorted(self.series.days("cardmarket")), day)
        us_day = _last(sorted(self.series.days("tcgplayer")), day)
        rate = self.archive.rate(us_day or day)
        since = _before(guide_day or day, HISTORY_DAYS)
        if wanted is None:
            return self.Context(guide_day, us_day, self.series.table("cardmarket", guide_day) if guide_day else {},
                                self._us_day(us_day) if us_day else {}, rate[1] if rate else None,
                                self.series.trends_since(list(self._link_index()["sealed"]), since))
        products = [p for p in wanted if p]
        guide: Dict[int, Dict[str, Optional[float]]] = {}
        trends: Dict[int, List[float]] = {}
        us: Dict[int, float] = {}
        singles = {i for p in products if not p.sealed for i in p.link.products}
        sealed = {i for p in products if p.sealed for i in (*p.link.products, *(p.contains or ())[:1])}
        if guide_day:
            guide = {i: dict(d[-1].prices) for i, d in self.series.read_many("cardmarket", list(singles), guide_day, guide_day).items() if d}
            for i, days in self.series.read_many("cardmarket", list(sealed), since, guide_day).items():
                trends[i] = [d.prices["trend"] for d in days if d.prices["trend"]]
                if days and days[-1].date == guide_day:
                    guide[i] = dict(days[-1].prices)
        if us_day:
            keys = {tcg_key(p.tcgplayer, e): p.tcgplayer for p in products if p.tcgplayer for e in (*EDITIONS, "Other")}
            found: Dict[int, List[float]] = defaultdict(list)
            for key, days in self.series.read_many("tcgplayer", list(keys), us_day, us_day).items():
                found[keys[key]] += [d.prices["market"] for d in days if d.prices["market"]]
            us = {product: statistics.median(prices) for product, prices in found.items() if prices}
        return self.Context(guide_day, us_day, guide, us, rate[1] if rate else None, trends)

    # links ---------------------------------------------------------------

    def _link_index(self) -> Dict[str, Any]:
        with self._lock:
            stamp = self.changed_at(self.links_path)
            if self._links is None or self._links[0] != stamp:
                document = self._load(self.links_path if stamp else self.old_links_path) or {"printings": [], "sealed": []}
                cards: Dict[int, List[Tuple[str, str, Products]]] = {}
                for card_id, code, rarity, products, method, tcg, *more in document["printings"]:  # version 2 had no more
                    guess, settles, disputed = (*more, *(0, (), 0)[len(more):])
                    cards.setdefault(card_id, []).append(
                        (code, sys.intern(rarity), Products(Link(tuple(products), sys.intern(method), guess == 1, tuple(settles), disputed == 1), tcg)))
                of_set: Dict[str, List[Dict[str, Any]]] = {}
                for row in document["sealed"]:
                    for ref in row.get("sets") or ():
                        of_set.setdefault(ref, []).append(row)
                self._links = (stamp, {"cards": cards, "sealed": {p["id"]: p for p in document["sealed"]}, "pages": document.get("pages") or {},
                                       "of_set": of_set if document["sealed"] and all("sets" in row for row in document["sealed"]) else None})
            return self._links[1]

    def page(self, product: int) -> str:
        """The address of a product at Cardmarket, for people to open."""
        return market_links.product_page(product, self._link_index()["pages"].get(str(product)))

    def products_of_set(self, ref: str) -> Optional[List[Dict[str, Any]]]:
        """The sealed products that surely belong to a set (its id): number, name, category. None: not worked out yet."""
        found = self._link_index()["of_set"]
        return None if found is None else found.get(ref, [])

    def products_of_sets(self) -> Dict[str, List[Dict[str, Any]]]:
        """The same for every set that has some."""
        return self._link_index()["of_set"] or {}

    def _products(self, ref: CardRef) -> Optional[Products]:
        rows = self._link_index()["cards"].get(ref.card_id, ())
        found = next((entry for code, rarity, entry in rows if code == ref.set_code and rarity == ref.rarity), None)
        if found is None:
            number, wanted = code_key(ref.set_code), rarity_name(ref.rarity)
            alike = [(code, entry) for code, rarity, entry in rows if code_key(code) == number and rarity_name(rarity) == wanted]
            own = {entry for code, entry in alike if same_print(code, ref.set_code)}
            same = own or {entry for _, entry in alike}
            # Two printings of other regions with the same number: neither may answer for a third.
            found = replace(next(iter(same)), other_language=True, other_print=not own) if len(same) == 1 else None
        recorded = self._recorded_links()
        stated = recorded.get(ref.key) or recorded.get(CardRef(*ref.printing).key)
        if stated:
            old = found or Products(Link((), OPEN))
            is_proven = old.link.confirmed and not old.other_print
            if stated.get("cardmarket") and not (stated.get("moved") and is_proven):  # nobody said it about this rarity
                old = replace(old, link=Link((stated["cardmarket"],), RECORDED, disputed=old.link.disputed), other_language=False, other_print=False, stated_by=stated.get("source") or "")
            return replace(old, tcgplayer=stated.get("tcgplayer") or old.tcgplayer)
        return found

    def _recorded_links(self) -> Dict[str, Dict[str, Any]]:
        stamp = self.changed_at(self.recorded_path)
        cached = self._recorded
        if cached is None or cached[0] != stamp:
            cached = self._recorded = (stamp, self.recorded())
        return cached[1]

    def _sealed(self, item: str) -> Optional[Products]:
        product = self.sealed_number(item)
        row = self._link_index()["sealed"].get(product)
        if row is None:
            return None
        stated = self._recorded_links().get(f"sealed:cm-{product}") or {}
        return Products(Link((product,), market_links.EXACT), stated.get("tcgplayer") or row["tcgplayer"], True,
                        tuple(row["contains"]) if row["contains"] else None)

    def products(self, item: Any) -> Optional[Products]:
        return self._products(item) if isinstance(item, CardRef) else self._sealed(str(item))

    def printings_by_product(self, cards: Iterable[Any]) -> Dict[int, List[CardRef]]:
        """The other way round: Cardmarket's product -> its printings. Only links that are certain or stated."""
        found: Dict[int, List[CardRef]] = defaultdict(list)
        for ref in references(cards):
            products = self._products(ref)
            if products and products.link.confirmed and len(products.link.products) == 1 and not products.other_language:
                found[products.link.products[0]].append(ref)
        return found

    # values --------------------------------------------------------------

    def _market(self, products: Optional[Products], context: "PriceBook.Context") -> Value:
        value = self._plain_market(products, context)
        if products is None or value.price.value is None:
            return value
        found = {*self._link_marks(products), *(mark for mark, there in (
            (CONVERTED, value.price.basis == "converted US price"), (DERIVED, value.price.basis == "derived from contents"),
            (FAR, price_rule.FAR_FLAG in value.price.flags)) if there)}
        return replace(value, marks=tuple(mark for mark in MARKS if mark in found))

    @staticmethod
    def _link_marks(products: Products) -> List[str]:
        """What is not certain about the products themselves."""
        marks = [OTHER_LANGUAGE] if products.other_language else []
        if products.link.products:
            by = LINK_BY_AGENT if _agent(products.stated_by) else LINK_BY_HAND
            marks += {market_links.ORDERED: [BY_PRICE], RECORDED: [by], OPEN: [UNPROVEN]}.get(products.link.method, [])
        return marks

    def _plain_market(self, products: Optional[Products], context: "PriceBook.Context") -> Value:
        if products is None:
            return Value(NOTHING, None, False, None)
        us = context.us.get(products.tcgplayer) if products.tcgplayer else None
        us_eur = us / context.rate if us and context.rate else None
        ids = products.link.products
        if len(ids) > 1 or (ids and not products.link.confirmed):
            price = price_rule.unconfirmed([price_rule.combine(context.guide.get(i, {})) for i in ids])
            return Value(price, context.guide_day if price.value or price.lowest_offer else None, False, products.link.method)
        guide = context.guide.get(ids[0], {}) if ids else {}
        price = price_rule.combine(guide, sealed=products.sealed, us_eur=us_eur, contents=self._contents(products, context),
                                   history=context.trends.get(ids[0]) if products.sealed and ids else None)
        day = context.us_day if price.state == "converted" else None if price.state == "none" else context.guide_day
        return Value(price, day, bool(ids) and products.link.confirmed,
                     products.link.method if ids else None, raw=guide.get("trend"), us_market=us,
                     us_date=context.us_day if us else None, rate=context.rate)

    def _contents(self, products: Products, context: "PriceBook.Context") -> Optional[float]:
        if not products.contains:
            return None
        box, boxes = products.contains
        value = price_rule.combine(context.guide.get(box, {}), sealed=True, history=context.trends.get(box)).value
        return value * boxes * price_rule.CASE_FACTOR if value else None

    def values(self, items: Iterable[Any], day: Optional[str] = None) -> List[Value]:
        """Values of many items on one day. Items are :class:`CardRef` or a sealed product id."""
        day, items = day or self.today().isoformat(), list(items)
        products = [self.products(item) for item in items]
        context = self._context(day, products)
        found = []
        for item, known in zip(items, products):
            found.append(self._or_stated(self._market(known, context), item, day))
        return found

    def reaches(self, day: str) -> bool:
        """Whether European prices were collected for this day, or shortly before it."""
        return _last(sorted(self.series.days("cardmarket")), day) is not None

    def _or_stated(self, value: Value, item: Any, day: str) -> Value:
        return value if value.price.value is not None and value.confirmed else self._stated_price(item, day) or value

    def stated(self, ref: CardRef) -> Optional[Value]:
        """The price somebody recorded for this printing, if it is recent enough to be used."""
        return self._stated_price(ref, self.today().isoformat())

    def own_price(self, held: CardRef, printing: CardRef, day: Optional[str] = None) -> Optional[Value]:
        """The price somebody stated for exactly this copy, saved under another id than the catalog's ``printing`` that
        answers for it, where that one has no sure value: what was said of the copy comes before a guess."""
        day = day or self.today().isoformat()
        if held.variant_id == printing.variant_id:
            return None
        stated = self._stated_price(held, day)
        if stated is None:
            return None
        known = self.values([printing], day)[0]
        return None if known.price.value is not None and known.confirmed else stated

    def _recorded_printings(self, references: Iterable[CardRef]) -> Dict[Printing, CardRef]:
        """The printings somebody recorded a price for, as the bulk file names them (without the picture)."""
        known = self._recorded_items()
        return {ref.printing: ref for ref in references if f"{ref.card_id}/{self.history().printing(ref.card_id, ref.variant_id)}" in known}

    def _stated_price(self, item: Any, day: str) -> Optional[Value]:
        """The newest EUR price a person or an assistant recorded; only used where the market gives no sure value."""
        earliest = (date.fromisoformat(day) - timedelta(days=RECORDED_AGE)).isoformat()
        points = [(p["t"], float(p["p"]), s["source"]) for s in self._recorded_series(item)
                  if s["currency"] == "EUR" and (s["source"] == "manual" or s["source"].startswith("agent:"))
                  and s["price_type"] not in ("offer", "low", "purchase")
                  for p in s["points"] if p.get("p") and earliest <= p["t"][:10] <= day]
        if not points:
            return None
        stamp, price, source = max(points)
        agent = _agent(source)  # an assistant's price never counts as sure
        return Value(Combined(price, price, price, "recorded price", price_rule.LOW if agent else price_rule.MEDIUM, (), None),
                     stamp[:10], True, RECORDED, source=source, raw=price, marks=(PRICE_BY_AGENT if agent else PRICE_BY_HAND,))

    def _recorded_series(self, item: Any) -> List[Dict[str, Any]]:
        index = self._recorded_items()
        if isinstance(item, CardRef):
            return index.get(f"{item.card_id}/{self.history().printing(item.card_id, item.variant_id)}", [])
        row = self._link_index()["sealed"].get(self.sealed_number(str(item)))
        return index.get(row["name"].lower(), []) if row else []

    def _recorded_items(self) -> Dict[str, List[Dict[str, Any]]]:
        store = self.history()
        everything = store.series()
        with self._lock:
            mark = (id(everything), self.changed_at(store.path), len(everything), store.names_stamp())
            if self._recorded_index is None or self._recorded_index[0] != mark:
                index: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
                for series in list(everything.values()):
                    subject = series["subject"]
                    if series["source"] in PURCHASE_SOURCES or series["price_type"] == "purchase":
                        continue  # what the owner paid is not a market price; the ledger shows it
                    if subject["kind"] == "variant":
                        index[f"{subject['card_id']}/{store.printing(subject['card_id'], subject['variant_id'])}"].append(series)
                    elif subject["kind"] == "product" and subject.get("name"):
                        index[subject["name"].lower()].append(series)
                self._recorded_index = (mark, dict(index))
            return self._recorded_index[1]

    # history -------------------------------------------------------------

    def chart(self, item: Any, ref: str, since: Optional[str] = None, until: Optional[str] = None,
              max_points: int = MAX_POINTS) -> List[Dict[str, Any]]:
        """All series of one item. A day without a price has no point; gaps stay gaps."""
        products = self.products(item)
        found: List[Dict[str, Any]] = []

        def add(name: str, source: str, currency: str, kind: str, label: str, points: List[Dict[str, Any]],
                confirmed: bool = True) -> None:
            if points:
                found.append({"id": name, "item_ref": ref, "source": source, "currency": currency, "kind": kind,
                              "label": label, "starts_on": points[0]["date"], "link_confirmed": confirmed,
                              "marks": self._link_marks(products) if products and not name.startswith("recorded:") else [],
                              "points": thin(points, max_points)})

        if products:
            rates = self.archive.rates()
            us = self._us_points(products, since, until)
            combined = self._combined_points(products, us, rates, since, until)
            ids = products.link.products
            add("combined", "cardmarket", "EUR", "combined", "Europe, Cardmarket", combined, products.link.confirmed)
            if products.link.confirmed and not products.sealed and len(ids) == 1:
                add("average", "cardmarket", "EUR", "average", "Average before the first recorded day",
                    self._averages(ids[0], since, until))
            for edition, days in us.items():
                add(f"tcgplayer:{edition}", "tcgplayer", "USD", "trend", f"US, TCGplayer, {edition}", [
                    _point(d.date, d.prices["market"], low=d.prices["low"]) for d in days if d.prices["market"]])
            for edition, days in us.items():
                converted = [_point(d.date, d.prices["market"] / rate[1], raw=d.prices["market"], rate=rate[1])
                             for d in days if d.prices["market"] and (rate := _rate(rates, d.date))]
                add(f"converted:{edition}", "tcgplayer", "EUR", "converted", f"US price in EUR, {edition}", converted)
        for series in self._recorded_series(item):
            points: Dict[str, Dict[str, Any]] = {}
            for point in series["points"]:
                day = point["t"][:10]
                if point.get("p") and (not since or day >= since) and (not until or day <= until):
                    points[day] = _point(day, float(point["p"]))
            details = [series["price_type"], *(str(series[k]) for k in ("condition", "language") if series.get(k))]
            add(f"recorded:{series['source']}:{':'.join(details)}", series["source"], series["currency"], "archived",
                f"{series['source']}, {', '.join(details)}", [points[d] for d in sorted(points)])
        return found

    def _us_points(self, products: Products, since: Optional[str], until: Optional[str]) -> Dict[str, List[Any]]:
        if not products.tcgplayer:
            return {}
        keys = {tcg_key(products.tcgplayer, edition): edition for edition in (*EDITIONS, "Other")}
        found = self.series.read_many("tcgplayer", list(keys), since, until)
        return {keys[key]: days for key, days in found.items() if days}

    def _combined_points(self, products: Products, us: Mapping[str, List[Any]], rates: Mapping[str, float],
                         since: Optional[str], until: Optional[str]) -> List[Dict[str, Any]]:
        earlier = _before(since, HISTORY_DAYS) if since and products.sealed else since
        box = products.contains[0] if products.contains else None
        found = self.series.read_many("cardmarket", [*products.link.products, *([box] if box else [])], earlier, until)
        by_product = {i: {d.date: d.prices for d in found[i]} for i in products.link.products}
        box_days = {d.date: d.prices for d in found[box]} if box else {}
        us_by_day: Dict[str, List[float]] = defaultdict(list)
        for days in us.values():
            for day in days:
                if day.prices["market"]:
                    us_by_day[day.date].append(day.prices["market"])
        us_days = sorted(self.series.days("tcgplayer"))
        points = []
        for day in sorted({d for days in by_product.values() for d in days}):
            if since and day < since:
                continue
            if not products.link.confirmed:
                price = price_rule.unconfirmed([price_rule.combine(days[day]) for days in by_product.values() if day in days])
                if price.value is not None:  # a range, never a line through the cheapest version
                    points.append({**_point(day, None, price.low, price.high, price.confidence)})
                continue
            prices = next(iter(by_product.values()))
            us_day = _last(us_days, day)
            us_rate = _rate(rates, us_day) if us_day else None
            us_eur = statistics.median(us_by_day[us_day]) / us_rate[1] if us_rate and us_by_day.get(us_day) else None
            contents = None
            if box and day in box_days:
                value = price_rule.combine(box_days[day], sealed=True, history=_trends(box_days, day)).value
                contents = value * products.contains[1] * price_rule.CASE_FACTOR if value else None
            price = price_rule.combine(prices[day], sealed=products.sealed, us_eur=us_eur, contents=contents,
                                       history=_trends(prices, day) if products.sealed else None)
            if price.value is not None:
                points.append(_point(day, price.value, price.low, price.high, price.confidence, prices[day]["trend"],
                                     us_rate[1] if us_eur and us_rate else None))
        return points

    def _averages(self, product: int, since: Optional[str], until: Optional[str]) -> List[Dict[str, Any]]:
        """What Cardmarket's own averages say about the weeks before the first recorded day."""
        first = next(iter(self.series.read("cardmarket", product)), None)
        if first is None:
            return []
        points = []
        for name, days in (("avg30", 30), ("avg7", 7)):
            start = (date.fromisoformat(first.date) - timedelta(days=days)).isoformat()
            if first.prices[name] and (not since or first.date >= since) and (not until or start <= until):
                points.append({**_point(first.date, first.prices[name]), "from_date": start})
        return points

    def revision(self) -> str:
        """Changes when any chart may have changed."""
        parts = [price_rule.RULE, self.series.revision(), self.changed_at(self.links_path), self.changed_at(self.recorded_path),
                 self.changed_at(self.archive.rates_path), self.changed_at(self.archive.exchange.hand_path),
                 self.changed_at(self.history().path)]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]


def _agent(source: str) -> bool:
    return source.startswith("agent:")


def product_number(item: Any) -> int:
    """``cm-123`` -> 123; -1 (no product) for anything else."""
    match = re.fullmatch(r"cm-(\d{1,12})", str(item))
    return int(match.group(1)) if match else -1


def _point(day: str, value: Optional[float], low: Optional[float] = None, high: Optional[float] = None,
           confidence: Optional[str] = None, raw: Optional[float] = None, rate: Optional[float] = None) -> Dict[str, Any]:
    def money(number: Optional[float]) -> Optional[float]:
        return None if number is None else round(number, 2)

    return {"date": day, "value": money(value), "low": money(low), "high": money(high), "confidence": confidence,
            "raw": money(raw), "rate": rate}


def references(cards: Iterable[Any]) -> Iterable[CardRef]:
    return (CardRef(int(card.id), p.set_code, p.set_rarity, p.image_id, p.variant_id or "") for card in cards for p in card.card_sets or [])


def _rate(rates: Mapping[str, float], day: str) -> Optional[Tuple[str, float]]:
    """The rate of the day, or the last one before it (weekends, holidays) up to a week back."""
    moment = date.fromisoformat(day)
    for back in range(PRICE_AGE + 1):
        stamp = (moment - timedelta(days=back)).isoformat()
        if stamp in rates:
            return stamp, rates[stamp]
    return None


def rarity_name(name: str) -> str:
    known = rarities.find(name)
    return known.name if known else name


def _before(day: str, days: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=days)).isoformat()


def _last(days: Sequence[str], day: str) -> Optional[str]:
    """The newest of ``days`` (sorted) up to ``day``, unless it is too old to be used."""
    at = bisect_right(days, day)
    return days[at - 1] if at and days[at - 1] >= _before(day, PRICE_AGE) else None


def _trends(days: Mapping[str, Mapping[str, Optional[float]]], day: str) -> List[float]:
    since = _before(day, HISTORY_DAYS)
    return [p["trend"] for d, p in days.items() if since <= d <= day and p["trend"]]


def thin(points: List[Dict[str, Any]], most: int) -> List[Dict[str, Any]]:
    """At most ``most`` points. Each stretch keeps its lowest and highest one, so no peak disappears."""
    if len(points) <= most:
        return points
    if most < 4:
        return [points[0], points[-1]][:most]
    inner, stretches = points[1:-1], (most - 2) // 2
    kept = [points[0]]
    height: Callable[[Dict[str, Any]], float] = lambda p: p["value"] if p["value"] is not None else p["high"]  # noqa: E731
    for n in range(stretches):
        part = inner[n * len(inner) // stretches:(n + 1) * len(inner) // stretches]
        if part:
            kept += sorted({id(p): p for p in (min(part, key=height), max(part, key=height))}.values(), key=lambda p: p["date"])
    return kept + [points[-1]]
