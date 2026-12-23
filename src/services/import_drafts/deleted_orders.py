"""An order that was here before and was deleted, read from the ledger's journal and the saved operations.

Nothing is stored for it: the journal still has the order as it was before the deletion, and the operation that deleted it says
whether its cards stayed in the collection. An undone import is no deletion: its cards went with it."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Literal, Optional, Sequence, Set, Tuple

from src.services.import_drafts.model import Draft
from src.services.ledger.journal import Journal
from src.services.ledger.model import Transaction
from src.services.ledger.service import COMBINED
from src.services.operations import Operations
from src.services.order_copies import is_imported, placed
from src.services.purchase_orders import KIND, OrderRecord
from src.services.sellers import same_seller, same_site

Amounts = Counter  # (copies, what they cost) of each line
KEPT = {"all": "You had this order before and deleted it. Its cards were kept.",
        "some": "You had this order before and deleted it. Some of its cards were kept."}


@dataclass(frozen=True)
class KnownAgain:
    message: Optional[str] = None  # its cards are still there, wholly or partly
    collection: Optional[str] = None  # where they went, if that was one
    settled: frozenset = frozenset()  # imports whose order was deleted together with its cards: nothing of them is left


@dataclass(frozen=True)
class _Deleted:
    id: str
    by: Optional[str]  # the operation that deleted it
    tx: Optional[Transaction]
    record: Optional[OrderRecord]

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


def known_again(draft: Draft, days: Set[str], journal: Journal, operations: Operations) -> KnownAgain:
    """``days``: those the document names."""
    lines = Counter((row.was.quantity if row.was else row.quantity, row.ordered_amount) for row in draft.rows
                    if row.kind in ("card", "sealed", "accessory") and not row.added)
    found = [one for one in _deleted(journal) if one.is_same(draft, days, lines)]
    if not found:
        return KnownAgain()
    done = {row["id"]: row for row in operations.list(limit=1_000_000)}
    states: List[str] = []
    files: Set[str] = set()
    settled: Set[str] = set()
    for one in found:
        left, places = _left(one, done, operations)
        states.append(left)
        files |= places
        if left == "none" and one.tx is not None:
            settled |= {line.link["import"] for line in one.tx.lines if "import" in line.link}
    left = next((state for state in ("all", "some") if state in states), None)
    return KnownAgain(KEPT[left] if left else None, next(iter(files)) if left and len(files) == 1 else None, frozenset(settled))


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
            yield _Deleted(record.id if record else tx.id, by, tx, record)


def _left(one: _Deleted, done: Dict[str, Dict[str, Any]], operations: Operations) -> Tuple[Literal["all", "some", "none"], Set[str]]:
    """Whether its cards are still in a collection, and in which ones they were put."""
    tx = one.tx
    puts = placed(operations, tx, one.id) if tx is not None else []
    entered = [item for item in ((one.record and one.record.entered) or {}).get("items") or () if item.get("added_to_collection")]
    came = tx is not None and is_imported(tx) and any(line.item is not None and line.item.kind == "card" and line.quantity > line.expected for line in tx.lines)
    if not (puts or entered or came):  # still on its way, or only written down: no card came with it
        return "none", set()
    files = {put.file for put in puts} | {item["collection"] for item in entered if item.get("collection")}
    result = (done.get(one.by or "") or {}).get("result") or {}
    if result.get("kept_cards", True):
        return "all", files
    if not puts and not entered:  # it brought none: it was entered for cards that were there already
        return "all", files
    return ("some" if result.get("warnings") or _gave_prices(tx, done.values(), operations) else "none"), files


def _gave_prices(tx: Optional[Transaction], rows: Sequence[Dict[str, Any]], operations: Operations) -> bool:  # type: ignore[type-arg]
    """Whether its import also found copies that were there before. These stay when the order is deleted with its cards."""
    for row in rows:
        if tx is None or row["name"] != "import" or row["undone"] or (row["result"] or {}).get("transaction_id") != tx.id:
            continue
        for stack in operations._full(row["id"])["stacks"]:
            before, after = stack["before"], stack["after"]
            if before and after and _priced(after) - _priced(before) > (after.get("quantity") or 0) - (before.get("quantity") or 0):
                return True
    return False


def _priced(stack: Dict[str, Any]) -> int:
    if not stack.get("purchase_price"):
        return 0
    return stack.get("quantity") or 0 if stack.get("priced_quantity") is None else stack["priced_quantity"]
