"""Applies automatic catalog updates to the base card database, and undoes them (docs/Updates.md).

:func:`run` is the job: check the sources, let :mod:`catalog_auto` decide, guard, back up, write, record. The
owner's edits live in the overlay and are never written here. Undo works on the stored before and after of every
changed card and leaves alone what a collection, a deck or a local edit uses, or what changed since.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import gzip
import hashlib
import io
import itertools
import json
import logging
import mmap
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import IO, Any, AsyncIterator, Awaitable, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core.models import ApiCard
from src.core.persistence import exclusive_files, persistence
from src.core.process_lock import LockTimeout, catalog_lock_file
from src.services import catalog_auto, catalog_base, catalog_faults, catalog_printings, catalog_sets, market_products, yugipedia_sets
from src.services.catalog_base import Packed, json_items
from src.services.catalog_overlay import OverlayError
from src.services.offload import Check, heavy, io_bound, stoppable, turn
from src.services.catalog_printings import Known, PrintingStore
from src.services.catalog_answers import CatalogAnswers
from src.services.catalog_edits import CatalogEdits
from src.services.catalog_repair import CatalogRepair
from src.services.sources import Checked, SourceClient, SourceError, iso, now, read_json, read_original, write_atomic, write_json
from src.services.update_scheduler import Job

logger = logging.getLogger(__name__)

YGO_API = "https://db.ygoprodeck.com/api/v7/"
WAIT_FOR_BACKUP = 120.0  # seconds: a backup copies all files that belong together
KEEP_UPDATES = 60  # undo records; older ones are deleted
EXAMPLES = 5  # of the changes of an unusual download, for its question
UNUSUAL_SHARE, UNUSUAL_AT_LEAST = 0.02, 20  # of the cards of the last download: see :func:`unusual`
RULES = 3  # raise it when the rules of catalog_auto change, so that every catalog is looked at again
CONFIRM_AT_MOST = 100  # cards per run that Yugipedia is asked about, ten per request
RawCard = Dict[str, Any]


@dataclass
class Current:
    stamp: List[Any]
    overlay: Optional[Dict[str, Any]]
    base: Packed
    view: Packed


@dataclass
class Prepared:
    plan: Any
    base: Packed
    view: List[Any]
    before: List[RawCard]  # only the cards that look different, for the history
    after: List[RawCard]
    changed: bool


class UpdateRefused(Exception):
    """The update was not applied and nothing changed."""


def _without_prices(card: Optional[RawCard]) -> Optional[RawCard]:
    if card is None:
        return None
    bare = {k: v for k, v in card.items() if k != "card_prices"}
    bare["card_sets"] = [{k: v for k, v in s.items() if k not in ("set_price", "one_source")} for s in card.get("card_sets") or []]
    return bare


def _stat(path: str) -> Optional[os.stat_result]:
    try:
        return os.stat(path)
    except OSError:
        return None


class _Shown:
    """Packed cards as the app's objects, one at a time and as often as asked."""

    def __init__(self, cards: Packed):
        self.cards = cards

    def __iter__(self) -> Iterator[ApiCard]:
        from src.services.ygo_api import parse_cards_data

        for raw in self.cards:
            yield from parse_cards_data([raw])


def _parse(body: IO[bytes]) -> Dict[str, Packed]:
    return {"data": Packed(json_items(body))}


def _pack(download: Mapping[str, Packed]) -> Packed:
    """A YGOPRODeck download in the form the app stores cards in."""
    from src.services.ygo_api import _serialize_cards, parse_cards_data

    return Packed(_serialize_cards(parse_cards_data([card]))[0] for card in download["data"])


def _difference(was: Mapping[str, Any], card: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The first value of a card that a download changes or takes away, None if there is none. Field "id": the card is gone,
    "card_sets": a printing is, or it has another rarity."""
    if card is None:
        return {"field": "id", "current": was["id"], "proposed": None}
    for key in catalog_auto.CARD_FIELDS:
        if (card.get(key) or None) != (was.get(key) or None):
            return {"field": key, "current": was.get(key), "proposed": card.get(key)}
    old, new = ({(s.get("set_code"), s.get("set_rarity")) for s in c.get("card_sets") or []} for c in (was, card))
    if old <= new:
        return None
    code, rarity = min(old - new, key=str)
    instead = sorted(str(r) for c, r in new - old if c == code)
    return {"field": "card_sets", "current": f"{code}, {rarity}", "proposed": f"{code}, {instead[0]}" if instead else None}


def unusual(new: Packed, old: Optional[Packed], examples: Optional[List[Dict[str, Any]]] = None) -> int:
    """How many cards differ from the last download in a way that is rare, if that is far more than usual, else 0.
    New cards, new printings, prices and pictures do not count. Between real downloads three days apart it was one card
    of 14,178; the edits and corrections of a whole catalog came to about 200. ``examples`` gets the first of them."""
    if not old:
        return 0
    count = 0
    for was in old:
        found = _difference(was, new.get(was["id"]))
        count += found is not None
        if found and examples is not None and len(examples) < EXAMPLES:
            examples.append({"card_id": was["id"], "name": was["name"], **found})
    return count if count > max(UNUSUAL_AT_LEAST, len(old) * UNUSUAL_SHARE) else 0


def check_cards(value: Any) -> Checked:
    cards = value["data"]
    if not all(isinstance(c["id"], int) and c["name"] and c["type"] for c in cards):
        return Checked(0, "a card without id, name or type")
    return Checked(sum(len(c.get("card_sets") or []) for c in cards) + len(cards),
                   None if cards else "no cards")


def check_sets(value: Any) -> Checked:
    good = [s for s in value if s["set_name"] and s["set_code"]]
    return Checked(len(good), None if good else "no sets")


class Owned:
    """The printings in the collections. A collection may have another id for a printing than the catalog, so the same
    set code with the same rarity counts as well."""

    def __init__(self) -> None:
        self.ids: Set[str] = set()
        self.names: Set[Tuple[int, str, str]] = set()
        self.counts: List[Tuple[str, Tuple[int, str, str], int]] = []
        self.copies: Dict[Tuple[int, str, str], Set[Tuple[str, Optional[int]]]] = {}  # with id and artwork

    @staticmethod
    def _name(card_id: int, set_code: str, rarity: str) -> Tuple[int, str, str]:
        return int(card_id), (set_code or "").strip().upper(), (rarity or "").strip().casefold()

    def add(self, card: Any) -> None:
        for variant in card.variants:
            if variant.variant_id:
                self.ids.add(variant.variant_id)
            name = self._name(card.card_id, variant.set_code, variant.rarity)
            self.names.add(name)
            self.counts.append((variant.variant_id, name, variant.total_quantity))
            self.copies.setdefault(name, set()).add((variant.variant_id, variant.image_id))

    def count(self, card_id: int, question: Mapping[str, Any]) -> int:
        """Copies of the printing of a question; one that ``has`` finds counts, by its id or by its name."""
        name = self._name(card_id, question.get("set_code") or "", question.get("rarity") or "")
        return sum(number for vid, other, number in self.counts if other == name or vid and vid == question.get("variant_id"))

    def has(self, card_id: int, printing: Mapping[str, Any]) -> bool:
        return printing.get("variant_id") in self.ids or self._name(card_id, printing.get("set_code") or "", printing.get("set_rarity") or "") in self.names

    def loses(self, card_id: int, printing: Mapping[str, Any], others: List[Mapping[str, Any]], first: Optional[int]) -> bool:
        """Whether copies are without their printing if this one goes and ``others`` of the card stay. Unlike ``has``
        this looks at the artwork: the same code and rarity with another picture is another printing. No artwork named
        means the first one of the card."""
        if printing.get("variant_id") in self.ids:
            return True
        name = self._name(card_id, printing.get("set_code") or "", printing.get("set_rarity") or "")
        equal = {o.get("variant_id") for o in others if self._name(card_id, o.get("set_code") or "", o.get("set_rarity") or "") == name}
        return any(variant_id not in equal and (not equal or (image or first) == (printing.get("card_image_id") or first))
                   for variant_id, image in self.copies.get(name, ()))


class CatalogUpdates:
    def __init__(self, client: SourceClient, service: Any = None, store: Optional[PrintingStore] = None,
                 today: Optional[Callable[[], str]] = None):
        self.client = client
        self._service = service
        self.store = store or PrintingStore()
        self.confirmed: Dict[int, Dict[str, Any]] = {}  # Yugipedia's word on changed cards, during one run
        self.english: Optional[Dict[str, catalog_auto.Pictures]] = None  # which picture is in which printing there, during one run
        self.repair = CatalogRepair(self)
        self.answers = CatalogAnswers(self)
        self.edits = CatalogEdits(self)
        self.today = today or (lambda: client.clock().date().isoformat())

    @property
    def service(self) -> Any:
        if self._service is None:
            from src.services.ygo_api import ygo_service

            return ygo_service
        return self._service

    # sources -------------------------------------------------------------

    async def fetch_sets(self) -> int:
        rows = await self.client.download("ygoprodeck_sets", YGO_API + "cardsets.php", check=check_sets)
        if rows is None:
            return 0
        count = await self.service.store_set_list(rows)
        await self.client.keep("ygoprodeck_sets")
        return count

    async def version(self) -> str:
        data = await self.client.json(YGO_API + "checkDBVer.php")
        try:
            return str(data[0]["database_version"])
        except (LookupError, TypeError) as exc:
            raise SourceError("ygoprodeck", "the version answer has another format") from exc

    async def run(self, progress: Callable[[str], None] = lambda _: None, dry_run: bool = False) -> Dict[str, Any]:
        """The daily job. Downloads only what changed, then updates every language on disk."""
        service = self.service
        await self.answers.resume()  # an update must not build on half an answer
        await io_bound(self.repair.mend)  # nor on half a correction
        if not service.database_languages():
            await service.load_card_database("en")  # first start: the full download
        languages = sorted(service.database_languages(), key=lambda lang: (lang != "en", lang))
        version = await self.version()
        await io_bound(self._settle)
        self.run_id, self.unusual = str(uuid.uuid4()), {}
        state = await io_bound(read_json, self.store.path("state")) or {}
        done = state.get("versions") or {}
        if version != state.get("sets_version"):
            progress("set list")
            await self.fetch_sets()
        await service.fetch_all_sets()
        lists = await io_bound(self._list_stamp)
        released = max((a["released"] for a in await io_bound(self.store.announced)
                        if a.get("released") and a["released"] <= self.today()), default="-")
        products, sold = await heavy(self._products)
        stamp = f"{version}/{lists}/{RULES}/{released}/{sold}"
        waiting = [lang for lang in languages if dry_run or done.get(lang) != stamp]
        result: Dict[str, Any] = {"version": version, "languages": {}}
        problems: List[str] = []
        if waiting:
            facts, coming = None, []  # what the sources say per set code: from the English cards, for every language
            self.confirmed: Dict[int, Dict[str, Any]] = {}
            self.english = None
            for language in waiting:
                progress(f"cards ({language})")
                name = f"ygoprodeck_{language}"
                previous = await heavy(self._pack_stored, name)
                new = None
                if previous is None or not str(done.get(language) or "").startswith(f"{version}/"):
                    params = {} if language == "en" else {"language": language}
                    raw = await self.client.download(name, YGO_API + "cardinfo.php", params, check=check_cards, reuse=False, parse=_parse)
                    new = await heavy(_pack, raw) if raw is not None else None
                    del raw
                refused = await heavy(self._too_different, language, new, previous, version, done) if new is not None else False
                if refused:
                    new = None  # everything but this download still goes on
                if facts is None:
                    english = new or previous if language == "en" else await heavy(self._pack_stored, "ygoprodeck_en")
                    facts, coming = await stoppable(self.facts, english or new or previous, bool(english), not dry_run, products)
                    del english
                try:
                    result["languages"][language] = await self.apply(language, new or previous, previous, facts, coming, dry_run)
                except (UpdateRefused, catalog_base.CatalogGuardError, OverlayError) as exc:
                    problems.append(f"{language}: {exc}")  # nothing was written; the other languages go on
                    continue
                if dry_run:
                    self.client._held.pop(name, None)
                    await io_bound(self.client.store.drop_held, "ygoprodeck", name)
                    continue
                if refused:
                    continue
                if new is not None:
                    await self.client.keep(name)
                done[language] = stamp
                await io_bound(write_json, self.store.path("state"), {"versions": done, "sets_version": version})
        await self.client.succeeded("ygoprodeck")
        if not dry_run:
            failed = {problem.partition(":")[0] for problem in problems}
            waiting = await self.answers.carry_waiting()
            result["repair"] = await self.repair.run([lang for lang in languages if lang not in failed], progress, waiting)
        if problems:
            raise UpdateRefused("; ".join(problems))
        totals = [r["counts"] for r in result["languages"].values()]
        result["changed"] = sum(t["cards"] + t["printings"] + t["fields"] for t in totals)
        # The status shows this; the lists themselves have their own files.
        result["languages"] = {lang: {**r["counts"], "update_id": r.get("update_id")} if not dry_run else r
                               for lang, r in result["languages"].items()}
        return result

    async def repair_now(self) -> Dict[str, Any]:
        """Correct what is wrong with what is here, without asking any source for an update."""
        await self.answers.resume()
        await io_bound(self.repair.mend)
        waiting = await self.answers.carry_waiting()
        languages = sorted(self.service.database_languages(), key=lambda lang: (lang != "en", lang))
        return await self.repair.run(languages, without=waiting, again=True)

    def _too_different(self, language: str, new: Packed, previous: Optional[Packed], version: str, done: Mapping[str, Any]) -> bool:
        """Whether a download waits for the owner's word because far more changed than usual."""
        examples: List[Dict[str, Any]] = []
        count = unusual(new, previous, examples)
        before = str(done.get(language) or "").partition("/")[0]
        if not count or f"{catalog_auto.MANY}:{before}" in self.store.review()["decided"]:
            return False
        group = catalog_auto._review_id(catalog_auto.MANY, before, version)
        self.unusual[language] = {
            "id": catalog_auto._review_id(catalog_auto.MANY, before, version, language), "group": group, "kind": catalog_auto.MANY,
            "language": language, "card_id": 0, "name": "YGOPRODeck", "seen": self.today(), "since": before,
            "field": "cards", "current": len(previous), "proposed": len(new), "examples": examples,
            "reason": f"{count} of {len(previous)} cards have another name, text, value or rarity than in the last download, "
                      "or are gone. Usually it is a handful. Nothing of this was taken over."}
        return True

    def _products(self) -> Tuple[catalog_printings.Products, str]:
        """What TCGplayer sells per set code, as (name, rarity), and a mark that changes with it."""
        found: Dict[str, List[Tuple[str, Optional[str]]]] = {}
        for _, _, name, number, rarity in (self.client.store.read(market_products.DOCUMENT) or {}).get("products") or ():
            if number and "-" in number:
                found.setdefault(number.strip().upper(), []).append((name, rarity))
        rows = sorted((code, sorted(map(str, listed))) for code, listed in found.items())
        return found, hashlib.sha256(json.dumps(rows).encode("utf-8")).hexdigest()[:12] if rows else "-"

    def _list_stamp(self) -> str:
        """Changes when a set list or a release date on Yugipedia changed."""
        return str((read_json(self.store.path("lists")) or {}).get("changed_at") or "-")

    def _pack_stored(self, name: str) -> Optional[Packed]:
        data = self.client.store.read(name, parse=_parse)
        return _pack(data) if data else None

    async def set_lists(self, progress: Callable[[str], None] = lambda _: None) -> Dict[str, Any]:
        """The daily job for Yugipedia's set lists. The first one takes some minutes and can be interrupted."""
        data = await yugipedia_sets.YugipediaSets(self.client, self.today).sync(progress)
        if data["changed"] or data["dates_changed"]:
            await io_bound(write_json, self.store.path("lists"), {"changed_at": data["checked_at"]})
        return {"lists": len(data["pages"]), "changed": data["changed"]}

    # apply ---------------------------------------------------------------

    def facts(self, cards: Iterable[RawCard], with_lists: bool, save: bool, products: catalog_printings.Products, check: Check) -> Tuple[Known, List[Any]]:
        """What the sources say per set code, and what they announce. Saved for lookups on the way."""
        def keep(codes: Dict[str, Dict[str, Any]]) -> None:
            check()
            if save:
                self.store.save(codes)

        coming, today = [], self.today()

        def rows() -> Iterator[yugipedia_sets.Row]:
            for row in yugipedia_sets.printings(yugipedia_sets.stored(self.client.store)):
                if catalog_auto.is_coming(row, today):
                    coming.append(row)
                yield row

        return catalog_auto.facts(cards, rows() if with_lists else (), today, keep, self._regional_codes(), products), coming

    def _regional_codes(self) -> Set[str]:
        """Codes in the files here that are not English ones, found in the text: no catalog is loaded for this."""
        found: Set[str] = set()
        for path in (self.service.overlay.path, *map(self.service._get_db_file, self.service.database_languages())):
            if os.path.exists(path) and os.path.getsize(path):
                with open(path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as text:
                    found.update(m[1] for m in re.finditer(rb'"set_code"\s*:\s*"([^"\\]+)"', text))
        return {code for code in (text.decode("utf-8").upper() for text in found) if "-EN" not in code}

    def _stamp(self, language: str) -> List[Any]:
        """Changes with every edit of the owner: the files the plan was made from."""
        return [(s.st_mtime_ns, s.st_size) if s else None for s in map(
            _stat, (self.service._get_db_file(language), self.service.overlay.path))]

    async def apply(self, language: str, ygo: Packed, previous: Optional[Packed], codes: Known,
                    coming: List[Any], dry_run: bool = False) -> Dict[str, Any]:
        """Plan and write one language. With ``dry_run`` only the plan is returned."""
        service = self.service
        if not await io_bound(service._is_migrated, language):
            raise UpdateRefused(f"The one-time move of local edits ({language}) is not finished yet")
        records = await self._confirm(language, ygo, previous)
        if language != "en" and self.english is None and "en" in service.database_languages():
            async with service._catalog_write("en"):
                shown = (await heavy(self._now, "en")).view
            self.english = await heavy(catalog_auto.pictures_of, shown)
            del shown
        # Planning takes seconds. The owner can edit meanwhile; if so, the plan is made again and edits wait for it.
        async with service._catalog_write(language):
            now_ = await heavy(self._now, language)
        prepared = await stoppable(self._plan, language, ygo, previous, codes, coming, records, now_)
        if language in self.unusual:
            prepared.plan.review.append(self.unusual[language])
        if dry_run:
            return self._summary(prepared.plan, full=True)
        async with self.whole(), service._catalog_write(language):
            if await io_bound(self._stamp, language) != now_.stamp:
                now_ = await heavy(self._now, language)
                prepared = await stoppable(self._plan, language, ygo, previous, codes, coming, records, now_)
                if language in self.unusual:
                    prepared.plan.review.append(self.unusual[language])
            summary = self._summary(prepared.plan)
            write = asyncio.ensure_future(heavy(self._write, language, prepared, now_))
            try:
                # Once the file is being written, a cancelled job still finishes this step.
                summary["update_id"] = await asyncio.shield(write)
            finally:
                await asyncio.wait([write])
                if not write.cancelled() and write.exception() is None and prepared.changed and language in service._cards_cache:
                    await heavy(service._publish_view, language, prepared.view)
            await heavy(self._save_facts, language, prepared.plan)
        return summary

    @staticmethod
    def _summary(plan: Any, full: bool = False) -> Dict[str, Any]:
        found: Dict[str, Any] = {"counts": plan.counts()}
        return {**found, "changes": plan.changes, "review": plan.review, "announced": plan.announced} if full else found

    def _now(self, language: str) -> Current:
        """What is there: the file, the overlay and the catalog as the owner sees it."""
        service = self.service
        stamp = self._stamp(language)
        doc = service._overlay_to_read()["languages"].get(language)
        with open(service._get_db_file(language), "rb") as handle:
            base = Packed(json_items(handle))
        shown = service._cards_cache.get(language)
        if shown is None:
            shown = service._view_of(base, doc)[0]
        return Current(stamp, doc, base, Packed(map(catalog_base.dump_card, shown)))

    async def _confirm(self, language: str, ygo: Packed, previous: Optional[Packed]) -> Dict[int, Dict[str, Any]]:
        """Ask Yugipedia about the cards whose name or stats changed. Without an answer they wait on the review list."""
        def wanted() -> List[int]:
            keys = ("name", *catalog_auto.STAT_FIELDS)
            changed = [c["id"] for c in ygo if catalog_auto.news(c, previous.get(c["id"]), keys)] if previous else []
            return [i for i in dict.fromkeys([*changed, *(card for card, _ in self._waiting(language))])
                    if i not in self.confirmed]

        ids = (await io_bound(wanted))[:CONFIRM_AT_MOST]
        if ids:
            try:
                self.confirmed.update(await yugipedia_sets.cards(self.client, ids))
            except SourceError as exc:
                logger.info("Changed names and stats wait: %s", exc)
        return self.confirmed

    def _waiting(self, language: str) -> Dict[Tuple[int, str], Any]:
        return {(i["card_id"], i["field"]): i["proposed"] for i in self.store.review()["items"]
                if i["language"] == language and catalog_auto.is_waiting(i)}

    def _plan(self, language: str, ygo: Packed, previous: Optional[Packed], codes: Known, coming: List[Any],
              records: Dict[int, Dict[str, Any]], current: Current, check: Check) -> Prepared:
        from src.services.ygo_api import _serialize_cards, parse_cards_data

        def normal(cards: Iterable[RawCard]) -> Packed:
            """As the app itself would store them."""
            return Packed(_serialize_cards(parse_cards_data([card]))[0] for card in cards)

        service, doc = self.service, current.overlay
        clean = normal(catalog_base.unbake(current.base, ygo, doc)[0])
        check()
        plan = catalog_auto.plan(catalog_auto.Inputs(
            language=language, base=clean, view=current.view, overlay=doc, ygo=ygo, previous=previous or Packed(),
            coming=coming, yugipedia_cards=records, set_date=self._set_dates(), today=self.today(), codes=codes,
            decided=self.store.review()["decided"], waiting=self._waiting(language), check=check,
            complete=catalog_faults.Lists(self.store).complete, english=None if language == "en" else self.english))
        base = normal(plan.base)
        plan.base = Packed()
        check()
        self._check_untouched(clean, base)
        preferred = {s["variant_id"] for c in current.view for s in c.get("card_sets") or [] if s.get("variant_id")}
        view, stats = service._view_of(base, doc, preferred)
        if stats.get("errors"):
            raise UpdateRefused(f"{stats['errors']} local edits could not be applied to the new data")
        check()
        shown = _Shown(current.view)
        catalog_base.check_view(shown, view, doc)
        changed = not base.same_text(current.base) and any(a != b for a, b in itertools.zip_longest(base, current.base))
        return Prepared(plan, base, view, *catalog_base.changed_cards(shown, view), changed)

    @staticmethod
    def _check_untouched(old: Packed, new: Packed) -> None:
        """A second, simple check on the file itself: every card and printing is still there, unchanged but for
        its price, and in the same order."""
        if new.ids[:len(old)] != old.ids:
            raise UpdateRefused("the update would drop or reorder cards")
        doubled = _doubled_ids(old)
        for card in old:
            if card["id"] in doubled:
                continue
            kept = (_without_prices(new.get(card["id"])) or {}).get("card_sets") or []
            mine = (_without_prices(card) or {})["card_sets"]
            if kept[:len(mine)] != mine:
                raise UpdateRefused(f"the update would change existing printings of card {card['id']}")

    def _set_dates(self) -> Callable[[str, str], Optional[str]]:
        registry = self.service._set_registry
        prefixes: Dict[str, List[str]] = {}
        dates: Dict[Tuple[str, str], str] = {}
        for entry in registry.values():
            code, day = str(entry.get("code") or "").upper(), entry.get("date")
            if day:
                prefixes.setdefault(code, []).append(day)
                for name in [entry.get("name"), *(entry.get("names") or [])]:
                    dates[(code, catalog_sets.name_key(name))] = day

        def find(set_code: str, set_name: str) -> Optional[str]:
            prefix = catalog_sets.prefix_of(set_code).upper()
            # Without the set's own name, only a date that holds for every set with this prefix counts.
            return dates.get((prefix, catalog_sets.name_key(set_name))) or max(prefixes.get(prefix) or [""]) or None

        return find

    def _write(self, language: str, prepared: Prepared, current: Current) -> Optional[str]:
        service, path, plan = self.service, self.service._get_db_file(language), prepared.plan
        if not prepared.changed:
            return None
        with lock_for(path):
            if self._stamp(language) != current.stamp:
                raise UpdateRefused("the card database changed while the update was prepared; it runs again later")
            self._backup_once(language, path)
            cards = {}
            for new in prepared.base:
                before, after = _without_prices(current.base.get(new["id"])), _without_prices(new)
                if before != after:
                    cards[str(new["id"])] = [before, after]
            record_id = None
            counts = plan.counts()
            summary = (f"Automatic catalog update ({language}): {counts['cards']} new cards, {counts['printings']} new "
                       f"printings, {counts['fields']} changed values")
            if cards:
                record_id = str(uuid.uuid4())
                self._begin({"id": record_id, "run": self.run_id, "language": language, "at": iso(now()), "summary": summary,
                             "counts": counts, "changes": plan.changes, "cards": cards}, path)
            with audit.batch("Automatic catalog update", reason=summary):
                try:
                    service._save_json_file(path, prepared.base.document())
                finally:
                    if record_id:
                        self._settle()
                service.overlay.unsaved.pop(language, None)
                service._audit_catalog(language, prepared.before, prepared.after)
        return record_id

    def _save_facts(self, language: str, plan: Any) -> None:
        """The derived files. The card database is already safe; if this fails the next run writes them again."""
        if language == "en" or not self.store.announced():
            self.store.save_announced(plan.announced)
        self.store.save_review(language, plan.review)
        self.store.save_doubts(language, plan.doubts)
        self.store.save_left_out(language, plan.left_out)

    # backup and undo -----------------------------------------------------

    def _backup_once(self, language: str, path: str) -> None:
        """One untouched copy of the database from before the first automatic update."""
        target = os.path.join(self.store.directory, "backup", f"{os.path.basename(path)}.gz")
        if os.path.exists(target):
            return
        packed = io.BytesIO()
        with open(path, "rb") as handle, gzip.GzipFile(fileobj=packed, mode="wb", compresslevel=6) as copy:
            shutil.copyfileobj(handle, copy, catalog_base.PART)
        write_atomic(target, packed.getvalue())
        with open(path, "rb") as handle, gzip.open(target, "rb") as copy:
            part = True
            while part:
                part = handle.read(1024 * 1024)
                if copy.read(len(part) or 1) != part:
                    raise UpdateRefused("the backup copy could not be verified")

    def _record_path(self, record_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f-]{36}", record_id):
            raise LookupError("No such update")
        return os.path.join(self.store.directory, "updates", f"{record_id}.json.gz")

    def _save_record(self, record: Mapping[str, Any]) -> None:
        write_atomic(self._record_path(record["id"]), gzip.compress(json.dumps(record, ensure_ascii=False).encode("utf-8"), 6))

    def _record(self, update_id: str) -> Dict[str, Any]:
        with gzip.open(self._record_path(update_id), "rb") as handle:
            return json.loads(handle.read())

    @contextlib.asynccontextmanager
    async def whole(self, refused: type = UpdateRefused) -> AsyncIterator[None]:
        """Nobody copies the data folder meanwhile: a backup has what is done in here completely or not at all. Taken
        before the lock of a language."""
        path = catalog_lock_file(os.path.dirname(self.service._get_db_file("en")))
        async with contextlib.AsyncExitStack() as held:
            try:
                await held.enter_async_context(turn(path, WAIT_FOR_BACKUP))
            except LockTimeout as exc:
                raise refused(str(exc)) from None
            yield

    def _list(self) -> List[Dict[str, Any]]:
        """Also the updates that only began. An error is raised, never taken for an empty list."""
        return read_original(self.store.path("updates"), list) or []

    def _begin(self, record: Mapping[str, Any], path: str) -> None:
        """Before the card database is written: how to undo it, and a note that it began. :meth:`_settle` ends it."""
        with lock_for(self.store.path("updates")):
            listed = self._list()  # first, so that nothing is written if it cannot be read
            self._save_record(record)
            note = {k: record[k] for k in ("id", "run", "language", "at", "summary", "counts")}
            write_json(self.store.path("updates"), [*listed, {**note, "begun": _digest(path)}])

    def _settle(self) -> None:
        """An update that began is either in the card database or never happened; also after a crash between the two."""
        with lock_for(self.store.path("updates")):
            begun = {u["language"] for u in self._list() if "begun" in u}
        for language in begun:
            path = self.service._get_db_file(language)
            with lock_for(path), lock_for(self.store.path("updates")):
                listed, gone = [], []
                for entry in self._list():
                    if "begun" in entry and entry["language"] == language:
                        if entry["begun"] == _digest(path) or not self._happened(entry["id"], path):
                            gone.append(entry)
                            continue
                        entry = {k: v for k, v in entry.items() if k != "begun"}
                    listed.append(entry)
                done = [e for e in listed if "begun" not in e]
                gone += done[:-KEEP_UPDATES]
                write_json(self.store.path("updates"), [e for e in listed if e not in gone])
                for entry in gone:
                    try:
                        os.remove(self._record_path(entry["id"]))
                    except OSError:
                        pass

    def _happened(self, update_id: str, path: str) -> bool:
        """The card database was changed since the update began: by the update, or by something after a crash?"""
        after = {int(cid): pair[1] for cid, pair in self._record(update_id)["cards"].items()}
        with open(path, "rb") as handle:
            return any(card["id"] in after and _without_prices(card) == after[card["id"]] for card in json_items(handle))

    def updates(self) -> List[Dict[str, Any]]:
        if any("begun" in u for u in self._list()):
            self._settle()
        return [u for u in self._list() if "begun" not in u]

    def update(self, update_id: str) -> Dict[str, Any]:
        """One automatic update with everything it changed."""
        listed = next((u for u in self.updates() if u["id"] == update_id), None)
        if listed is None:
            raise LookupError("No such update")
        return {**listed, "changes": self._record(update_id)["changes"]}

    def _references(self) -> Tuple[Set[int], "Owned"]:
        """Card (or picture) ids and printings that collections and decks use. Unreadable files stop the undo."""
        cards: Set[int] = set()
        printings = Owned()
        for filename in persistence.list_collections():
            for card in persistence.load_collection(filename).cards:
                cards.add(card.card_id)
                printings.add(card)
                cards.update(v.image_id for v in card.variants if v.image_id)
        for folder, _, files in os.walk(persistence.decks_dir):
            for name in files:
                if name.endswith(".ydk"):
                    with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                        cards.update(int(line) for line in handle.read().split() if line.isdigit())
        return cards, printings

    def printings_in_collections(self) -> "Owned":
        found = Owned()
        for filename in persistence.list_collections():
            for card in persistence.load_collection(filename).cards:
                found.add(card)
        return found

    async def undo(self, update_id: str) -> Dict[str, Any]:
        """Take an automatic update back, in every language of its run. ``kept`` lists what stays and why; for that the
        undo can be tried again."""
        updates = await io_bound(self.updates)
        listed = next((u for u in updates if u["id"] == update_id), None)
        if listed is None:
            raise LookupError("No such update")
        parts = [u for u in updates if u is listed or listed.get("run") and u.get("run") == listed["run"]]
        parts = [u for u in parts if not u.get("undone")]
        if not parts:
            raise UpdateRefused("This update is already undone")
        result: Dict[str, Any] = {"id": update_id, "reverted": 0, "kept": [], "languages": [u["language"] for u in parts]}
        async with self.whole():
            for part in parts:
                language, service = part["language"], self.service
                async with service._catalog_write(language):
                    view, done = await heavy(self._undo, part["id"], language)
                    if language in service._cards_cache:
                        await heavy(service._publish_view, language, view)
                    del view
                result["reverted"] += done["reverted"]
                result["kept"] += done["kept"]
        return result

    def _undo(self, update_id: str, language: str) -> Tuple[Any, Dict[str, Any]]:
        service, path = self.service, self.service._get_db_file(language)
        # Nobody can start to use a printing between the look at what is used and the write.
        collections = [os.path.join(persistence.data_dir, name) for name in persistence.list_collections()]
        with exclusive_files(*collections), lock_for(path):
            record = self._record(update_id)
            used_cards, used_printings = self._references()
            doc = service._overlay_to_read()["languages"].get(language) or {}
            edited = doc.get("cards") or {}
            with open(path, "rb") as handle:
                base = Packed(json_items(handle))
            shown = _Shown(Packed(map(catalog_base.dump_card, service._view_of(base, doc)[0])))
            kept: List[Dict[str, Any]] = []
            removed: List[Tuple[int, str]] = []
            result, left, count = Packed(), {}, 0

            def keep(card: RawCard, reason: str, **what: Any) -> None:
                kept.append({"card_id": card["id"], "language": language, "reason": reason, **what})
                left[str(card["id"])] = record["cards"][str(card["id"])]

            for card in base:
                before, after = record["cards"].get(str(card["id"])) or (None, None)
                now_ = _without_prices(card) if after else None
                if after is None or now_ == before:  # not of this update, or taken back by an earlier try
                    result.append(card)
                    continue
                if now_ != after:
                    keep(card, "changed since")
                    result.append(card)
                    continue
                local = (edited.get(str(card["id"])) or {}).get("variants") or {}
                if before is None:
                    ids = {s["variant_id"] for s in card.get("card_sets") or []}
                    pictures = {i["id"] for i in card.get("card_images") or []}
                    if {card["id"], *pictures} & used_cards or any(used_printings.has(card["id"], s) for s in card.get("card_sets") or []) or str(card["id"]) in edited:
                        keep(card, "in use")
                        result.append(card)
                    else:
                        removed += [(card["id"], i) for i in ids]
                        count += 1
                    continue
                had = {s["variant_id"] for s in before["card_sets"]}
                sets = []
                for s in card.get("card_sets") or []:
                    if s["variant_id"] not in had:
                        if not used_printings.has(card["id"], s) and s["variant_id"] not in local:
                            removed.append((card["id"], s["variant_id"]))
                            continue
                        keep(card, "in use", variant_id=s["variant_id"])
                    sets.append(s)
                old_pictures = {i["id"] for i in before.get("card_images") or []}
                needed = used_cards | {s.get("card_image_id") for s in sets} | {
                    (op.get("data") or {}).get("card_image_id") for op in local.values()}
                pictures = []
                for image in card.get("card_images") or []:
                    if image["id"] not in old_pictures:
                        if image["id"] not in needed:
                            continue
                        keep(card, "in use", image_id=image["id"])
                    pictures.append(image)
                back = {**before, "card_sets": sets}
                if "card_images" in card or pictures:
                    back["card_images"] = pictures
                if "card_prices" in card:
                    back["card_prices"] = card["card_prices"]
                if str(card["id"]) in left:
                    left[str(card["id"])] = [before, _without_prices(back)]
                count += _without_prices(back) != after
                result.append(back)
            view, stats = service._view_of(result, doc)
            if stats.get("errors"):
                raise UpdateRefused("local edits could not be applied to the earlier data")
            catalog_base.check_view(shown, view, doc, allow_removed=removed)
            whole = {k["card_id"] for k in kept if not {"variant_id", "image_id"} & set(k)}
            parts = {(k["card_id"], k.get("variant_id") or k.get("image_id")) for k in kept}
            reverted = [c["id"] for c in record["changes"] if c["card_id"] not in whole and (
                c["card_id"], c["proposed"] if c["kind"] == "artwork" else c.get("variant_id")) not in parts]
            # First of all: the next run must not bring back what is taken away now.
            self.store.record_decisions({i: {"decision": "undone"} for i in reverted}, iso(now()))
            with audit.batch("Undo automatic catalog update", reason=record["summary"]):
                service._save_json_file(path, result.document())
                service.overlay.unsaved.pop(language, None)
                service._audit_catalog(language, *catalog_base.changed_cards(shown, view))
            try:
                self._save_record({**record, "cards": left})
                with lock_for(self.store.path("updates")):
                    listed = self._list()
                    for entry in listed:
                        if entry["id"] == update_id:
                            entry.update({"kept": len(left)} if left else {"undone": iso(now()), "kept": 0})
                    write_json(self.store.path("updates"), listed)
            except OSError as exc:  # the undo itself is done; trying again finds nothing more to do
                logger.warning("The undo of %s could not be noted: %s", update_id, exc)
        return view, {"reverted": count, "kept": kept}

    # review list ---------------------------------------------------------

    async def accept(self, ids: Iterable[str], artworks: Optional[Mapping[str, List[int]]] = None,
                     note: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None) -> Dict[str, Any]:
        """Apply review items the owner chose. That is the owner's decision, so it goes into the overlay.

        An id may be that of a group: the same question in several languages. ``artworks``: for a question about
        artworks, by its id, the pictures that were printed under this code. ``note`` gets each part as soon
        as it is made: what ``undo_reviewed_update`` needs to take it back."""
        from src.core.models import ApiCardSet
        from src.core.utils import generate_variant_id
        from src.services.catalog_update import _now, normalize_rarity, update_job

        wanted, artworks = set(ids), artworks or {}
        items = [i for i in (await io_bound(self.store.review))["items"] if i["id"] in wanted or i["group"] in wanted]
        result: Dict[str, Any] = {"applied": 0, "skipped": []}

        async def noted(part: Dict[str, Any]) -> None:
            if note:
                await note(part)

        answered: List[Dict[str, Any]] = []
        used = (await io_bound(self._references))[1] if any(i["kind"] == "unlisted" for i in items) else Owned()
        for language in sorted({i["language"] for i in items}):
            fields: Dict[int, Dict[str, Any]] = {}
            expected: Dict[int, Dict[str, Any]] = {}
            printings, chosen = [], []
            for item in (i for i in items if i["language"] == language):
                if item["kind"] in (catalog_auto.MANY, "renumbered"):
                    answered.append(item)
                    continue
                if item["kind"] == "unlisted":
                    if used.has(item["card_id"], {**item, "set_rarity": item["rarity"]}):
                        result["skipped"].append({"id": item["id"], "reason": "a collection has copies of it"})
                    elif part := await self.service.delete_reviewed_printing(item["card_id"], item["variant_id"], language):
                        await noted(part)
                        answered.append(item)
                        result["applied"] += 1
                    continue
                pictures = artworks.get(item["group"]) or artworks.get(item["id"]) or []
                rarities = [item["rarity"]] if item["kind"] == "printing" and normalize_rarity(item["rarity"]) else []
                if item["kind"] == "artwork" and pictures and set(pictures) <= set(item["image_ids"]):
                    rarities = item["rarities"]
                elif item["kind"] == "printing":
                    pictures = [item["image_id"]]
                if item["kind"] == "field":
                    fields.setdefault(item["card_id"], {})[item["field"]] = item["proposed"]
                    expected.setdefault(item["card_id"], {})[item["field"]] = item["current"]
                elif rarities:
                    printings += [(item["card_id"], ApiCardSet(
                        variant_id=generate_variant_id(item["card_id"], item["set_code"], rarity, picture, item["set_name"]),
                        set_name=item["set_name"], set_code=item["set_code"], set_rarity=rarity,
                        card_image_id=picture)) for rarity in rarities for picture in pictures]
                else:
                    result["skipped"].append({"id": item["id"], "reason": "choose at least one of the listed artworks"
                                              if item["kind"] == "artwork" else "cannot be imported"})
                    continue
                chosen.append(item)
            done = await self.service.apply_reviewed_update(fields, [], printings, language=language, expected=expected)
            if done.get("undo"):
                await noted(done["undo"])
                await io_bound(update_job._save_undo, {"id": done["undo"]["id"], "at": _now(), "parts": [done["undo"]]})
            result["applied"] += done["fields"] + done["printings"]
            result["skipped"] += done["skipped"]
            missed = {(s.get("card_id"), s.get("field"), s.get("set_code")) for s in done["skipped"]}
            chosen = [i for i in chosen if (i["card_id"], i.get("field"), i.get("set_code")) not in missed
                      and (i["card_id"], None, None) not in missed]
            await io_bound(self.store.decide, [i["id"] for i in chosen], "applied", iso(now()))
        if answered:
            allowed = {f"{catalog_auto.MANY}:{i['since']}": {"decision": "applied"} for i in answered if i["kind"] == catalog_auto.MANY}
            await io_bound(self.store.record_decisions, allowed, iso(now()))
            await io_bound(self.store.decide, [i["group"] for i in answered], "applied", iso(now()))
            result["run_again"] = any(i["kind"] != "unlisted" for i in answered)
        return result

    def questions(self) -> List[Dict[str, Any]]:
        """The review list with one entry per question, whatever number of languages it concerns."""
        found: Dict[str, Dict[str, Any]] = {}
        for item in sorted(self.store.review()["items"], key=lambda i: i["language"] != "en"):
            if item["kind"] == "rarity" or catalog_auto.is_waiting(item):  # the first is from an older version
                continue
            entry = found.setdefault(item["group"], {**item, "id": item["group"], "languages": []})
            entry["languages"].append(item["language"])
        return list(found.values())

    def with_copies(self, questions: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """How many copies the collections have of the printings that an answer would remove."""
        if not any(q["kind"] == "unlisted" for q in questions):
            return list(questions)
        owned = self.printings_in_collections()
        return [{**q, "copies": owned.count(q["card_id"], q)} if q["kind"] == "unlisted" else q for q in questions]

    def jobs(self) -> List[Job]:
        return [Job("set_lists", "Set lists, regional codes and release dates", "yugipedia", timedelta(days=1),
                    self.set_lists, setting="catalog"),
                Job("catalog", "New sets, cards, artworks and rarities", "ygoprodeck", timedelta(days=1), self.run,
                    setting="catalog")]


def _digest(path: str) -> Optional[str]:
    """Of a file's content; None if there is none."""
    try:
        with open(path, "rb") as handle:
            found = hashlib.sha256()
            for part in iter(lambda: handle.read(catalog_base.PART), b""):
                found.update(part)
            return found.hexdigest()
    except FileNotFoundError:
        return None


def _doubled_ids(cards: Packed) -> Set[int]:
    seen: Set[int] = set()
    doubled: Set[int] = set()
    for number in cards.ids:
        (doubled if number in seen else seen).add(number)
    return doubled
