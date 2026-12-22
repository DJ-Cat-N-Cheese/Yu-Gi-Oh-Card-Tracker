"""Three-way merge for stale saves (#585).

A page loads a collection or deck, the user edits it, and meanwhile someone
else (the API, an agent, another tab) changes the same file. Saving the page's
copy as is would silently undo the other change. Instead the save merges:

    result = theirs + (mine - base)

where ``base`` is the file as the page loaded it, ``mine`` is the page's copy
and ``theirs`` is the file now.

* Collections are merged card by card. Per stack (variant, condition, language,
  edition, storage, position) quantities and known purchase cost add up both
  sides' differences; other fields take the side that changed them. So a card
  ends with its old copies plus what was really added minus what was really
  removed, and a side that only moved or edited copies does not change that
  count. Where it is unclear whether both sides mean the same copies (both took
  copies out of one stack, or one side edited copies the other moved or removed)
  the card is a conflict: nothing is saved and :class:`SaveConflictError` tells
  the caller to reload and ask. Only an identical result on both sides that
  emptied the same stacks counts as one change, made twice.
* Storage definitions and the collection's name/description merge per field.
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

    def __init__(self, target: str, conflicts: List[str], gone: bool = False, theirs: Optional[Mapping] = None):
        self.target = target
        self.conflicts = conflicts
        self.theirs = theirs  # the state of the file these conflicts are about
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


def _quantity(row: Optional[Mapping[str, Any]]) -> int:
    return (row or {}).get("quantity") or 0


def _copies(rows: Mapping[str, Mapping[str, Any]]) -> int:
    return sum(_quantity(row) for row in rows.values())


def _details(row: Mapping[str, Any]) -> Dict[str, Any]:
    """What can be edited without touching the number of copies."""
    details = {field: value for field, value in row.items() if field not in ("quantity", *_COST_FIELDS)}
    details["cost of a copy"] = _cost(row).unit
    return details


def _merge_card(base: Mapping[str, Dict], mine: Mapping[str, Dict], theirs: Mapping[str, Dict],
                conflicts: List[str]) -> Dict[str, Dict]:
    """The stacks of one card after both sides' changes; what cannot be decided goes to ``conflicts``."""
    if mine == base or theirs == base:
        return dict(theirs if mine == base else mine)
    both_took = [key for key, row in base.items()
                 if _quantity(mine.get(key)) < row["quantity"] and _quantity(theirs.get(key)) < row["quantity"]]
    if both_took and mine == theirs and _copies(mine) <= _copies(base) and not any(key in mine for key in both_took):
        return dict(mine)  # two pages emptied the same stacks in the same way: one change, not two

    result: Dict[str, Dict] = {}
    found: List[str] = []
    for key in _ordered_keys(theirs, mine, base):
        b, m, t = base.get(key), mine.get(key), theirs.get(key)
        sample = t or m or b or {}
        label = f"{sample.get('name')} ({sample.get('set_code')}, {sample.get('storage_location') or 'unassigned'})"
        if key in both_took:
            found.append(f"{label}: both sides moved, edited or removed copies")
        elif _edited_and_taken(base, b, mine, m, t) or _edited_and_taken(base, b, theirs, t, m):
            found.append(f"{label}: edited on one side while its copies were moved or removed on the other")
        else:
            row = _merge_entry(label, b, m, t, found)
            if row is not None:
                result[key] = row
    if found:
        found[0] += f" (your version has {_copies(mine)} copies of this card, the saved one {_copies(theirs)})"
        conflicts.extend(found)
    return result


def _edited_and_taken(base: Mapping, b: Optional[Dict], taker: Mapping, taken: Optional[Dict],
                      edited: Optional[Dict]) -> bool:
    """One side took copies out of a stack, the other edited that stack: is the edit lost on some copies?

    It is if the stack is gone, or if the copies live on in another stack.
    """
    if b is None or edited is None or _quantity(taken) >= b["quantity"] or _details(edited) == _details(b):
        return False
    lives_on = any(_quantity(row) > _quantity(base.get(key)) for key, row in taker.items())
    return taken is None or lives_on


def _ordered_keys(*sides: Mapping[str, Any]) -> List[str]:
    return list(dict.fromkeys(key for side in sides for key in side))


def _merge_entry(label: str, base: Optional[Dict], mine: Optional[Dict], theirs: Optional[Dict],
                 conflicts: List[str]) -> Optional[Dict]:
    """One stack; at most one side took copies out of it (see :func:`_merge_card`)."""
    if mine == base:
        return theirs
    if theirs == base:
        return mine
    quantity = _quantity(theirs) + _quantity(mine) - _quantity(base)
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

    With ``prefer_mine`` (the user chose "Overwrite with mine") every card,
    storage field and detail with a conflict is taken from ``mine`` exactly as it
    is there; everything without a conflict is still merged.
    """
    conflicts: List[str] = []
    b_cards, m_cards, t_cards = (_rows_by_card(side["entries"]) for side in (base, mine, theirs))
    merged: Dict[str, Any] = {}
    for card in _ordered_keys(t_cards, m_cards, b_cards):
        found: List[str] = []
        m = m_cards.get(card, {})
        rows = _merge_card(b_cards.get(card, {}), m, t_cards.get(card, {}), found)
        merged.update(m if found else rows)
        conflicts.extend(found)
    # Keep the order of the file, then what this side added.
    entries = {key: merged[key] for key in _ordered_keys(theirs["entries"], mine["entries"]) if key in merged}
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
    if conflicts and not prefer_mine:
        raise SaveConflictError(target, conflicts, theirs=theirs)
    return {"meta": meta, "entries": entries, "storage": storage}


def _rows_by_card(entries: Mapping[str, Mapping[str, Any]]) -> Dict[Any, Dict[str, Any]]:
    grouped: Dict[Any, Dict[str, Any]] = {}
    for key, row in entries.items():
        grouped.setdefault(row.get("card_id"), {})[key] = row
    return grouped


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
