"""Import drafts: read a source, look at every row, correct it. Saves nothing but the draft.

A draft lives in ``data/imports/<id>/``: ``draft.json`` and the unchanged source. Every
change raises ``revision``; a caller that sends the revision it saw is told when someone
else changed the draft meanwhile. ``base`` names the result that was shown, computed from
the collection, products and purchases of that moment.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import shutil
import uuid
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import date as date_type
from datetime import datetime, timezone
from typing import AbstractSet, Annotated, Any, Callable, ContextManager, Dict, Iterator, List, Literal, NamedTuple, Optional, Set, Tuple, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.core import user_scope
from src.core import live
from src.core.audit import audit
from src.core.constants import CARD_CONDITIONS
from src.core.file_locks import lock_for
from src.core.models import Collection
from src.core.persistence import PersistenceManager, locks_before_moving, persistence, sanitize_collection_filename
from src.services.changed_orders import is_to_come
from src.services.exchange_rates import exchange_rates, is_close
from src.services.import_drafts import prices_paid
from src.services.import_drafts.deleted_orders import KnownAgain, Printed, known_again, printed
from src.services.import_drafts.commit import change_collection, included, ledger_change, saved_rows, summary
from src.services.import_drafts.model import ORDERS, Draft, Kind, Mode, Options, Order, OrderAmount, Ordered, Place, Printing, Row, RowKind
from src.services.import_drafts.plan import STATUSES, UNRESOLVED, Plan, RowPlan, State, card_input, make_plan, only_rates_differ, question_of
from src.services.import_drafts.reader import UnreadableSource, printings, read_source, table_lines
from src.services.importers.resolver import VariantResolver
from src.services.ledger.model import Transaction
from src.services.ledger.money import BASE_CURRENCY, MoneyError, exponent, parse_amount, parse_rate
from src.core.process_lock import process_lock
from src.core.work_done import note_replayed
from src.services.order_times import Moments, OrderTimes, news
from src.services.sellers import same_seller, same_site
from src.services.ledger.service import ORDER_TIMES, Amount, ConflictError, LedgerService, NotFoundError, RevisionChanged, fingerprint, ledger_service, new_id
from src.services.operations import Done, Operations, Parts
from src.services.operations import operations as shared_operations
from src.services.preferences import where_cards_go
from src.services.printing_moves import holds_drafts
from src.services.results_service import ResultsService
from src.services.sealed.products import ProductInput, ProductService, SealedProduct, product_service
from src.services.sealed.yugioh import check_language, in_language
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)

IMPORTS_DIR = os.path.join("data", "imports")
MAX_BYTES = 20 * 1024 * 1024
MAX_REQUESTS = 50
_ID = re.compile(r"^imp-[0-9a-f]{12}$")


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrderInput(_Input):
    """Details of the purchase; fields left out stay as they are."""

    platform: Optional[str] = Field(None, max_length=60)
    reference: Optional[str] = Field(None, max_length=120)
    seller: Optional[str] = Field(None, max_length=200)
    date: Optional[date_type] = None
    currency: Optional[str] = Field(None, pattern=r"^[A-Z]{3}$")
    fx_rate: Optional[Amount] = Field(None, description="EUR for one unit of the currency. null: the rate of the order's day is used")
    fx_source: Optional[Literal["typed"]] = Field(None, description="\"typed\": a person entered fx_rate for this order. Without it, a rate that is only sent back "
                                                                  "as it was shown is not taken for a typed one")
    rates: Optional[Dict[str, Optional[Amount]]] = Field(None, max_length=20, description="The same for each currency among the prices, "
                                                         "e.g. {\"USD\": \"0.92\"}; null: not known. Currencies left out stay as they are")
    missing_rates: Optional[Dict[str, Optional[Amount]]] = Field(None, max_length=20, description="Like rates, but only for the prices whose day has no known "
                                                                 "rate; the others keep the rate of their day. fx_rate and rates replace it")
    shipping: Optional[Amount] = None
    fees: Optional[Amount] = None
    amounts: Optional[List[AmountInput]] = Field(None, max_length=50, description="All tips, refunds and other amounts of the whole order that the document "
                                                 "does not name; this list takes the place of the one before. Shared among the rows like postage")


class AmountInput(_Input):
    kind: Literal["tip", "refund", "other"]
    amount: Amount = Field(description="Only `other` can be negative: the order became cheaper")
    date: Optional[date_type] = Field(None, description="null: the day of the order")
    note: str = Field("", max_length=500)


class OptionsInput(_Input):
    mode: Optional[Mode] = None
    collection: Optional[str] = Field(None, max_length=200, description="File name of the collection")
    default_storage: Optional[str] = Field(None, max_length=200, description="For rows that name no storage")
    missing_storages: Optional[Literal["create", "map", "unassigned", "stop"]] = None
    storage_map: Optional[Dict[str, Optional[str]]] = None
    overwrite_prices: Optional[bool] = None
    record_purchase: Optional[bool] = Field(None, description="Also record a purchase in the ledger")
    without_prices: Optional[bool] = Field(None, description="Save although prices without an exchange rate stay empty")
    again: Optional[bool] = Field(None, description="Only for an order that was saved before, and only if somebody really got its cards twice: add them "
                                  "a second time. Or for one with `duplicate_day` that is another order after all. Its costs are never recorded twice")
    arrived: Optional[bool] = Field(None, description="False: still on its way; copies count as expected until confirmed")


class CsvInput(_Input):
    preset: Optional[str] = None
    separator: Optional[str] = Field(None, min_length=1, max_length=1)
    column_map: Dict[str, str] = Field(default_factory=dict, description="Our field -> column of the file")
    discard_corrections: bool = Field(False, description="Read the file again although rows were corrected")


class DraftChange(_Input):
    options: Optional[OptionsInput] = None
    order: Optional[OrderInput] = None
    csv: Optional[CsvInput] = None


class PrintingChoice(_Input):
    card_id: int
    variant_id: str


class PlaceChoice(BaseModel):
    """One of `choose` or `others`; `copies` may stay in it."""

    model_config = ConfigDict(extra="forbid")

    storage: Optional[str] = Field(None, max_length=200)
    position: Optional[str] = Field(None, max_length=200, description="The slot, '': without one. null: any")
    copies: Optional[int] = None


class RowChange(_Input):
    """Correct a row. Fields left out stay as they are."""

    printing: Optional[PrintingChoice] = Field(None, description="Any printing of the catalog")
    for_equal: bool = Field(False, description="With `printing`: it also counts for the other open rows with the very same question (`equal_rows`)")
    product_id: Optional[str] = Field(None, description="An existing sealed product")
    new_product: Optional[ProductInput] = Field(None, description="Create this product when the draft is saved")
    kind: Optional[Literal["card", "sealed", "accessory"]] = Field(None, description="What an unread line is")
    name: Optional[str] = Field(None, max_length=300)
    quantity: Optional[int] = Field(None, ge=1, le=100_000)
    condition: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    storage: Optional[str] = Field(None, max_length=200)
    unit_amount: Optional[Amount] = Field(None, description="Price per copy in the order's currency; null: unknown")
    market_amount: Optional[Amount] = Field(None, description="What one copy is worth, in the same currency; null: unknown")
    purchase_date: Optional[date_type] = Field(None, description="Day of this purchase, if it differs from the order")
    exclude: Optional[bool] = None
    missing: Optional[int] = Field(None, ge=0, description="Copies that were sent but did not arrive")
    not_sent: Optional[int] = Field(None, ge=0)
    cancelled: Optional[int] = Field(None, ge=0)
    there: Optional[int] = Field(None, ge=0, description="Of an order whose cards are partly in the collection already: so many copies of this row are there and only get "
                                                       "price and date; the others are added. null: as `mode` says (add: none, prices_only: all)")
    place: Union[None, Annotated[str, Field(max_length=200)], Annotated[List[PlaceChoice], Field(min_length=1, max_length=20)]] = Field(None, description=(
        "Which of the copies that have a price are meant, if `choose` or `others` names several: the entries of these, the first one's copies first. Or the name of one storage, '': those in none"))
    place_too: Optional[PlaceChoice] = Field(None, description="One more place, after those that `place` named")
    refunded: Optional[Amount] = Field(None, description="Money back for this row; null: none")
    refunded_on: Optional[date_type] = Field(None, description="The day it came back; null: the day of the order")
    sent: Optional[Literal["changed", "replaced"]] = Field(None, description="The other values say what the seller sent, and the row was read rightly. changed: the "
                                                           "same card, but in German for example; replaced: something else instead. What had been ordered is kept "
                                                           "in `was`. With a `quantity` below that of the row it is about so many copies; they become a row of their own")
    note: Optional[str] = Field(None, max_length=500, description="Why, in a few words")
    reset: bool = Field(False, description="Take back every correction of this row first")


class RowNew(_Input):
    """Something that came in addition to what the document names."""

    kind: Literal["card", "sealed", "accessory"] = "card"
    printing: Optional[PrintingChoice] = Field(None, description="card: any printing of the catalog")
    product_id: Optional[str] = Field(None, description="sealed: an existing product")
    new_product: Optional[ProductInput] = Field(None, description="sealed: create this product when the draft is saved")
    name: Optional[str] = Field(None, max_length=300, description="accessory: what it is")
    quantity: int = Field(1, ge=1, le=100_000)
    condition: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    storage: Optional[str] = Field(None, max_length=200)
    unit_amount: Optional[Amount] = Field(None, description="Price per copy; null: not known, 0: it was free")
    note: Optional[str] = Field(None, max_length=500)

    @model_validator(mode="after")
    def _says_what(self) -> "RowNew":
        if not {"card": self.printing, "sealed": self.product_id or self.new_product, "accessory": (self.name or "").strip()}[self.kind]:
            raise ValueError(f"{self.kind}: say which one")
        if (self.printing and self.kind != "card") or ((self.product_id or self.new_product) and self.kind != "sealed"):
            raise ValueError(f"{self.kind}: this does not fit together")
        return self


class RowFilter(_Input):
    q: Optional[str] = Field(None, max_length=200, description="Words; each must occur in the row")
    status: Optional[List[str]] = None
    kind: Optional[List[RowKind]] = None
    set: Optional[str] = None
    rarity: Optional[str] = None
    storage: Optional[str] = None
    noted: Optional[bool] = Field(None, description="Only rows with (or without) notes about what was assumed")
    edited: Optional[bool] = Field(None, description="Only rows you corrected (or did not)")
    left_out: Optional[bool] = Field(None, description="Only rows you left out (or did not)")


@dataclass
class DraftView:
    draft: Draft
    plan: Plan
    earlier: Optional[Draft] = None  # the latest other import of the same file, without its rows


@dataclass
class RowPage:
    revision: int
    base: str
    total: int
    rows: List[RowPlan]
    facets: Dict[str, Dict[str, int]]
    currency: str = "EUR"


def _signature(path: str) -> Tuple[int, int, int]:
    info = os.stat(path)
    return info.st_ino, info.st_size, info.st_mtime_ns


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class UnreadableDraft(ConflictError):
    def __init__(self, draft_id: str) -> None:
        super().__init__("This import cannot be read any more. Throw it away and upload the file again if something is "
                         "missing; what was already saved from it stays.", draft_id)


class SourceTooLarge(ValueError):
    def __init__(self) -> None:
        super().__init__(f"the file is larger than {MAX_BYTES // (1024 * 1024)} MB; split it or leave out what is not needed")


def _bulk(draft: Draft) -> Tuple[int, int]:
    """Copies and money of all articles that a document names, whatever came instead, to know an order without a number again."""
    rows = [row for row in draft.rows if row.kind in ("card", "sealed", "accessory") and not row.added]
    return sum(row.was.quantity if row.was else row.quantity for row in rows), sum(row.ordered_amount or 0 for row in rows)


def _days(order: Order) -> Set[str]:
    return {day[:10] for day in (order.date, order.moments.ordered, order.moments.paid) if day}


def _head(signature: Any, draft: Draft) -> Tuple[Any, Draft, Tuple[int, int]]:
    return signature, draft.model_copy(update={"rows": []}), _bulk(draft)


class ImportDraftService:
    def __init__(self, directory: str = IMPORTS_DIR, *, ledger: LedgerService = ledger_service,
                 store: PersistenceManager = persistence, catalog: Any = ygo_service,
                 duplicate_order: Optional[Callable[[str, str], Optional[str]]] = None,
                 operations: Operations = shared_operations, products: ProductService = product_service,
                 doubts: Optional[Callable[[], Dict[str, Dict[str, Any]]]] = None,
                 owned_copies: Optional[Callable[[], Any]] = None, history: Optional[Any] = None) -> None:
        self.directory = directory
        self.ledger, self.store, self.products, self.operations = ledger, store, products, operations
        operations.add_store("import_draft", self._mark, self._writing)
        operations.add_store(prices_paid.STORE, lambda data: prices_paid.follow(self._history(), data))
        self._given_history = history
        self.resolver = VariantResolver(catalog, doubts=doubts or _known_doubts)
        self._duplicate_order = duplicate_order or _older_order
        self._older_unnumbered: Callable[[], List[_Bought]] = (lambda: []) if duplicate_order else _older_unnumbered
        self._owned_copies = owned_copies or ResultsService(ledger, store).owned_copies
        self._plans: Dict[str, Tuple[Any, Plan]] = {}
        self._collection: Optional[Tuple[Any, Collection]] = None  # last one compared with, only read
        self._copies: Dict[str, Tuple[Any, Dict[Printed, int]]] = {}  # of each printing, by collection
        self._drafts: Dict[str, Tuple[Any, Draft]] = {}  # recently read, shared: never changed
        self._heads: Dict[str, Tuple[Any, Draft, Tuple[int, int]]] = {}  # every draft without its rows, and :func:`_bulk`
        self._tidied, self._depth = False, 0

    # ------------------------------------------------------------------ files
    def _folder(self, draft_id: str) -> str:
        if not _ID.match(draft_id):
            raise NotFoundError(f"import {draft_id} not found")
        return os.path.join(self.directory, draft_id)

    def _load(self, draft_id: str) -> Draft:
        path = os.path.join(self._folder(draft_id), "draft.json")
        try:
            signature = _signature(path)
            known = self._drafts.get(draft_id)
            if known is not None and known[0] == signature:
                return known[1]
            with open(path, encoding="utf-8") as handle:
                draft = Draft(**json.load(handle))
        except FileNotFoundError:
            raise NotFoundError(f"import {draft_id} not found") from None
        except (ValueError, TypeError) as exc:
            logger.error("Import draft %s cannot be read: %s", draft_id, exc)
            raise UnreadableDraft(draft_id) from None
        self._keep(self._drafts, draft_id, (signature, draft))
        self._heads[draft_id] = _head(signature, draft)
        return draft

    @staticmethod
    def _keep(cache: Dict[str, Any], draft_id: str, value: Any) -> None:
        cache.pop(draft_id, None)
        while len(cache) >= 4:
            cache.pop(next(iter(cache)), None)
        cache[draft_id] = value

    def _write(self, folder: str, name: str, data: bytes) -> None:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, name)
        with open(os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(path + ".tmp", path)

    def _save(self, draft: Draft) -> None:
        draft.total_rows = len(draft.rows)
        self._write(self._folder(draft.id), "draft.json", draft.model_dump_json().encode("utf-8"))
        signature = _signature(os.path.join(self._folder(draft.id), "draft.json"))
        self._keep(self._drafts, draft.id, (signature, draft))
        self._heads[draft.id] = _head(signature, draft)

    @contextmanager
    def _writing(self) -> Iterator[None]:
        path = os.path.join(self.directory, ".lock")
        with lock_for(path):
            if self._depth:  # this thread holds it already
                yield
                return
            with process_lock(path):
                self._depth = 1
                try:
                    if not self._tidied:
                        self._tidied = True
                        self._remove_leftovers()
                    yield
                finally:
                    self._depth = 0

    def _remove_leftovers(self) -> None:
        """Folders without a draft: the app stopped, or the disk was full, while one was created.
        Creating happens under the lock, so none of them is still being written."""
        for name in os.listdir(self.directory):
            folder = os.path.join(self.directory, name)
            if _ID.match(name) and not os.path.exists(os.path.join(folder, "draft.json")):
                shutil.rmtree(folder, ignore_errors=True)

    # ------------------------------------------------------------------ create, list, throw away
    def create(self, content: bytes, filename: str = "", *, options: Optional[OptionsInput] = None,
               kind: Optional[Kind] = None, request_id: Optional[str] = None) -> Tuple[DraftView, bool]:
        """Read a file or text into a new draft; saves nothing else. ``kind``: what it is, if not to be recognized. The same ``request_id`` returns
        the first draft again (second value: whether that happened)."""
        if len(content) > MAX_BYTES:
            raise SourceTooLarge
        digest = hashlib.sha256(content).hexdigest()
        mark = fingerprint([digest, filename, options, *([kind] if kind else [])])
        with self._writing():
            earlier = self._earlier(request_id, mark)
        if earlier is not None:
            return self._view(earlier), True
        if kind == "shop_order":  # an agent that asks twice gets the order that waits already
            waiting = next((head for head in self.list() if head.kind == kind and head.sha256 == digest and head.state != "committed"), None)
            if waiting is not None:
                note_replayed()
                return self.get(waiting.id), True
        draft = Draft(id=f"imp-{uuid.uuid4().hex[:12]}", kind="", filename=re.split(r"[/\\\\]", filename)[-1][:200],
                      size=len(content), sha256=digest, created_at=_now(), updated_at=_now(), request_id=request_id)
        kept = read_source(draft, content, self.resolver, kind=kind)  # may take a while: others are not kept waiting
        if options is not None:
            self._set_options(draft, options)
        if draft.options.collection is None and (options is None or "collection" not in options.model_fields_set):  # named as null: ask
            draft.options.collection = where_cards_go(files=self.store.list_collections()).collection
        self._as_known(draft, options)
        if request_id:
            draft.requests[request_id] = mark
        self._view(draft)  # before saving, so that nothing impossible is stored
        with self._writing():
            earlier = self._earlier(request_id, mark)
            try:
                if earlier is None:
                    self._write(self._folder(draft.id), "source.bin", kept)
                    self._save(draft)
            except BaseException:  # nothing of the document stays behind that nobody can see or delete
                shutil.rmtree(self._folder(draft.id), ignore_errors=True)
                raise
        if earlier is not None:
            return self._view(earlier), True
        audit.record("import_draft", draft.id, "create", summary=f"Read {draft.filename or 'pasted text'} for import",
                     metadata={"kind": draft.kind, "rows": len(draft.rows)})
        return self._view(draft), False

    def _as_known(self, draft: Draft, said: Optional[OptionsInput]) -> None:
        """An order that was deleted while its cards stayed: they are taken as there, unless somebody says otherwise."""
        given = said.model_fields_set if said is not None else set()
        if draft.kind not in ORDERS or draft.options.again or "mode" in given:
            return
        known = self._known_again(draft)
        if known.message:
            draft.options.mode, draft.options.arrived = "prices_only", True
            if "collection" not in given and known.collection in self.store.list_collections():
                draft.options.collection = known.collection

    def _known_again(self, draft: Draft) -> KnownAgain:
        """Reads the operations. Whoever holds the lock of the drafts or of the journal must hold theirs already, as saving takes it first."""
        if draft.kind not in ORDERS or draft.state == "committed" or self._duplicate(draft):
            return KnownAgain()
        self.ledger.book()  # catches up with the file
        return known_again(draft, _days(draft.order), self.ledger.journal, self.operations, self._held)

    def _held(self) -> Dict[str, Optional[Dict[Printed, int]]]:
        """Copies of each printing in each collection. ``None``: it cannot be read."""
        out: Dict[str, Optional[Dict[Printed, int]]] = {}
        for name in self.store.list_collections():
            try:
                signature = _signature(os.path.join(self.store.data_dir, name))
                if name not in self._copies or self._copies[name][0] != signature:
                    copies: Dict[Printed, int] = Counter()
                    for card in self.store.load_collection(name).cards:
                        for variant in card.variants:
                            copies[printed(card.card_id, variant.set_code, variant.rarity)] += sum(entry.quantity for entry in variant.entries)
                    self._copies[name] = signature, copies
                out[name] = self._copies[name][1]
            except (OSError, ValueError, yaml.YAMLError):
                out[name] = None
        return out

    def _earlier(self, request_id: Optional[str], mark: str) -> Optional[Draft]:
        for head in self.list() if request_id else ():
            if head.request_id == request_id:
                if head.requests.get(request_id, mark) != mark:
                    raise ConflictError(f"request id {request_id!r} was already used for something else", head.id)
                note_replayed()
                return self._load(head.id)
        return None

    def list(self) -> List[Draft]:
        """Newest first, without rows."""
        found = {}
        for name in os.listdir(self.directory) if os.path.isdir(self.directory) else ():
            if not _ID.match(name):
                continue
            try:
                signature = _signature(os.path.join(self.directory, name, "draft.json"))
                head = self._heads.get(name)
                if head is None or head[0] != signature:  # another request may have replaced ``_heads`` meanwhile
                    head = _head(signature, self._load(name))
                found[name] = head
            except (FileNotFoundError, NotFoundError):  # a folder without a draft: a create that failed
                continue
            except UnreadableDraft:  # see ``unreadable``
                continue
        self._heads = found
        return sorted((head for _, head, _ in found.values()), key=lambda d: d.created_at, reverse=True)

    def unreadable(self) -> List[str]:
        """Drafts whose file is damaged. They can only be thrown away."""
        readable = {draft.id for draft in self.list()}
        return sorted(name for name in (os.listdir(self.directory) if os.path.isdir(self.directory) else ())
                      if _ID.match(name) and name not in readable and os.path.exists(os.path.join(self.directory, name, "draft.json")))

    def delete(self, draft_id: str) -> None:
        """Throw a draft away, also a damaged one. What was already saved stays."""
        with self._writing():
            try:
                name = self._load(draft_id).filename or "pasted text"
            except UnreadableDraft:
                name = "a file that could not be read any more"
            shutil.rmtree(self._folder(draft_id))
            self._plans.pop(draft_id, None)
            self._drafts.pop(draft_id, None)
        audit.record("import_draft", draft_id, "delete", summary=f"Threw away the import of {name}")

    # ------------------------------------------------------------------ looking at it
    def get(self, draft_id: str) -> DraftView:
        return self._view(self._load(draft_id))

    def _view(self, draft: Draft) -> DraftView:
        same = [head for head in self.list() if head.sha256 == draft.sha256 and head.id != draft.id and draft.sha256]
        saved = [head for head in same if head.operation_id]
        return DraftView(draft, self._plan(draft), next(iter(saved or same), None))

    def _plan(self, draft: Draft) -> Plan:
        name, signature = draft.options.collection, None
        if name:
            path = os.path.join(self.store.data_dir, name)
            signature = (path, *_signature(path)) if os.path.exists(path) else (path,)
        owned, unread = (), None
        if draft.options.mode == "prices_only" and draft.options.record_purchase:
            try:
                owned = self._owned()
            except ConflictError as exc:  # a collection that cannot be read
                unread = str(exc)
        again = self._known_again(draft)  # reads the operations, which must never wait for the journal
        saved_before = self._saved_before(draft, again.settled)  # may read the operations too
        with self.ledger.journal.lock:  # one consistent state
            book = self.ledger.book()
            products = self.ledger.records("product", SealedProduct)
            key = (draft.revision, draft.updated_at, signature, self.ledger.path, len(self.ledger.journal.operations),
                   self._duplicate(draft), len(draft.warnings), owned, unread, saved_before, again, exchange_rates.version(), date_type.today())
            known = self._plans.get(draft.id)
            if known is not None and known[0] == key:
                return known[1]
            stock: Dict[Tuple[str, Optional[str]], int] = {}
            for lot in book.lots.values():
                if lot.item.kind == "sealed":
                    place = (lot.item.key, lot.item.facets.get("language"))
                    stock[place] = stock.get(place, 0) + lot.on_hand
            bought: Dict[str, int] = {}
            for lot in book.lots.values() if owned else ():
                if lot.item.kind == "card" and lot.on_hand > 0:
                    bought[lot.item.identity[2]] = bought.get(lot.item.identity[2], 0) + lot.on_hand
        day, new_dates = self._new_dates(draft, key[5])
        state = State(products=products, sealed_stock=stock, duplicate_of=key[5], saved_before=saved_before, known_again=again.message, duplicate_day=day, new_dates=new_dates, owned=dict(owned), bought=bought, collection_problem=unread)
        if name:
            try:
                if self._collection is None or self._collection[0] != signature:
                    self._collection = (signature, self.store.load_collection(name))
                state.collection = self._collection[1]
            except FileNotFoundError:
                state.collection_problem = f"The collection {os.path.splitext(name)[0]} does not exist any more. Choose another one."
            except ValueError:
                state.collection_problem = f"The collection {name} cannot be read."
        plan = make_plan(draft, state)
        self._keep(self._plans, draft.id, (key, plan))
        return plan

    def _owned(self) -> Tuple[Tuple[str, int], ...]:
        """Copies of each printing in all collections: a purchase belongs to no file."""
        out: Dict[str, int] = {}
        for item, copies in self._owned_copies():
            if item.kind == "card":
                out[item.identity[2]] = out.get(item.identity[2], 0) + copies
        return tuple(sorted(out.items()))

    def open_rows(self, draft_id: str) -> Tuple[str, str]:
        """(name, text): the rows that are still open, to put them right elsewhere and import them again."""
        draft = self._load(draft_id)
        rows = [plan for plan in self._plan(draft).rows if plan.status in UNRESOLVED]
        name = os.path.splitext(draft.filename)[0] or "import"
        if draft.csv is None:
            return f"{name}-open.txt", "".join(f"# {plan.reason}\n{plan.row.source_text}\n" for plan in rows)
        with open(os.path.join(self._folder(draft.id), "source.bin"), "rb") as handle:
            lines = table_lines(draft, handle.read())
        out = io.StringIO(newline="")
        writer = csv.writer(out, delimiter=draft.csv.separator, lineterminator="\r\n")
        writer.writerow([*draft.csv.headers, "Line", "What is open"])
        for plan in rows:
            line = lines[plan.row.line - 2] if plan.row.line else []
            writer.writerow([*line, *[""] * (len(draft.csv.headers) - len(line)), plan.row.line, plan.reason])
        return f"{name}-open.csv", out.getvalue()

    def _saved_before(self, draft: Draft, settled: AbstractSet[str] = frozenset()) -> bool:
        """Another import saved this order: the same file, or the same order in another state or form. The ledger does not
        always know it: the purchase was not recorded, or was deleted since. ``settled``: imports of which nothing is left."""
        if draft.kind not in ORDERS or draft.state == "committed":
            return False
        for head in self.list():
            if head.id == draft.id or head.id in settled or not head.operation_id or head.dated:
                continue
            if draft.sha256 and head.sha256 == draft.sha256:
                return True
            one, other = draft.order, head.order
            if head.kind not in ORDERS or not same_site(one.platform, other.platform):
                continue
            if one.reference and other.reference:
                if one.reference == other.reference:
                    return True
            elif _days(one) & _days(other) and (not one.seller or not other.seller or same_seller(one.seller, other.seller)) \
                    and self._heads[head.id][2] == _bulk(draft):
                return True
        return bool(draft.sha256 and self.operations.imported_without_purchase(draft.sha256))

    def _duplicate(self, draft: Draft) -> Optional[str]:
        order = draft.order
        reference = order.reference
        if draft.state == "committed" or not (reference or draft.kind in ORDERS):
            return None
        bought = [tx for tx in self.ledger.records("tx", Transaction).values()
                  if tx.type == "buy" and same_site(tx.platform, order.platform)]
        if reference:
            found = next((tx.id for tx in bought if tx.reference == reference), None) or self._duplicate_order(order.platform.strip().lower(), reference)
            if found or draft.kind not in ORDERS:
                return found
        # Saved without its number, as the older reader did: the same day, seller, copies and prices.
        # A line may have been left out then, so the document it came from counts as well.
        days, bulk = _days(order), _bulk(draft)
        self.list()  # reads what is not known yet
        documents = {draft_id: known for draft_id, (_, _, known) in self._heads.items() if draft_id != draft.id}
        if draft.options.again and reference:
            return None  # somebody says that the one without a number is another order
        for tx in bought:
            if not (reference and tx.reference) and tx.date in days and (not tx.counterparty or not order.seller or same_seller(tx.counterparty, order.seller)) \
                    and bulk in ((sum(line.quantity for line in tx.lines), sum(line.amount or 0 for line in tx.lines)),
                                 *(documents.get(line.link.get("import", "")) for line in tx.lines)):
                return tx.id
        if reference:  # a line that the older reader could not read is not in it, so most of the lines have to do
            named = Counter((row.was.quantity if row.was else row.quantity, row.ordered_amount) for row in draft.rows if row.kind in ("card", "sealed", "accessory") and not row.added)
            for one in [_Bought(tx.id, tx.platform, tx.date, tx.counterparty, [(line.quantity, line.amount) for line in tx.lines]) for tx in bought if not tx.reference] + self._older_unnumbered():
                lines = Counter(line for line in one.lines if line[1] is not None)  # what was entered by hand without a price says nothing
                if same_site(one.platform, order.platform) and one.day in days and one.seller and order.seller and same_seller(one.seller, order.seller) \
                        and not lines - named and 2 * sum(lines.values()) >= sum(named.values()):
                    return one.id
        return None

    def _new_dates(self, draft: Draft, found: Optional[str]) -> Tuple[Optional[str], Dict[str, str]]:
        """The day of the recorded order, if it has no number and this document has one, and what this document says about the way of the order that is recorded already, and the order does not know."""
        said = draft.order.moments
        if found is None:
            return None, {}
        try:
            entry = self._entries().get(found)
        except NotFoundError:
            return None, {}
        known = entry.transaction.reference if entry.transaction else entry.order and entry.order.external_order_id
        number = draft.order.reference if not known else None
        return entry.date if number else None, {**({"reference": number} if number and entry.transaction else {}), **news(entry.moments, said)}

    def _entries(self) -> Any:
        from src.services.money_entries import MoneyEntries
        from src.services.purchases_service import PurchasesService, purchases_service

        shared = purchases_service.ledger is self.ledger
        return MoneyEntries(purchases_service if shared else PurchasesService(
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(self.ledger.path))), "purchases"), self.ledger))

    def rows(self, draft_id: str, wanted: Optional[RowFilter] = None, *, sort: str = "position", descending: bool = False,
             limit: int = 100, offset: int = 0) -> RowPage:
        """A page of rows. Facets count the rows that match the words and the kind, for narrowing further."""
        view = self.get(draft_id)
        wanted = wanted or RowFilter()
        words = self._select(view.plan.rows, RowFilter(q=wanted.q, kind=wanted.kind))
        chosen = self._select(words, RowFilter(status=wanted.status, set=wanted.set, rarity=wanted.rarity,
                                               storage=wanted.storage, noted=wanted.noted, edited=wanted.edited,
                                               left_out=wanted.left_out))
        facets: Dict[str, Dict[str, int]] = {"status": {}, "kind": {}, "set": {}, "rarity": {}, "storage": {}}
        for plan in words:
            for name, value in (("status", plan.status), ("kind", plan.row.kind), ("set", _set_of(plan)),
                                ("rarity", plan.row.printing.rarity if plan.row.printing else None),
                                ("storage", plan.storage)):
                if value:
                    facets[name][value] = facets[name].get(value, 0) + 1
        if sort not in _SORTS:
            raise ValueError(f"sort must be one of {', '.join(_SORTS)}")
        places = {plan.row.id: place for place, plan in enumerate(view.plan.rows)}  # a part of a row stands below it
        chosen.sort(key=lambda p: (places[p.row.id],) if sort == "position" else _SORTS[sort](p), reverse=descending)
        return RowPage(view.draft.revision, view.plan.base, len(chosen), chosen[offset:offset + limit], facets,
                       view.draft.order.currency)

    @staticmethod
    def _select(rows: List[RowPlan], wanted: RowFilter) -> List[RowPlan]:
        words = (wanted.q or "").lower().split()
        out = []
        for plan in rows:
            row, p = plan.row, plan.row.printing
            if (wanted.status and plan.status not in wanted.status) or (wanted.kind and row.kind not in wanted.kind) \
                    or (wanted.set and _set_of(plan) != wanted.set) or (wanted.storage and plan.storage != wanted.storage) \
                    or (wanted.rarity and (p is None or p.rarity != wanted.rarity)) \
                    or wanted.noted not in (None, bool(open_notes(row))) or wanted.edited not in (None, bool(row.original)) \
                    or wanted.left_out not in (None, row.excluded):
                continue
            if words:
                text = " ".join(str(v) for v in (row.name, row.source_text, row.comment, row.storage, plan.storage, plan.reason,
                                                 *((p.name, p.set_code, p.set_name, p.rarity) if p else ())) if v).lower()
                if not all(word in text for word in words):
                    continue
            out.append(plan)
        return out

    # ------------------------------------------------------------------ correcting it
    def _change(self, draft_id: str, revision: Optional[int], change: Callable[[Draft], str], action: str,
                request_id: Optional[str], payload: Any) -> DraftView:
        mark = fingerprint([action, revision, payload])
        with self.operations.reading(), self._writing():  # the plan reads the operations: their lock comes first, see ``file_locks.py``
            before = self._load(draft_id)
            if request_id and request_id in before.requests:
                if before.requests[request_id] != mark:
                    raise ConflictError(f"request id {request_id!r} was already used for something else", draft_id)
                note_replayed()
                return self._view(before)
            if before.state == "committed":
                raise ConflictError("this import was already saved")
            # Rows are shared until one is changed (``_own``); copying all of a long list takes too long.
            draft = before.model_copy(update={
                "order": before.order.model_copy(deep=True), "options": before.options.model_copy(deep=True), "rows": list(before.rows),
                "requests": dict(before.requests), "warnings": list(before.warnings)})
            if revision is not None and revision != draft.revision:
                raise RevisionChanged(f"changed meanwhile (now revision {draft.revision}); load it again", draft.id)
            summary = change(draft)
            if draft == before:
                return self._view(before)
            draft.revision += 1
            if request_id:
                draft.requests = dict([*draft.requests.items(), (request_id, mark)][-MAX_REQUESTS:])
            draft.updated_at = _now()
            plan = self._plan(draft)  # before saving, so that nothing impossible is stored
            self._save(draft)
        old = {row.id: row for row in before.rows}
        changed = [row for row in draft.rows if old.get(row.id) != row][:20]
        audit.record("import_draft", draft.id, action, summary=summary, metadata={"revision": draft.revision},
                     before={str(r.id): old[r.id].model_dump(mode="json", exclude={"alternatives"}) for r in changed if r.id in old},
                     after={str(r.id): r.model_dump(mode="json", exclude={"alternatives"}) for r in changed})
        return DraftView(draft, plan, self._view(draft).earlier)

    def change(self, draft_id: str, data: DraftChange, *, revision: Optional[int] = None,
               request_id: Optional[str] = None) -> DraftView:
        """Change options, purchase details or the columns of a CSV file; everything is calculated again."""
        def work(draft: Draft) -> str:
            if data.csv is not None:
                self._read_again(draft, data.csv)
            if data.order is not None:
                self._set_order(draft, data.order)
            if data.options is not None:
                self._set_options(draft, data.options)
            return "Changed the options of an import"

        return self._change(draft_id, revision, work, "update", request_id, data)

    def _read_again(self, draft: Draft, data: CsvInput) -> None:
        if draft.csv is None:
            raise ConflictError("this import has no columns to choose")
        _nothing_saved(draft)
        if any(row.original for row in draft.rows) and not data.discard_corrections:
            raise ConflictError("rows were corrected; reading the file again would lose that (discard_corrections)")
        with open(os.path.join(self._folder(draft.id), "source.bin"), "rb") as handle:
            read_source(draft, handle.read(), self.resolver, column_map=data.column_map, preset=data.preset,
                        separator=data.separator, kind="csv")

    @staticmethod
    def _set_order(draft: Draft, data: OrderInput) -> None:
        def rate_for(currency: str, rate: Optional[Amount]) -> Optional[str]:
            if not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError(f"{currency[:20]!r} is not a currency")
            return None if rate is None else parse_rate(rate)

        order, given = draft.order, data.model_fields_set
        shown, is_listed, currency_before = order.rate(order.currency), order.listed(order.currency) is not None, order.currency
        if data.currency is not None and data.currency != order.currency:
            _nothing_saved(draft)
            before = order.currency
            ImportDraftService._set_currency(draft, data.currency)
            if order.fx_rate is not None and before != BASE_CURRENCY:
                order.rates[before] = order.fx_rate  # prices with that sign still need it
            order.fx_rate = order.rates.pop(data.currency, None)
            draft.options.without_prices = False  # said about the prices that had no rate until now
        if data.currency is not None:  # said by a person, also if it is the assumed one
            order.unclear = [other for other in order.unclear if other != "currency"]
        for name in ("platform", "seller"):
            if name in given:
                setattr(order, name, (getattr(data, name) or "").strip())
        if "reference" in given:
            order.reference = (data.reference or "").strip() or None
        if "date" in given:
            order.date = data.date.isoformat() if data.date else None
        if "fx_rate" in given:
            rate = None if data.fx_rate is None else parse_rate(data.fx_rate)
            # Sent back as it was shown: one from the list goes on following the day, and none goes to another currency.
            is_missing = not is_listed and order.fx_rate is None and order.currency in order.missing_rates
            repeated = rate and shown and data.fx_source != "typed" and currency_before != BASE_CURRENCY and is_close(rate, shown)
            if not (repeated and (is_listed or is_missing or order.currency != currency_before)):
                order.fx_rate = rate
                order.missing_rates.pop(order.currency, None)
        for currency, rate in (data.rates or {}).items():
            known = rate_for(currency, rate)
            order.missing_rates.pop(currency, None)
            if currency == order.currency:
                order.fx_rate = known
            else:
                order.rates = {name: value for name, value in {**order.rates, currency: known}.items() if value is not None}
        for currency, rate in (data.missing_rates or {}).items():
            known = rate_for(currency, rate)
            order.missing_rates = {name: value for name, value in {**order.missing_rates, currency: known}.items() if value is not None}
        if data.amounts is not None:
            order.amounts = []
            for one in data.amounts:
                minor = parse_amount(one.amount, order.currency, allow_negative=one.kind == "other")
                if minor == 0 or (minor < 0 and one.kind != "other"):
                    raise ValueError(f"{one.kind}: enter an amount above 0")
                if one.date and is_to_come(one.date.isoformat()):
                    raise ValueError(f"{one.date} has not come yet")
                order.amounts.append(OrderAmount(kind=one.kind, amount=minor, date=one.date and one.date.isoformat(), note=one.note.strip()))
        for name in ("shipping", "fees"):
            if name in given:
                setattr(order, name, parse_amount(getattr(data, name) or 0, order.currency))
                order.unclear = [other for other in order.unclear if other != name]

    @staticmethod
    def _set_currency(draft: Draft, currency: str) -> None:
        """The figures stay as printed; only their currency was read wrongly."""
        shift = exponent(currency) - exponent(draft.order.currency)

        def same(minor: Optional[int]) -> Optional[int]:
            if minor is None or shift == 0:
                return minor
            if shift < 0 and minor % 10 ** -shift:
                raise ValueError(f"the prices have decimals, which {currency} does not have")
            return minor * 10 ** shift if shift > 0 else minor // 10 ** -shift

        for name in ("shipping", "fees", "stated_articles", "stated_total"):
            setattr(draft.order, name, same(getattr(draft.order, name)))
        for index in range(len(draft.rows)):
            row = _own(draft, index)
            for name in ("unit_amount", "market_amount", "refunded"):
                if name != "refunded" and getattr(row, name.replace("amount", "currency")) is not None:
                    continue  # its own sign says it
                setattr(row, name, same(getattr(row, name)))
                if name in row.original:
                    row.original[name] = same(row.original[name])
            if row.was is not None:
                row.was.unit_amount = same(row.was.unit_amount)
        for one in draft.order.amounts:
            one.amount = same(one.amount) or 0
        draft.order.currency = currency

    def _set_options(self, draft: Draft, data: OptionsInput) -> None:
        values = {name: getattr(data, name) for name in data.model_fields_set}
        for name in ("mode", "missing_storages", "storage_map", "overwrite_prices", "record_purchase", "without_prices", "again", "arrived"):
            if name in values and values[name] is None:
                raise ValueError(f"{name} must have a value")
        if values.get("collection"):
            values["collection"] = sanitize_collection_filename(values["collection"])
            if values["collection"] not in self.store.list_collections():
                raise NotFoundError(f"collection {values['collection']} not found")
        if "default_storage" in values:
            values["default_storage"] = (values["default_storage"] or "").strip() or None
        draft.options = Options(**{**draft.options.model_dump(), **values})

    def change_rows(self, draft_id: str, data: RowChange, *, row_ids: Optional[List[int]] = None,
                    wanted: Optional[RowFilter] = None, revision: Optional[int] = None,
                    request_id: Optional[str] = None) -> DraftView:
        """Apply one correction to the named rows, or to every row a filter shows."""
        if (row_ids is None) == (wanted is None):
            raise ValueError("name the rows, or give a filter")
        def work(draft: Draft) -> str:
            ids = row_ids
            if ids is None:  # storages cannot be corrected, only left out
                storages = not data.model_fields_set - {"exclude", "reset"}
                ids = [p.row.id for p in self._select(self._plan(draft).rows, wanted)
                       if not p.row.saved and (storages or p.row.kind != "storage")]
            places = {row.id: index for index, row in enumerate(draft.rows)}
            ids = list(dict.fromkeys(ids))
            if data.for_equal and data.printing is not None:
                asked = {question_of(row) for row in draft.rows if row.id in ids} - {None}
                ids += [row.id for row in draft.rows if row.id not in ids and question_of(row) in asked]
            for row_id in ids:
                if row_id not in places:
                    raise NotFoundError(f"row {row_id} not found")
                row = _own(draft, places[row_id])
                if data.sent is None:
                    self._correct(draft, row, data)
                else:
                    self._sent(draft, row, data)
            return f"Corrected {len(ids)} {'row' if len(ids) == 1 else 'rows'} of an import"

        return self._change(draft_id, revision, work, "correct", request_id, [data, row_ids, wanted])

    def add_row(self, draft_id: str, data: RowNew, *, revision: Optional[int] = None, request_id: Optional[str] = None) -> DraftView:
        """Something that came in addition. It is the last row."""
        def work(draft: Draft) -> str:
            if draft.state != "ready":
                raise ConflictError("say first which columns of the file hold what", draft.id)
            _nothing_saved(draft)
            row = Row(id=_next_id(draft), kind=data.kind, source_text="", name=(data.name or "").strip(), quantity=data.quantity, added=True)
            draft.rows.append(row)
            self._correct(draft, row, RowChange(**{name: getattr(data, name) for name in data.model_fields_set}))
            if row.kind == "sealed" and not row.name:
                row.name = row.new_product.name if row.new_product else self.ledger.records("product", SealedProduct)[row.product_id].name
            row.original = {}  # nothing of it was read from the document
            return f"Added {row.name or 'a row'} to an import"

        return self._change(draft_id, revision, work, "add_row", request_id, data)

    def remove_row(self, draft_id: str, row_id: int, *, revision: Optional[int] = None, request_id: Optional[str] = None) -> DraftView:
        """Only a row that was added by hand: what the document names is left out instead, or was not sent."""
        def work(draft: Draft) -> str:
            row = next((row for row in draft.rows if row.id == row_id), None)
            if row is None:
                raise NotFoundError(f"row {row_id} not found")
            if not row.added or row.saved:
                raise ConflictError("only a row that was added by hand can be removed; leave this one out, or say that it was not sent", draft.id)
            draft.rows.remove(row)
            return f"Removed {row.name or 'a row'} from an import"

        return self._change(draft_id, revision, work, "remove_row", request_id, [row_id])

    def _sent(self, draft: Draft, row: Row, data: RowChange) -> None:
        """The seller sent something else: the row says what came, ``was`` what had been ordered."""
        if row.saved:
            raise ConflictError(f"row {row.id} is saved already; undo that first", row.saved)
        if row.kind not in ("card", "sealed", "accessory") or row.excluded:
            raise ConflictError(f"row {row.id} is not a part of the order")
        if data.reset:
            raise ValueError("take the row back first, then say what came")
        count = data.quantity or row.arrived
        if count > row.arrived:
            raise ValueError(f"row {row.id}: only {row.arrived} copies came; add what came in addition as a row of its own")
        if count < 1:
            raise ValueError(f"row {row.id}: none of its copies came")
        if count < row.quantity:  # the others stay as they are, also those that were not sent
            if row.priced_quantity is not None:
                raise ConflictError(f"row {row.id}: only some of its copies have a price, so it cannot be divided")
            if row.refunded and not row.lost:
                raise ConflictError(f"row {row.id}: money came back for all of its copies; take that off first")
            part = row.model_copy(deep=True, update={"id": _next_id(draft), "quantity": count, "missing": 0, "not_sent": 0, "cancelled": 0, "refunded": None, "refunded_on": None, "there": None})
            row.there = None
            part.original.pop("quantity", None)
            for name in ("missing", "not_sent", "cancelled", "refunded"):
                part.original.pop(name, None)
            if row.was is not None:
                part.was.quantity, row.was.quantity = count, row.was.quantity - count
            row.quantity -= count
            row.original.pop("quantity", None)
            draft.rows.insert(draft.rows.index(row) + 1, part)
            row = part
        if row.was is None and not row.added:
            row.was = Ordered(**{name: getattr(row, name) for name in Ordered.model_fields if name != "replaced"})
        named, original = data.printing is not None, dict(row.original)
        self._correct(draft, row, data.model_copy(update={"quantity": None}))
        if data.kind == "accessory" or data.product_id is not None or data.new_product is not None:
            row.printing = None
        if row.kind != "sealed":
            row.product_id = row.new_product = None
        if row.kind == "sealed" and data.sent == "replaced":
            row.name = row.new_product.name if row.new_product else self.ledger.records("product", SealedProduct)[row.product_id].name
        if row.kind == "card" and data.language is not None and not named and row.printing is not None:
            row.printing = _printed_in(row, data.language)
        row.original = original  # those are corrections of what was read
        if row.was is not None:
            row.was.replaced = data.sent == "replaced"
            if all(getattr(row, name) == getattr(row.was, name) for name in Ordered.model_fields if name != "replaced"):
                row.was, row.note = None, data.note or ""

    def _correct(self, draft: Draft, row: Row, data: RowChange) -> None:
        given = data.model_fields_set
        if row.saved:
            raise ConflictError(f"row {row.id} is saved already; undo that first", row.saved)
        if row.kind == "storage" and given - {"exclude", "reset"}:
            raise ConflictError("a storage can only be taken or left out")
        if data.reset:
            for name, value in row.original.items():
                setattr(row, name, Row.model_validate({**row.model_dump(), name: value}).__dict__[name])
            row.original = {}
            if row.was is not None:
                for name in ("kind", "name", "unit_amount", "language", "condition", "first_edition", "printing", "product_id", "new_product"):
                    setattr(row, name, getattr(row.was, name))
                row.was = None
            row.note, row.refunded_on, row.there, row.place = "", None, None, None
        if data.note is not None:
            row.note = data.note.strip()
        if data.refunded_on and is_to_come(data.refunded_on.isoformat()):
            raise ValueError(f"{data.refunded_on} has not come yet")
        if "refunded_on" in given:
            row.refunded_on = data.refunded_on and data.refunded_on.isoformat()
        if "there" in given:
            if row.kind != "card":
                raise ValueError(f"row {row.id}: only of cards it can be said that they are there already")
            row.there = data.there
        if "place" in given:
            row.place = [Place(storage=data.place or None)] if isinstance(data.place, str) else data.place and [Place(storage=one.storage or None, position=one.position) for one in data.place]
        if data.place_too is not None:
            one = Place(storage=data.place_too.storage or None, position=data.place_too.position)
            row.place = [*(place for place in row.place or () if place != one), one]
        values: Dict[str, Any] = {}
        for name in ("kind", "name", "quantity"):
            if getattr(data, name) is not None:
                values[name] = getattr(data, name)
        if data.condition is not None:
            if data.condition not in CARD_CONDITIONS:
                raise ValueError(f"condition must be one of {', '.join(CARD_CONDITIONS)}")
            values["condition"] = data.condition
        if data.language is not None:
            values["language"] = check_language(data.language)
        if data.first_edition is not None:
            values["first_edition"] = data.first_edition
        if "storage" in given:
            values["storage"] = (data.storage or "").strip() or None
        if "purchase_date" in given:
            values["purchase_date"] = None if data.purchase_date is None else data.purchase_date.isoformat()
        for name in ("unit_amount", "market_amount", "refunded"):
            if name in given:
                amount = getattr(data, name)
                own = None if name == "refunded" else getattr(row, name.replace("amount", "currency"))
                values[name] = None if amount is None else parse_amount(amount, own or draft.order.currency)
        if data.exclude is not None:
            values["excluded"] = data.exclude
        for name in ("missing", "not_sent", "cancelled"):
            if getattr(data, name) is not None:
                values[name] = getattr(data, name)
        if data.printing is not None:
            values["printing"], values["kind"] = self._printing(row, data.printing), "card"
            values["name"] = values["printing"].name or row.name
        if data.product_id is not None or data.new_product is not None:
            if data.product_id is not None and data.new_product is not None:
                raise ValueError("choose an existing product or a new one, not both")
            if data.product_id is not None and data.product_id not in self.ledger.records("product", SealedProduct):
                raise NotFoundError(f"product {data.product_id} not found")
            values.update(product_id=data.product_id, new_product=data.new_product, kind="sealed")
        for name, value in values.items():
            old = getattr(row, name)
            if old == value:
                continue
            if name not in row.original:
                row.original[name] = old.model_dump(mode="json") if isinstance(old, BaseModel) else old
            elif row.original[name] == (value.model_dump(mode="json") if isinstance(value, BaseModel) else value):
                del row.original[name]  # back to what the document says
            setattr(row, name, value)
        if row.kind == "card":  # what a card needs to be saved; shown in the row
            row.language, row.condition = row.language or "EN", row.condition or "Near Mint"
        if row.kind != "unread" and row.lost > row.quantity:
            raise ValueError(f"row {row.id}: {row.lost} copies did not arrive, but only {row.quantity} were bought")
        if row.refunded is not None:
            paid = row.line_amount
            if paid is None:
                raise ValueError(f"row {row.id}: enter the price before the refund")
            if row.refunded > paid + draft.order.shipping + draft.order.fees:
                raise ValueError(f"row {row.id}: the refund is higher than what was paid")

    # ------------------------------------------------------------------ saving it
    def commit(self, draft_id: str, *, revision: int, base: str, unresolved: Literal["stop", "keep"] = "stop",
               request_id: Optional[str] = None) -> Tuple[DraftView, Done]:
        """Save exactly what was shown: ``revision`` and ``base`` name it. Everything or nothing, one undo.
        Open rows stop it, or stay in the draft (``keep``) to be saved later. Never those of an order."""
        seen = self._load(draft_id)

        def prepare(collection: Optional[Collection]) -> Parts:
            draft = self._load(draft_id)
            if draft.state == "committed":
                raise ConflictError("this import was already saved", draft.operation_id)
            if draft.revision != revision or draft.options.collection != seen.options.collection:
                raise RevisionChanged(f"changed meanwhile (now revision {draft.revision}); look at it again", draft.id)
            plan = self._plan(draft)
            if plan.base != base:
                what = "an exchange rate" if only_rates_differ(plan.base, base) else "the collection, a product or a purchase"
                raise ConflictError(f"{what} changed meanwhile, so saving would do something else than you saw; look at it again", draft.id)
            if plan.block_reason:
                raise ConflictError(plan.block_reason, draft.id)
            if plan.saves.open_rows and unresolved == "stop":
                raise ConflictError(f"{plan.saves.open_rows} rows are still open; decide them, or keep them in the draft", draft.id)
            change_collection(collection, draft, plan)
            purchase_id = new_id("tx-")
            paid = prices_paid.points(draft, included(plan), purchase_id) if draft.options.record_purchase else []
            # After a finished draft is discarded, the ledger cannot identify a document saved without a purchase.
            source = {"source_sha256": draft.sha256} if draft.kind in ORDERS and not draft.options.record_purchase and plan.saves.cards else {}
            return Parts({"import_id": draft.id, "saves": asdict(plan.saves)}, summary(draft, plan),
                         ledger_change(draft, plan, self.ledger, self.products, purchase_id),
                         follow=[{"store": "import_draft", "data": {
                             **source, "id": draft.id, "rows": saved_rows(plan), "state": "ready" if plan.saves.open_rows else "committed"}},
                                 *([{"store": prices_paid.STORE, "data": {"add": paid}}] if paid else [])],
                         undo_follow=[{"store": "import_draft", "data": {"id": draft.id, "rows": [], "state": "ready"}},
                                      *([{"store": prices_paid.STORE, "data": {"purchase_id": purchase_id}}] if paid else [])])

        done = self.operations.run("import", prepare, collection=seen.options.collection, subject=f"import:{draft_id}#{revision}",
                                   request_id=request_id, payload=[draft_id, revision, base, unresolved], locks=[self._writing])
        return self._view(self._load(draft_id)), done

    def add_dates(self, draft_id: str, *, revision: int, base: str, request_id: Optional[str] = None) -> Tuple[DraftView, Done]:
        """The order is recorded already, and this document knows more about its way: only that is added. No card and no
        cost comes a second time. ``revision`` and ``base`` name what was shown; one undo takes the dates away again."""
        def prepare(_collection: Optional[Collection]) -> Parts:
            draft = self._load(draft_id)
            if draft.state == "committed":
                raise ConflictError("this import was already saved", draft.operation_id)
            if draft.revision != revision:
                raise RevisionChanged(f"changed meanwhile (now revision {draft.revision}); look at it again", draft.id)
            plan = self._plan(draft)
            if plan.base != base:
                raise ConflictError("the order or something else changed meanwhile; look at it again", draft.id)
            if not plan.new_dates:
                raise ConflictError("this document says nothing new about an order that is recorded", draft.id)
            entry = self._entries().get(plan.duplicate_of)

            def change(book: Any) -> Dict[str, Any]:
                dates = {name: value for name, value in plan.new_dates.items() if name != "reference"}
                if "reference" in plan.new_dates:
                    book.put_transaction(book.transactions()[entry.transaction.id].model_copy(deep=True, update={"reference": plan.new_dates["reference"]}))
                if not dates:
                    return {"id": entry.id}
                moments = Moments(**{**entry.moments.model_dump(), **dates})
                book.put(ORDER_TIMES, entry.id, OrderTimes.at(moments, entry.date, entry.order.received_date))
                return {"id": entry.id}

            words = f"Added {', '.join('number' if name == 'reference' else name for name in plan.new_dates)} to order {draft.order.reference or entry.id}"
            mark = {"id": draft.id, "rows": []}
            return Parts({"import_id": draft.id, "entry_id": entry.id, "dates": plan.new_dates}, words,
                         lambda key: self.ledger.run("order dates", change, summary=words, request_id=key, entity="purchase"),
                         follow=[{"store": "import_draft", "data": {**mark, "state": "committed", "dated": entry.id}}],
                         undo_follow=[{"store": "import_draft", "data": {**mark, "state": "ready"}}], history=("purchase", "update"))

        done = self.operations.run("import dates", prepare, collection=None, subject=f"import:{draft_id}#{revision}",
                                   request_id=request_id, payload=[draft_id, revision, base], locks=[self._writing])
        return self._view(self._load(draft_id)), done

    def _history(self) -> Any:
        if self._given_history is not None:
            return self._given_history
        from src.services.pricing_service import pricing_service

        return pricing_service.history

    def renamed(self, old: str, new: str) -> None:
        """An import that is not saved yet goes to its collection under the new name."""
        if not os.path.isdir(self.directory):
            return
        with self._writing():
            for head in self.list():
                if head.state == "committed" or head.options.collection != old:
                    continue
                before = self._load(head.id)
                self._save(before.model_copy(update={"options": before.options.model_copy(update={"collection": new}),
                                                     "revision": before.revision + 1, "updated_at": _now()}))
                live.publish("changes", "changed", {"areas": ["imports"]})

    def follows_names(self) -> ContextManager[None]:
        """Its lock comes before those of collections, so a rename takes it first: ``file_locks.py``."""
        return self._writing() if os.path.isdir(self.directory) and not holds_drafts() else nullcontext()

    def _mark(self, data: Dict[str, Any]) -> None:
        """The draft follows the operation that saved it, or its undo. Safe to repeat."""
        with self._writing():
            try:
                before = self._load(data["id"])
            except NotFoundError:  # thrown away meanwhile
                return
            done, undone, chosen = data["operation_id"], data["undoes"], set(data["rows"])
            rows = [row.model_copy(update={"saved": None if undone else done})
                    if (row.saved == undone if undone else row.id in chosen) else row for row in before.rows]
            last = next((row.saved for row in reversed(rows) if row.saved), None) if undone else done
            after = before.model_copy(update={"state": data["state"], "operation_id": last, "rows": rows, "dated": data.get("dated")})
            if after != before:
                self._save(after.model_copy(update={"revision": before.revision + 1, "updated_at": _now()}))
                live.publish("changes", "changed", {"areas": ["imports"]})  # no history entry of its own says it

    def _printing(self, row: Row, choice: PrintingChoice) -> Printing:
        card = self.resolver._lookup_card_by_id(choice.card_id)
        for printing in [*row.alternatives, *printings(self.resolver, card)]:
            if (printing.card_id, printing.variant_id) == (choice.card_id, choice.variant_id):
                return printing
        raise NotFoundError(f"printing {choice.variant_id} of card {choice.card_id} not found")

    def printings_of(self, draft_id: str, row_id: int) -> List[Printing]:
        """Every printing of the card a row is about, for "none of these"."""
        row = next((r for r in self._load(draft_id).rows if r.id == row_id), None)
        if row is None:
            raise NotFoundError(f"row {row_id} not found")
        card = self.resolver._lookup_card_by_id(row.printing.card_id) if row.printing else \
            self.resolver._lookup_by_normalized_name(row.name) if row.name else None
        return printings(self.resolver, card) or row.alternatives


def open_notes(row: Row) -> List[str]:
    """What was not certain while reading, without what somebody has entered since."""
    answered = tuple(start for name, start in (("unit_amount", "The price "), ("market_amount", "The market price "), ("purchase_date", "The date "))
                     if name in row.original)
    return [note for note in row.notes if not (answered and note.startswith(answered))]


def _own(draft: Draft, index: int) -> Row:
    """A copy of the row that belongs to this draft alone and may be changed."""
    draft.rows[index] = draft.rows[index].model_copy(deep=True)
    return draft.rows[index]


def _next_id(draft: Draft) -> int:
    return max((row.id for row in draft.rows), default=0) + 1


def _printed_in(row: Row, language: str) -> Printing:
    """The same printing as a copy in another language has it on the card."""
    p, card = row.printing, in_language(card_input(row), language)
    return p if card.variant_id == p.variant_id else p.model_copy(update={"set_code": card.set_code, "variant_id": card.variant_id})


def _nothing_saved(draft: Draft) -> None:
    saved = next((row.saved for row in draft.rows if row.saved), None)
    if saved:
        raise ConflictError("a part of these rows is saved already; undo that first", saved)


def _known_doubts() -> Dict[str, Dict[str, Any]]:
    from src.services import updates

    return updates.catalog_updates.store.doubts()


def _older_order(platform: str, reference: str) -> Optional[str]:
    """Orders that are no purchase of the ledger: not moved yet, or only notes."""
    from src.services.purchases_service import purchases_service

    found = purchases_service.find_outside_ledger(platform, reference)
    return found.id if found else None


class _Bought(NamedTuple):
    """What a purchase without a number can be known by."""

    id: str
    platform: str
    day: Optional[str]
    seller: str
    lines: List[Tuple[int, Optional[int]]]  # copies, and what they cost


def _older_unnumbered() -> List[_Bought]:
    from src.services.purchases_service import purchases_service

    return [_Bought(one.id, one.platform, one.order_date, one.seller, [(item.quantity, None if item.unit_price is None else round(item.unit_price * item.quantity * 100)) for item in one.items])
            for one in purchases_service.outside_ledger() if not one.external_order_id and one.status != "undone"]


def _set_of(plan: RowPlan) -> Optional[str]:
    if plan.row.printing:
        return plan.row.printing.set_code.split("-", 1)[0]
    return plan.row.code


_SORTS: Dict[str, Callable[[RowPlan], Any]] = {
    "position": lambda p: p.row.id,
    "name": lambda p: (p.row.name.lower(), p.row.id),
    "set": lambda p: (_set_of(p) or "~", p.row.printing.set_code if p.row.printing else "", p.row.id),
    "quantity": lambda p: (p.row.quantity, p.row.id),
    "price": lambda p: (p.row.unit_amount if p.row.unit_amount is not None else -1, p.row.id),
    "status": lambda p: (STATUSES.index(p.status), p.row.id),
}

__all__ = ["DraftView", "ImportDraftService", "MoneyError", "RowPage", "SourceTooLarge", "UnreadableSource", "import_draft_service"]

def _imports_for(root: str) -> "ImportDraftService":
    if root == user_scope.DATA_ROOT:
        return ImportDraftService()
    return ImportDraftService(os.path.join(root, "imports"), ledger=ledger_service.for_root(root), store=persistence.for_root(root),
                              operations=shared_operations.for_root(root), products=product_service.for_root(root))


# Multi-user: every account's imports in progress, registered on its own operations.
import_draft_service = user_scope.UserScoped(_imports_for)
persistence.rename_listeners.append(import_draft_service.renamed)
locks_before_moving.insert(0, lambda: import_draft_service.follows_names())  # before that of the scan session
