"""Which copies of a collection an order brought, read from the operations that put them there.

An import and "Arrived" save the order and its cards as one operation, and a scanned card names its copy. So nothing has to be
noted a second time with the order, and what was undone does not count."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Tuple

from src.core.models import Collection
from src.core.stack_cost import take_copies
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.ledger.book import Lot
from src.services.ledger.model import ItemRef, Line, Transaction
from src.services.ledger.money import convert
from src.services.operations import Operations
from src.services.sealed.yugioh import check_language
from src.services.stack_history import (
    Printing, Stack, as_named_now, certain_copies, changes_of, departures, moment_of, only_cards, own_copies_only, printing_now, refilled, renames, row_stack,
    without_undone,
)

PUT_BY = ("receive into collection", "change order")  # operations of a saved order; their result names it as ``id``


@dataclass(frozen=True)
class Put:
    file: str  # as it is called today
    printing: Printing  # likewise
    stack: Stack
    copies: int
    at: str
    group: Any  # of the operation, as the history names it
    item: ItemRef = field(compare=False)  # the printing: a collection can have it under another id than the order

    def is_of(self, item: ItemRef) -> bool:
        return item.same_item(self.item) and fits(item, self.stack)


def is_imported(tx: Transaction) -> bool:
    return any("import" in line.link for line in tx.lines)


def fits(item: ItemRef, stack: Stack) -> bool:
    facets = item.facets
    return (facets.get("condition") in (None, stack[0]) and facets.get("language") in (None, check_language(stack[1]))
            and facets.get("edition") in (None, "1st" if stack[2] else "unlimited"))


def placed(operations: Operations, tx: Transaction, entry_id: str) -> List[Put]:
    """What this order put into collections, oldest first."""
    rows, out = operations.list(limit=1_000_000), []
    scans = {ref for line in tx.lines for ref in line.arrived}
    for row in reversed(rows):
        result = row["result"]
        if row["state"] != "done" or row["undone"] or row["undoes"] or not row["collection"] or not (
                result.get("transaction_id") == tx.id or (result.get("id") == entry_id and row["name"] in PUT_BY)
                or result.get("source_ref") in scans or scans & set(result.get("copies") or ())):
            continue
        if not out:
            departures.read()
        full = operations._full(row["id"])
        for part in (full, *full["more"]):
            names = _names(part["collection"], row["at"])  # its old name can be another collection's by now
            named = renames(rows, set(names))
            for stack in part["stacks"]:
                copies = ((stack["after"] or {}).get("quantity") or 0) - ((stack["before"] or {}).get("quantity") or 0)
                if copies > 0:
                    data = stack["card_data"]
                    printing = printing_now((data["card_id"], data["variant_id"]), moment_of(row["at"]), named)
                    info = {name: data.get(name) for name in ("set_code", "rarity", "image_id") if data.get(name)}
                    out.append(Put(names[-1], printing, row_stack(data), copies, row["at"], row["group"],
                                   ItemRef(kind="card", key=f"{printing[0]}/{printing[1]}", info=info)))
    return out


def _names(file: str, at: str) -> List[str]:
    """What a collection was called since then, today's name last."""
    names = [file]
    for moment, old, new, _ in departures.renamed:
        if moment >= moment_of(at) and old == names[-1]:
            names.append(new)
    return names


def of_lines(tx: Transaction, lots: Mapping[str, Lot], puts: Iterable[Put]) -> List[Tuple[Line, Put, int]]:
    """Which line brought which copies, never more than the ledger still has of it: sold and lost ones are gone. Two lines
    with equal cards share one stack, so each copy is given out once."""
    left, out = {n: (put, put.copies) for n, put in enumerate(puts)}, []
    for line in tx.lines:
        lot = lots.get(f"{tx.id}:{line.id}")
        if line.item is None or line.item.kind != "card" or lot is None:
            continue
        open_copies = lot.on_hand
        for n, (put, free) in left.items():
            take = min(open_copies, free) if put.is_of(line.item) else 0
            if take > 0:
                left[n], open_copies = (put, free - take), open_copies - take
                out.append((line, put, take))
    return out


def take_out(collection: Collection, filename: str, tx: Transaction, shares: Iterable[Tuple[Line, Put, int]], rows: List[Dict[str, Any]]) -> Tuple[int, List[str]]:
    """Take the copies of this order out of the collection, where the history since then leaves no doubt which they are.
    Returns how many went, and in words what stayed. ``rows``: as :meth:`Operations.list` gives them."""
    mine = [share for share in shares if share[1].file == filename]
    if not mine:
        return 0, []
    since = min((put.at for _, put, _ in mine), key=moment_of)
    changes = changes_of(filename, since)
    named = renames(rows, {filename, *(change["entity_id"] for change in changes)})
    history = only_cards(as_named_now(without_undone(changes, rows), named), {put.printing[0] for _, put, _ in mine})
    others, sure = own_copies_only(rows), {}  # type: ignore[var-annotated]
    for put in {put for _, put, _ in mine}:
        later = [one for one in history if moment_of(one["timestamp"]) >= moment_of(put.at) and one.get("correlation_id") != put.group]
        sure[put] = {} if put.stack in refilled(put.printing, later, others) else certain_copies({put.stack: put.copies}, put.printing, later, others)
    removed, stayed = 0, {}  # type: ignore[var-annotated]
    for line, put, wanted in mine:
        card = next((c for c in collection.cards if c.card_id == put.printing[0]), None)
        variant = next((v for v in card.variants if v.variant_id == put.printing[1]), None) if card else None
        rest = wanted
        for entry in list(variant.entries) if variant else ():
            stack = row_stack(entry.model_dump())
            take = min(entry.quantity, rest, sure[put].get(stack, 0))
            if take > 0:
                sure[put][stack] -= take
                take_copies(entry, take, _price(tx, line))  # their cost leaves with them
                rest -= take
                if not entry.quantity:
                    remove_entry(variant, entry)
        removed += wanted - rest
        if card is not None:
            CollectionEditor.drop_empty(collection, card.card_id)
        if rest:
            before = stayed.get(line.id, (line, 0, 0))
            stayed[line.id] = line, before[1] + rest, before[2] + wanted
    return removed, [f"{line.item.label or line.label}: {rest} of {wanted} copies of this order could not be found for certain, so they were not "
                     "taken out. If you still have them, remove them on the card page." for line, rest, wanted in stayed.values()]


def _price(tx: Transaction, line: Line) -> float:
    """EUR per copy, as the import and "Arrived" wrote it to the collection."""
    cents = None if line.amount is None or not line.quantity else convert(line.amount * 100, tx.currency, tx.fx_rate)
    return 0.0 if not cents else round(cents / 10_000 / line.quantity, 6)
