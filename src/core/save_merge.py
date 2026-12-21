"""Three-way merge for stale saves (#585).

A page loads a collection or deck, the user edits it, and meanwhile someone
else (the API, an agent, another tab) changes the same file. Saving the page's
copy as is would silently undo the other change. Instead the save merges:

    result = theirs + (mine - base)

where ``base`` is the file as the page loaded it, ``mine`` is the page's copy
and ``theirs`` is the file now.

* Collections are merged per entry (card, variant, condition, language,
  edition, storage, position): quantities and known purchase cost add up their
  deltas (a price corrected on both sides is a conflict); other fields take the
  side that changed them. Storage definitions and the collection's
  name/description merge per field. Two different changes to the same field,
  or a quantity that would drop below zero, are a conflict: nothing is saved
  and :class:`SaveConflictError` tells the caller to reload and ask.
* Decks are merged per section by card counts (the other side's additions are
  kept, both sides' removals apply); they never conflict.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Mapping, Optional

from src.core.stack_cost import Cost, cost_fields, cost_from

_COST_FIELDS = ("purchase_price", "priced_quantity")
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
    if theirs == base:
        return mine
    quantity = (theirs or {}).get("quantity", 0) + (mine or {}).get("quantity", 0) - (base or {}).get("quantity", 0)
    if mine == theirs and (quantity < 0 or (mine or {}).get("quantity") == (base or {}).get("quantity")):
        return mine  # the same edit, or the same last copies removed, on both sides
    template = theirs or mine or base or {}
    label = f"{template.get('name')} ({template.get('set_code')}, {template.get('storage_location') or 'unassigned'})"
    if quantity < 0:
        conflicts.append(f"{label}: both sides removed copies")
        return mine if prefer_mine else None
    if quantity == 0:
        return None
    row: Dict[str, Any] = {}
    for field in set(base or {}) | set(mine or {}) | set(theirs or {}):
        if field == "quantity" or field in _COST_FIELDS:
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
    try:
        cost = _merge_cost(base, mine, theirs)
    except ValueError:
        conflicts.append(f"{label}: purchase_price changed on both sides")
        cost = _cost(mine)
    price, priced = cost_fields(quantity, _fit(cost, quantity))
    row["purchase_price"] = price
    if priced is not None:
        row["priced_quantity"] = priced
    return row


def _cost(row: Optional[Mapping[str, Any]]) -> Cost:
    row = row or {}
    return cost_from(row.get("quantity") or 0, row.get("purchase_price"), row.get("priced_quantity"))


def _fit(cost: Cost, quantity: int) -> Cost:
    """Never more priced copies than copies (both sides removed the same ones)."""
    if cost.priced <= quantity:
        return cost
    return Cost(quantity, cost.total * quantity / cost.priced)


def _merge_cost(base: Optional[Mapping], mine: Optional[Mapping], theirs: Optional[Mapping]) -> Cost:
    """Known cost after both sides' changes.

    Copies added or removed add up. A side that changed the price without
    changing the number of copies *corrected* it: the correction applies to the
    copies the other side has, and two different corrections are a conflict.
    """
    b, m, t = _cost(base), _cost(mine), _cost(theirs)
    if m == b:
        return t
    if t == b or m == t and (mine or {}).get("quantity") == (base or {}).get("quantity"):
        return m
    quantity = (base or {}).get("quantity") or 0
    mine_corrected = (mine or {}).get("quantity") == quantity
    theirs_corrected = (theirs or {}).get("quantity") == quantity
    if not mine_corrected and not theirs_corrected:
        priced, total = m.priced + t.priced - b.priced, m.total + t.total - b.total
        if priced <= 0:
            return Cost()
        if total <= 0:
            raise ValueError
        return Cost(priced, total)
    if mine_corrected and theirs_corrected:
        raise ValueError
    corrected, other = (m, t) if mine_corrected else (t, m)
    if other.priced and b.priced and other.unit != b.unit:
        raise ValueError  # the other side's copies had another price: no safe answer
    if not corrected.priced:
        return Cost(max(0, other.priced - b.priced), max(0.0, other.total - b.total))
    if not b.priced:  # copies got a price for the first time; the other side's keep theirs
        return Cost(corrected.priced + other.priced, corrected.total + other.total)
    priced = max(0, corrected.priced + other.priced - b.priced)
    return Cost(priced, priced * corrected.unit)


def merge_collection_snapshots(base: Mapping, mine: Mapping, theirs: Mapping, target: str,
                               prefer_mine: bool = False) -> Dict[str, Any]:
    """Merge ``audit_snapshots.collection_snapshot`` dicts; raise on conflicts.

    With ``prefer_mine`` (the user chose "Overwrite with mine") conflicts are
    resolved in favour of ``mine`` and every other change is still merged.
    """
    conflicts: List[str] = []
    entries: Dict[str, Any] = {}
    b_entries, m_entries, t_entries = base["entries"], mine["entries"], theirs["entries"]
    same_moves = _same_moves(b_entries, m_entries, t_entries)
    for key in list(t_entries) + [k for k in m_entries if k not in t_entries] + [
            k for k in b_entries if k not in t_entries and k not in m_entries]:
        if key in entries:
            continue
        b, m, t = b_entries.get(key), m_entries.get(key), t_entries.get(key)
        if (m or t or b).get("card_id") in same_moves:
            row = m
        else:
            row = _merge_entry(key, b, m, t, conflicts, prefer_mine)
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
    if conflicts:
        _keep_my_copies(b_entries, m_entries, t_entries, entries)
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


def _rows_by_card(entries: Mapping[str, Mapping[str, Any]]) -> Dict[Any, Dict[str, Any]]:
    grouped: Dict[Any, Dict[str, Any]] = {}
    for key, row in entries.items():
        grouped.setdefault(row.get("card_id"), {})[key] = row
    return grouped


def _copies(rows: Optional[Mapping[str, Mapping[str, Any]]]) -> int:
    return sum(row.get("quantity") or 0 for row in (rows or {}).values())


def _same_moves(base: Mapping, mine: Mapping, theirs: Mapping) -> set:
    """Cards whose copies both sides moved or edited in exactly the same way
    (two tabs): that is one move, not two."""
    changed = {row.get("card_id") for key, row in mine.items() if base.get(key) != row}
    if not changed:
        return set()
    b, m, t = _rows_by_card(base), _rows_by_card(mine), _rows_by_card(theirs)
    return {card for card in changed if m[card] == t.get(card) and _copies(m[card]) == _copies(b.get(card))}


def _keep_my_copies(base: Mapping, mine: Mapping, theirs: Mapping, result: Dict[str, Any]) -> None:
    """"Overwrite with mine" for cards both sides rearranged in different ways:
    their half of the rearrangement must not stay as extra copies."""
    b, m, t, r = (_rows_by_card(side) for side in (base, mine, theirs, result))
    for card, rows in r.items():
        if _copies(t.get(card)) == _copies(b.get(card)) and _copies(rows) != _copies(m.get(card)):
            for key in rows:
                del result[key]
            result.update(m.get(card, {}))


def _check_moves(base: Mapping, mine: Mapping, theirs: Mapping, result: Dict[str, Any], conflicts: List[str]) -> None:
    """A move on my side (same copies, other place) must neither bring back
    copies the other side removed meanwhile (R1-06) nor double copies both sides
    moved to different places: per card identity the result must hold the other
    side's total when my side only moved copies. On a conflict ``result`` gets my
    rows for that card, which is what "Overwrite with mine" then saves."""
    b_tot, m_tot, t_tot, r_tot = _totals(base), _totals(mine), _totals(theirs), _totals(result)
    for ident in set(b_tot) | set(m_tot):
        if m_tot[ident] != b_tot[ident] or r_tot[ident] == t_tot[ident]:
            continue  # not a pure move on my side, or no copy was lost or doubled
        my_rows = {key: row for key, row in mine.items() if _identity(row) == ident}
        moved = any((base.get(key) or {}).get("quantity") != row.get("quantity") for key, row in my_rows.items())
        if not moved:
            continue
        for key in [k for k, row in result.items() if _identity(row) == ident]:
            del result[key]
        result.update(my_rows)
        sample = next(iter(my_rows.values()))
        conflicts.append(f"{sample.get('name')} ({sample.get('set_code')}): moved here while its copies "
                         f"were moved or removed elsewhere")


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
