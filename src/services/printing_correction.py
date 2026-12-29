"""A copy gets another set code or rarity, because it was entered wrong: what was paid for it goes along.

The purchase that holds the copy changes with the collection, as one operation (``operations.py``), and one Undo takes
both back. If only some copies of a purchase are corrected, its line is parted in two: the money of both is what it was,
to the cent, also a refund. Copies that were sold, lost or have not arrived stay under the name they had then.

The catalog repair (``printing_moves.py``) renames a printing everywhere; here only the copies of one collection change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Type, TypeVar

from src.core.models import language_key
from src.services import results_service as results
from src.services.collection_operations import Correction
from src.services.ledger.book import Lot
from src.services.ledger.model import ItemRef, Line, Pull, Source, Transaction
from src.services.ledger.money import portion
from src.services.ledger.service import Draft, LedgerService, Outcome
from src.services.purchase_orders import KIND as ORDER, LineNote, OrderRecord
from src.services.sealed.yugioh import GAME, CardInput

NAME = "correct printing"
M = TypeVar("M", Transaction, Pull, OrderRecord)


def follow(ledger: LedgerService, store: Any, filename: str, corrections: Iterable[Correction]) -> Optional[Callable[[str], Outcome]]:
    """What changes in the ledger; ``None`` if nothing was recorded for these copies. Call it under the locks of the
    operation, before the collection file changes: the file says which copies it holds."""
    corrections = list(corrections)
    cards = {str(one.card_id) for one in corrections}
    book = ledger.book()
    if not any(lot.on_hand > 0 and lot.item.kind == "card" and lot.item.key.partition("/")[0] in cards for lot in book.lots.values()):
        return None
    service = results.results_service
    if service.ledger is not ledger or service.store is not store:
        service = results.ResultsService(ledger, store)
    here = service.copies_in(filename).lots
    draft = Draft(ledger)
    moving = _Moving(draft, book.lots.values(), here)
    for one in corrections:
        moving.correct(one)
    before, after = book.balance(), draft.book().balance()
    # Shared postage is rounded per line, so with one line more a cent can move between copies of the same order.
    cents = sum(len(value.lines) for value in draft.changes.values() if isinstance(value, Transaction))
    if any(abs(after[name] - value) > (0 if name in ("acquired", "refunded", "not_spread", "difference") else cents) for name, value in before.items()):
        raise ValueError("the purchases would not add up any more, so nothing was changed")
    changes = dict(draft.changes)
    if not changes:
        return None

    def change(entry: Draft) -> Dict[str, Any]:
        entry.changes.update(changes)
        return {}

    return lambda key: ledger.run(NAME, change, summary="The purchase follows its corrected card", request_id=key)


def _printing(card_id: int, variant_id: str) -> str:
    """The purchase can name the same printing by another id than the collection."""
    return ItemRef(kind="card", game=GAME, key=f"{card_id}/{variant_id}").identity[2]


def _renamed(item: ItemRef, one: Correction) -> ItemRef:
    new = CardInput.model_construct(card_id=one.card_id, variant_id=one.new_id, name=one.name, set_code=one.set_code, rarity=one.rarity,
                                    image_id=one.image_id, language=None, condition=None, first_edition=None).item()
    facets = dict(item.facets)
    was, now = language_key(one.old_language), language_key(one.language)  # the stack can spell it ``en``, the purchase ``EN``
    if now != was and language_key(facets.get("language")) == was:
        facets["language"] = now
    return new.model_copy(update={"facets": facets, "info": {**item.info, **new.info}})


def _part(amount: Optional[int], quantity: int, keep: int) -> Tuple[Optional[int], Optional[int]]:
    """The amount of the first ``keep`` copies and of the others."""
    if amount is None:
        return None, None
    first = portion(amount, quantity, 0, keep)
    return first, amount - first


@dataclass
class _Held:
    """The copies of one lot that lie in the collection."""

    lot: str
    item: ItemRef
    opened: bool
    copies: int
    order: Tuple[int, int]


class _Moving:
    """Several corrections, one after the other. The book is read once: there can be thousands."""

    def __init__(self, draft: Draft, lots: Iterable[Lot], here: Dict[str, int]) -> None:
        self.draft = draft
        self.held: Dict[str, List[_Held]] = {}  # by printing
        for lot in lots:
            copies = min(here.get(lot.id, 0), lot.on_hand)
            if lot.item.kind == "card" and copies > 0:
                self.held.setdefault(lot.item.identity[2], []).append(_Held(lot.id, lot.item, lot.origin == "open", copies, (lot.seq, lot.order)))
        self.refunds: Dict[str, List[str]] = {}  # by lot: money that came back for it
        for tx in draft.transactions().values():
            for source in (source for line in tx.lines for source in line.sources) if tx.type == "adjust" else ():
                if source.quantity == 0:
                    self.refunds.setdefault(source.lot, []).append(tx.id)
        self.orders = {record.transaction_id: record.id for record in draft.all(ORDER, OrderRecord).values()}

    def _own(self, kind: str, record_id: str, model: Type[M]) -> M:
        known = self.draft.changes.get((kind, record_id))
        return known if isinstance(known, model) else self.draft.get(kind, record_id, model)

    def correct(self, one: Correction) -> None:
        traits = {"language": language_key(one.old_language), "condition": one.condition, "edition": "1st" if one.first_edition else "unlimited"}

        def differs(held: _Held) -> int:
            return sum(1 for name, value in held.item.facets.items() if traits.get(name, value) != value)

        left, new_key = one.copies, _printing(one.card_id, one.new_id)
        for held in sorted(self.held.get(_printing(one.card_id, one.old_id), ()), key=lambda held: (differs(held), held.order)):  # bought in the same state first
            count = min(left, held.copies)
            if count > 0:
                item = _renamed(held.item, one)
                lot = self._opened(held.lot, item) if held.opened else self._bought(held.lot, count, item, one)
                held.copies -= count
                left -= count
                self.held.setdefault(new_key, []).append(_Held(lot, item, held.opened, count, held.order))

    def _opened(self, lot: str, item: ItemRef) -> str:
        pull = self._own("pull", lot, Pull)
        pull.item = item
        self.draft.put("pull", pull.id, pull)
        return lot

    def _bought(self, lot: str, count: int, item: ItemRef, one: Correction) -> str:
        """``count`` copies of this lot are of the new printing. The answer is the lot they are in now."""
        tx_id, _, line_id = lot.partition(":")
        tx = self._own("tx", tx_id, Transaction)
        place, line = next((n, line) for n, line in enumerate(tx.lines) if line.id == line_id)
        before, keep = line.model_copy(deep=True), line.quantity - count
        if keep == 0:
            line.item, new = item, line
        else:
            line.amount, amount = _part(line.amount, line.quantity, keep)
            new = line.model_copy(deep=True, update={"id": str(tx.next_line), "item": item, "quantity": count, "amount": amount,
                                                     "expected": 0, "arrived": line.arrived[keep:]})
            line.quantity, line.arrived = keep, line.arrived[:keep]
            tx.next_line += 1
            tx.lines.insert(place + 1, new)
        self.draft.put_transaction(tx)
        new_lot = f"{tx_id}:{new.id}"
        self._refunded(lot, new_lot, item, before.quantity, keep)
        self._ordered(tx, before, line, new, one)
        return new_lot

    def _refunded(self, old_lot: str, new_lot: str, item: ItemRef, quantity: int, keep: int) -> None:
        """Money that came back for this purchase belongs to all of its copies."""
        found = list(dict.fromkeys(self.refunds.get(old_lot, ())))
        for tx_id in found:
            tx = self._own("tx", tx_id, Transaction)
            lines: List[Line] = []
            for line in tx.lines:
                lines.append(line)
                if not any(s.lot == old_lot and s.quantity == 0 for s in line.sources):
                    continue
                if keep == 0:
                    line.item = item
                    continue
                first, rest = _part(line.amount, quantity, keep)
                if first and rest:  # a line without money says nothing
                    line.amount = first
                    lines.append(line.model_copy(deep=True, update={
                        "id": str(tx.next_line), "item": item, "amount": rest, "sources": [Source(lot=new_lot, quantity=0)]}))
                    tx.next_line += 1
            tx.lines = lines
            self.draft.put_transaction(tx)
        if found:
            self.refunds[new_lot] = found

    def _ordered(self, tx: Transaction, before: Line, line: Line, new: Line, one: Correction) -> None:
        """The order as it was entered says the same, with its link to the collection and its price per copy."""
        record = self._own(ORDER, self.orders[tx.id], OrderRecord) if tx.id in self.orders else None
        note = record.lines.get(line.id) if record and record.entered else None
        if record is None or note is None or note.key != before.item.key:
            return  # corrected in the ledger since; it is shown from there
        items = record.entered["items"]
        exact = (note.quantity, note.amount) == (before.quantity, before.amount)
        names = {"variant_id": one.new_id, "set_code": one.set_code, "rarity": one.rarity, "image_id": one.image_id}
        if new.item.facets.get("language") != before.item.facets.get("language"):
            names["language"] = new.item.facets.get("language")
        if new.id == line.id:
            items[note.index].update(names)
            note.key = new.item.key
        else:
            items.append({**items[note.index], **names, "quantity": new.quantity})
            record.lines[new.id] = LineNote(index=len(items) - 1, key=new.item.key, quantity=new.quantity if exact else 0, amount=new.amount, facets=note.facets)
            items[note.index]["quantity"] = line.quantity
            if exact:
                note.quantity, note.amount = line.quantity, line.amount
        self.draft.put(ORDER, record.id, record)
