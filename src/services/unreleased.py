"""Printings that are not released yet (#631): the full refresh does not take them over, and those already in the
card database can be listed and removed (``unreleased_cleanup``).

A printing is unreleased only if something says so: Yugipedia's lists announce it for a later day, or the day of its
set is still to come. Where no day is known, it counts as released."""

from __future__ import annotations

from datetime import date
from typing import Any, Callable, Dict, Iterable, Mapping, Optional

from src.services import catalog_sets
from src.services.catalog_update import normalize_rarity


def today() -> str:
    return date.today().isoformat()


def release_finder(registry: Mapping[str, Mapping[str, Any]],
                   announced: Iterable[Mapping[str, Any]]) -> Callable[[str, str, str], Optional[str]]:
    """``(set code, set name, rarity)`` -> the day the printing comes out, if that day is still to come."""
    day = today()
    coming: Dict[Any, str] = {}
    for item in announced:
        if item.get("set_code") and (item.get("released") or "") > day:
            coming[item["set_code"].upper(), normalize_rarity(item.get("rarity"))] = item["released"]
    dates = catalog_sets.date_finder(registry)

    def find(set_code: str, set_name: str, rarity: str) -> Optional[str]:
        code = (set_code or "").strip().upper()
        found = coming.get((code, normalize_rarity(rarity))) or coming.get((code, None)) or dates(set_code or "", set_name or "")
        return found if found and found > day else None

    return find
