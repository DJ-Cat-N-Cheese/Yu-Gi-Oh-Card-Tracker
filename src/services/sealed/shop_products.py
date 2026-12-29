"""Find a sealed product by name in the product lists of Cardmarket and TCGplayer, which the automatic updates store.

What a name or a list says is taken over: the kind, the set if its name is there word for word, the boxes of a case.
Nothing else is filled in (contents are never guessed, see ``products``).

:func:`of_set` goes the other way, from a set to its products, and is stricter: see :mod:`src.services.set_products`.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.services import market_links
from src.services.catalog_sets import name_key
from src.services.market_values import PriceBook
from src.services.sealed.products import Stock, closed_quote, product_service, type_from_text
from src.services.shown_price import Shown, ShownPrices
from src.services.sources import SourceStore

CATEGORIES = {"Yugioh Display": "booster_box", "Yugioh Booster": "booster_pack", "Yugioh Structure Deck": "structure_deck",
              "Yugioh Starter Deck": "starter_deck", "Yugioh Collector Tins": "tin", "Yugioh Special Edition": "special_edition"}
NO_PRODUCTS = ("Yugioh Event Tickets",)
PACKS = re.compile(r"\((\d+)x? Boosters?\)", re.I)
_PACK = re.compile(r"\bpack\b", re.I)


@dataclass(frozen=True)
class ShopProduct:
    id: str
    name: str
    type: str
    foreign: bool  # Korean, Japanese and other Asian editions
    external_ids: Dict[str, str]
    set_code: Optional[str] = None
    set_name: Optional[str] = None
    packs_per_box: Optional[int] = None
    boxes_per_case: Optional[int] = None
    found_by: frozenset = field(default=frozenset(), repr=False)


def _kind(name: str, category: str) -> str:
    said = type_from_text(name)
    return said if said == "case" else CATEGORIES.get(category, said)


def _bare(name: str) -> str:
    """Only what names the set."""
    return _PACK.sub(" ", market_links.PACKAGING.sub(" ", re.sub(r"\[[^\]]*\]", " ", name)))


def shop_products(sealed: Sequence[Mapping[str, Any]], theirs: Mapping[str, Any], sets: Iterable[Mapping[str, Any]]) -> List[ShopProduct]:
    by_words: Dict[frozenset, List[Tuple[str, str]]] = {}
    by_bare: Dict[frozenset, List[Tuple[str, str]]] = {}  # without "Special Edition" and the like
    by_name: Dict[str, List[Tuple[str, str]]] = {}
    for one in sets:
        if one.get("code") and one.get("name"):
            entry = (str(one["code"]), str(one["name"]))
            by_name.setdefault(name_key(entry[1]), []).append(entry)
            by_words.setdefault(frozenset(market_links.words(entry[1])), []).append(entry)
            by_bare.setdefault(frozenset(market_links.words(_bare(entry[1]))), []).append(entry)

    def made(key: str, name: str, category: str, ids: Dict[str, str], group: Optional[str], boxes: Optional[int]) -> ShopProduct:
        kind, foreign = _kind(name, category), bool(market_links.FOREIGN.search(name))
        fits = by_name.get(name_key(group)) or [] if group else []
        full, bare = (frozenset(market_links.words(text)) for text in (name, _bare(name)))
        fits = fits or by_words.get(full) or by_words.get(bare) or by_bare.get(bare) or []
        code, title = fits[0] if len(set(fits)) == 1 and not foreign else (None, None)
        packs = PACKS.search(name) if kind == "booster_box" else None
        return ShopProduct(key, name, kind, foreign, ids, code, title, int(packs[1]) if packs else None, boxes,
                           frozenset(market_links.words(f"{name} {title or ''} {code or ''}")))

    groups = {row[0]: theirs["sets"].get(str(row[1])) for row in theirs["products"] if not row[3]}
    listed = [p for p in sealed if p.get("categoryName") not in NO_PRODUCTS]
    found, have = [], set()
    for row in market_links.sealed_rows(listed, theirs["products"]):
        ids = {"cardmarket": str(row["id"]), **({"tcgplayer": str(row["tcgplayer"])} if row["tcgplayer"] else {})}
        found.append(made(f"cm-{row['id']}", row["name"], row["category"], ids, groups.get(row["tcgplayer"]),
                          row["contains"][1] if row["contains"] else None))
        have.add((found[-1].type, frozenset(market_links.words(_bare(row["name"])))))
    for number, _, name, card, _ in theirs["products"]:
        kind = type_from_text(name)
        if card or kind == "other" or (kind, frozenset(market_links.words(_bare(name)))) in have:
            continue  # a card, no product, or one that Cardmarket has under another wording
        found.append(made(f"tcg-{number}", name, "", {"tcgplayer": str(number)}, groups.get(number), None))
    return found


def search(products: Iterable[ShopProduct], text: str = "", set_code: Optional[str] = None, kind: Optional[str] = None) -> List[ShopProduct]:
    """Every word of ``text`` has to begin a word of the name, the set or its code. The closest names come first."""
    wanted = market_links.words(text)
    fits = [p for p in products if (kind is None or p.type == kind) and (set_code is None or (p.set_code or "").upper() == set_code.upper())
            and all(any(have.startswith(word) for have in p.found_by) for word in wanted)]
    return sorted(fits, key=lambda p: (p.foreign, -len(wanted & p.found_by), len(p.name), p.name, p.id))


# What a set is mostly bought as comes first. A case holds what stands above it.
ORDER = ("booster_box", "booster_pack", "structure_deck", "starter_deck", "tin", "special_edition", "bundle", "other", "case")


def _in_order(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[Mapping[str, Any], str]]:
    """The products of a set with their kinds."""
    kinds = [(row, _kind(row["name"], row["category"])) for row in rows]
    return sorted(kinds, key=lambda one: (ORDER.index(one[1]), len(one[0]["name"]), one[0]["name"]))


def names_by_set(book: Optional[PriceBook]) -> Dict[str, List[Dict[str, str]]]:
    """What the catalog says about the sealed products of each set: all but what changes with the day."""
    return {ref: [{"id": f"cm-{row['id']}", "name": row["name"], "type": kind} for row, kind in _in_order(rows)]
            for ref, rows in (book.products_of_sets() if book else {}).items()}


@dataclass(frozen=True)
class SetProduct:
    id: str
    name: str
    type: str
    price: Shown
    url: str
    own: Tuple[Stock, ...] = ()  # the same product can be there in several languages; those with copies come first


def of_set(shown: ShownPrices, set_id: str) -> Optional[List[SetProduct]]:
    """The sealed products that surely belong to this set, with the price of today. None: not worked out yet."""
    rows = shown.book.products_of_set(set_id) if shown.book else None
    if rows is None:
        return None
    if not rows:
        return []
    stock = product_service.stock(with_prices=False)
    mine = {one.product.id: one.product for one in stock}
    own: Dict[Optional[str], List[Stock]] = {}
    for one in sorted(stock, key=lambda one: one.sealed + one.expected == 0):
        own.setdefault(one.product.external_ids.get("cardmarket"), []).append(one)
    table, day, found = shown.table({}), date.today().isoformat(), []
    for row, kind in _in_order(rows):
        same, price = tuple(own.get(str(row["id"]), ())), table.of_sealed(row["id"])
        if price.cents is None or price.state == "offer_only":  # as on the page of the own products: a price entered by hand is more than an offer
            said = next((said for said in (closed_quote(mine, one.product.item(), day) for one in same) if said.amount is not None), None)
            if said:
                price = Shown(said.amount, {"high": "normal", "medium": "medium"}.get(said.confidence, "low"), date=said.price_date)
        found.append(SetProduct(f"cm-{row['id']}", row["name"], kind, price, market_links.product_page(row["id"]), same))
    return found


def offers(shown: ShownPrices, rows: Iterable[Stock]) -> Dict[str, Shown]:
    """The cheapest offer for each own product without a price, as the page of its set shows it. It is no value and part of no sum."""
    without = [row.product for row in rows if row.price is not None and row.price.amount is None]
    if not without or shown.book is None:
        return {}
    table = shown.table({})
    found = {one.id: table.of_sealed(shown.book.sealed_number(one.id)) for one in without}
    return {ref: offer for ref, offer in found.items() if offer.state == "offer_only" and offer.cents is not None}


def states(shown: ShownPrices, rows: Iterable[Stock]) -> Dict[str, str]:
    """How sure each own product's price is, as the page of its set says it: a price that is only old is not a doubtful
    one, its day says it. Only where that page shows the same amount; else the price says it itself."""
    priced = [row for row in rows if row.price is not None and row.price.amount is not None]
    if not priced or shown.book is None:
        return {}
    table = shown.table({})
    found = {row.product.id: (table.of_sealed(shown.book.sealed_number(row.product.id)), row) for row in priced}
    return {ref: price.state for ref, (price, row) in found.items() if price.cents == row.price.amount and price.state != "offer_only"}


class ShopProducts:
    """The lists of this installation, read once until one of them changes."""

    def __init__(self, store: Callable[[], SourceStore]):
        self._store, self._lock = store, threading.Lock()
        self._kept: Optional[Tuple[Any, List[ShopProduct]]] = None

    def all(self, sets: Sequence[Mapping[str, Any]]) -> Optional[List[ShopProduct]]:
        """None: no list was stored yet."""
        store = self._store()

        def changed(name: str) -> Optional[int]:
            try:
                return os.stat(store.document_path(name)).st_mtime_ns
            except OSError:
                return None

        stamps = (changed("cardmarket_sealed"), changed("tcgplayer_products"))
        if stamps == (None, None):
            return None
        stamp = (*stamps, len(sets), hash(tuple((s.get("code"), s.get("name")) for s in sets)))
        with self._lock:
            if self._kept is None or self._kept[0] != stamp:
                sealed = (store.read("cardmarket_sealed") or {}).get("products") or []
                theirs = store.read("tcgplayer_products") or {"products": [], "sets": {}}
                self._kept = (stamp, shop_products(sealed, theirs, sets))
            return self._kept[1]
