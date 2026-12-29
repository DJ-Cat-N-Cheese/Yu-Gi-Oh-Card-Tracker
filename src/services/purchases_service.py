"""Purchase orders (#573) in the form of ``/api/v1/purchases`` and today's pages. The ledger is their only store.

``purchase_orders.py`` turns orders into ledger transactions and back. Every purchase of the ledger is shown here,
whoever recorded it. Orders of the old file ``data/purchases/purchases.json`` are shown too until they are moved
(``plan_move``/``move``); the file itself is never written again. Changing or deleting one moves that one.
PDFs of older orders stay in ``data/purchases/attachments/``; nothing is added there.

Every change is one ledger operation with its own undo, and is recorded in the history (entity type ``purchase``).
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from src.services import operations
from src.services.ledger.model import ItemRef, Line, Transaction
from src.services.ledger.money import real_currency
from src.services.ledger.service import (
    ORDER_CHANGES, ORDER_TIMES, ConflictError, Draft, LedgerService, LineInput, Outcome, TransactionInput, fingerprint, ledger_service)
from src.services.order_copies import Given, Put, given, is_imported, of_lines, placed
from src.services.purchase_models import (  # noqa: F401 - names used by callers of this module
    CONDITIONS, PLATFORMS, DuplicateOrderError, PurchaseItem, PurchaseOrder, PurchaseOrderInput, order_fingerprint,
)
from src.services.purchase_orders import KIND, MovePlan, OrderRecord, Orders, Shown, card_ref, move_old, read, release, shown_lines, stated, write
from src.services.sealed.products import ProductService, product_service

PURCHASES_DIR = os.path.join("data", "purchases")
RECORD = "record order"
EQUAL_WITHIN = timedelta(minutes=10)


def _content_mark(raw: Dict[str, Any]) -> str:
    return order_fingerprint(raw.get("platform") or "other", raw.get("seller"), raw.get("order_date"),
                             [PurchaseItem(**item) for item in raw.get("items") or []])


def fingerprinted(doc: Dict[str, Any]) -> List[str]:
    """The orders whose stored fingerprint is that of their present content."""
    return [oid for oid, raw in doc["orders"].items() if raw.get("import_fingerprint") and raw["import_fingerprint"] == _content_mark(raw)]


def renew_fingerprints(doc: Dict[str, Any], order_ids: Iterable[str]) -> None:
    """After the printings in them got other names: the same order is still recognised when it is imported again."""
    for oid in order_ids:
        doc["orders"][oid]["import_fingerprint"] = _content_mark(doc["orders"][oid])


def _moment(text: str) -> datetime:
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:  # an old order
        return datetime.min.replace(tzinfo=timezone.utc)
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


class PurchasesService:
    def __init__(self, directory: str = PURCHASES_DIR, ledger: Optional[LedgerService] = None) -> None:
        """Without ``ledger``: the app's own, or for another folder the ledger next to it."""
        self.directory = directory
        if ledger is None:
            ledger = ledger_service if directory == PURCHASES_DIR else LedgerService(
                os.path.join(os.path.dirname(os.path.abspath(directory)), "ledger", "journal.jsonl"))
        self.ledger = ledger
        self.products = product_service if ledger is product_service.ledger else ProductService(ledger)
        self._old_file: Tuple[Any, Dict[str, PurchaseOrder]] = (None, {})
        self._shown: Shown = {}

    @property
    def path(self) -> str:
        """The old file. Only read."""
        return os.path.join(self.directory, "purchases.json")

    @property
    def attachments_dir(self) -> str:
        return os.path.join(self.directory, "attachments")

    # ---------------------------------------------------------------- storage
    def _old(self) -> Dict[str, PurchaseOrder]:
        try:
            info = os.stat(self.path)
        except FileNotFoundError:
            return {}
        mark = (info.st_mtime_ns, info.st_size, info.st_ino)
        if self._old_file[0] != mark:
            with open(self.path, "r", encoding="utf-8") as handle:
                doc = json.load(handle)
            if not isinstance(doc, dict) or not isinstance(doc.get("orders"), dict):
                raise ValueError(f"{self.path} is not a purchases file")
            self._old_file = (mark, {i: PurchaseOrder(**raw) for i, raw in doc["orders"].items()})
        return self._old_file[1]

    def _all(self, draft: Optional[Draft] = None, *, to_look: bool = False) -> Orders:
        """``to_look``: the orders are shared with other callers and must not be changed. That is much faster."""
        before = self._shown if to_look else None
        if draft is not None:
            return read(draft.all(KIND, OrderRecord), draft.transactions(), self._old(), before)
        with self.ledger.journal.lock:  # both kinds from one moment
            records, transactions = self.ledger.records(KIND, OrderRecord), self.ledger.records("tx", Transaction)
        return read(records, transactions, self._old(), before)

    def _orders(self) -> Dict[str, PurchaseOrder]:
        return self._all().shown

    # ---------------------------------------------------------------- reading
    def list_orders(self, *, platform: Optional[str] = None, seller: Optional[str] = None,
                    since: Optional[str] = None, until: Optional[str] = None,
                    card_id: Optional[int] = None, query: Optional[str] = None) -> List[PurchaseOrder]:
        orders = list(self._orders().values())
        out = []
        q = (query or "").strip().lower()
        for order in orders:
            if platform and order.platform != platform:
                continue
            if seller and seller.lower() not in (order.seller or "").lower():
                continue
            if since and (order.order_date or "") < since:
                continue
            if until and (order.order_date or "9999") > until:
                continue
            if card_id is not None and not any(i.card_id == card_id for i in order.items):
                continue
            if q and not (q in (order.seller or "").lower() or q in (order.external_order_id or "").lower()
                          or q in order.notes.lower() or any(q in i.card_name.lower() or q in (i.product_name or "").lower()
                                                             for i in order.items)):
                continue
            out.append(order)
        out.sort(key=lambda o: (o.order_date or "", o.created_at), reverse=True)
        return out

    def get_order(self, order_id: str) -> PurchaseOrder:
        return self._get(self._all(), order_id)

    @staticmethod
    def _get(orders: Orders, order_id: str) -> PurchaseOrder:
        if order_id not in orders.shown:  # an order the ledger had already goes by either id
            record = orders.records.get(order_id)
            wanted = record.transaction_id if record and record.state == "same" else order_id
            order_id = next((r.id for r in orders.records.values() if r.transaction_id == wanted and r.id in orders.shown), wanted)
        if order_id not in orders.shown:
            raise KeyError(order_id)
        return orders.shown[order_id]

    def find_duplicate(self, platform: str, external_order_id: Optional[str],
                       fingerprint: Optional[str] = None, *, exclude_id: Optional[str] = None) -> Optional[PurchaseOrder]:
        return self._duplicate(self._orders().values(), platform, external_order_id, fingerprint, exclude_id)

    def find_outside_ledger(self, platform: str, external_order_id: Optional[str]) -> Optional[PurchaseOrder]:
        """The same, but only among orders that are no purchase of the ledger: not moved yet, or only notes."""
        return self._duplicate(self.outside_ledger(), platform, external_order_id)

    def outside_ledger(self) -> List[PurchaseOrder]:
        orders = self._all()
        return [order for i, order in orders.shown.items() if orders.parts(i)[1] is None]

    @staticmethod
    def _duplicate(orders: Iterable[PurchaseOrder], platform: str, external_order_id: Optional[str], fingerprint: Optional[str] = None,
                   exclude_id: Optional[str] = None) -> Optional[PurchaseOrder]:
        for order in orders:
            if order.id == exclude_id or order.platform != platform or order.status == "undone":
                continue
            if external_order_id and order.external_order_id and order.external_order_id.strip() == external_order_id.strip():
                return order
            # The present content too: a correction of the catalog can have given its printings other ids.
            if fingerprint and fingerprint in (order.import_fingerprint, order_fingerprint(order.platform, order.seller, order.order_date, order.items)):
                return order
        return None

    @staticmethod
    def _equal_just_now(orders: Iterable[PurchaseOrder], new: PurchaseOrder) -> Optional[PurchaseOrder]:
        """The same purchase recorded within the last minutes: perhaps sent again because the answer got lost. Two really equal
        ones are possible, so it is only named."""
        def content(order: PurchaseOrder) -> Any:
            return order_fingerprint(order.platform, order.seller, order.order_date, order.items), order.public()["total"]

        if new.external_order_id:  # that tells them apart
            return None
        since = _moment(new.created_at) - EQUAL_WITHIN
        return next((o for o in orders if o.status != "undone" and _moment(o.created_at) >= since and content(o) == content(new)), None)

    def _printing(self, card_id: int, variant_id: Optional[str]) -> Optional[ItemRef]:
        from src.services.sealed.items import known_item  # it knows the entries, which know this module

        return known_item(ItemRef(kind="card", key=f"{card_id}/{variant_id}"), self.ledger) if variant_id else None

    def purchases_for_variant(self, card_id: int, variant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every purchase of a card (or one printing), newest first, with its order context."""
        rows, wanted = [], self._printing(card_id, variant_id)
        for order in self.list_orders(card_id=card_id):
            if order.status == "undone":
                continue
            for item in order.items:
                if item.card_id != card_id or (wanted and not card_ref(item).same_item(wanted)):
                    continue
                rows.append({
                    "order_id": order.id, "platform": order.platform, "seller": order.seller,
                    "external_order_id": order.external_order_id, "order_date": order.order_date,
                    "currency": order.currency, **item.model_dump(mode="json"),
                })
        return rows

    def purchases_in(self, card_id: int, collection: str, lots: Mapping[str, int], variant_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """As :meth:`purchases_for_variant`, with ``here``: how many of the copies lie in this collection now. ``lots`` says
        it for the purchases of the ledger; an order that was not moved there yet names its collection itself."""
        orders, here, wanted = self._all(), [], self._printing(card_id, variant_id)
        for order in self.list_orders(card_id=card_id):
            if order.status == "undone":
                continue
            _, tx = orders.parts(order.id)
            lines = shown_lines(tx)
            for number, item in enumerate(order.items):
                if item.card_id == card_id and (wanted is None or card_ref(item).same_item(wanted)):
                    here.append(lots.get(f"{tx.id}:{lines[number].id}", 0) if tx else item.quantity if item.collection == collection else 0)
        return [{**row, "here": copies} for row, copies in zip(self.purchases_for_variant(card_id, variant_id), here)]

    def cost_basis(self, card_id: int, variant_id: Optional[str] = None) -> Dict[str, Dict[str, float]]:
        """``{currency: {"quantity", "cost", "average"}}`` over all purchases (shipping not allocated)."""
        out: Dict[str, Dict[str, float]] = {}
        for row in self.purchases_for_variant(card_id, variant_id):
            bucket = out.setdefault(row["currency"], {"quantity": 0, "cost": 0.0, "average": 0.0})
            bucket["quantity"] += row["quantity"]
            bucket["cost"] = round(bucket["cost"] + row["quantity"] * row["unit_price"], 2)
        for bucket in out.values():
            bucket["average"] = round(bucket["cost"] / bucket["quantity"], 4) if bucket["quantity"] else 0.0
        return out

    def spend_summary(self, *, since: Optional[str] = None, until: Optional[str] = None,
                      platform: Optional[str] = None) -> Dict[str, Any]:
        """Totals per currency and per month (``YYYY-MM``) for the matching orders."""
        orders = self.list_orders(since=since, until=until, platform=platform)
        per_currency: Dict[str, Dict[str, float]] = {}
        per_month: Dict[str, Dict[str, float]] = {}
        orders = [o for o in orders if o.status != "undone"]  # undone imports are not spend
        for order in orders:
            total = order.total if order.total is not None else order.computed_total()
            bucket = per_currency.setdefault(order.currency, {"orders": 0, "items": 0, "total": 0.0, "shipping": 0.0, "fees": 0.0})
            bucket["orders"] += 1
            bucket["items"] += sum(i.quantity for i in order.items)
            bucket["total"] = round(bucket["total"] + total, 2)
            bucket["shipping"] = round(bucket["shipping"] + order.shipping, 2)
            bucket["fees"] = round(bucket["fees"] + order.fees, 2)
            month = (order.order_date or "unknown")[:7]
            month_bucket = per_month.setdefault(month, {})
            month_bucket[order.currency] = round(month_bucket.get(order.currency, 0.0) + total, 2)
        return {"orders": len(orders), "per_currency": per_currency,
                "per_month": dict(sorted(per_month.items(), reverse=True))}

    # ---------------------------------------------------------------- writing
    def _change(self, name: str, order_id: str, change: Callable[[Draft, Orders, PurchaseOrder], Dict[str, Any]], *, summary: str,
                action: str = "update", request_id: Optional[str] = None) -> Outcome:
        def work(draft: Draft) -> Dict[str, Any]:
            orders = self._all(draft)
            return change(draft, orders, self._get(orders, order_id).model_copy(deep=True))

        return self.ledger.run(name, work, summary=summary, entity="purchase", action=action, request_id=request_id)

    def create_order(self, data: PurchaseOrderInput, *, source: str = "manual",
                     import_fingerprint: Optional[str] = None, allow_duplicate: bool = False) -> PurchaseOrder:
        return self.record_order(data, source=source, import_fingerprint=import_fingerprint, allow_duplicate=allow_duplicate)[0]

    def record_order(self, data: PurchaseOrderInput, *, source: str = "manual", import_fingerprint: Optional[str] = None,
                     allow_duplicate: bool = False, request_id: Optional[str] = None, payload: Any = None) -> Tuple[PurchaseOrder, Outcome]:
        """Without a date and items the order is only a note: its copies and its cost do not count.
        ``payload``: what the caller sent, if ``data`` was completed since; a repeated request is compared with it."""
        def new(order_id: str, at: str) -> PurchaseOrder:
            return PurchaseOrder(**data.model_dump(), id=order_id, source=source, import_fingerprint=import_fingerprint, created_at=at, updated_at=at)

        def change(draft: Draft) -> Dict[str, Any]:
            real_currency(data.currency)
            duplicate = None if allow_duplicate else self._duplicate(
                self._all(draft).shown.values(), data.platform, data.external_order_id, import_fingerprint)
            if duplicate is not None:
                raise DuplicateOrderError(duplicate.id)
            order = new(uuid.uuid4().hex[:12], draft.now)
            equal = None if allow_duplicate else self._equal_just_now(self._all(draft).shown.values(), order)
            write(draft, self.products, order, None, None)
            return {"id": order.id, "at": draft.now, **({"warnings": [
                f"An equal purchase was recorded shortly before ({equal.id}, {equal.created_at}). Both are kept. If it is the same one, "
                "undo or delete one of them."]} if equal else {})}

        done = self.ledger.run(RECORD, change, summary=f"Recorded {data.platform} order {data.external_order_id or ''}".strip(),
                               request_id=request_id, payload=payload or [data, allow_duplicate], entity="purchase", action="create")
        try:
            return self.get_order(done.result["id"]), done
        except KeyError:  # a repeated request whose order was deleted since: the first answer again
            return new(done.result["id"], done.result["at"]), done

    def update_order(self, order_id: str, data: PurchaseOrderInput) -> PurchaseOrder:
        def change(draft: Draft, orders: Orders, before: PurchaseOrder) -> Dict[str, Any]:
            duplicate = self._duplicate(orders.shown.values(), data.platform, data.external_order_id, exclude_id=before.id)
            if duplicate is not None:
                raise DuplicateOrderError(duplicate.id)
            values = data.model_dump()
            entered = stated(*orders.parts(before.id)) if before.id in orders.records else before.total if before.id in self._old() else None
            if entered is None and data.total == before.public()["total"]:
                values["total"] = None  # it was our own sum, sent back; nobody stated it
            write(draft, self.products, PurchaseOrder(**{**before.model_dump(), **values, "updated_at": draft.now}), *orders.parts(before.id))
            return {"id": before.id}

        done = self._change("correct order", order_id, change, summary=f"Updated order {data.external_order_id or order_id}")
        return self.get_order(done.result["id"])

    def mark_undone(self, order_id: str) -> PurchaseOrder:
        """Undo Import: keep the order for the record, but it no longer owns any cards, and its copies do not count."""
        def change(draft: Draft, orders: Orders, order: PurchaseOrder) -> Dict[str, Any]:
            order.status, order.updated_at = "undone", draft.now
            for item in order.items:
                item.added_to_collection = False
            write(draft, self.products, order, *orders.parts(order.id))
            return {"id": order.id}

        done = self._change("undo order", order_id, change, summary=f"Marked order {order_id} undone (import undone)")
        return self.get_order(done.result["id"])

    def _delete(self, draft: Draft, orders: Orders, order: PurchaseOrder, release_sales: bool = False,
                keep_stock: bool = False) -> Dict[str, Any]:
        record, tx = orders.parts(order.id)
        kept = self._still_on_the_shelf(draft, tx) if keep_stock and tx is not None else []
        draft.remove(ORDER_TIMES, order.id)
        draft.remove(ORDER_CHANGES, order.id)
        if tx is not None:
            if release_sales:
                release(draft, tx)
            draft.remove("tx", tx.id)
        if kept:  # without a purchase record from now on: the cost is unknown
            draft.put_transaction(self.ledger.prepare(draft, TransactionInput(
                type="adjust", date=tx.date, note=f"Kept when order {order.external_order_id or order.id} was deleted", lines=kept)))
        if order.id in self._old():  # so that it does not come back from there
            draft.put(KIND, order.id, OrderRecord(id=order.id, state="deleted", created_at=order.created_at, updated_at=draft.now))
        elif record is not None:
            draft.remove(KIND, order.id)
        return {"id": order.id}

    @staticmethod
    def _still_on_the_shelf(draft: Draft, tx: Transaction) -> List[LineInput]:
        """The sealed copies of this purchase that the owner has: not sold, opened or lost, and not still on their way.
        Cards stay in their collection by themselves, sealed products exist in the ledger alone."""
        lots = draft.book().lots
        have = ((line, lots.get(f"{tx.id}:{line.id}")) for line in tx.lines if line.item is not None and line.item.kind == "sealed")
        return [LineInput(item=line.item, label=line.label, quantity=lot.on_hand, reason="opening_balance")
                for line, lot in have if lot is not None and lot.on_hand > 0]

    def check_delete(self, order_id: str, release_sales: bool = False) -> None:
        """Raises what :meth:`delete_order` would, before anything else is changed for it."""
        with self.ledger.journal.lock:
            self.ledger.book()  # catches up with the file
            draft = Draft(self.ledger)
            orders = self._all(draft)
            self._delete(draft, orders, self._get(orders, order_id), release_sales)
            draft.book()

    def delete_order(self, order_id: str, request_id: Optional[str] = None, *, release_sales: bool = False,
                     keep_stock: bool = False) -> Outcome:
        """Only the order. Refused while sales or openings use its copies; with ``release_sales`` its sales stay with an
        unknown cost, and only openings refuse. With ``keep_stock`` the sealed copies on the shelf stay. With its cards and prices as one step:
        :func:`src.services.purchase_import.delete_order_with_cards`."""
        return self._change("delete order", order_id, partial(self._delete, release_sales=release_sales, keep_stock=keep_stock), summary=f"Deleted order {order_id}", action="delete", request_id=request_id)

    def brought(self, order_id: str) -> Tuple[Optional[Transaction], List[Tuple[Line, Put, int]]]:
        """An imported order, and which copies it put into a collection that are neither sold nor lost: ``(line, where, copies)``."""
        with self.ledger.journal.lock:
            book, tx = self.ledger.book(), self.ledger.records("tx", Transaction).get(order_id)
            if tx is None or not is_imported(tx):
                return None, []
            lots = {lot.id: lot for lot in book.lots.values() if lot.transaction_id == tx.id}
        return tx, of_lines(tx, lots, placed(operations.operations, tx, order_id))

    def prices_given(self, order_id: str) -> List[Given]:
        """Prices that the import of this order gave to copies which were in the collection before."""
        orders = self.ledger.records("tx", Transaction)
        tx = orders.get(order_id)
        return given(operations.operations, tx, lambda one: orders.get(one) or self._deleted(one)) if tx is not None and is_imported(tx) else []

    def _deleted(self, order_id: str) -> Optional[Transaction]:
        """An order as it was before it was deleted."""
        with self.ledger.journal.lock:
            before = next((one.before[("tx", order_id)] for one in reversed(self.ledger.journal.operations) if one.before.get(("tx", order_id))), None)
        return Transaction.model_validate(before) if before else None

    # ---------------------------------------------------------------- the old file
    def waiting(self) -> int:
        """Orders of the old file that the ledger does not count yet."""
        old = self._old()
        return len(old.keys() - self.ledger.records(KIND, OrderRecord).keys()) if old else 0

    def plan_move(self, owned: Callable[[], Iterable[Tuple[ItemRef, int]]]) -> MovePlan:
        """What :meth:`move` would do. Changes nothing."""
        with self.ledger.journal.lock:
            self.ledger.book()  # catches up with the file
            return self._plan(Draft(self.ledger), owned)

    def _plan(self, draft: Draft, owned: Callable[[], Iterable[Tuple[ItemRef, int]]]) -> MovePlan:
        return move_old(draft, self.products, self._old(), owned)

    def move(self, token: str, owned: Callable[[], Iterable[Tuple[ItemRef, int]]], *, request_id: Optional[str] = None) -> Outcome:
        """Move every order that is not in the ledger yet, as one operation with one undo. Safe to repeat."""
        def change(draft: Draft) -> Dict[str, Any]:
            plan = self._plan(draft, owned)
            if not plan.rows:
                return {"id": "", "orders": 0, "notes": 0, "copies": 0}
            if plan.token != token:
                raise ConflictError("the orders or the ledger changed since you looked; look at the preview again")
            self._keep_copy()
            return {"id": "", "orders": sum(1 for r in plan.rows if r.action == "move"), "copies": sum(r.copies for r in plan.rows),
                    "notes": sum(1 for r in plan.rows if r.action == "note")}

        return self.ledger.run("move old orders", change, request_id=request_id, payload=token, entity="purchase", action="import",
                               summary=lambda r: f"Moved {r['orders']} old orders into the ledger")

    def _keep_copy(self) -> None:
        """A copy next to the old file, in case somebody edits or deletes that one."""
        with open(self.path, "rb") as handle:
            mark = fingerprint(handle.read().decode("utf-8"))[:12]
        copy = os.path.join(self.directory, f"purchases-before-ledger-{mark}.json")
        if not os.path.exists(copy):
            shutil.copy2(self.path, copy + ".tmp")
            os.replace(copy + ".tmp", copy)


purchases_service = PurchasesService()
