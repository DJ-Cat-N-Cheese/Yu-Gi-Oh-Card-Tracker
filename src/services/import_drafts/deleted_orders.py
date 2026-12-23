"""An order that was here before and was deleted, read from the ledger's journal and the saved operations.

Nothing is stored for it: the journal still has the order as it was before the deletion, and the operation that deleted it says
whether its cards stayed in the collection. An undone import is no deletion: its cards went with it."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Set, Tuple

from src.core import rarities
from src.services.import_drafts.model import Draft
from src.services.ledger.journal import Journal
from src.services.ledger.model import Transaction
from src.services.ledger.service import COMBINED
from src.services.operations import Operations
from src.services.order_copies import is_imported, placed
from src.services.purchase_orders import KIND, OrderRecord
from src.services.sellers import same_seller, same_site

Amounts = Counter  # (copies, what they cost) of each line
Printed = Tuple[int, str, str]  # card, set code, rarity: the inner id of a printing can be another one since


def printed(card_id: int, set_code: str, rarity: str) -> Printed:
    return card_id, set_code.upper(), rarities.key(rarity)


@dataclass(frozen=True)
class KnownAgain:
    message: Optional[str] = None  # its cards are still there, wholly or partly
    collection: Optional[str] = None  # where most of them are
    settled: frozenset = frozenset()  # imports of which nothing is left: their order was deleted, and its cards are not there any more


@dataclass(frozen=True)
class _Deleted:
    id: str
    by: Optional[str]  # the operation that deleted it
    tx: Optional[Transaction]
    record: Optional[OrderRecord]
    lost: int = 0  # copies that were reported as not sent, missing or cancelled

    def imports(self) -> Set[str]:
        return {line.link["import"] for line in self.tx.lines if "import" in line.link} if self.tx is not None else set()

    def is_same(self, draft: Draft, days: Set[str], lines: Amounts) -> bool:
        order = draft.order
        platform, number, seller, day = self._head()
        if not same_site(platform, order.platform):
            return False
        if number and order.reference:
            return number.strip() == order.reference
        # Without a number: the same day and seller, and at least half of the lines. Some can have been corrected since.
        mine = self._lines()
        both = sum((mine & lines).values())
        return day in days and bool(seller) and same_seller(seller, order.seller) and both > 0 and 2 * both >= max(sum(mine.values()), sum(lines.values()))

    def _head(self) -> Tuple[str, Optional[str], str, Optional[str]]:
        if self.tx is not None:
            return self.tx.platform, self.tx.reference, self.tx.counterparty, self.tx.date
        entered = (self.record and self.record.entered) or {}
        return entered.get("platform") or "", entered.get("external_order_id"), entered.get("seller") or "", entered.get("order_date")

    def _lines(self) -> Amounts:
        return Counter((line.quantity, line.amount) for line in self.tx.lines) if self.tx is not None else Counter()


def known_again(draft: Draft, days: Set[str], journal: Journal, operations: Operations, held: Callable[[], Dict[str, Optional[Mapping[Printed, int]]]]) -> KnownAgain:
    """``days``: those the document names. ``held``: the copies in each collection now; ``None``: it cannot be read."""
    lines = Counter((row.was.quantity if row.was else row.quantity, row.ordered_amount) for row in draft.rows
                    if row.kind in ("card", "sealed", "accessory") and not row.added)
    with journal.lock:
        found = [one for one in _deleted(journal) if one.is_same(draft, days, lines)]
    if not found:
        return KnownAgain()
    done = {row["id"]: row for row in operations.list(limit=1_000_000)}
    kept, settled = False, set()  # type: ignore[var-annotated]
    for one in found:
        if _is_left(one, done, operations):
            kept = True
        else:
            settled |= one.imports()
    if kept:
        words, file = _present(draft, held())
        if words is not None:
            sure = draft.order.reference and any(one.tx is None or one.tx.reference for one in found)
            return KnownAgain(f"You {'' if sure else 'probably '}had this order before and deleted it. {words}", file, frozenset(settled))
        settled.update(*(one.imports() for one in found))  # they were kept, and are gone since
    return KnownAgain(settled=frozenset(settled))


def _present(draft: Draft, held: Dict[str, Optional[Mapping[Printed, int]]]) -> Tuple[Optional[str], Optional[str]]:
    """What became of cards that were kept, in words (``None``: not one is there any more), and the collection that has most of them."""
    cards = [row for row in draft.rows if row.kind == "card" and not row.excluded and row.arrived]
    wanted: Dict[Printed, int] = Counter()
    for row in cards:
        if row.printing is not None:
            wanted[printed(row.printing.card_id, row.printing.set_code, row.printing.rarity)] += row.arrived
    found = {file: sum(min(copies, has.get(one, 0)) for one, copies in wanted.items()) for file, has in held.items() if has is not None}
    file = max(found, key=lambda name: found[name], default=None)
    file = file if file is not None and found[file] else None
    there = sum(min(copies, sum(has.get(one, 0) for has in held.values() if has is not None)) for one, copies in wanted.items())
    total, is_sure = sum(wanted.values()), all(row.printing is not None for row in cards) and None not in held.values()
    if not there and is_sure:
        ids = {card_id for card_id, _, _ in wanted}
        near = next((name for name, has in held.items() if has and any(copies and one[0] in ids for one, copies in has.items())), None)
        # A printing can have been corrected since, so nobody can say that these are others.
        return (None, None) if near is None else ("Its cards are only there in another printing. They are only added if you choose it at their line.", near)
    if there >= total or not there:  # not there: some printings are still open, or a collection cannot be read
        words = "Its cards were kept."
    else:
        words = (f"{there} of its {total} cards are still there." if is_sure else "Some of its cards are still there.") + " The others are only added if you choose it at their line."
    chosen = draft.options.collection
    return words + (f" They are in {os.path.splitext(file)[0]}." if file and chosen and not found.get(chosen) else ""), file


def _deleted(journal: Journal) -> Iterator[_Deleted]:
    for op in journal.operations:
        if op.undoes or op.id in journal.undone:
            continue
        by = op.request_id[len(COMBINED):] if (op.request_id or "").startswith(COMBINED) else None
        gone = [Transaction(**op.before[key]) for key, value in op.changes.items()
                if key[0] == "tx" and value is None and key not in journal.records and (op.before.get(key) or {}).get("type") == "buy"]
        records = {key[1]: OrderRecord(**before) for key, before in op.before.items() if key[0] == KIND and before and key in op.changes}
        if op.name == "delete order" and not gone and op.result.get("id") in records:  # only a note, or not in the ledger yet
            yield _Deleted(op.result["id"], by, None, records[op.result["id"]])
        for tx in gone:
            record = next((one for one in records.values() if one.transaction_id == tx.id), None)
            lost = sum(source.quantity for key, before in op.before.items() if key[0] == "tx" and before and before.get("type") == "adjust"
                       for line in Transaction(**before).lines if line.reason in ("missing", "not_sent", "cancelled")
                       for source in line.sources if source.lot.partition(":")[0] == tx.id and _is_card(tx, source.lot))
            yield _Deleted(record.id if record else tx.id, by, tx, record, lost)


def _is_card(tx: Transaction, lot: str) -> bool:
    return any(line.item is not None and line.item.kind == "card" for line in tx.lines if line.id == lot.partition(":")[2])


def _is_left(one: _Deleted, done: Dict[str, Dict[str, Any]], operations: Operations) -> bool:
    """Whether any of its cards stayed in a collection when it was deleted."""
    tx = one.tx
    put = sum(put.copies for put in placed(operations, tx, one.id)) if tx is not None else 0
    entered = [item for item in ((one.record and one.record.entered) or {}).get("items") or () if item.get("added_to_collection")]
    came = sum(line.quantity - line.expected for line in tx.lines if line.item is not None and line.item.kind == "card") - one.lost if tx is not None and is_imported(tx) else 0
    if not (put or entered or came > 0):  # still on its way, or only written down: no card came with it
        return False
    result = (done.get(one.by or "") or {}).get("result") or {}
    # Copies that it did not put there were there before, so they stayed in any case. Those that could not be taken out are in ``warnings``.
    return bool(result.get("kept_cards", True) or came > put or result.get("warnings"))
