"""Which copies of a collection an order brought, read from the operations that put them there.

An import and "Arrived" save the order and its cards as one operation, and a scanned card names its copy. So nothing has to be
noted a second time with the order, and what was undone does not count."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from src.core.models import Collection, CollectionEntry
from src.core.stack_cost import Cost, cost_from, entry_cost, set_cost, take_copies
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.ledger.book import Lot
from src.services.ledger.model import ItemRef, Line, Transaction
from src.services.ledger.money import convert
from src.services.operations import Operations
from src.services.sealed.yugioh import check_language
from src.services.stack_history import (
    Printing, Stack, as_named_now, certain_copies, changes_of, departures, intact_stack, moment_of, only_cards, own_copies_only, printing_now, refilled, renames, row_stack,
    without_undone,
)

PUT_BY = ("receive into collection", "change order")  # operations of a saved order; their result names it as ``id``
DELETE_ORDER = {True: "Delete purchase order and its cards", False: "Delete purchase order, keep cards"}  # with ``remove_cards``


@dataclass(frozen=True)
class Put:
    file: str  # as it is called today
    printing: Printing  # likewise
    stack: Stack
    copies: int
    at: str
    group: Any  # of the operation, as the history names it
    item: ItemRef = field(compare=False)  # the printing: a collection can have it under another id than the order

    # The day supplied by this addition to an undated stack and how many copies were already there.
    dated: Optional[Tuple[str, int]] = None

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
                    before, day = stack["before"], stack["after"].get("purchase_date")
                    dated = (day, before["quantity"]) if day and before and not before.get("purchase_date") else None
                    out.append(Put(names[-1], printing, row_stack(data), copies, row["at"], row["group"],
                                   ItemRef(kind="card", key=f"{printing[0]}/{printing[1]}", info=info), dated))
    return out


@dataclass(frozen=True)
class Given:
    """A price that the import of an order gave to copies which were there before."""

    file: str  # as it is called today
    printing: Printing  # likewise
    stack: Optional[Stack]  # None when the stack was split or replaced
    label: str
    copies: int  # so many got it
    before: Dict[str, Any]
    after: Dict[str, Any]
    back: Optional[Cost]  # what the stack costs without it, with the copies that the order added. None: cannot be told
    later: Cost = Cost()  # what other orders have put on top since; part of what the stack costs now


def given(operations: Operations, tx: Transaction, order_of: Callable[[str], Optional[Transaction]]) -> List[Given]:
    """Newest first, so that they can be taken back one after the other. ``order_of``: another order, also a deleted one."""
    rows, out = operations.list(limit=1_000_000), []
    orders = _order_groups(rows)
    for row in rows:
        if row["name"] != "import" or row["state"] != "done" or row["undone"] or row["undoes"] or not row["collection"] or row["result"].get("transaction_id") != tx.id:
            continue
        departures.read()
        full = operations._full(row["id"])
        for part in (full, *full["more"]):
            names = _names(part["collection"], row["at"])
            named = renames(rows, set(names))
            changes = changes_of(names[-1], row["at"])
            later = [change for change in as_named_now(without_undone(changes, rows), named) if change.get("correlation_id") != row["group"]]
            for stack in part["stacks"]:
                before, after, data = stack["before"], stack["after"], stack["card_data"]
                if not before or not after or after["quantity"] < before["quantity"]:
                    continue
                item, where = ItemRef(kind="card", key=f"{data['card_id']}/{data['variant_id']}"), row_stack(data)
                price = _unit(tx, item, where)
                old, new, added = _cost(before), _cost(after), after["quantity"] - before["quantity"]
                own = Cost(added, added * price) if price else Cost()
                priced, total = new.priced - old.priced - own.priced, new.total - old.total - own.total
                if new == old or price and not priced and abs(total) < 0.005:
                    continue  # nothing, or only what was added
                known = price or not added
                other = price - (old.unit or 0.0)  # a price that was replaced makes the stack dearer or cheaper by this much per copy
                changed = round((total - priced * price) / other) if price and old.priced and abs(other) > 0.000001 else 0
                copies = max(1, priced + changed) if known else new.priced - old.priced or 1
                printing = printing_now((data["card_id"], data["variant_id"]), moment_of(row["at"]), named)
                since: List[Tuple[str, Cost]] = []
                place = intact_stack(where, after["quantity"], printing, later, priced=new.priced, each=lambda change, at: since.append(
                    (order, _added(change, printing, at))) if (order := orders.get(change.get("correlation_id"), tx.id)) != tx.id else None)
                on_top = _on_top(since, lambda order: _unit(found, item, where) if (found := order_of(order)) is not None else 0.0)
                out.append(Given(names[-1], printing, place, data.get("name") or "",
                                 copies, before, after, Cost(old.priced + own.priced, old.total + own.total) if known else None,
                                 on_top))
    return out


def _unit(tx: Transaction, item: ItemRef, where: Stack) -> float:
    """EUR per copy of this printing in this stack, as the order says it; 0 if it says none or several."""
    prices = {_price(tx, line) for line in tx.lines if line.item is not None and line.item.same_item(item) and fits(line.item, where)}
    return prices.pop() if len(prices) == 1 else 0.0


def _on_top(changes: List[Tuple[str, Cost]], unit: Callable[[str], float]) -> Cost:
    """What other orders have put on top: only of those that took nothing away, so that each change is its price times
    the copies that got it (or left with it). Another one replaced a price: then nothing of it counts, also not what its
    deleting gave back, and the stack no longer costs what it did."""
    orders = {order for order, _ in changes} - {order for order, added in changes if abs(added.total - added.priced * unit(order)) >= 0.005}
    mine = [added for order, added in changes if order in orders]
    return Cost(sum(one.priced for one in mine), sum(one.total for one in mine))


def _order_groups(rows: Iterable[Dict[str, Any]]) -> Dict[Any, str]:
    """The history groups of what orders did to collections, each with its order."""
    names = ("import", *PUT_BY, *DELETE_ORDER.values())
    return {row["group"]: order for row in rows
            if row["name"] in names and row["state"] == "done" and not row["undone"] and not row["undoes"]
            and (order := row["result"].get("transaction_id") or row["result"].get("deleted") or row["result"].get("id"))}


def _added(change: Mapping[str, Any], printing: Printing, at: Stack) -> Cost:
    """What a change added to the known cost of a stack that was there before and after it."""
    old, new = (next((_cost(row) for row in ((change.get(side) or {}).get("cards") or {}).values()
                      if (row.get("card_id"), row.get("variant_id")) == printing and row_stack(row) == at), None) for side in ("before", "after"))
    return Cost() if old is None or new is None else Cost(new.priced - old.priced, new.total - old.total)


def _cost(values: Mapping[str, Any]) -> Cost:
    return cost_from(values["quantity"], values.get("purchase_price"), values.get("priced_quantity"))


def with_price(collection: Collection, one: Given) -> Optional[CollectionEntry]:
    """The stack, if it still costs what the import made of it. Copies without a price can have come or gone since."""
    entries = [entry for card in collection.cards if card.card_id == one.printing[0] for variant in card.variants if variant.variant_id == one.printing[1]
               for entry in variant.entries if row_stack(entry.model_dump()) == one.stack]
    if len(entries) != 1 or one.back is None:
        return None
    now, then = entry_cost(entries[0]), _cost(one.after)
    return entries[0] if now.priced == then.priced + one.later.priced and abs(now.total - then.total - one.later.total) < 0.005 else None


def take_prices_back(collection: Collection, filename: str, prices: Iterable[Given], dates: bool) -> Tuple[int, List[str]]:
    """Price and day of these copies as before the import. Returns how many copies, and in words what was changed since and stays.
    ``dates``: also the day of a stack to which the order added copies, because these leave as well."""
    done, stayed = 0, []
    for one in prices:
        if one.file != filename:
            continue
        entry = with_price(collection, one)
        if entry is None or one.back is None:
            stayed.append(f"{one.label}: the price of {one.copies} {'copy' if one.copies == 1 else 'copies'} was changed since, or cannot be told apart, so it stays.")
            continue
        set_cost(entry, Cost(one.back.priced + one.later.priced, one.back.total + one.later.total))
        if (entry.purchase_date or None) == one.after.get("purchase_date") and (dates or one.after["quantity"] == one.before["quantity"]):
            entry.purchase_date = one.before.get("purchase_date")
        done += one.copies
    return done, stayed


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
    dated = {}
    for put in {put for _, put, _ in mine}:
        later = [one for one in history if moment_of(one["timestamp"]) >= moment_of(put.at) and one.get("correlation_id") != put.group]
        if put.dated:
            dated[put] = intact_stack(put.stack, put.dated[1] + put.copies, put.printing, later)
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
                # Only this order supplied the date. Clear it only when its additions have all
                # left the original stack and nobody has put another date there since.
                if stack == dated.get(put) and put.dated == (entry.purchase_date, entry.quantity) and not sum(sure[put].values()):
                    entry.purchase_date = None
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
