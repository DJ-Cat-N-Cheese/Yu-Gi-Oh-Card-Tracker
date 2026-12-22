"""Recording collection changes for Undo, and undoing them.

A changelog entry says what happened (``ADD`` 2x ...). Since #608 it also
carries ``stacks``: every stack the change touched, before and after, with its
quantity, purchase cost, dates and value. Undo puts exactly that back. If a
stack was changed again since, only this change's copies and cost are taken out
or put back; if the copies are no longer where the change left them, Undo
refuses instead of losing or doubling cards. Entries written by older versions
have no ``stacks``: their copies come back with an unknown price.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from src.core.audit import audit
from src.core.audit_snapshots import entry_rows, row_cost
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.core.stack_cost import Cost, entry_cost, set_cost
from src.core.utils import transform_set_code
from src.services import scan_journal
from src.services.collection_editor import CollectionEditor, remove_entry

logger = logging.getLogger(__name__)

LEGACY_SET_MESSAGE = ("This change set a quantity without recording the previous one (older changelog entry), "
                      "so it cannot be undone automatically. Edit the quantity instead.")

_IDENTITY = ("card_id", "name", "set_code", "rarity", "image_id", "variant_id", "language", "condition",
             "first_edition", "storage_location", "storage_position")
_COST = ("purchase_price", "priced_quantity")
_DETAILS = ("purchase_date", "market_value", "scanned_at")
Rows = Dict[str, Dict[str, Any]]


class UndoError(ValueError):
    """The change cannot be undone; nothing was changed."""


# --------------------------------------------------------------------------- recording


def stack_rows(collection: Collection, card_ids: Optional[Iterable[int]] = None) -> Rows:
    """The stacks of some cards (default: all) as they are now; compare two with
    :func:`change_records` or :func:`touched_stacks`."""
    if card_ids is None:
        return entry_rows(collection.cards)
    wanted = set(card_ids)
    return entry_rows(card for card in collection.cards if card.card_id in wanted)


def _values(row: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    values = {"quantity": row["quantity"]}
    values.update({name: row[name] for name in _COST + _DETAILS if row.get(name)})
    return values


def _identity(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {name: row.get(name) for name in _IDENTITY}


def touched_stacks(before: Rows, after: Rows) -> List[Dict[str, Any]]:
    """Every stack that differs: ``{"card_data", "before", "after"}`` (``None`` = no such stack)."""
    keys = list(before) + [key for key in after if key not in before]
    return [{"card_data": _identity(after.get(key) or before[key]),
             "before": _values(before.get(key)), "after": _values(after.get(key))}
            for key in keys if _values(before.get(key)) != _values(after.get(key))]


def change_records(before: Rows, after: Rows) -> List[Dict[str, Any]]:
    """Changelog changes that turn ``before`` into ``after``, removals first.

    A stack whose number of copies stayed the same but whose price, date or
    value changed is an ``EDIT``.
    """
    records = []
    for stack in touched_stacks(before, after):
        old, new = (stack[side] or {"quantity": 0} for side in ("before", "after"))
        delta = new["quantity"] - old["quantity"]
        action = "ADD" if delta > 0 else "REMOVE" if delta < 0 else "EDIT"
        records.append({"action": action, "quantity": abs(delta) or new["quantity"],
                        "card_data": stack["card_data"], "stacks": [stack]})
    return sorted(records, key=lambda record: record["action"] != "REMOVE")


def record_change(collection: Collection, card_ids: Iterable[int], change: Callable[[], Any]) -> Tuple[Any, List[Dict[str, Any]]]:
    """Run ``change()`` and return ``(its result, the changelog changes it made)``."""
    card_ids = set(card_ids)
    before = stack_rows(collection, card_ids)
    result = change()
    return result, change_records(before, stack_rows(collection, card_ids))


def storage_changes(before: List[StorageDefinition], after: List[StorageDefinition]) -> List[Dict[str, Any]]:
    """Every storage that was made, changed or removed: ``{"name", "at", "before", "after"}`` (``None`` = no such storage)."""
    old, new = ({one.name: one.model_dump(mode="json") for one in side} for side in (before, after))
    places = list(old)
    return [{"name": name, "at": places.index(name) if name in old else None,
             "before": old.get(name), "after": new.get(name)}
            for name in places + [name for name in new if name not in old] if old.get(name) != new.get(name)]


def log_records(log: Any, target: str, records: List[Dict[str, Any]], description: str,
                storages: Optional[List[Dict[str, Any]]] = None) -> Optional[int]:
    """Write the changes of one user action to a changelog (or pending changelog):
    one change as itself, several as one batch, so one Undo reverts them all.
    ``storages`` (:func:`storage_changes`) belong to the same step.
    Returns the id of the entry; ``None`` without changes."""
    if storages:
        return log.log_batch_change(target, description, records, storages=storages)
    if len(records) == 1:
        record = records[0]
        return log.log_change(target, record["action"], record["card_data"], record["quantity"], record["stacks"])
    return log.log_batch_change(target, description, records) if records else None


def _stack_key(data: Mapping[str, Any]) -> Tuple[Any, ...]:
    return (data["card_id"], data["variant_id"], data["condition"], data["language"], bool(data["first_edition"]),
            data.get("storage_location") or None, data.get("storage_position") or None)


def _net_effect(records: Iterable[Mapping[str, Any]]) -> Dict[Tuple[Any, ...], Tuple[Any, Any]]:
    """What several changes did together: per stack its values before the first and after the last."""
    net: Dict[Tuple[Any, ...], Tuple[Any, Any]] = {}
    for record in records:
        for stack in record.get("stacks") or ():
            key = _stack_key(stack["card_data"])
            net[key] = (net[key][0] if key in net else stack["before"], stack["after"])
    return {key: change for key, change in net.items() if change[0] != change[1]}


def save_and_log(persistence: Any, manager: Any, collection: Collection, filename: str, *,
                 description: str = "Collection change", entries: Optional[List[Tuple[str, str, tuple]]] = None,
                 **options: Any) -> List[int]:
    """Save a collection and write the changelog entry of what the save did to the file.

    Both happen under the file's lock. The entry is built from the file before
    and after the save, not from what the caller wanted: a merge or "Overwrite
    with mine" can do less or more, and Undo must revert what really happened.
    ``entries`` are the caller's own entries (``PendingChangelog.take``); they
    are kept as separate Undo steps if together they describe exactly the change
    of the file, else one entry for the whole save replaces them. ``options`` go
    to ``save_collection``. Returns the ids of the entries written: none if the
    save changed no card.
    """
    with persistence.collection_lock(filename), audit.batch():  # the history finds the entry to undo by their common id
        saved = persistence.save_collection(collection, filename, **options)
        records = change_records((saved.before or {}).get("entries", {}), saved.after["entries"])
        own = [record for _target, method, args in entries or ()
               for record in (args[1] if method == "log_batch_change" else
                              [{"stacks": args[3] if len(args) > 3 else None}])]
        if own and _net_effect(own) == _net_effect(records):
            return [getattr(manager, method)(filename, *args) for _target, method, args in entries]
        if own:
            description = "Edits combined with changes made elsewhere"
        return [manager.log_batch_change(filename, description, records)] if records else []


def as_logged_change(mode: str, quantity: int, previous: int) -> Optional[Tuple[str, int]]:
    """How a change is written to the changelog (#600 R1-02).

    A SET is written as the ADD or REMOVE of the difference to the previous
    quantity, so its undo restores the previous quantity. The changelog format
    is unchanged (ADD/REMOVE entries already exist). Returns None for a SET
    that changes nothing.
    """
    if mode != 'SET':
        return mode, quantity
    delta = quantity - previous
    if delta == 0:
        return None
    return ('ADD', delta) if delta > 0 else ('REMOVE', -delta)


# --------------------------------------------------------------------------- undoing


def revert_quantity(change: Dict[str, Any]) -> int:
    """Quantity to add to revert an ADD or REMOVE entry; refuses anything else."""
    action = change.get('action')
    if action == 'ADD':
        return -change['quantity']
    if action == 'REMOVE':
        return change['quantity']
    if action == 'SET':
        raise UndoError(LEGACY_SET_MESSAGE)
    raise UndoError(f"Cannot undo a {action} entry.")


def _changes_of(record: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return record.get('changes', []) if record.get('type') == 'batch' else [record]


class UndoService:
    @staticmethod
    def apply_inverse(collection: Collection, change_record: Dict[str, Any]):
        """
        Applies the inverse of the recorded change to the collection, newest
        first. Raises :class:`UndoError` if it cannot be undone completely; work
        on a copy (``Collection.working_copy``), which can then be thrown away.
        """
        if not change_record:
            return
        for change in reversed(_changes_of(change_record)):
            if change.get('stacks'):
                for stack in reversed(change['stacks']):
                    _restore_stack(collection, stack)
            else:
                _revert_legacy(collection, change)
        for storage in reversed(change_record.get('storages') or ()):
            _restore_storage(collection, storage, alone=not _changes_of(change_record))

    @staticmethod
    def undo_last(persistence: Any, manager: Any, filename: str,
                  expected_id: Optional[int] = None) -> Optional[Tuple[Dict[str, Any], Collection]]:
        """Undo the last logged change of a collection file: load, revert, save, mark.

        All under the file's lock and on the file's current state, so two pages
        cannot undo the same change twice, and nothing saved meanwhile is lost.
        Returns ``(change, saved collection)``, or ``None`` if there is nothing
        to undo. On an exception neither the file nor the changelog changed.

        A change that is part of an operation (an imported order, for example) is undone
        with everything else that belongs to it, or not at all.
        """
        peek = manager.get_last_change(filename)
        if peek and peek.get('operation_id'):  # before the lock: operations take theirs first
            if expected_id is not None and peek.get('id') != expected_id:
                raise UndoError("Something else was changed or undone since; nothing was undone.")
            return UndoService._undo_operation(persistence, filename, peek)
        with persistence.collection_lock(filename):
            last = manager.get_last_change(filename)
            if not last:
                return None
            if last.get('operation_id'):
                raise UndoError("Something else was changed meanwhile; nothing was undone. Try again.")
            if expected_id is not None and last.get('id') != expected_id:
                raise UndoError("Something else was changed or undone since; nothing was undone.")
            return UndoService._undo(persistence, manager, filename, last)

    @staticmethod
    def undo_change(persistence: Any, manager: Any, filename: str,
                    change_id: int) -> Optional[Tuple[Dict[str, Any], Collection]]:
        """Undo one change, also if others came after it. ``None`` if it does not exist or was undone before.

        Refuses with :class:`UndoError` if a later change took away what this one left; otherwise like
        :meth:`undo_last`.
        """
        def find() -> Optional[Dict[str, Any]]:
            return next((one for one in manager.load_history(filename) if one.get('id') == change_id), None)

        peek = find()
        if peek and peek.get('operation_id'):
            return UndoService._undo_operation(persistence, filename, peek)
        with persistence.collection_lock(filename):
            change = find()
            return UndoService._undo(persistence, manager, filename, change) if change else None

    @staticmethod
    def _undo_operation(persistence: Any, filename: str, change: Dict[str, Any]) -> Tuple[Dict[str, Any], Collection]:
        """The change is a part of an operation. Call it without the file's lock."""
        from src.services import operations as combined
        try:
            combined.operations.undo(change['operation_id'], filename=filename)
        except (ValueError, RuntimeError) as exc:  # one of its parts cannot be undone: nothing was
            raise UndoError(str(exc)) from exc
        return change, persistence.load_collection(filename)

    @staticmethod
    def _undo(persistence: Any, manager: Any, filename: str, change: Dict[str, Any]) -> Tuple[Dict[str, Any], Collection]:
        collection = persistence.load_collection(filename)
        original = collection.working_copy()
        UndoService.apply_inverse(collection, change)
        with audit.batch("Undo last change"):
            with scan_journal.undoing(change.get("correlation_id")) as undo:
                persistence.save_collection(collection, filename)
            if manager.undo_change(filename, change.get('id')) is None:
                original.adopt_base(collection)
                with scan_journal.undoing(None, failed=undo):
                    persistence.save_collection(original, filename)
                raise UndoError("The undo could not be recorded, so it was not applied.")
        return change, collection


def _restore_storage(collection: Collection, change: Mapping[str, Any], alone: bool) -> None:
    """``alone``: the change was only about storages. Otherwise the copies are back already, and a new storage that
    has been used since simply stays."""
    name, before, after = change['name'], change.get('before'), change.get('after')
    storages = collection.storage_definitions
    now = next((one for one in storages if one.name == name), None)
    if before is None:
        used = any(entry.storage_location == name for card in collection.cards
                   for variant in card.variants for entry in variant.entries)
        if now is not None and not used:
            storages.remove(now)
        elif used and alone:
            raise UndoError(f"There are cards in {name} now, so making it cannot be undone. Move them first.")
    elif after is None:
        if now is not None:
            raise UndoError(f"There is a new storage called {name}, so the old one cannot come back. Rename it first.")
        storages.insert(change['at'], StorageDefinition(**before))
    elif now is None or now.model_dump(mode="json") != after:
        raise UndoError(f"The storage {name} was changed again since, so this change cannot be undone.")
    else:
        storages[storages.index(now)] = StorageDefinition(**before)


def _label(data: Mapping[str, Any]) -> str:
    where = data.get('storage_location') or 'no storage'
    return f"{data.get('name') or data.get('card_id')} ({data.get('set_code') or '?'}, {where})"


def _locate(collection: Collection, data: Mapping[str, Any], create: bool):
    """``(card, variant, entry or None)`` for a stack; missing parents are created on request."""
    card = next((c for c in collection.cards if c.card_id == data['card_id']), None)
    if card is None and create:
        card = CollectionCard(card_id=data['card_id'], name=data.get('name') or 'Unknown Card', variants=[])
        collection.cards.append(card)
    variant = next((v for v in card.variants if v.variant_id == data['variant_id']), None) if card else None
    if variant is None and create:
        variant = CollectionVariant(variant_id=data['variant_id'], set_code=data.get('set_code') or '',
                                    rarity=data.get('rarity') or '', image_id=data.get('image_id'), entries=[])
        card.variants.append(variant)
    if variant is None:
        return card, None, None
    CollectionEditor._merge_duplicate_entries(variant)
    entry = CollectionEditor._find_entry(variant, data['condition'], data['language'], bool(data['first_edition']),
                                         data.get('storage_location'), data.get('storage_position'))
    return card, variant, entry


def _entry_values(entry: Optional[CollectionEntry]) -> Optional[Dict[str, Any]]:
    return _values(entry.model_dump()) if entry is not None else None


def _restore_stack(collection: Collection, stack: Mapping[str, Any]) -> None:
    data, before, after = stack['card_data'], stack.get('before'), stack.get('after')
    _card, variant, entry = _locate(collection, data, create=before is not None)
    current = _entry_values(entry)
    if current == after:  # nothing happened since: put the old stack back as it was
        if before is None:
            remove_entry(variant, entry)
        else:
            if entry is None:
                entry = _new_entry(data)
                variant.entries.append(entry)
            for name in _COST + _DETAILS:
                setattr(entry, name, before.get(name))
            entry.quantity = before['quantity']
        CollectionEditor.drop_empty(collection, data['card_id'])
        return

    # Changed since: take out, or put back, only what this change did, and only
    # if that is still in the file. A stack that has fewer copies than an addition
    # left there, or more than a removal left, may have lost this change already
    # (overwritten or reverted elsewhere); undoing it again would lose or double cards.
    old, new = before or {"quantity": 0}, after or {"quantity": 0}
    delta = old['quantity'] - new['quantity']
    held_now = (current or {"quantity": 0})['quantity']
    if delta < 0 and held_now < new['quantity']:
        raise UndoError(f"Copies of {_label(data)} that this change added are no longer there "
                        f"({held_now} instead of {new['quantity']}), so it cannot be undone. Edit the quantity instead.")
    if delta > 0 and held_now > new['quantity']:
        raise UndoError(f"{_label(data)} has more copies than this change left there ({held_now} instead of "
                        f"{new['quantity']}), so the removed ones may be back already and it cannot be undone. "
                        "Edit the quantity instead.")
    if delta == 0 and not any(current is not None and current.get(name) == new.get(name)
                              for name in _COST + _DETAILS if old.get(name) != new.get(name)):
        raise UndoError(f"What this change edited on {_label(data)} was changed again or is gone, "
                        "so it cannot be undone.")
    old_cost, new_cost = row_cost(old), row_cost(new)
    if delta < 0:
        _take_back(entry, -delta, Cost(new_cost.priced - old_cost.priced, new_cost.total - old_cost.total),
                   # Same copies at another price: someone corrected it. (More copies: a later purchase.)
                   corrected=entry.quantity == new['quantity'] and entry_cost(entry).unit != new_cost.unit)
    else:
        if entry is None:
            entry = _new_entry(data)
            entry.quantity = 0
            variant.entries.append(entry)
        if delta > 0:
            held = entry_cost(entry)
            entry.quantity += delta
            priced = max(0, min(old_cost.priced - new_cost.priced, delta))
            total = max(0.0, old_cost.total - new_cost.total) if priced else 0.0
            set_cost(entry, Cost(held.priced + priced, held.total + total))
        elif (current or {}).get('purchase_price') == new.get('purchase_price'):
            set_cost(entry, old_cost if entry.quantity == old['quantity'] else
                     Cost(min(old_cost.priced, entry.quantity), min(old_cost.priced, entry.quantity) * (old_cost.unit or 0)))
    for name in _DETAILS:  # a value someone changed since stays
        if current is None or current.get(name) == new.get(name):
            setattr(entry, name, old.get(name))
    CollectionEditor.drop_empty(collection, data['card_id'])


def _new_entry(data: Mapping[str, Any]) -> CollectionEntry:
    return CollectionEntry(condition=data['condition'], language=data['language'],
                           first_edition=bool(data['first_edition']), storage_location=data.get('storage_location'),
                           storage_position=data.get('storage_position'))


def _take_back(entry: CollectionEntry, quantity: int, added: Cost, corrected: bool) -> None:
    """Remove ``quantity`` copies that came with the cost ``added``."""
    held = entry_cost(entry)
    priced = max(0, min(added.priced, held.priced, quantity))
    priced = max(priced, quantity - (entry.quantity - held.priced))  # not enough unpriced copies left
    total = added.total if priced == added.priced and not corrected else priced * (held.unit or 0.0)
    if priced == held.priced:
        total = held.total
    elif total >= held.total or total < 0:
        total = priced * held.unit
    entry.quantity -= quantity
    set_cost(entry, Cost(held.priced - priced, held.total - total))


def _revert_legacy(collection: Collection, change: Dict[str, Any]) -> None:
    """Undo an entry without ``stacks`` (written before #608)."""
    data = dict(change.get('card_data') or {})
    if not data.get('card_id'):
        raise UndoError("This change does not name its card, so it cannot be undone.")
    if change.get('action') == 'UPDATE':
        old = change.get('old_data')
        if not old:
            raise UndoError("This older change does not say what it replaced, so it cannot be undone.")
        language = old.get('language', data.get('language', 'EN'))
        previous = {**data, **{k: old[k] for k in ('condition', 'first_edition', 'storage_location') if k in old},
                    'language': language, 'variant_id': None}
        if language != data.get('language'):
            previous['set_code'] = transform_set_code(data['set_code'], language)
        moved = _legacy_take(collection, data, change['quantity'])
        _legacy_put(collection, previous, moved)
        return
    quantity = revert_quantity(change)
    if quantity < 0:
        _legacy_take(collection, data, -quantity)
    elif quantity > 0:
        _legacy_put(collection, data, CollectionEntry(quantity=quantity))


def _legacy_identity(data: Mapping[str, Any]) -> Dict[str, Any]:
    from src.core.utils import generate_variant_id
    return {**data, 'variant_id': data.get('variant_id') or generate_variant_id(
                data['card_id'], data.get('set_code') or '', data.get('rarity') or '', data.get('image_id')),
            'language': data.get('language', 'EN'), 'condition': data.get('condition', 'Near Mint'),
            'first_edition': data.get('first_edition', False)}


def _legacy_take(collection: Collection, data: Mapping[str, Any], quantity: int) -> CollectionEntry:
    data = _legacy_identity(data)
    _card, _variant, entry = _locate(collection, data, create=False)
    if entry is None or entry.quantity < quantity:
        raise UndoError(f"The copies of {_label(data)} are no longer there, so this change cannot be undone. "
                        "Edit the quantity instead.")
    part = CollectionEditor.split_entry(entry, quantity)
    CollectionEditor.drop_empty(collection, data['card_id'])
    return part


def _legacy_put(collection: Collection, data: Mapping[str, Any], entry: CollectionEntry) -> None:
    data = _legacy_identity(data)
    _card, variant, _entry = _locate(collection, data, create=True)
    for name in ('condition', 'language', 'first_edition', 'storage_location', 'storage_position'):
        setattr(entry, name, data.get(name))
    CollectionEditor.place_entry(variant, entry)
