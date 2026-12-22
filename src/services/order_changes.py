"""Change an order after it was placed: not everything was sent, something else came, a tip was added.

A person or an agent says what the seller wrote as a list of :class:`OrderChange`. The first call works out in memory what that
does to the order, the collection and the money and says it in words; nothing is saved. The second call, with the ``token`` of that
answer, does exactly this as one operation with one undo, or refuses if something is different by now.

Nothing is guessed. Where a wish fits several orders, lines, printings or stacks, or a copy was sold, moved or is needed by a deck,
the answer asks (:class:`Question`), and the next call brings the ``answers``.

What is kept: copies that were not sent stay on their line and leave through an entry of their own with its day, as "Something went
wrong" does it. A changed or replaced line gets its new item, and what had been ordered goes to :class:`OrderChanges`. The order
number and the import stay on the order, so the same document read again finds it and brings nothing back.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date as date_type
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Literal, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.core.models import Collection, CollectionEntry, Deck, StorageDefinition
from src.core.stack_cost import Cost, add_copies, take_copies
from src.core.vocabulary import LANGUAGES
from src.services import operations as combined
from src.services.changed_orders import Changed, OrderChanges, is_to_come, later_entry, money_back, money_back_for_all, tip_note
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.deck_summary import Catalog
from src.services.import_drafts.model import Printing, Row
from src.services.import_drafts.plan import card_input, find_products, normal, proposed_product
from src.services.import_drafts.reader import match_card, printings
from src.services.import_drafts.shop_order import ShopLine
from src.services.importers.models import normalize_condition, normalize_language
from src.services.importers.resolver import VariantResolver
from src.services.ledger.model import Extra, ItemRef, Line, Source, Transaction
from src.services.ledger.money import BASE_CURRENCY, convert, format_amount, parse_amount, portion, split
from src.services.ledger.service import (
    ORDER_CHANGES, ConflictError, Draft, LineInput, NotFoundError, TransactionInput, fingerprint,
)
from src.services.money_entries import Entry, MoneyEntries
from src.services.operations import Done, Operations, Parts
from src.services.purchase_orders import KIND, LineNote, OrderRecord, _item, shown_lines, to_float, tx_total
from src.services.sealed.items import complete_item, shown_label
from src.services.sealed.products import SealedProduct
from src.services.sealed.yugioh import CardInput, check_language, code_language, in_language
from src.services.sellers import same_seller
from src.services.stack_history import (
    Stack, as_named_now, certain_copies, changes_of, departures, moment_of, only_cards, own_copies_only, printing_now, refilled, renames, without_undone,
)

NAME = "change order"
MAX_CHANGES = 200
Do = Literal["remove", "change", "replace", "add", "tip", "refund", "other"]
Decks = Callable[[], Tuple[List[Tuple[str, Deck]], Catalog]]
_LANGUAGES = {str(one["id"]): str(one["label"]) for one in LANGUAGES}


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OrderWanted(_Input):
    """Which order: its id, its number, or the seller and the day."""

    id: Optional[str] = Field(None, max_length=100)
    number: Optional[str] = Field(None, max_length=120, description="The order number, on Cardmarket the purchase number")
    seller: Optional[str] = Field(None, max_length=200)
    date: Optional[date_type] = Field(None, description="The day it was ordered or paid")

    @model_validator(mode="after")
    def _something(self) -> "OrderWanted":
        if not (self.id or self.number or self.seller or self.date):
            raise ValueError("say which order: its number, or the seller and the date")
        return self


class ItemWanted(_Input):
    """What a line is from now on. For `change` only what is different; for `replace` and `add` also what it is."""

    item: Optional[str] = Field(None, max_length=300, description="Exactly: card:<card_id>/<variant_id> or sealed:<product id>")
    kind: Literal["card", "sealed", "accessory"] = Field("card", description="With `name`. sealed: a closed product; accessory: sleeves and the like")
    name: Optional[str] = Field(None, max_length=300)
    code: Optional[str] = Field(None, max_length=40, description="Set code such as TDE-EN001")
    rarity: Optional[str] = Field(None, max_length=80)
    language: Optional[str] = Field(None, max_length=40, description="DE, German, ...")
    condition: Optional[str] = Field(None, max_length=40, description="Near Mint, NM, EX, ...")
    first_edition: Optional[bool] = None

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        code = normalize_language(value, default="")
        if not code:
            raise ValueError(f"the language {value[:40]!r} is not known")
        return check_language(code)

    @field_validator("condition")
    @classmethod
    def _condition(cls, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        known = normalize_condition(value, default="")
        if not known:
            raise ValueError(f"the condition {value[:40]!r} is not known")
        return known

    @property
    def names_one(self) -> bool:
        return bool(self.item or self.name or self.code)


class OrderChange(_Input):
    """One thing the seller wrote, or that you want to be different."""

    do: Do = Field(description="remove: was not sent. change: another language, condition, edition, printing or price. replace: something else "
                               "came instead. add: came in addition. tip, refund, other: only money, of the order or of `line`")
    line: Optional[str] = Field(None, max_length=300, description="Id of the line, or the name or set code on it")
    quantity: Optional[int] = Field(None, ge=1, le=100_000, description="How many of its copies; default: all that are still there. add: 1")
    to: Optional[ItemWanted] = Field(None, description="change, replace, add")
    price: Optional[str] = Field(None, max_length=30, description="The new price of one copy, such as '3.50'. Without it a change or replacement keeps "
                                                                  "the price, and the price of something added is not known; '0': it was free")
    refund: Optional[str] = Field(None, max_length=30, description="remove, change, replace: what came back for these copies together")
    amount: Optional[str] = Field(None, max_length=30, description="tip, refund, other: such as '2.00'. Only `other` can be negative: then it became cheaper")
    date: Optional[date_type] = Field(None, description="Of the money, or when it was noticed; default: today")
    note: str = Field("", max_length=500, description="Short, such as 'Seller sent German instead of English'")
    collection: Optional[str] = Field(None, max_length=200, description="add: file the card goes into; default: where the rest of the order is")
    storage: Optional[str] = Field(None, max_length=200, description="add: the storage there")
    arrived: Optional[bool] = Field(None, description="add: false while it is on its way; default: like the rest of the order")

    @model_validator(mode="after")
    def _fits(self) -> "OrderChange":
        def need(name: str) -> None:
            if getattr(self, name) in (None, ""):
                raise ValueError(f"{self.do}: {name} is missing")

        allowed = {"remove": {"line", "quantity", "refund"}, "change": {"line", "quantity", "to", "price", "refund"},
                   "replace": {"line", "quantity", "to", "price", "refund"}, "add": {"quantity", "to", "price", "collection", "storage", "arrived"},
                   "tip": {"line", "amount"}, "refund": {"line", "amount"}, "other": {"line", "amount"}}[self.do]
        for name in ("line", "quantity", "to", "price", "refund", "amount", "collection", "storage", "arrived"):
            if name not in allowed and getattr(self, name) is not None:
                raise ValueError(f"{self.do}: {name} does not belong here")
        if self.do in ("remove", "change", "replace"):
            need("line")
        if self.do in ("replace", "add"):
            need("to")
            if not self.to.names_one:
                raise ValueError(f"{self.do}: say what came, with `item`, `name` or `code`")
        if self.do == "change" and self.to is None and self.price is None:
            raise ValueError("change: say what is different, with `to` or `price`")
        if self.do in ("tip", "refund", "other"):
            need("amount")
        return self


class Choice(NamedTuple):
    id: str
    words: str


@dataclass
class Question:
    id: str
    change: Optional[int]  # which one, counted from 0; None: the order
    words: str
    choices: List[Choice]


@dataclass
class Step:
    """What one change does, in words: to the order, the collection and the money."""

    change: int
    words: List[str] = field(default_factory=list)


@dataclass
class Preview:
    order_id: Optional[str] = None
    title: str = ""
    steps: List[Step] = field(default_factory=list)
    questions: List[Question] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    currency: str = BASE_CURRENCY
    original_total: Optional[int] = None
    total_before: Optional[int] = None
    total: Optional[int] = None
    refunded: Optional[int] = None
    token: Optional[str] = None  # None: there are questions

    @property
    def paid(self) -> Optional[int]:
        return None if None in (self.total, self.refunded) else self.total - self.refunded


class _Asked(Exception):
    """This change cannot go on before a question is answered."""


@dataclass
class _Move:
    """What a change means for the collection."""

    number: int
    line: str
    origin: str = ""  # the line that knows where the copies are
    old: Optional[ItemRef] = None
    out: int = 0
    new: Optional[ItemRef] = None
    came: int = 0
    old_price: Optional[float] = None  # EUR per copy
    price: Optional[float] = None
    into: Optional[Tuple[str, Optional[str]]] = None  # add: file and storage


Place = Tuple[str, Stack]  # collection file and stack


class OrderChanger:
    def __init__(self, entries: MoneyEntries, resolver: VariantResolver, products: Any, decks: Optional[Decks] = None,
                 service: Optional[Operations] = None) -> None:
        self.entries, self.resolver, self.products, self.decks, self._service = entries, resolver, products, decks, service

    @property
    def operations(self) -> Operations:
        return self._service or combined.operations

    def preview(self, order: OrderWanted, changes: Sequence[OrderChange], answers: Mapping[str, str]) -> Preview:
        """What the changes would do. Nothing is saved."""
        found = self._order(order, answers)
        if isinstance(found, Question):
            return Preview(questions=[found])
        work = _Work(self, found, changes, answers)
        return work.run({file: self._load(file) for file in work.files})

    def apply(self, order: OrderWanted, changes: Sequence[OrderChange], answers: Mapping[str, str], token: str, *,
              request_id: Optional[str] = None) -> Done:
        """Do what the preview with this ``token`` said."""
        payload = [order, list(changes), dict(answers), token]
        again = self.operations.answered(NAME, payload, request_id)
        if again is not None:
            return again
        found = self._order(order, answers)
        if isinstance(found, Question):
            raise ConflictError(found.words)
        files = _Work(self, found, changes, answers).files

        def prepare(first: Optional[Collection], more: Optional[Dict[str, Collection]] = None) -> Parts:
            work = _Work(self, self.entries.get(found.id), changes, answers)
            if work.files != files:
                raise ConflictError("The order was changed meanwhile. Nothing was saved; look at the preview again")
            seen = work.run({**({files[0]: first} if files else {}), **(more or {})})
            if seen.questions or seen.token != token:
                raise ConflictError("Something is different from what the preview showed. Nothing was saved; look at the preview again")
            ledger = self.entries.ledger

            def write(draft: Draft) -> Dict[str, Any]:
                draft.changes.update(work.draft.changes)  # nobody else writes meanwhile, see ``Operations.run``
                return {"id": found.id}

            return Parts({"id": found.id, "cards_removed": work.moved, "warnings": seen.warnings}, f"Changed {seen.title}",
                         lambda key: ledger.run(NAME, write, summary=f"Changed {seen.title}", request_id=key, payload=payload, entity="purchase"),
                         history=("purchase", "update"))

        return self.operations.run(NAME, prepare, collection=files[0] if files else None, more=files[1:], request_id=request_id, payload=payload)

    def _load(self, file: str) -> Collection:
        try:
            return self.operations.store.load_collection(file)
        except FileNotFoundError:
            raise ConflictError(f"the collection '{file.removesuffix('.json')}' does not exist") from None
        except ValueError:
            raise ConflictError(f"{file} cannot be read, so nothing can be changed there. Repair the file or put a backup of it back") from None

    def _order(self, wanted: OrderWanted, answers: Mapping[str, str]) -> Any:
        """The one purchase that is meant, or a question."""
        every = [e for e in self.entries.list(type="buy", limit=1_000_000).entries]
        chosen = answers.get("order") or wanted.id
        if chosen:
            fits = [e for e in every if chosen in (e.id, e.transaction and e.transaction.id)]
        else:
            number, day = (wanted.number or "").lstrip("# ").casefold(), wanted.date and wanted.date.isoformat()
            fits = [e for e in every if (not number or (e.reference or "").lstrip("# ").casefold() == number)
                    and (not wanted.seller or same_seller(e.counterparty, wanted.seller))
                    and (not day or day in {e.date, *(m[:10] for m in (e.moments.ordered, e.moments.paid) if m)})]
        if not fits:
            raise NotFoundError("no purchase fits this order")
        if len(fits) > 1:
            return Question("order", None, f"{len(fits)} orders fit; which one is it?", [Choice(e.id, _title(e)) for e in fits[:50]])
        if fits[0].state != "counted":
            raise ConflictError({"undone": "The import of this order was undone; import it again first",
                                 "not_moved": "This order is still in the old list; take the old orders over first"}.get(
                fits[0].state, "This order has no date or no items; add them first"), fits[0].id)
        return fits[0]


def _title(entry: Entry) -> str:
    parts = [f"the order {entry.reference}" if entry.reference else "the order", f"from {entry.counterparty}" if entry.counterparty else "", f"of {entry.date}"]
    return " ".join(part for part in parts if part)


def _copies(count: int) -> str:
    return "1 copy" if count == 1 else f"{count} copies"


def _facets_words(item: ItemRef) -> str:
    edition = {"1st": "1st Edition", "unlimited": "not 1st Edition"}.get(item.facets.get("edition", ""))
    language = item.facets.get("language")
    return ", ".join(part for part in (_LANGUAGES.get(language or "", language), item.facets.get("condition"), edition) if part)


def _place_words(place: Place) -> str:
    file, (condition, language, first, storage, position) = place
    where, name = " ".join(part for part in (storage, position) if part), file.removesuffix(".json")
    return f"{f'{where} in {name}' if where else f'{name}, without a storage'} ({language}, {condition}{', 1st Edition' if first else ''})"


def _stack_of(entry: CollectionEntry) -> Stack:
    return entry.condition, entry.language, entry.first_edition, entry.storage_location or None, entry.storage_position or None


class _Work:
    """One list of changes, worked out on a draft of the ledger and on loaded collections."""

    def __init__(self, service: OrderChanger, entry: Entry, changes: Sequence[OrderChange], answers: Mapping[str, str]) -> None:
        self.service, self.entry, self.wanted, self.answers = service, entry, changes, answers
        self.ledger = service.entries.ledger
        self.ledger.book()  # catches up with the file
        self.draft = Draft(self.ledger)
        self.tx: Transaction = self.draft.get("tx", entry.transaction.id, Transaction)
        self.changes = (self.draft.all(ORDER_CHANGES, OrderChanges).get(entry.id) or OrderChanges()).model_copy(deep=True)
        if not self.changes.changes and self.changes.original_total is None:
            self.changes.original_total = entry.total
        self.delta = 0  # of the total of the order
        self.back_for: Set[str] = set()  # lines for which money came back with these changes
        self.moves: List[_Move] = []
        self.moved = 0  # copies that left a stack
        self._left: Counter = Counter()  # (file, card id) -> copies that left, less those that came
        self.out = Preview(entry.id, _title(entry), currency=self.tx.currency, original_total=self.changes.original_total, total_before=entry.total)
        self.placed = self._placed()
        self.links: Dict[str, Optional[Tuple[str, Optional[str]]]] = {}  # changed line -> file and storage of its copies; None: in no collection
        self.files = sorted({file for places in self.placed.values() for file, *_ in places} | {c.collection for c in changes if c.collection})
        usual = self._usual()
        if usual and usual[0] not in self.files and any(  # the order waits for a collection that nothing of it has reached yet
                (c.do == "add" and c.arrived and not c.collection) or (c.do in ("change", "replace") and any(line.item.kind != "card" for line in self.tx.lines))
                for c in changes):
            self.files = sorted([*self.files, usual[0]])

    # ------------------------------------------------------------------ asking
    def ask(self, number: int, what: str, words: str, choices: List[Choice]) -> str:
        """The answer; without one the question goes to the caller and this change stops here."""
        name = f"{number + 1}.{what}"
        given = self.answers.get(name)
        if given is not None and any(choice.id == given for choice in choices):
            return given
        self.out.questions.append(Question(name, number, words, choices))
        raise _Asked

    # ------------------------------------------------------------------ the whole
    def run(self, collections: Dict[str, Collection]) -> Preview:
        self.collections = collections
        for number, change in enumerate(self.wanted):
            step = Step(number)
            self.out.steps.append(step)
            try:
                self._do(number, change, step)
                for move in self.moves:
                    self._move(move, step)
            except _Asked:
                pass
            self.moves = []
        if not self.out.questions:
            self._decks()
            self._finish()
        out = self.out
        out.warnings = list(dict.fromkeys(self.draft.warnings))
        if not out.questions:
            out.token = fingerprint([self.entry.transaction.revision, [[s.change, s.words] for s in out.steps], out.warnings, out.total, out.refunded])
        return out

    def _do(self, number: int, change: OrderChange, step: Step) -> None:
        day = (change.date or date_type.today()).isoformat()
        if day < self.tx.date:
            raise ValueError(f"{day} is before the order ({self.tx.date})")
        if is_to_come(day):
            raise ValueError(f"{day} has not come yet")
        if change.do == "add":
            self._add(number, change, day, step)
        elif change.do in ("tip", "refund", "other"):
            self._money(number, change, day, step)
        else:
            line = self._line(number, change.line or "")
            count, change = self._available(number, line, change)
            if change.do == "remove":
                self._remove(number, line, count, change, day, step)
            else:
                self._become(number, line, count, change, day, step)
        self.draft.put_transaction(self.tx)
        self.tx = self.draft.get("tx", self.tx.id, Transaction)

    def _finish(self) -> None:
        """The total somebody stated, the links to the collection and what the order was go with the changes."""
        out, tx = self.out, self.tx
        summed = tx_total(tx)
        before = self.entry.total
        out.total = None if before is None else before + self.delta
        if out.total is not None and out.total < 0:
            raise ValueError("The order would cost less than nothing. Record what came back as a refund")
        unknown = any(line.amount is None for line in tx.lines)
        if out.total is None and not unknown:
            out.total = summed
        stated = None if out.total is None or (out.total == summed and not unknown) else to_float(out.total, tx.currency)
        lots = {f"{tx.id}:{line.id}" for line in tx.lines}
        rows = [line for one in self.draft.transactions().values() if one.type == "adjust" and one.currency == tx.currency
                for line in one.lines if line.amount and any(source.lot in lots for source in line.sources)]
        foreign = any(one.type == "adjust" and one.currency != tx.currency and any(s.lot in lots for line in one.lines if line.amount for s in line.sources)
                      for one in self.draft.transactions().values())
        out.refunded = None if foreign else sum(line.amount or 0 for line in rows)
        if out.total is not None and out.refunded is not None and out.refunded > out.total:
            raise ValueError(f"{self._eur(out.refunded)} would have come back, but the order cost {self._eur(out.total)}")
        costs = sum(max(0, extra.amount) for extra in tx.extras)
        weights = [line.amount or 0 for line in tx.lines]
        for line, share in zip(tx.lines, split(costs, weights) if any(weights) else weights):
            back = sum(one.amount or 0 for one in rows if any(source.lot == f"{tx.id}:{line.id}" for source in one.sources))
            if line.id not in self.back_for or line.amount is None or back <= line.amount + share:
                continue
            most, said = line.amount + costs, f"{shown_label(line.item)}: {self._eur(back)} came back in all, but it cost {self._eur(line.amount)}"
            if back > most:
                raise ValueError(f"{said}, or {self._eur(most)} with all postage and other costs")
            self.draft.warnings.append(f"{said}. The rest then counts as postage or other costs")
        self._record(stated)
        self.draft.put(ORDER_CHANGES, self.entry.id, self.changes)
        self.draft.book()  # raises if it does not add up

    def _record(self, stated: Optional[float]) -> None:
        """``order`` record: total, and per line the item with its place in the collection."""
        tx, old = self.tx, self.entry.record
        if old is None and stated is None:
            return
        record = old.model_copy(deep=True) if old else OrderRecord(id=self.entry.id, transaction_id=tx.id, source="ledger", created_at=tx.created_at)
        entered = dict(record.entered or {})
        entered["total"] = stated
        if "items" in entered:
            items, notes = [], {}
            for line in shown_lines(tx):
                item = _item(line, tx.currency, old)
                if line.id in self.links:
                    file, storage = self.links[line.id] or (None, None)
                    item = item.model_copy(update={"collection": file, "storage_location": storage, "added_to_collection": file is not None})
                notes[line.id] = LineNote(index=len(items), key=line.item.key, quantity=line.quantity, amount=line.amount, facets=line.item.facets)
                items.append(item.model_dump(mode="json"))
            entered["items"], record.lines = items, notes
        record.entered, record.total_of, record.updated_at = entered, tx_total(tx), self.draft.now
        self.draft.put(KIND, record.id, record)

    # ------------------------------------------------------------------ which line, how many
    def _line(self, number: int, wanted: str) -> Line:
        lines = [line for line in self.tx.lines if line.item is not None]
        exact = next((line for line in lines if line.id == wanted), None)
        if exact is not None:
            return exact
        text = normal(wanted)
        code = [line for line in lines if normal(str(line.item.info.get("set_code") or "")) == text]
        named = [line for line in lines if normal(shown_label(line.item).removesuffix(str(line.item.info.get("set_code") or ""))) == text]
        fits = code or named or [line for line in lines if text and text in normal(shown_label(line.item))]
        if not fits:
            raise NotFoundError(f"{wanted!r} is not in {self.out.title}")
        if len(fits) == 1:
            return fits[0]
        chosen = self.ask(number, "line", f"{wanted}: {len(fits)} lines fit; which one is it?", [
            Choice(line.id, f"{line.quantity}x {shown_label(line.item)} ({', '.join(p for p in (_facets_words(line.item), self._eur(line.amount)) if p)})") for line in fits])
        return next(line for line in fits if line.id == chosen)

    def _available(self, number: int, line: Line, change: OrderChange) -> Tuple[int, OrderChange]:
        """How many copies are meant. Copies that were sold, opened, lost or reported before are not there any more. What came
        back was said for all of them, so fewer copies get their share of it, and the question names it."""
        lot = self.draft.book().lots[f"{self.tx.id}:{line.id}"]
        used, name = lot.used - lot.never_came, shown_label(line.item)
        if change.quantity is not None and change.quantity > line.quantity:
            raise ValueError(f"{name}: the order has only {_copies(line.quantity)}")
        count = change.quantity or line.quantity - lot.never_came
        if count <= lot.remaining:
            return count, change
        if not lot.remaining:
            raise ConflictError(f"{name}: no copy of this order is left to change; " + (
                "they were sold, opened or given away since" if used else "all of them were reported as not received before"))
        back = parse_amount(change.refund, self.tx.currency) if change.refund else None
        if back:
            back = portion(back, count, 0, lot.remaining)
            change = change.model_copy(update={"refund": self._text(back)})
        if used:
            self.ask(number, "used", f"{name}: {_copies(used)} of this order {'was' if used == 1 else 'were'} sold, opened or given away since, so only "
                     f"{lot.remaining} can be changed.", [Choice("rest", f"Change only the {lot.remaining}" + (f", with {self._eur(back)} back" if back else ""))])
        return lot.remaining, change

    def _split(self, line: Line, count: int) -> Tuple[Line, Optional[int], int]:
        """(the line that has exactly these copies, what they cost, how many of them are on their way)"""
        lot = self.draft.book().lots[f"{self.tx.id}:{line.id}"]
        waiting = min(count, lot.expected)
        if count == line.quantity and not lot.used:
            return line, line.amount, waiting
        part = None if line.amount is None else portion(line.amount, line.quantity, line.quantity - count, line.quantity)
        scans = max(0, len(line.arrived) - (line.quantity - lot.never_came - lot.expected - (count - waiting)))
        new = line.model_copy(deep=True, update={"id": str(self.tx.next_line), "quantity": count, "amount": part, "expected": waiting,
                                                 "arrived": line.arrived[len(line.arrived) - scans:] if scans else []})
        self.tx.next_line += 1
        line.quantity, line.amount = line.quantity - count, None if line.amount is None else line.amount - (part or 0)
        line.expected, line.arrived = line.expected - waiting, line.arrived[:len(line.arrived) - scans]
        self.tx.lines.insert(self.tx.lines.index(line) + 1, new)
        return new, part, waiting

    # ------------------------------------------------------------------ the changes
    def _remove(self, number: int, line: Line, count: int, change: OrderChange, day: str, step: Step) -> None:
        lot = self.draft.book().lots[f"{self.tx.id}:{line.id}"]
        here = count - min(count, lot.expected)
        back = None if change.refund is None else parse_amount(change.refund, self.tx.currency)
        cost = None if line.amount is None else portion(line.amount, line.quantity, line.quantity - count, line.quantity)
        most = None if cost is None else cost + sum(max(0, extra.amount) for extra in self.tx.extras)
        if back and most is not None and back > most:
            raise ValueError(f"{shown_label(line.item)}: {self._eur(back)} came back, but it cost {self._eur(cost)}, or {self._eur(most)} with all postage and other costs")
        self._adjust([LineInput(item=line.item, quantity=count, reason="not_sent", amount=self._text(back or None), sources=[Source(lot=lot.id, quantity=count)])],
                     day, change.note or "Not available")
        if back:
            self.back_for.add(line.id)
        step.words.append(f"{shown_label(line.item)}: {_copies(count)} not sent. " + (
            f"{self._eur(back)} came back on {day}" if back else "No money back is recorded for it" if count == 1 else "No money back is recorded for them"))
        if here:
            self.moves.append(_Move(number, line.id, line.id, line.item, here, old_price=self._each(line)))

    def _become(self, number: int, line: Line, count: int, change: OrderChange, day: str, step: Step) -> None:
        old, before, old_price = line.item, line.id, self._each(line)
        item = self._item(number, change, old)
        same = item.same_item(old) and item.facets == old.facets
        if same and change.price is None:
            raise ValueError(f"{shown_label(old)}: that is what the order says already")
        known = next((one for one in self.changes.changes if one.line == before and one.kind != "amount"), None)
        line, part, waiting = self._split(line, count)
        price = part if change.price is None else parse_amount(change.price, self.tx.currency) * count
        line.item, line.amount, line.label = item, price, "" if not same else line.label
        if part is not None and price is not None:
            self.delta += price - part
        kind: Any = "replaced" if change.do == "replace" else "changed"
        if known is not None and known.kind != "changed":  # one that was added stays so, and one that replaced another
            kind = known.kind
        if known is None or line.id != before:  # what had been ordered first stays; one that was added has nothing before it
            self.changes.changes.append(Changed(kind=kind, line=line.id, date=day, quantity=count, note=change.note, was_amount=part,
                                                was=old if known is None else known.was))
            if known is not None:
                known.quantity -= count
        else:
            known.kind, known.note, known.date = kind, change.note or known.note, day
        if not same:
            step.words.append(f"{shown_label(old)}: {_copies(count)} {'replaced by' if change.do == 'replace' else 'now'} {shown_label(item)}, {_facets_words(item)}"
                              + (f" (was {_facets_words(old)})" if item.same_item(old) or change.do == "change" else ""))
        if change.price is not None:
            step.words.append(f"{'' if step.words else shown_label(old) + ': '}{_copies(count)} for {self._eur(price)} instead of {self._eur(part) if part is not None else 'an unknown price'}")
        elif change.do == "replace":
            step.words.append(f"The price stays {self._eur(price)}" if price is not None else "The price stays unknown")
        if change.refund is not None and (back := parse_amount(change.refund, self.tx.currency)):
            self.draft.put_transaction(self.tx)
            self._adjust([money_back(self.tx, line, back)], day, change.note)
            self.back_for.add(line.id)
            step.words.append(f"{self._eur(back)} came back for it on {day}")
        if count > waiting:
            here, is_card = count - waiting, item.kind == "card"
            self.moves.append(_Move(number, line.id, before, old, here, item if is_card else None, here if is_card else 0, old_price, self._each(line),
                                    self._usual() if is_card and old.kind != "card" else None))

    def _add(self, number: int, change: OrderChange, day: str, step: Step) -> None:
        item, count = self._item(number, change, None), change.quantity or 1
        amount = None if change.price is None else parse_amount(change.price, self.tx.currency) * count
        lots = [lot for lot in self.draft.book().lots.values() if lot.transaction_id == self.tx.id]
        arrived = change.arrived if change.arrived is not None else not lots or any(lot.on_hand or lot.used - lot.never_came for lot in lots)
        line = Line(id=str(self.tx.next_line), item=item, quantity=count, amount=amount, expected=0 if arrived or item.kind == "accessory" else count)
        self.tx.next_line += 1
        self.tx.lines.append(line)
        self.delta += amount or 0
        self.changes.changes.append(Changed(kind="added", line=line.id, date=day, quantity=count, note=change.note))
        facets = _facets_words(item)
        step.words.append(f"{shown_label(item)}: {_copies(count)} added{f', {facets}' if facets else ''}, " + (
            "price not known" if amount is None else "free" if not amount else f"for {self._eur(amount)}") + ("" if arrived else ", on the way"))
        if item.kind != "card":
            return
        into = (change.collection, change.storage) if change.collection else self._usual()
        if into and change.storage:
            into = into[0], change.storage
        if into and arrived:
            self.moves.append(_Move(number, line.id, new=item, came=count, price=self._each(line), into=into))
        elif into:
            line.link = {"into": into[0], **({"storage": into[1]} if into[1] else {})}
        else:
            step.words.append("It is only in the order: nobody said which collection it is in")

    def _money(self, number: int, change: OrderChange, day: str, step: Step) -> None:
        amount = parse_amount(change.amount or "", self.tx.currency, allow_negative=change.do == "other")
        if not amount:
            raise ValueError(f"{change.do}: the amount is 0")
        line = self._line(number, change.line) if change.line else None
        name = shown_label(line.item) if line else "the whole order"
        if change.do == "refund":
            if line:
                self.back_for.add(line.id)
            self._adjust([money_back(self.tx, line, amount)] if line else money_back_for_all(self.draft, self.tx, amount), day, change.note)
            step.words.append(f"{self._eur(amount)} came back for {name} on {day}" + ("" if line else ", shared among its lines"))
            return
        what = "Tip" if change.do == "tip" else "Other costs" if amount > 0 else "Price reduced"
        if line is None:
            note = tip_note(change.do, change.note) or what
            self.tx.extras.append(Extra(kind="other", amount=amount, note=note, date=day))
            step.words.append(f"{what}: {self._eur(abs(amount))} for the whole order, shared among its lines like postage")
        else:
            if line.amount is None:
                raise ValueError(f"{name}: its price is not known; enter it first")
            if line.amount + amount < 0:
                raise ValueError(f"{name}: it would cost less than nothing")
            line.amount += amount
            self.changes.changes.append(Changed(kind="amount", line=line.id, date=day, quantity=line.quantity, amount=amount, note=change.note or what))
            step.words.append(f"{what}: {self._eur(abs(amount))} for {name}")
        self.delta += amount

    def _adjust(self, lines: List[LineInput], day: str, note: str) -> None:
        head = later_entry(self.ledger, self.tx, day, note)
        self.draft.put_transaction(self.ledger.prepare(self.draft, TransactionInput(type="adjust", lines=lines, **head)))
        self.draft.book()  # raises if it does not add up

    # ------------------------------------------------------------------ what came
    def _item(self, number: int, change: OrderChange, old: Optional[ItemRef]) -> ItemRef:
        wanted = change.to or ItemWanted()
        card = old is not None and old.kind == "card"
        facets = dict(old.facets) if card else {}
        said = {"language": wanted.language, "condition": wanted.condition,
                "edition": None if wanted.first_edition is None else "1st" if wanted.first_edition else "unlimited"}
        if card and wanted.rarity and not wanted.names_one:
            code = str(old.info.get("set_code") or "")
            wanted = wanted.model_copy(update={"code": code, "name": shown_label(old).removesuffix(f" {code}")})
        if wanted.code and not wanted.language and (named := code_language(wanted.code.upper())) not in (None, "EN"):
            wanted = wanted.model_copy(update={"language": named})  # the letters in the code say it
        said["language"] = wanted.language
        if not wanted.names_one:
            assert old is not None
            item = old
        elif wanted.item:
            kind, _, key = wanted.item.partition(":")
            item = self._exact(kind, key)
        elif wanted.kind == "accessory":
            item = complete_item(ItemRef(kind="accessory", key=wanted.name or wanted.code or "", label=wanted.name or wanted.code or ""), self.draft)
        elif wanted.kind == "sealed":
            item = self._sealed(number, wanted)
        else:
            item = self._card(number, wanted, facets.get("language"))
        if item.kind == "accessory":
            return item
        if item.kind != "card":
            language = wanted.language or item.facets.get("language")
            return item.model_copy(update={"facets": {"language": language} if language else {}})
        if wanted.names_one and wanted.language is None and old is None:
            facets["language"] = item.facets.get("language") or "EN"
        facets.update({name: value for name, value in said.items() if value})
        if wanted.names_one:
            facets.setdefault("condition", "Near Mint")
            facets.setdefault("edition", "unlimited")
        card_id, _, variant_id = item.key.partition("/")
        spoken, code = facets.get("language"), item.info.get("set_code")
        if variant_id and code and spoken and (wanted.language or wanted.names_one):
            image = item.info.get("image_id")
            printed = in_language(CardInput(card_id=int(card_id), variant_id=variant_id, name=item.label.removesuffix(f" {code}"), set_code=code,
                                            rarity=item.info.get("rarity") or "", image_id=image), spoken)
            item = printed.item()
        return item.model_copy(update={"facets": facets})

    def _exact(self, kind: str, key: str) -> ItemRef:
        card_id, _, variant_id = key.partition("/")
        if kind == "card" and card_id.isascii() and card_id.isdigit():
            resolver = self.service.resolver
            known = next((p for p in printings(resolver, resolver._lookup_card_by_id(int(card_id))) if p.variant_id == variant_id), None)
            if known is not None:
                return card_input(Row(id=0, kind="card", source_text="", printing=known)).item()
        item = complete_item(ItemRef(kind=kind, key=key), self.draft)
        if kind == "card" and not item.info.get("set_code"):
            raise NotFoundError(f"the printing {key} is not in the card database")
        return item

    def _card(self, number: int, wanted: ItemWanted, language: Optional[str]) -> ItemRef:
        spoken = wanted.language or language or "EN"
        row = Row(id=0, kind="card", source_text="", name=wanted.name or "", quantity=1, language=spoken)
        match_card(row, ShopLine(name=wanted.name or wanted.code or "", code=wanted.code, rarity=wanted.rarity), spoken, self.service.resolver)
        if row.printing is None:
            if not row.alternatives:
                raise NotFoundError(f"the card {wanted.name or wanted.code!r} is not in the card database")
            found = {f"card:{p.card_id}/{p.variant_id}": p for p in row.alternatives}
            chosen = self.ask(number, "printing", f"{wanted.name or wanted.code}: {row.problem or 'several printings fit; choose one.'}",
                              [Choice(name, _printing_words(p)) for name, p in found.items()])
            row.printing = found[chosen]
        return card_input(row).item()

    def _sealed(self, number: int, wanted: ItemWanted) -> ItemRef:
        row = Row(id=0, kind="sealed", source_text=wanted.name or "", name=wanted.name or "", quantity=1, code=wanted.code)
        product, others = find_products(row, self.draft.all("product", SealedProduct).values())
        if product is None:
            chosen = self.ask(number, "product", f"{wanted.name}: which sealed product is it?", [
                *(Choice(one.id, one.name) for one in others), Choice("new", f"A new one: {wanted.name}")])
            product = next((one for one in others if one.id == chosen), None)
        if product is None:
            product = self.service.products.complete(proposed_product(row))
            self.draft.put("product", product.id, product)
        return product.item(wanted.language)

    # ------------------------------------------------------------------ collection
    def _placed(self) -> Dict[str, List[Tuple[str, Stack, int, str]]]:
        """Per line: where this order put its copies, how many and when. By the operations that did it, else by the links of an old order."""
        tx, entry, rows = self.tx, self.entry, self.service.operations.list(limit=1_000_000)
        out: Dict[str, List[Tuple[str, Stack, int, str]]] = {}
        scans = {ref for line in tx.lines for ref in line.arrived}
        mine = [row for row in rows if row["state"] == "done" and not row["undone"] and not row["undoes"] and row["collection"] and (
            row["result"].get("transaction_id") == tx.id or (row["result"].get("id") == entry.id and row["name"] in (NAME, "receive into collection"))
            or row["result"].get("source_ref") in scans or scans & set(row["result"].get("copies") or ()))]
        files, added = set(self.service.operations.store.list_collections()), []  # type: ignore[var-annotated]
        for row in mine:
            full = self.service.operations._full(row["id"])
            for part in (full, *full["more"]):
                file = self._file(part, row)
                names = renames(rows, {part["collection"], file})
                for stack in part["stacks"]:
                    delta = ((stack["after"] or {}).get("quantity") or 0) - ((stack["before"] or {}).get("quantity") or 0)
                    if delta > 0:
                        data = stack["card_data"]
                        printing = printing_now((data["card_id"], data["variant_id"]), moment_of(row["at"]), names)
                        added.append((file, printing, (data["condition"], data["language"], bool(data["first_edition"]),
                                                      data.get("storage_location") or None, data.get("storage_position") or None), delta, row["at"]))
        for line in entry.lines:
            if line.item is None or line.item.kind != "card" or "/" not in line.item.key:
                continue
            card_id, _, variant_id = line.item.key.partition("/")
            found = [(file, stack, count, at) for file, printing, stack, count, at in added
                     if printing == (int(card_id), variant_id) and _fits(line.item, stack)]
            if not found and line.added and line.collection and entry.order is not None:
                item = next((i for i, l in zip(entry.order.items, shown_lines(tx)) if l.id == line.id), None)
                if item is not None:
                    found = [(line.collection, (item.condition, item.language, bool(item.first_edition), item.storage_location or None, None), item.quantity,
                              entry.order.created_at)]
            found = [one for one in found if one[0] in files]  # of a collection that was deleted nothing is left to change
            if found:
                out[line.id] = found
        return out

    def _file(self, part: Mapping[str, Any], row: Mapping[str, Any]) -> str:
        """Its name today. Its old name can be another collection's by now."""
        departures.read()
        name = departures.file_now(part["collection"], moment_of(row["at"]))
        if name in self.service.operations.store.list_collections() or part.get("id") != row["id"]:
            return name
        try:
            return self.service.operations.where_now(dict(row)) or name
        except ConflictError:  # it was deleted
            return name

    def _usual(self) -> Optional[Tuple[str, Optional[str]]]:
        """Where most copies of the order went."""
        counts: Counter = Counter()
        for places in self.placed.values():
            for file, stack, count, _ in places:
                counts[file, stack[3]] += count
        waiting = next(((line.link["into"], line.link.get("storage")) for line in self.tx.lines if line.link.get("into")), None)
        return counts.most_common(1)[0][0] if counts else waiting

    def _move(self, move: _Move, step: Step) -> None:
        """Take the copies from where they are and put what came in their place."""
        if move.old is not None and move.old.kind == "card":
            places = self.placed.get(move.origin)
            if not places:
                step.words.append("Your collection stays as it is: this order did not put the card into one")
                return
            taken = self._find(move, places)
            if not taken:
                step.words.append("Your collection stays as it is")
                if move.new is not None:
                    self.links[move.line] = None
                return
            if move.new is not None and move.new.same_item(move.old) and move.new.facets == move.old.facets:
                for place, count in taken:
                    self._reprice(move, place, count)
                self._stay(move, taken)
                return
            for place, count in taken:
                self._take(move, place, count)
            if move.new is None:
                self.changes.taken[move.origin] = self.changes.taken.get(move.origin, 0) + move.out
                step.words.append(f"{_copies(move.out)} {'comes' if move.out == 1 else 'come'} out of " + ", ".join(_place_words(place) for place, _ in taken))
                return
        elif move.into is not None:
            taken = [((move.into[0], (None, None, None, move.into[1], None)), move.came)]
        else:
            return
        facets, put = move.new.facets, []
        for (file, stack), count in taken:
            now: Place = file, (facets.get("condition") or "Near Mint", facets.get("language") or "EN", facets.get("edition") == "1st", stack[3], stack[4])
            self._put(move, now, count)
            put.append((now, count))
            step.words.append(f"{_copies(count)} {'goes' if count == 1 else 'go'} into {_place_words(now)}" if move.into else
                              f"{_copies(count)} {'is' if count == 1 else 'are'} now in {_place_words(now)}")
        self._stay(move, put)

    def _stay(self, move: _Move, places: Sequence[Tuple[Place, int]]) -> None:
        """Later changes of the same list find the copies here."""
        self.placed[move.line] = [(file, stack, count, self.draft.now) for (file, stack), count in places]
        self.links[move.line] = places[0][0][0], places[0][0][1][3]

    def _find(self, move: _Move, places: Sequence[Tuple[str, Stack, int, str]]) -> List[Tuple[Place, int]]:
        """The stacks these copies are certainly in; else the person says it. Empty: they are not in the collection any more."""
        card_id, _, variant_id = move.old.key.partition("/")
        printing = int(card_id), variant_id
        there = {(file, _stack_of(entry)): entry.quantity for file in {file for file, *_ in places} for entry in self._entries(file, printing)}
        sure: Counter = Counter()
        rows = self.service.operations.list(limit=1_000_000)
        for file, stack, count, at in places:
            named = changes_of(file, at)
            changes = only_cards(as_named_now(without_undone(named, rows), renames(rows, {file, *(one["entity_id"] for one in named)})), {printing[0]})
            others = own_copies_only(rows)
            changes = [one for one in changes if moment_of(one["timestamp"]) > moment_of(at) and one.get("correlation_id") not in self._groups(rows, at)]
            if stack not in refilled(printing, changes, others):
                for now, sure_count in certain_copies({stack: count}, printing, changes, others).items():
                    sure[file, now] += sure_count
        found = {place: min(count, there[place]) for place, count in sure.items() if there.get(place) and _fits(move.old, place[1])}
        if len(found) == 1 and next(iter(found.values())) >= move.out:
            return [(next(iter(found)), move.out)]
        if found and sum(found.values()) == move.out:
            return sorted(found.items(), key=lambda one: str(one[0]))
        choices = {f"{fingerprint([file, list(stack)])[:8]}": (file, stack) for (file, stack), count in there.items() if count >= move.out}
        name = shown_label(move.old)
        words = f"{name}: it is not certain where {'the copy' if move.out == 1 else f'the {move.out} copies'} of this order {'is' if move.out == 1 else 'are'} now. Which stack is it?"
        if not choices and there:
            words += " No stack has that many; change fewer copies at a time."
        chosen = self.ask(move.number, "stack", words, [
            *(Choice(name, f"{there[place]} in {_place_words(place)}") for name, place in choices.items()),
            Choice("none", "None: leave the collection as it is")])
        return [] if chosen == "none" else [(choices[chosen], move.out)]

    @staticmethod
    def _groups(rows: Iterable[Mapping[str, Any]], at: str) -> Set[Any]:
        """The operation itself that put the copies there."""
        return {row["group"] for row in rows if row["at"] == at}

    def _entries(self, file: str, printing: Tuple[int, str]) -> List[CollectionEntry]:
        return [entry for card in self.collections[file].cards if card.card_id == printing[0] for variant in card.variants if variant.variant_id == printing[1]
                for entry in variant.entries]

    def _stacks(self, move: _Move, place: Place) -> List[Tuple[Any, CollectionEntry]]:
        file, stack = place
        card_id, _, variant_id = move.old.key.partition("/")
        return [(variant, entry) for card in self.collections[file].cards if card.card_id == int(card_id) for variant in card.variants
                if variant.variant_id == variant_id for entry in variant.entries if _stack_of(entry) == stack]

    def _reprice(self, move: _Move, place: Place, count: int) -> None:
        [(_, entry)] = self._stacks(move, place)
        take_copies(entry, count, move.old_price)
        add_copies(entry, count, Cost(count, count * move.price) if move.price else Cost())

    def _take(self, move: _Move, place: Place, count: int) -> None:
        [(variant, entry)], card_id = self._stacks(move, place), int(move.old.key.partition("/")[0])
        take_copies(entry, count, move.old_price)
        if not entry.quantity:
            remove_entry(variant, entry)
        self.moved += count
        self._left[place[0], card_id] += count
        CollectionEditor.drop_empty(self.collections[place[0]], card_id)

    def _put(self, move: _Move, place: Place, count: int) -> None:
        (file, (condition, language, first, storage, position)), item = place, move.new
        collection = self.collections[file]
        card_id, _, variant_id = item.key.partition("/")
        if storage and all(one.name != storage for one in collection.storage_definitions):
            collection.storage_definitions.append(StorageDefinition(name=storage))
        code = item.info.get("set_code") or ""
        CollectionEditor.apply_change(
            collection, SimpleNamespace(id=int(card_id), name=item.label.removesuffix(f" {code}")), code,  # type: ignore[arg-type]
            item.info.get("rarity") or "", language, count, condition, first, image_id=item.info.get("image_id"), variant_id=variant_id, mode="ADD",
            storage_location=storage, storage_position=position, purchase_price=move.price, purchase_date=self.tx.date)
        self._left[file, int(card_id)] -= count

    def _decks(self) -> None:
        """Ask before a deck loses a card it had."""
        gone = {key: count for key, count in self._left.items() if count > 0}
        if not gone or self.service.decks is None:
            return
        decks, catalog = self.service.decks()
        for (file, card_id), count in gone.items():
            owned = sum(entry.quantity for card in self.collections[file].cards if catalog.card_id(card.card_id) == catalog.card_id(card_id)
                        for variant in card.variants for entry in variant.entries)
            short = [name for name, deck in decks if owned < _needs(deck, catalog, card_id) <= owned + count]
            if not short:
                continue
            name = catalog.name(catalog.card_id(card_id)) or str(card_id)
            try:
                self.ask(-1, f"deck.{card_id}", f"{name} is in {'the deck' if len(short) == 1 else 'the decks'} {', '.join(short[:5])}. Then only {owned} "
                         f"{'is' if owned == 1 else 'are'} left in {file.removesuffix('.json')}.", [Choice("yes", "Change the order anyway")])
            except _Asked:
                self.out.questions[-1].change = None

    # ------------------------------------------------------------------ money in words
    def _eur(self, minor: Optional[int]) -> str:
        return "" if minor is None else f"{format_amount(minor, self.tx.currency)} {self.tx.currency}"

    def _text(self, minor: Optional[int]) -> Optional[str]:
        return format_amount(minor, self.tx.currency)

    def _each(self, line: Line) -> Optional[float]:
        """What one copy cost in EUR, as the collection keeps it: without postage."""
        price = None if line.amount is None else convert(line.amount * 100, self.tx.currency, self.tx.fx_rate)
        return None if not price else price / 10_000 / line.quantity


def _fits(item: ItemRef, stack: Stack) -> bool:
    facets = item.facets
    return (facets.get("condition") in (None, stack[0]) and facets.get("language") in (None, check_language(stack[1]))
            and facets.get("edition") in (None, "1st" if stack[2] else "unlimited"))


def _needs(deck: Deck, catalog: Catalog, card_id: int) -> int:
    return sum(catalog.card_id(card) == catalog.card_id(card_id) for card in [*deck.main, *deck.extra, *deck.side])


def _printing_words(p: Printing) -> str:
    return ", ".join(part for part in (f"{p.name} {p.set_code}".strip(), p.rarity, p.set_name, f"artwork {p.image_id}" if p.image_id else "",
                                       "" if p.in_catalog else "not in the card database") if part)
