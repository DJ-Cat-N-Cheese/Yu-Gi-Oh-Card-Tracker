"""Duplicate passcodes in a card database file (#641).

An old refresh left some cards twice in ``card_db.json``: the same passcode (card id) as an OCG/YGOPRODeck
copy and a TCG copy, each with its own printings. Everything else in the app assumes one card per id, so
edits, the overlay and the reviewed update reached only one copy, or overwrote one with the other.

This module reports them and builds the merged card: one card per passcode with

* the printings of every copy (by variant id, then set code + rarity + artwork), so the collection and
  deck references (card id + variant id) stay valid;
* every artwork of every copy;
* per field the value Yugipedia confirms (from the catalog update's cached Yugipedia list, if there is
  one), else the non-empty value, else the first copy's value. The first copy is the one the overlay
  and the editors used, so local edits (kept in the overlay) still apply on top after the merge.

The merge itself is ``ygo_service.merge_duplicate_passcodes`` (audited, undoable).
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

MERGE_FIELDS = ("name", "type", "frameType", "desc", "typeline", "race", "atk", "def", "level", "scale",
                "linkval", "linkmarkers", "attribute", "archetype")
YUGIPEDIA_FIELDS = {"attribute", "level", "atk", "def", "linkval", "scale", "race"}


class DuplicatePasscodeError(ValueError):
    """The card id is in the database more than once: merge the duplicates first."""

    def __init__(self, card_id: int):
        super().__init__(f"Card {card_id} is in the database more than once; merge the duplicate passcodes "
                         "first (Settings → Card database update, or POST /api/v1/db/duplicates/merge)")
        self.card_id = card_id


def duplicate_ids(cards: Sequence[Any]) -> List[int]:
    seen, dups = set(), set()
    for card in cards:
        (dups if card.id in seen else seen).add(card.id)
    return sorted(dups)


def single_card(cards: Sequence[Any], card_id: int) -> Optional[Any]:
    """The card with ``card_id``; None if missing; :class:`DuplicatePasscodeError` if it is there twice."""
    found = [c for c in cards if c.id == card_id]
    if len(found) > 1:
        raise DuplicatePasscodeError(card_id)
    return found[0] if found else None


def load_yugipedia_cards(path: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
    """The catalog update's cached Yugipedia list (no network); {} without one."""
    path = path or os.path.join("data", "catalog_update", "yugipedia_cards.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return {int(k): v for k, v in (json.load(handle).get("cards") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def _dump(card: Any) -> Dict[str, Any]:
    return card.model_dump(mode="json", by_alias=True, exclude_unset=True)


def _printing(s: Any) -> Dict[str, Any]:
    return {"variant_id": s.variant_id, "set_code": s.set_code, "rarity": s.set_rarity, "image_id": s.image_id}


def _pick(field: str, values: List[Any], yp: Optional[Mapping[str, Any]], language: str) -> Tuple[int, str]:
    """(index of the copy whose value is kept, why)."""
    if yp:
        target = (yp.get("names") or {}).get(language) if field == "name" else (
            yp.get(field) if field in YUGIPEDIA_FIELDS else None)
        if target is not None:
            for index, value in enumerate(values):
                if value == target or (isinstance(value, str) and isinstance(target, str)
                                       and value.strip().lower() == target.strip().lower()):
                    return index, "Yugipedia"
    for index, value in enumerate(values):
        if not _empty(value):
            return index, "not empty" if any(_empty(v) for v in values) else "first copy"
    return 0, "first copy"


def merge_copies(copies: Sequence[Any], yp: Optional[Mapping[str, Any]] = None,
                 language: str = "en", referenced: Optional[set] = None) -> Tuple[Any, Dict[str, Any]]:
    """One card from the copies of a passcode, and what was decided. A printing that repeats another one
    (same set code, rarity and artwork) is dropped only if no collection uses its variant id."""
    referenced = referenced or set()
    base = copies[0].model_copy(deep=True)
    decisions: Dict[str, Any] = {}
    for field in MERGE_FIELDS:
        attr = "def_" if field == "def" else field
        values = [getattr(c, attr, None) for c in copies]
        if all(v == values[0] for v in values):
            continue
        index, why = _pick(field, values, yp, language)
        setattr(base, attr, values[index])
        decisions[field] = {"values": values, "kept": values[index], "from_copy": index, "why": why}
    sets, seen_ids, seen_keys = [], set(), {}
    dropped: Dict[str, str] = {}
    for copy in copies:
        for s in copy.card_sets:
            key = (s.set_code, (s.set_rarity or "").lower(), s.image_id)
            if s.variant_id and s.variant_id in seen_ids:
                continue
            if key in seen_keys and s.variant_id not in referenced:
                if s.variant_id and seen_keys[key]:
                    dropped[s.variant_id] = seen_keys[key]
                continue
            seen_ids.add(s.variant_id)
            seen_keys.setdefault(key, s.variant_id)
            sets.append(s.model_copy(deep=True))
    base.card_sets = sets
    if dropped:
        # dropped variant id -> the kept variant id with the same set code, rarity and artwork
        decisions["printings_dropped"] = dropped
    images, image_ids = [], set()
    for copy in copies:
        for image in copy.card_images or []:
            if image.id not in image_ids:
                image_ids.add(image.id)
                images.append(image.model_copy(deep=True))
    base.card_images = images
    return base, decisions


def duplicate_report(cards: Sequence[Any], yp_cards: Optional[Mapping[int, Mapping[str, Any]]] = None,
                     overlay_lang: Optional[Mapping[str, Any]] = None, language: str = "en",
                     referenced: Optional[set] = None) -> Dict[str, Any]:
    """Dry run: every duplicated passcode with its copies, the field differences, the printings, and the
    merged result. Changes nothing."""
    yp_cards = yp_cards or {}
    local_fields = {int(k): dict(v.get("fields") or {})
                    for k, v in ((overlay_lang or {}).get("cards") or {}).items()}
    rows = []
    for card_id in duplicate_ids(cards):
        copies = [c for c in cards if c.id == card_id]
        merged, decisions = merge_copies(copies, yp_cards.get(card_id), language, referenced)
        dropped = decisions.pop("printings_dropped", {})
        local = local_fields.get(card_id, {})
        for field, decision in decisions.items():
            if field in local and local[field] != decision["kept"]:
                decision["local_edit_shown"] = local[field]  # what the app shows: the local edit wins
        printings = [[_printing(s) for s in c.card_sets] for c in copies]
        total = sum(len(p) for p in printings)
        rows.append({
            "card_id": card_id,
            "copies": [{"name": c.name, "printings": p} for c, p in zip(copies, printings)],
            "differences": decisions,
            "merged": {"name": merged.name, "shown_name": local.get("name", merged.name),
                       "printings": len(merged.card_sets), "images": len(merged.card_images or [])},
            "printings_kept": len(merged.card_sets), "printings_total": total,
            "printings_dropped": dropped,
            "local_edits_on_top": sorted(local),
            "on_yugipedia": card_id in yp_cards,
        })
    return {"language": language, "duplicates": len(rows), "items": rows}
