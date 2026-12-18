"""Three-way merge for stale saves (#585).

A page loads a collection or deck, the user edits it, and meanwhile someone
else (the API, an agent, another tab) changes the same file. Saving the page's
copy as is would silently undo the other change. Instead the save merges:

    result = theirs + (mine - base)

where ``base`` is the file as the page loaded it, ``mine`` is the page's copy
and ``theirs`` is the file now.

* Collections are merged per entry (card, variant, condition, language,
  edition, storage, position): quantities add up their deltas; other fields
  take the side that changed them. Storage definitions and the collection's
  name/description merge per field. Two different changes to the same field,
  or a quantity that would drop below zero, are a conflict: nothing is saved
  and :class:`SaveConflictError` tells the caller to reload and ask.
* Decks are merged per section by card counts (the other side's additions are
  kept, both sides' removals apply); they never conflict.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Mapping, Optional

_MISSING = object()


class SaveConflictError(Exception):
    """The file changed since it was loaded and the changes cannot be combined.

    ``gone`` is True when the file was renamed or deleted elsewhere; saving
    would recreate it under the old name, so the only safe choice is reload.
    """

    def __init__(self, target: str, conflicts: List[str], gone: bool = False):
        self.target = target
        self.conflicts = conflicts
        self.gone = gone
        if gone:
            super().__init__(f"{target} was renamed or deleted elsewhere since it was opened")
            return
        shown = "; ".join(conflicts[:3]) + (f"; and {len(conflicts) - 3} more" if len(conflicts) > 3 else "")
        super().__init__(f"{target} was changed elsewhere since it was opened, and the changes conflict: {shown}")


def _merge_value(base: Any, mine: Any, theirs: Any) -> Any:
    if mine == base:
        return theirs
    if theirs == base or mine == theirs:
        return mine
    raise ValueError


def _merge_mapping(base: Mapping, mine: Mapping, theirs: Mapping, label: str, conflicts: List[str],
                   prefer_mine: bool = False) -> Dict:
    """Per-key three-way merge of flat mappings (missing keys count as absent)."""
    result: Dict[str, Any] = {}
    for key in list(theirs) + [k for k in mine if k not in theirs]:
        try:
            value = _merge_value(base.get(key, _MISSING), mine.get(key, _MISSING), theirs.get(key, _MISSING))
        except ValueError:
            conflicts.append(f"{label} {key!r} changed on both sides")
            if not prefer_mine:
                continue
            value = mine.get(key, _MISSING)
        if value is not _MISSING:
            result[key] = value
    return result


def _merge_entry(key: str, base: Optional[Dict], mine: Optional[Dict], theirs: Optional[Dict],
                 conflicts: List[str], prefer_mine: bool = False) -> Optional[Dict]:
    if mine == base:
        return theirs
    if theirs == base or mine == theirs:
        return mine
    quantity = (theirs or {}).get("quantity", 0) + (mine or {}).get("quantity", 0) - (base or {}).get("quantity", 0)
    template = theirs or mine or base or {}
    label = f"{template.get('name')} ({template.get('set_code')}, {template.get('storage_location') or 'unassigned'})"
    if quantity < 0:
        conflicts.append(f"{label}: both sides removed copies")
        return mine if prefer_mine else None
    if quantity == 0:
        return None
    row: Dict[str, Any] = {}
    for field in set(base or {}) | set(mine or {}) | set(theirs or {}):
        if field == "quantity":
            continue
        # A side without the entry did not change its fields.
        b = base.get(field) if base is not None else _MISSING
        m = mine.get(field) if mine is not None else b
        t = theirs.get(field) if theirs is not None else b
        if b is _MISSING:  # added on both sides
            m = t if m is _MISSING else m
            t = m if t is _MISSING else t
        try:
            row[field] = _merge_value(b, m, t)
        except ValueError:
            conflicts.append(f"{label}: {field} changed on both sides")
            row[field] = m
    row["quantity"] = quantity
    return row


def merge_collection_snapshots(base: Mapping, mine: Mapping, theirs: Mapping, target: str,
                               prefer_mine: bool = False) -> Dict[str, Any]:
    """Merge ``audit_snapshots.collection_snapshot`` dicts; raise on conflicts.

    With ``prefer_mine`` (the user chose "Overwrite with mine") conflicts are
    resolved in favour of ``mine`` and every other change is still merged.
    """
    conflicts: List[str] = []
    entries: Dict[str, Any] = {}
    b_entries, m_entries, t_entries = base["entries"], mine["entries"], theirs["entries"]
    for key in list(t_entries) + [k for k in m_entries if k not in t_entries] + [
            k for k in b_entries if k not in t_entries and k not in m_entries]:
        if key in entries:
            continue
        row = _merge_entry(key, b_entries.get(key), m_entries.get(key), t_entries.get(key), conflicts, prefer_mine)
        if row is not None:
            entries[key] = row
    storage: Dict[str, Any] = {}
    b_storage, m_storage, t_storage = base["storage"], mine["storage"], theirs["storage"]
    for name in list(t_storage) + [n for n in m_storage if n not in t_storage]:
        b, m, t = b_storage.get(name), m_storage.get(name), t_storage.get(name)
        try:
            value = _merge_value(b, m, t)
        except ValueError:
            if b is not None and m is not None and t is not None:
                value = _merge_mapping(b, m, t, f"storage {name!r} field", conflicts, prefer_mine)
            else:
                conflicts.append(f"storage {name!r} was removed on one side and changed on the other")
                if not prefer_mine:
                    continue
                value = m
        if value is not None:
            storage[name] = value
    meta = _merge_mapping(base["meta"], mine["meta"], theirs["meta"], "collection field", conflicts, prefer_mine)
    _check_moves(b_entries, m_entries, t_entries, entries, conflicts)
    if conflicts and not prefer_mine:
        raise SaveConflictError(target, conflicts)
    return {"meta": meta, "entries": entries, "storage": storage}


def _identity(row: Mapping[str, Any]) -> tuple:
    """An entry without its place: card, variant, condition, language, edition."""
    return (row.get("card_id"), row.get("variant_id"), row.get("condition"), row.get("language"),
            bool(row.get("first_edition")))


def _totals(entries: Mapping[str, Mapping[str, Any]]) -> Counter:
    totals: Counter = Counter()
    for row in entries.values():
        totals[_identity(row)] += row.get("quantity") or 0
    return totals


def _check_moves(base: Mapping, mine: Mapping, theirs: Mapping, result: Mapping, conflicts: List[str]) -> None:
    """A move on my side (same copies, other place) must not bring back copies
    that the other side removed meanwhile (R1-06): per card identity the result
    must hold the other side's total when my side only moved copies."""
    b_tot, m_tot, t_tot, r_tot = _totals(base), _totals(mine), _totals(theirs), _totals(result)
    for ident in set(b_tot) | set(m_tot):
        if m_tot[ident] != b_tot[ident] or t_tot[ident] == b_tot[ident]:
            continue  # not a pure move on my side, or the other side kept the copies
        moved = any(
            _identity(row) == ident and (base.get(key) or {}).get("quantity") != row.get("quantity")
            for key, row in mine.items()
        ) or any(_identity(row) == ident and key not in mine for key, row in base.items())
        if moved and r_tot[ident] != t_tot[ident]:
            sample = next((row for row in list(mine.values()) + list(base.values()) if _identity(row) == ident), {})
            conflicts.append(f"{sample.get('name')} ({sample.get('set_code')}): moved here while copies "
                             f"were removed elsewhere")


def merge_deck_sections(base: Mapping[str, List[int]], mine: Mapping[str, List[int]],
                        theirs: Mapping[str, List[int]]) -> Dict[str, List[int]]:
    """Per section: keep ``theirs`` order, apply my removals (from the end) and my additions."""
    result: Dict[str, List[int]] = {}
    for section in ("main", "extra", "side"):
        b, m, t = Counter(base.get(section, [])), Counter(mine.get(section, [])), Counter(theirs.get(section, []))
        target = Counter()
        for card in set(b) | set(m) | set(t):
            count = t[card] + m[card] - b[card]
            if count > 0:
                target[card] = count
        merged: List[int] = []
        remaining = Counter(target)
        for card in theirs.get(section, []):
            if remaining[card] > 0:
                merged.append(card)
                remaining[card] -= 1
        for card in mine.get(section, []):
            if remaining[card] > 0:
                merged.append(card)
                remaining[card] -= 1
        result[section] = merged
    return result


def rebase_live_deck(live: Any, sent: Mapping[str, List[int]], saved: Any) -> bool:
    """After saving a copy of an edited deck, bring the live (still edited) deck up to date.

    ``sent`` are the sections of the copy before the save, ``saved`` is the copy
    after it (merged with changes made elsewhere). Those other changes are
    applied to ``live`` and ``live``'s base becomes the saved state, so its
    next save neither loses them nor applies its own edits twice.
    Returns True if ``live`` changed.
    """
    changed = False
    for section in ("main", "extra", "side"):
        delta = Counter(getattr(saved, section))
        delta.subtract(Counter(sent.get(section, [])))
        cards: List[int] = getattr(live, section)
        for card, count in delta.items():
            if count > 0:
                cards.extend([card] * count)
                changed = True
            elif count < 0:
                for _ in range(-count):
                    for index in range(len(cards) - 1, -1, -1):
                        if cards[index] == card:
                            del cards[index]
                            changed = True
                            break
    live._base_sections = {k: list(v) for k, v in (saved._base_sections or {}).items()}
    live._base_path = saved._base_path
    return changed
