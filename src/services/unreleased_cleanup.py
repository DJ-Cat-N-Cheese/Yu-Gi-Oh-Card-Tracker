"""The unreleased printings that are in the card database already (#631): a list, and a clean-up that can be undone.

A printing that somebody owns or has waiting is never removed. What is removed comes back by itself on its release day."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from src.core.persistence import exclusive_files, persistence
from src.services import catalog_overlay, printing_moves, updates
from src.services.art_sources import CODE_RE, same_print
from src.services.async_utils import io_bound
from src.services.unreleased import release_finder
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    card_id: int
    name: str
    variant_id: str
    set_code: str
    set_name: str
    set_rarity: str
    image_id: Optional[int]
    released: str
    in_use: bool  # somebody owns it or has it waiting, or a deck needs the card: it is never removed


def _print(code: str) -> str:
    """The same for every language of one print: ALP-EN001 and ALP-DE001."""
    match = CODE_RE.match(code.strip())
    return f"{match['prefix']}-{match['num']}".upper() if match else code.strip().upper()


class Unreadable(ValueError):
    """A file that could name a printing cannot be read. Raised before anything is changed."""


class _Named:
    """Every printing that a file besides the card database names. One file that cannot be read stops everything, as it
    could name any."""

    def __init__(self) -> None:
        self.ids: Set[str] = set()
        self.prints: Dict[str, List[Tuple[Optional[int], str, Optional[str]]]] = {}

    def add(self, card_id: Optional[int], code: str, rarity: Optional[str]) -> None:
        """``rarity`` None: not decided yet, so it can be any."""
        self.prints.setdefault(_print(code), []).append((card_id, code.strip().upper(), rarity.strip().casefold() if rarity else None))

    def has(self, card_id: int, variant_id: str, set_code: str, rarity: str) -> bool:
        """By its id, or as the same print in any language: a German copy has an id of its own."""
        rarity = rarity.strip().casefold()
        return variant_id in self.ids or any(
            owner in (None, card_id) and theirs in (None, rarity) and same_print(code, set_code.strip())
            for owner, code, theirs in self.prints.get(_print(set_code), ()))

    def read(self, document: Any, card_id: Optional[int] = None) -> None:
        if isinstance(document, list):
            for item in document:
                self.read(item, card_id)
        if not isinstance(document, dict):
            return
        item = document.get("item")
        if isinstance(item, dict) and item.get("kind") == "card":  # the ledger: "card id/variant id"
            owner, _, variant_id = str(item.get("key")).partition("/")
            self.ids.add(variant_id)
            self.read(item.get("info"), int(owner) if owner.isdigit() else None)
        card_id = document["card_id"] if isinstance(document.get("card_id"), int) else card_id
        if isinstance(document.get("variant_id"), str):
            self.ids.add(document["variant_id"])
        code, rarity = document.get("set_code"), document.get("rarity") or document.get("set_rarity")
        if isinstance(code, str) and code.strip():
            self.add(card_id, code, rarity if isinstance(rarity, str) else None)
        codes, rarities = document.get("codes"), document.get("rarities")  # what a scan line thinks possible
        if isinstance(codes, list):
            for possible in (c for c in codes if isinstance(c, str)):
                for one in [r for r in rarities or () if isinstance(r, str)] if isinstance(rarities, list) else []:
                    self.add(card_id, possible, one)
                if not rarities:
                    self.add(card_id, possible, None)
        for value in document.values():
            self.read(value, card_id)


def _data_root() -> str:
    return os.path.dirname(persistence.data_dir)


def _named_in_files() -> _Named:
    named, data = _Named(), _data_root()
    for path in printing_moves.record_files(data):
        with open(path, encoding="utf-8") as handle:
            named.read(json.load(handle))
    journal = os.path.join(data, "ledger", "journal.jsonl")
    if os.path.exists(journal):
        with open(journal, encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    named.read(json.loads(line))
    return named


def _listed(cards: Iterable[Any]) -> List[Entry]:
    """The unreleased printings of ``cards``. Run off the event loop."""
    find = release_finder(ygo_service._set_registry, updates.catalog_updates.store.announced())
    found = [(card, [(s, day) for s in card.card_sets if (day := find(s.set_code, s.set_name, s.set_rarity))]) for card in cards]
    found = [(card, printings) for card, printings in found if printings]
    if not found:
        return []
    needed, owned = updates.catalog_updates._references()  # ids of cards and pictures in collections and decks
    named = _named_in_files()
    for card_id, code, rarity in owned.names:
        named.add(card_id, code, rarity)
    entries = []
    for card, printings in found:
        # Without any printing the card leaves the database, so a card somebody needs keeps them.
        keeps_card = len(printings) == len(card.card_sets) and bool(needed & {card.id, *(i.id for i in card.card_images)})
        for s, day in printings:
            in_use = (keeps_card or owned.has(card.id, {"variant_id": s.variant_id, "set_code": s.set_code, "set_rarity": s.set_rarity})
                      or named.has(card.id, s.variant_id, s.set_code, s.set_rarity))
            entries.append(Entry(card.id, card.name, s.variant_id, s.set_code, s.set_name, s.set_rarity, s.image_id, day, in_use))
    return sorted(entries, key=lambda e: (e.released, e.set_code, e.name))


async def _set_days() -> None:
    try:
        await ygo_service.fetch_all_sets()
    except Exception as exc:  # noqa: BLE001 - without the list only Yugipedia's announcements count
        logger.warning("Set list unavailable: %s", exc)


async def listing(language: str) -> List[Entry]:
    await _set_days()
    return await io_bound(_listed, await ygo_service.load_card_database(language))


async def remove(language: str, variant_ids: Optional[Sequence[str]] = None) -> Tuple[int, Optional[str]]:
    """Take unreleased printings that nobody uses out of the card database: those named, or all. Each comes back by
    itself on its release day. Returns how many, and the name of the change for its undo."""
    await _set_days()

    async def work() -> int:
        cards = await ygo_service.load_card_database(language)

        def record() -> int:
            # Nobody can start to use one between the look at what is used and the write.
            with printing_moves.drafts_lock(_data_root()), exclusive_files(
                    *(os.path.join(persistence.data_dir, name) for name in persistence.list_collections())):
                try:
                    listed = _listed(cards)
                except (OSError, ValueError) as exc:
                    raise Unreadable(str(exc)) from exc
                chosen = [e for e in listed if not e.in_use and (variant_ids is None or e.variant_id in variant_ids)]
                if chosen:
                    ygo_service.overlay.update(language, lambda doc: _hide(doc, cards, chosen),
                                               summary=f"Removed {len(chosen)} printings that are not released yet")
                return len(chosen)

        count = await io_bound(record)
        if count:
            await ygo_service.save_card_database(await ygo_service._reload_view(language), language)
        return count

    return await updates.catalog_updates.edits.change(language, "Removed printings that are not released yet", work)


def _hide(doc: Dict[str, Any], cards: Iterable[Any], chosen: Sequence[Entry]) -> None:
    index = {(c.id, s.variant_id): s for c in cards for s in c.card_sets}
    for entry in chosen:
        op = ((doc["cards"].get(str(entry.card_id)) or {}).get("variants") or {}).get(entry.variant_id)
        if op and op.get("op") == "add":  # added by hand or by an import: kept, or it would not come back
            op["hidden_until"] = entry.released
            continue
        catalog_overlay.record_variant_delete(doc, entry.card_id, index[entry.card_id, entry.variant_id])
        doc["cards"][str(entry.card_id)]["variants"][entry.variant_id]["until"] = entry.released
