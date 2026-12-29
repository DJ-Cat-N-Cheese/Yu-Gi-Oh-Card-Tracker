"""Opening sealed products pack by pack.

An opening is an ``open`` transaction plus one ``pull`` record per card. Counts, packs
left and costs are derived from those records, so every correction (move, release, another
pack, another printing) changes them all together, and an opening survives restarts for
as long as it takes.

Assigning a card never touches a collection, and cards already in a collection are never
claimed: only a card handed in here with its own ``source_ref`` (the scan) can be assigned,
and each ``source_ref`` at most once.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date as date_type
from typing import Any, Callable, Dict, Iterable, List, Literal, Mapping, Optional, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.services.ledger.book import OpeningResult, opening_progress
from src.services.ledger.model import Hold, ItemRef, Line, OpenInfo, Pull, Source, Transaction, UnitInfo, Valuation
from src.services.ledger.money import BASE_CURRENCY, parse_amount, portion
from src.services.ledger.results import PackValue
from src.services.ledger.service import (
    Amount, ConflictError, Draft, LedgerService, NotFoundError, Outcome, fingerprint, ledger_service, new_id,
)
from src.services.sealed import prices
from src.services.sealed.matching import (
    ClosedProduct, OpeningState, OrderedCopy, Suggestion, card_language, language_refusal, ordered_copies, place, suggest, twin,
)
from src.services.sealed.scan_target import ScanTarget
from src.services.sealed.products import SealedProduct
from src.services.sealed.yugioh import CardInput, check_language, corrected_to, same_language, same_printing, set_prefix


class StateChanged(ConflictError):
    """It is no longer as the caller saw it, so the same request can never succeed."""


class MissingValues(ValueError):
    """The product's contents are not known yet; ``fields`` must be entered once."""

    def __init__(self, fields: List[str]) -> None:
        super().__init__("enter once what the product contains: " + ", ".join(fields))
        self.fields = fields


class IncompleteOpening(ValueError):
    """Finishing now would leave cards unrecorded; the owner has to agree to that."""

    def __init__(self, packs: Optional[int], cards: Optional[int], undecided: int = 0) -> None:
        self.packs, self.cards, self.undecided = packs, cards, undecided
        parts = ["an unknown number of packs" if packs is None else _count(packs, "pack") if packs else "",
                 "an unknown number of cards from recorded packs" if cards is None
                 else f"{_count(cards, 'card')} from recorded packs" if cards else ""]
        waiting = f"; {_count(undecided, 'card')} still to be decided in Review" if undecided else ""
        super().__init__("not recorded yet: " + " and ".join(p for p in parts if p) + waiting)


def _count(number: int, one: str) -> str:
    return f"{number} {one}" if number == 1 else f"{number} {one}s"


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartOpening(_Input):
    product_id: str
    lot_id: Optional[str] = Field(None, description="Which purchase the copy comes from; default: the oldest")
    date: Optional[str] = Field(None, description="Opening day (YYYY-MM-DD); default: today")
    language: Optional[str] = Field(None, description="Language of the product, if the purchase does not say")
    packs: Optional[int] = Field(None, ge=0, le=1000, description="Packs in this copy, if the product does not say")
    cards_per_pack: Optional[int] = Field(None, ge=1, le=1000)
    fixed_count: Optional[int] = Field(None, ge=0, le=1000)
    set_codes: Optional[List[str]] = None
    remember: bool = Field(True, description="Keep the values entered here for the product")
    allow_unknown: bool = Field(False, description="Open although the contents are not fully known")
    method: Literal["value", "equal"] = "value"

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        return check_language(value)

    @field_validator("date")
    @classmethod
    def _date(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else date_type.fromisoformat(value).isoformat()


class Assignment(_Input):
    """One card to record. Without ``opening_id`` it is assigned only if there is one clear fit."""

    card: CardInput
    source_ref: Optional[str] = Field(None, min_length=1, max_length=200,
                                      description="Unique id of the scan; needed for automatic assignment")
    opening_id: Optional[str] = Field(None, description="The owner's choice; overrides the suggestion")
    order_lot_id: Optional[str] = Field(None, description="Instead of opening_id: it is the copy that was ordered; "
                                                          "one copy of that purchase counts as received")
    pack: Optional[int] = Field(None, ge=0, le=1000, description="0: fixed contents or promo. Default: the pack in progress")
    value: Optional[Amount] = Field(None, description="Value of the card on opening day in EUR, if you know better")


class OpeningChange(_Input):
    """Correct what is known about an opening; fields left out stay as they are."""

    packs: Optional[int] = Field(None, ge=0, le=1000)
    cards_per_pack: Optional[int] = Field(None, ge=1, le=1000)
    language: Optional[str] = None
    date: Optional[str] = None
    method: Optional[Literal["value", "equal"]] = None
    unrecorded_cards: Optional[int] = Field(None, ge=0, le=100000)
    unrecorded_value: Optional[Amount] = Field(None, description="Value of one card that was not recorded, in EUR")
    contents_from_product: bool = Field(False, description="Use the list of fixed contents the product has now")
    pack_value: Optional[Amount] = Field(None, description="What one loose pack was worth on opening day, in EUR")
    name: Optional[str] = Field(None, min_length=1, max_length=200, description="To tell two boxes of one product apart")

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        return check_language(value)

    @field_validator("date")
    @classmethod
    def _date(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else date_type.fromisoformat(value).isoformat()


class ClosedPacks(_Input):
    """What became of the packs that were not recorded: a number for each answer. Together they are all of them."""

    kept: int = Field(0, ge=0, le=1000, description="Still closed: they become loose packs in stock")
    not_scanned: int = Field(0, ge=0, le=1000, description="Opened, but nobody recorded their cards")
    sold: int = Field(0, ge=0, le=1000)
    given_away: int = Field(0, ge=0, le=1000)
    lost: int = Field(0, ge=0, le=1000)

    @property
    def taken(self) -> int:
        return self.kept + self.sold + self.given_away + self.lost


_ONE_ANSWER = {"keep_sealed": "kept", "not_scanned": "not_scanned", "sold": "sold", "given_away": "given_away"}


class FinishOpening(_Input):
    packs_left: Optional[Literal["keep_sealed", "not_scanned", "sold", "given_away"]] = Field(
        None, description="What became of packs that were not recorded; needed if there are any. One answer for all of them")
    packs: Optional[ClosedPacks] = Field(None, description="Instead of `packs_left`: how many were kept, sold, ...")
    sold_for: Optional[Amount] = Field(None, description="For sold packs: EUR for all of them together, after fees")
    pack_product_id: Optional[str] = Field(None, description="The booster pack they are; default: known or created")
    missing_cards: Optional[int] = Field(None, ge=0, le=100000, description="How many cards of recorded packs were not "
                                         "recorded; asked for when the pack size is not known")
    accept_missing_cards: bool = Field(False, description="Finish although cards of recorded packs are missing")
    cards_per_pack: Optional[int] = Field(None, ge=1, le=1000, description="Asked for when nothing else says how to share "
                                          "the cost between the promos and the packs")
    accept_unknown_split: bool = Field(False, description="Finish without it: only the total stays known, the cost of "
                                       "each card and pack is unknown until `cards_per_pack` is entered")
    date: Optional[str] = None

    @model_validator(mode="after")
    def _one_way(self) -> "FinishOpening":
        if self.packs is not None:
            if self.packs_left is not None:
                raise ValueError("send either packs_left or packs")
            if self.sold_for is not None and not self.packs.sold:
                raise ValueError("sold_for needs the number of packs that were sold")
        return self

    @field_validator("date")
    @classmethod
    def _date(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else date_type.fromisoformat(value).isoformat()


@dataclass
class AssignResult:
    status: Literal["assigned", "already_assigned", "from_order", "needs_choice", "ordinary", "held"]
    source_ref: Optional[str]
    pull_id: Optional[str] = None
    opening_id: Optional[str] = None
    pack: Optional[int] = None
    suggestion: Optional[Suggestion] = None
    warnings: List[str] = field(default_factory=list)
    twin_id: Optional[str] = None  # the same printing was already in this pack: the other card


@dataclass
class OpeningView:
    transaction: Transaction
    result: OpeningResult
    pulls: List[Pull]
    costs: Dict[str, Optional[int]]
    sold: Dict[str, bool]
    estimated: Set[str]
    holds: List[Hold] = field(default_factory=list)  # scanned cards to be decided, by pack
    closed: Optional[PackValue] = None  # what the packs still closed are worth today; None: none are, or nobody knows how many
    picture: Optional[str] = None  # the own picture of the product


def hold_id(source_ref: str) -> str:
    return f"h-{fingerprint(source_ref)}"


class OpeningService:
    def __init__(self, ledger: LedgerService) -> None:
        self.ledger = ledger
        self.target = ScanTarget(ledger.path)
        self._refs: Set[str] = set()  # every scan that was ever assigned, read from the journal up to _refs_op
        self._refs_op: Tuple[int, str] = (0, "")

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _opening(draft: Draft, opening_id: str) -> Transaction:
        tx = draft.transactions().get(opening_id)
        if tx is None or tx.type != "open":
            raise NotFoundError(f"opening {opening_id} not found")
        if tx.open.plan.get("product_type") == "case":
            raise ConflictError("a case is unpacked in one step and holds no cards; it can only be cancelled as a whole")
        return tx.model_copy(deep=True)

    def _released(self, pulls: Dict[str, Pull]) -> Set[str]:
        """Scans that were assigned once and are not now: released, or their assignment undone. Not those whose answer
        was taken back: they are assigned with the next one."""
        operations = self.ledger.journal.operations
        count, last = self._refs_op
        if count > len(operations) or (count and operations[count - 1].id != last):
            count, self._refs = 0, set()  # another journal
        for op in operations[count:]:
            self._refs.update(value["source_ref"] for (kind, _), value in op.changes.items()
                              if kind == "pull" and value and value.get("source_ref"))
            self._refs.difference_update(op.result.get("answer_undone") or ())
        self._refs_op = (len(operations), operations[-1].id if operations else "")
        return self._refs - {p.source_ref for p in pulls.values()}

    @staticmethod
    def _states(transactions: Dict[str, Transaction], pulls: Dict[str, Pull], holds: Dict[str, Hold]) -> Dict[str, OpeningState]:
        """Running openings; cases unpacked in one step are finished and never appear."""
        grouped: Dict[str, List[Pull]] = defaultdict(list)
        for pull in pulls.values():
            grouped[pull.opening_id].append(pull)
        return {tx.id: OpeningState.build(tx, grouped[tx.id], [h for h in holds.values() if h.opening_id == tx.id])
                for tx in transactions.values() if tx.type == "open" and not tx.open.finished}

    @staticmethod
    def _state(draft: Draft, tx: Transaction, without: Iterable[str] = ()) -> OpeningState:
        """One opening as it is in this draft, without some of its cards or kept places."""
        gone = set(without)
        return OpeningState.build(tx, [p for p in draft.pulls().values() if p.opening_id == tx.id and p.id not in gone],
                                  [h for h in draft.holds().values() if h.opening_id == tx.id and h.id not in gone])

    @staticmethod
    def _closed_products(products: Dict[str, SealedProduct], lots: List[Any], card: CardInput) -> List[ClosedProduct]:
        """Products in stock that are still marked as sealed and could contain the card."""
        prefix, language, found = set_prefix(card.set_code), card_language(card), {}
        for lot in lots:
            product = products.get(lot.item.key)
            speaks = same_language(lot.item.facets.get("language"))
            if product is None or product.type == "case" or (speaks and language and speaks != language):
                continue
            if prefix in product.set_codes or any(c.item.key == card.item().key for c in product.fixed_cards):
                known = found.setdefault((product.id, speaks), ClosedProduct(product.id, product.name, speaks, 0, lot.id))
                known.copies += lot.on_hand
        return list(found.values())

    @staticmethod
    def _value(card_item: Any, day: str, given: Optional[Amount]) -> Valuation:
        if given is not None:
            return Valuation(amount=parse_amount(given, BASE_CURRENCY), as_of=day, set_by="owner", confidence="high",
                             rule="owner")
        return prices.price_adapter.quote(card_item, day)

    def _price_pack(self, draft: Draft, tx: Transaction) -> None:
        """What a loose pack was worth on opening day: needed to share the cost between packs and promos."""
        info = tx.open
        promos = info.fixed_total != 0 or any(p.opening_id == tx.id and p.unit == 0 and not p.whole_unit
                                              for p in draft.pulls().values())
        if info.units_total == 0 or not promos or (info.unit_valuation and (
                info.unit_valuation.amount is not None or info.unit_valuation.set_by == "owner")):
            return
        fitting = self.known_packs(draft.all("product", SealedProduct), tx)
        if len(fitting) == 1:
            info.unit_valuation = prices.price_adapter.quote(fitting[0].item(info.plan.get("language")), tx.date)

    def _promo_added(self, draft: Draft, opening_ids: Iterable[str]) -> None:
        """An extra promo in a product without fixed contents: from now on the price of its packs matters."""
        for opening_id in sorted(set(opening_ids)):
            tx = self._opening(draft, opening_id)
            before = tx.open.unit_valuation
            self._price_pack(draft, tx)
            if tx.open.unit_valuation != before:
                draft.put_transaction(tx)

    @staticmethod
    def _size_from_product(draft: Draft, tx: Transaction) -> None:
        """The cards per pack may have been entered at the product after this copy was opened."""
        product = draft.all("product", SealedProduct).get(tx.open.plan.get("product_id") or "")
        if tx.open.unit_size is None and product is not None:
            tx.open.unit_size = product.cards_per_pack

    @staticmethod
    def _add(state: OpeningState, pull: Pull) -> None:
        """Count a pull in the working state, so the next card of the same batch sees it."""
        state.pulls.append(pull)
        state.progress = opening_progress(state.info, state.pulls, state.held)
        state.last_used = max(state.last_used + 1, pull.seq)
        if pull.slot is not None:
            state.slot_counts[pull.slot] += 1
        if pull.item.facets.get("language"):
            state.languages[pull.item.facets["language"]] += 1

    # ------------------------------------------------------------------ opening a product
    def start(self, data: StartOpening, *, request_id: Optional[str] = None) -> Outcome:
        """Take one sealed copy out of stock and start recording its cards."""
        day = data.date or date_type.today().isoformat()

        def change(draft: Draft) -> Dict[str, Any]:
            product = draft.get("product", data.product_id, SealedProduct)
            if product.type == "case":
                raise ConflictError("a case is unpacked into its boxes, not opened pack by pack")
            entered = {"packs_per_box": data.packs, "cards_per_pack": data.cards_per_pack,
                       "fixed_count": None if product.fixed_cards else data.fixed_count, "set_codes": data.set_codes}
            entered = {k: v for k, v in entered.items() if v not in (None, [])}
            if entered:
                details = {**product.model_dump(), **entered}
                filled = SealedProduct(**{**details, "origin": {**product.origin, **{k: "owner" for k in entered}}})
                if data.remember and any(getattr(product, k) in (None, []) for k in entered):
                    kept = {k: v for k, v in entered.items() if getattr(product, k) in (None, [])}
                    draft.put("product", product.id, SealedProduct(**{
                        **product.model_dump(), **kept, "origin": {**product.origin, **{k: "owner" for k in kept}}}))
                product = filled
            missing = product.missing_values()
            if missing and not data.allow_unknown:
                raise MissingValues(missing)
            if product.packs_per_box == 0 and product.fixed_total == 0:
                raise ValueError("there must be at least one pack, or cards that lie in every copy")
            lot = self._sealed_lot(draft, product, data.lot_id, data.language, day)
            language = lot.item.facets.get("language") or data.language
            plan = {"product_id": product.id, "product_name": product.name, "product_type": product.type,
                    "set_codes": product.set_codes, "language": language,
                    "fixed_cards": _contents(product)}
            tx = Transaction(
                id=new_id("open-"), type="open", date=day,
                lines=[Line(id="1", item=product.item(language), quantity=1, sources=[Source(lot=lot.id, quantity=1)])],
                open=OpenInfo(units_total=product.packs_per_box, unit_size=product.cards_per_pack,
                              fixed_total=product.fixed_total, fixed_slots=bool(product.fixed_cards),
                              method=data.method, plan=plan))
            self._price_pack(draft, tx)
            draft.put_transaction(tx)
            return {"id": tx.id, "missing": missing}

        return self.ledger.run("start opening", change, summary="Opened a sealed product", request_id=request_id,
                               payload=data, entity="opening", action="create")

    @staticmethod
    def _sealed_lot(draft: Draft, product: SealedProduct, lot_id: Optional[str], language: Optional[str],
                    day: str) -> Any:
        lots = [lot for lot in draft.book().lots.values()
                if lot.item.kind == "sealed" and lot.item.key == product.id and lot.remaining > 0]
        if lot_id is not None:
            lots = [lot for lot in lots if lot.id == lot_id]
        if language is not None:
            lots = [lot for lot in lots if same_language(lot.item.facets.get("language")) in (None, language)]
        if not lots:
            raise StateChanged(f"no sealed copy of {product.name} is in stock"
                               + (f" in {language}" if language else "") + "; add it first")
        lots, ordered = [lot for lot in lots if lot.on_hand > 0], lots
        if not lots:
            raise ConflictError(f"{product.name} is still on its way; confirm first that it arrived", ordered[0].transaction_id)
        in_time = [lot for lot in lots if lot.date <= day]
        if not in_time:
            raise ConflictError(f"{product.name} was bought on {min(l.date for l in lots)}, after the opening day {day}")
        return min(in_time, key=lambda l: (l.date, l.seq, l.order))

    def unpack_case(self, product_id: str, *, lot_id: Optional[str] = None, language: Optional[str] = None,
                    date: Optional[str] = None, request_id: Optional[str] = None) -> Outcome:
        """Turn one case into its sealed boxes; each box takes an equal share of the cost."""
        day = date or date_type.today().isoformat()

        def change(draft: Draft) -> Dict[str, Any]:
            product = draft.get("product", product_id, SealedProduct)
            if product.type != "case":
                raise ConflictError(f"{product.name} is not a case")
            if product.missing_values():
                raise MissingValues(product.missing_values())
            inner = draft.get("product", product.contains_product_id, SealedProduct)
            lot = self._sealed_lot(draft, product, lot_id, language, day)
            speaks = lot.item.facets.get("language") or language
            tx = draft.put_transaction(Transaction(
                id=new_id("open-"), type="open", date=day,
                lines=[Line(id="1", item=product.item(speaks), quantity=1, sources=[Source(lot=lot.id, quantity=1)])],
                open=OpenInfo(units_total=0, fixed_total=product.boxes_per_case, finished=True, finished_on=day,
                              method="equal", plan={"product_id": product.id, "product_name": product.name,
                                                    "product_type": product.type, "language": speaks})))
            for order in range(product.boxes_per_case):
                pull = Pull(id=new_id("p-"), seq=draft.seq, order=order, opening_id=tx.id, item=inner.item(speaks), unit=0,
                            assigned_by="checklist", created_at=draft.now)
                draft.put("pull", pull.id, pull)
            return {"id": tx.id, "boxes": product.boxes_per_case, "product_id": inner.id}

        return self.ledger.run("unpack case", change, summary=lambda r: f"Unpacked a case into {r['boxes']} boxes",
                               request_id=request_id, payload=[product_id, lot_id, language, date],
                               entity="opening", action="create")

    # ------------------------------------------------------------------ matching
    def suggest(self, cards: List[Tuple[CardInput, Optional[str]]], *,
                preferred_id: Optional[str] = None) -> List[Suggestion]:
        """Where cards in the scan preview would go. Cards earlier in the list count as placed.

        ``preferred_id``: the product the owner is scanning into; default: the one remembered
        by :meth:`scan_into`.
        """
        with self.ledger.journal.lock:
            transactions = self.ledger.records("tx", Transaction)
            pulls = self.ledger.records("pull", Pull)
            products = self.ledger.records("product", SealedProduct)
            lots = list(self.ledger.book().lots.values())
            released = self._released(pulls)
        states = self._states(transactions, pulls, self.ledger.records("hold", Hold))
        preferred_id = preferred_id or self.scanning_into()
        known = {p.source_ref: p for p in pulls.values() if p.source_ref}
        arrived = _arrived(transactions)
        waiting = [lot for lot in lots if lot.expected]
        sealed = [lot for lot in sorted(lots, key=lambda l: (l.date, l.seq)) if lot.item.kind == "sealed" and lot.on_hand]
        names = _order_names(transactions)
        placed: Dict[str, int] = defaultdict(int)  # ordered copies used up by earlier cards of this list
        out = []
        for card, ref in cards:
            pull = known.get(ref) if ref else None
            if pull is not None:
                out.append(Suggestion("assigned", pull.opening_id, pull.unit, pull.slot, reasons=pull.reasons,
                                      pull_id=pull.id))
                continue
            if ref in arrived:
                out.append(Suggestion("from_order", reasons=["Counted as the copy you ordered."]))
                continue
            orders = _left(ordered_copies(card, waiting, names), placed)
            found = suggest(card, states.values(), orders, preferred_id, self._closed_products(products, sealed, card),
                            ref in released)
            if found.preselected == "order":
                placed[found.orders[0].lot_id] += 1
            elif found.opening_id is not None:
                self._add(states[found.opening_id], Pull(id="preview", opening_id=found.opening_id, item=card.item(),
                                                         unit=found.unit, slot=found.slot))
            out.append(found)
        return out

    def recording(self, assignments: List[Assignment], preferred_id: Optional[str] = None,
                  by: Literal["owner", "agent"] = "owner") -> Callable[[Draft], Dict[str, Any]]:
        """The change :meth:`assign` makes; also used as a part of a combined operation."""
        def change(draft: Draft) -> Dict[str, Any]:
            transactions, pulls = draft.transactions(), draft.pulls()
            holds = {h.source_ref: h for h in draft.holds().values()}
            states = self._states(transactions, pulls, draft.holds())
            waiting = [lot for lot in self.ledger.book().lots.values() if lot.expected]
            names, arrived = _order_names(transactions), _arrived(transactions)
            placed: Dict[str, int] = defaultdict(int)
            into = preferred_id or self.scanning_into()
            known = {p.source_ref: p for p in pulls.values() if p.source_ref}
            released = self._released(pulls)
            rows: List[Dict[str, Any]] = []
            with_promo: Set[str] = set()
            for given in assignments:
                row: Dict[str, Any] = {"source_ref": given.source_ref, "warnings": []}
                rows.append(row)
                earlier = known.get(given.source_ref) if given.source_ref else None
                if earlier is not None:
                    row.update(status="already_assigned", pull_id=earlier.id)
                    if given.order_lot_id or given.opening_id not in (None, earlier.opening_id):
                        row["warnings"].append("This scan already belongs to another opened product; move it instead.")
                    continue
                if given.order_lot_id is not None:
                    if given.opening_id is not None:
                        raise ValueError("give either opening_id or order_lot_id, not both")
                    if arrived.get(given.source_ref) != given.order_lot_id:
                        self._arrive(draft, given.order_lot_id, given.card, given.source_ref)
                        placed[given.order_lot_id] += 1
                        if given.source_ref:
                            arrived[given.source_ref] = given.order_lot_id
                    self._drop_hold(draft, states, holds.pop(given.source_ref, None))
                    row.update(status="from_order")
                    continue
                if given.source_ref in arrived:
                    if given.opening_id is None:
                        row.update(status="from_order")
                        continue
                    self._expect_again(draft, arrived.pop(given.source_ref), given.source_ref)
                hold = holds.get(given.source_ref) if given.source_ref else None
                if hold is not None and given.opening_id is None:  # decided now: it goes to the place it kept
                    self._drop_hold(draft, states, hold)
                    tx = self._opening(draft, hold.opening_id)
                    state = states.get(tx.id) or states.setdefault(tx.id, self._state(draft, tx))
                    unit, slot, reason = place(state, given.card)
                    refusal = language_refusal(state, given.card)
                    if unit is None and set_prefix(given.card.set_code) in (state.info.plan.get("set_codes") or []):
                        unit = hold.unit  # its pack was closed or finished meanwhile, but the place is its own
                    if (unit is None or refusal) and given.pack is None:
                        draft.put("hold", hold.id, hold)
                        state.held[hold.unit] += 1
                        state.progress = opening_progress(state.info, state.pulls, state.held)
                        row.update(status="needs_choice", opening_id=tx.id)
                        row["warnings"].append(refusal or reason)
                        continue
                    if given.pack is not None:
                        unit, slot, reason = self._place_by_owner(state, given.card, given.pack, row["warnings"])
                    elif unit:
                        unit, reason = hold.unit or unit, f"It kept its place in pack {hold.unit or unit}."
                    assigned_by, reasons = "auto", [reason]
                elif given.opening_id is None:
                    if given.source_ref is None:
                        raise ValueError("automatic assignment needs source_ref, so that no scan is counted twice")
                    found = suggest(given.card, states.values(), _left(ordered_copies(given.card, waiting, names), placed),
                                    into, released=given.source_ref in released)
                    if found.decision != "auto":
                        row.update(status="needs_choice" if found.decision == "choose" else "ordinary",
                                   opening_id=found.opening_id)
                        continue
                    state, unit, slot = states[found.opening_id], found.unit, found.slot
                    assigned_by, reasons = "auto", found.reasons
                else:
                    self._drop_hold(draft, states, hold)
                    tx = self._opening(draft, given.opening_id)
                    state = states.get(tx.id) or states.setdefault(tx.id, self._state(draft, tx))
                    stays = hold is not None and hold.opening_id == tx.id and given.pack is None and place(state, given.card)[0]
                    unit, slot, reason = self._place_by_owner(state, given.card, hold.unit if stays else given.pack, row["warnings"])
                    assigned_by, reasons = by, ["Chosen by you." if by == "owner" else "Chosen by an assistant.", reason]
                item = given.card.item()
                double = twin(state, given.card, unit)
                if double is not None:
                    row["twin_id"] = double.id
                    row["warnings"].append(f"{item.label} is already in pack {unit}. If the card was scanned twice, remove this one.")
                pull = Pull(id=new_id("p-"), seq=draft.seq, order=len(rows), opening_id=state.id, item=item, unit=unit, slot=slot,
                            valuation=self._value(item, transactions[state.id].date, given.value),
                            source_ref=given.source_ref, assigned_by=assigned_by, reasons=[r for r in reasons if r],
                            created_at=draft.now)
                draft.put("pull", pull.id, pull)
                self._add(state, pull)
                if pull.source_ref:
                    known[pull.source_ref] = pull
                    holds.pop(pull.source_ref, None)
                row.update(status="assigned", pull_id=pull.id)
                if unit == 0:
                    with_promo.add(state.id)
            self._promo_added(draft, with_promo)
            return {"rows": rows}

        return change

    def assign(self, assignments: List[Assignment], *, preferred_id: Optional[str] = None,
               request_id: Optional[str] = None, by: Literal["owner", "agent"] = "owner") -> Tuple[Outcome, List[AssignResult]]:
        """Record cards. Those without a clear fit are reported back, never forced."""
        def summary(result: Dict[str, Any]) -> str:
            count = sum(1 for r in result["rows"] if r["status"] == "assigned")
            return f"Recorded {_count(count, 'card')} from opened products"

        outcome = self.ledger.run("assign cards", self.recording(assignments, preferred_id, by), summary=summary, request_id=request_id,
                                  payload=[assignments, preferred_id], entity="opening", action="create")
        self.target.used()
        return outcome, self._assign_results(outcome, assignments, preferred_id)

    # ------------------------------------------------------------------ cards to be decided
    @staticmethod
    def _drop_hold(draft: Draft, states: Dict[str, OpeningState], hold: Optional[Hold]) -> None:
        if hold is None:
            return
        draft.remove("hold", hold.id)
        state = states.get(hold.opening_id)
        if state is not None:
            state.held[hold.unit] -= 1
            state.held += Counter()  # without the zeros
            state.progress = opening_progress(state.info, state.pulls, state.held)

    def hold(self, source_ref: str, *, opening_id: Optional[str] = None, reason: str = "",
             request_id: Optional[str] = None) -> Tuple[Outcome, AssignResult]:
        """A card was scanned but nobody knows yet which one it is. It keeps its place in the pack of the product
        being scanned into, so that the next cards go to the right pack. If no product is chosen and not exactly
        one has a pack in progress, no place is kept (``needs_choice``): the card only waits in Review."""
        if not source_ref:
            raise ValueError("source_ref is needed, so that no scan is counted twice")

        def change(draft: Draft) -> Dict[str, Any]:
            row: Dict[str, Any] = {"status": "held", "source_ref": source_ref, "warnings": []}
            earlier = next((p for p in draft.pulls().values() if p.source_ref == source_ref), None)
            if earlier is not None:
                return {**row, "status": "already_assigned", "pull_id": earlier.id, "opening_id": earlier.opening_id, "pack": earlier.unit}
            if source_ref in _arrived(draft.transactions()):
                return {**row, "status": "from_order"}
            kept = next((h for h in draft.holds().values() if h.source_ref == source_ref), None)
            if kept is not None and opening_id in (None, kept.opening_id):
                return {**row, "opening_id": kept.opening_id, "pack": kept.unit}
            states = self._states(draft.transactions(), draft.pulls(), draft.holds())
            self._drop_hold(draft, states, kept)
            into = opening_id or self.scanning_into()
            if into is None:
                busy = [s for s in states.values() if any(not u.full and (u.count or u.held) for u in s.progress.units)]
                into = busy[0].id if len(busy) == 1 else None
            state = states.get(into or "")
            if state is None or state.progress.current_unit is None:
                if opening_id is not None:
                    raise ConflictError("this product is not open (any more)" if state is None else f"every pack of {state.name} is full")
                return {**row, "status": "needs_choice"}
            mine = Hold(id=hold_id(source_ref), seq=draft.seq, opening_id=state.id, unit=state.progress.current_unit,
                        source_ref=source_ref, reason=reason[:300], created_at=draft.now)
            draft.put("hold", mine.id, mine)
            return {**row, "opening_id": state.id, "pack": mine.unit}

        outcome = self.ledger.run("keep a place", change, summary="Kept a place for a card to be decided", request_id=request_id,
                                  payload=[source_ref, opening_id], entity="opening", action="create")
        self.target.used()
        row = outcome.result
        return outcome, AssignResult(row["status"], source_ref, row.get("pull_id"), row.get("opening_id"), row.get("pack"))

    def drop_holds(self, source_refs: List[str], *, request_id: Optional[str] = None) -> Outcome:
        """These scans were no cards of a pack after all. Refs without a kept place are fine."""
        def change(draft: Draft) -> Dict[str, Any]:
            return self._drop(draft, set(source_refs))

        return self.ledger.run("free a place", change, summary=lambda r: f"{_count(r['dropped'], 'card')} to be decided removed from a pack",
                               request_id=request_id, payload=source_refs, entity="opening", action="delete")

    @staticmethod
    def _drop(draft: Draft, refs: Set[str]) -> Dict[str, Any]:
        gone = [h for h in draft.holds().values() if h.source_ref in refs]
        for one in gone:
            draft.remove("hold", one.id)
        return {"id": gone[0].opening_id if gone else None, "dropped": len(gone)}

    @staticmethod
    def _arrive(draft: Draft, lot_id: str, card: CardInput, source_ref: Optional[str]) -> None:
        """One ordered copy was scanned: it is received now."""
        tx_id, _, line_id = lot_id.partition(":")
        tx = draft.get("tx", tx_id, Transaction)
        line = next((l for l in tx.lines if l.id == line_id), None)
        lot = draft.book().lots.get(lot_id)
        if line is None or lot is None or not lot.expected:
            raise ConflictError(f"no copy of {card.name or card.set_code} is expected from this purchase any more", tx_id)
        if not (line.item.key == card.item().key or same_printing(line.item.info, card.item().info)):
            raise ConflictError(f"this purchase is about {line.item.label}, not {card.name or card.set_code}", tx_id)
        line.expected -= 1
        if source_ref:
            line.arrived.append(source_ref)
        draft.put_transaction(tx)

    @staticmethod
    def _expect_again(draft: Draft, lot_id: str, source_ref: str) -> None:
        tx_id, _, line_id = lot_id.partition(":")
        tx = draft.get("tx", tx_id, Transaction)
        for line in tx.lines:
            if line.id == line_id:
                line.arrived.remove(source_ref)
                line.expected += 1
        draft.put_transaction(tx)

    # ------------------------------------------------------------------ "I am scanning into this box"
    def scan_into(self, opening_id: Optional[str]) -> Optional[str]:
        """Remember the owner's choice for every device; ``None`` forgets it."""
        if opening_id is not None:
            tx = self.ledger.records("tx", Transaction).get(opening_id)
            if tx is None or tx.type != "open":
                raise NotFoundError(f"opening {opening_id} not found")
            if tx.open.finished:
                raise StateChanged("this opening is already finished")
        self.target.set(opening_id)
        return opening_id

    def scanning_into(self) -> Optional[str]:
        opening_id = self.target.get()
        tx = self.ledger.records("tx", Transaction).get(opening_id) if opening_id else None
        return opening_id if tx is not None and tx.type == "open" and not tx.open.finished else None

    def _assign_results(self, outcome: Outcome, assignments: List[Assignment],
                        preferred_id: Optional[str]) -> List[AssignResult]:
        source = self.ledger.at(outcome.operation_id) if outcome.replayed else self.ledger  # the first answer again
        pulls = source.records("pull", Pull)
        out = []
        for given, row in zip(assignments, outcome.result["rows"]):
            pull = pulls.get(row.get("pull_id") or "")
            result = AssignResult(row["status"], row["source_ref"], row.get("pull_id"),
                                  pull.opening_id if pull else row.get("opening_id"), pull.unit if pull else None,
                                  warnings=row["warnings"], twin_id=row.get("twin_id"))
            if row["status"] in ("needs_choice", "ordinary"):
                [result.suggestion] = self.suggest([(given.card, given.source_ref)], preferred_id=preferred_id)
            out.append(result)
        return out

    @staticmethod
    def _place_by_owner(state: OpeningState, card: CardInput, pack: Optional[int],
                        warnings: List[str]) -> Tuple[int, Optional[str], str]:
        """The owner may put any card anywhere; what looks odd is said, not refused."""
        total = state.progress.units_total
        if pack is not None and total is not None and pack > total:
            raise ConflictError(f"{state.name} has only {total} packs; correct the number of packs first")
        unit, slot, reason = place(state, card)
        if unit is None:
            warnings.append(reason)
            if pack is None:
                pack = state.progress.current_unit if state.progress.current_unit is not None else 0
                if pack == 0 and total:
                    raise ConflictError(f"every pack of {state.name} is full; say which pack the card came from")
        if pack is None:
            return unit, slot, reason
        if pack:
            unit_now = next((u for u in state.progress.units if u.unit == pack), None)
            if unit_now is not None and unit_now.size is not None and unit_now.count >= unit_now.size:
                warnings.append(f"Pack {pack} now has {unit_now.count + 1} cards instead of {unit_now.size}.")
            return pack, None, f"Pack {pack}."
        slot = state.free_slot(card)[1]
        if slot is None and state.info.fixed_slots:
            warnings.append("The card is not on the list of contents; it is counted as an extra card.")
        return 0, slot, "Fixed contents or promo."

    # ------------------------------------------------------------------ corrections
    def _selected(self, draft: Draft, ids: List[str]) -> List[Pull]:
        """Pulls named by their own id or by the scan they came from."""
        pulls = draft.pulls()
        by_ref = {p.source_ref: p for p in pulls.values() if p.source_ref}
        chosen: Dict[str, Pull] = {}
        for name in ids:
            pull = pulls.get(name) or by_ref.get(name)
            if pull is None:
                raise NotFoundError(f"card {name} is not recorded in any opened product")
            if pull.item.kind != "card":
                raise ConflictError("this is a sealed product, not a card; put the pack back, or cancel unpacking the case")
            chosen[pull.id] = pull.model_copy(deep=True)
        return list(chosen.values())

    def move(self, ids: List[str], opening_id: str, *, pack: Optional[int] = None,
             request_id: Optional[str] = None) -> Outcome:
        """Move cards to another opened product or pack; their cost follows."""
        def change(draft: Draft) -> Dict[str, Any]:
            chosen = self._selected(draft, ids)
            tx = self._opening(draft, opening_id)
            moving = {p.id for p in chosen}
            state = self._state(draft, tx, moving)
            for order, pull in enumerate(sorted(chosen, key=lambda p: (p.seq, p.order))):
                warnings: List[str] = []
                unit, slot, reason = self._place_by_owner(state, _card_of(pull), pack, warnings)
                draft.warnings.extend(f"{pull.item.label}: {w}" for w in warnings)
                if pull.opening_id != tx.id and (pull.valuation is None or pull.valuation.set_by == "market"):
                    pull.valuation = self._value(pull.item, tx.date, None)
                pull.opening_id, pull.unit, pull.slot, pull.seq, pull.order = tx.id, unit, slot, draft.seq, order
                pull.assigned_by, pull.reasons = "owner", ["Moved here by you.", reason]
                draft.put("pull", pull.id, pull)
                self._add(state, pull)
            self._promo_added(draft, [tx.id])
            return {"id": tx.id, "pull_ids": sorted(moving)}

        return self.ledger.run("move cards", change, summary=lambda r: f"Moved {_count(len(r['pull_ids']), 'card')} to another opened product or pack",
                               request_id=request_id, payload=[ids, opening_id, pack], entity="opening", action="move")

    def release(self, ids: List[str], *, order_lot_id: Optional[str] = None,
                request_id: Optional[str] = None) -> Outcome:
        """Turn recorded cards back into ordinary cards (not from any opened product), or with
        ``order_lot_id`` into the copies that were ordered."""
        return self.ledger.run("release cards", self.releasing(ids, order_lot_id), summary=lambda r: f"Released {_count(len(r['pull_ids']), 'card')} from an opened product",
                               request_id=request_id, payload=[ids, order_lot_id] if order_lot_id else ids,
                               entity="opening", action="delete")

    def releasing(self, ids: List[str], order_lot_id: Optional[str] = None, *, undone: bool = False) -> Callable[[Draft], Dict[str, Any]]:
        """The change :meth:`release` makes; also a part of a combined operation. ``undone``: nobody said that the cards are
        not from there, only the answer that put them there is taken back. They keep their places until the next one."""
        def change(draft: Draft) -> Dict[str, Any]:
            chosen = self._selected(draft, ids)
            self._release(draft, {p.id: p for p in chosen})
            for pull in chosen if order_lot_id else ():
                self._arrive(draft, order_lot_id, _card_of(pull), pull.source_ref)
            back = [p for p in chosen if undone and p.source_ref]
            for pull in back:
                draft.put("hold", hold_id(pull.source_ref), Hold(id=hold_id(pull.source_ref), seq=draft.seq, opening_id=pull.opening_id, unit=pull.unit,
                                                                 source_ref=pull.source_ref, created_at=draft.now))
            return {"id": chosen[0].opening_id if chosen else None, "pull_ids": sorted(p.id for p in chosen),
                    **({"answer_undone": [p.source_ref for p in back]} if back else {})}

        return change

    @staticmethod
    def _release(draft: Draft, pulls: Dict[str, Pull]) -> None:
        """Remove pulls. Copies already sold stay sold, but their cost becomes unknown."""
        for tx in list(draft.transactions().values()):
            if not any(source.lot in pulls for line in tx.lines for source in line.sources):
                continue
            tx = tx.model_copy(deep=True)
            for line in tx.lines:
                gone = [s for s in line.sources if s.lot in pulls]
                if not gone:
                    continue
                name = pulls[gone[0].lot].item.label
                if tx.type != "sell" or pulls[gone[0].lot].whole_unit:
                    raise ConflictError(f"{name} is used by another entry ({line.reason or tx.type}, {tx.date}); "
                                        "remove that first", tx.id)
                line.sources = [s for s in line.sources if s.lot not in pulls]
                line.unknown_quantity += sum(s.quantity for s in gone)
                draft.warnings.append(f"{name} was sold on {tx.date}; the cost of that sale is now unknown")
            draft.put_transaction(tx)
        for pull_id in pulls:
            draft.remove("pull", pull_id)

    def correct_card(self, pull_id: str, *, card: Optional[CardInput] = None, value: Optional[Amount] = None,
                     market_value: bool = False, request_id: Optional[str] = None) -> Outcome:
        """The scanner read the printing wrong, or the owner knows the opening-day value better."""
        return self.ledger.run("correct card", self.correcting(pull_id, card, value, market_value),
                               summary="Corrected a card from an opened product", request_id=request_id,
                               payload=[pull_id, card, value, market_value], entity="opening")

    def correcting(self, pull_id: str, card: Optional[CardInput], value: Optional[Amount],
                   market_value: bool) -> Callable[[Draft], Dict[str, Any]]:
        """The change :meth:`correct_card` makes; also a part of a combined operation."""
        def change(draft: Draft) -> Dict[str, Any]:
            [pull] = self._selected(draft, [pull_id])
            tx = self._opening(draft, pull.opening_id)
            if card is not None:
                was = pull.item.facets  # what is not said stays as it is
                right = corrected_to(card, was.get("language"), pull.item.info.get("set_code"))
                pull.item = right.item()
                pull.item.facets = {**{name: value for name, value in was.items() if name in ("condition", "edition", "language")}, **pull.item.facets}
                self._correct_uses(draft, pull)
                state = self._state(draft, tx, [pull.id])
                if state.info.fixed_slots and pull.unit == 0:
                    pull.slot = state.free_slot(right)[1]
                if place(state, right)[0] is None:
                    draft.warnings.append(f"{pull.item.label} does not look like a card of {state.name}")
            if value is not None or market_value or (
                    card is not None and (pull.valuation is None or pull.valuation.set_by == "market")):
                pull.valuation = self._value(pull.item, tx.date, value)
            draft.put("pull", pull.id, pull)
            return {"id": pull.opening_id, "pull_ids": [pull.id]}

        return change

    @staticmethod
    def _correct_uses(draft: Draft, pull: Pull) -> None:
        """The copy may be sold or lost already: that entry was about the same misread card."""
        for tx in list(draft.transactions().values()):
            if not any(source.lot == pull.id for line in tx.lines for source in line.sources):
                continue
            tx = tx.model_copy(deep=True)
            for line in list(tx.lines):
                position = 0
                for source in line.sources:
                    if source.lot == pull.id:
                        break
                    position += source.quantity
                else:
                    continue
                if line.item.same_item(pull.item):
                    continue
                if line.quantity > 1:  # sold together with others: this copy gets a line and its part of the money
                    part = None if line.amount is None else portion(line.amount, line.quantity, position, position + 1)
                    line.sources = [s for s in line.sources if s.lot != pull.id]
                    line.quantity -= 1
                    line.amount = None if part is None else line.amount - part
                    line = line.model_copy(deep=True, update={
                        "id": str(tx.next_line), "quantity": 1, "amount": part, "unknown_quantity": 0,
                        "sources": [Source(lot=pull.id, quantity=1)]})
                    tx.next_line += 1
                    tx.lines.append(line)
                draft.warnings.append(f"The {'sale' if tx.type == 'sell' else 'entry'} of {tx.date} was corrected from "
                                      f"{line.item.label} to {pull.item.label}.")
                line.item = pull.item
            draft.put_transaction(tx)

    def set_pack(self, opening_id: str, pack: int, *, closed: bool = True, actual_cards: Optional[int] = None,
                 request_id: Optional[str] = None) -> Outcome:
        """Close a pack early. ``actual_cards``: the pack really held that many. Otherwise the
        missing cards count as not recorded. ``closed=False`` opens it again."""
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            progress = self._state(draft, tx).progress
            now = progress.fixed if pack == 0 else next((u for u in progress.units if u.unit == pack), None)
            count, total = (now.count + now.held if now else 0) + (progress.fixed_extra if pack == 0 else 0), progress.units_total
            if pack < 0 or (total is not None and pack > total):
                raise ConflictError(f"there is no pack {pack}")
            if closed and pack and not count:
                raise ConflictError("no card of this pack is recorded; leave it unopened, or finish the opening early")
            if actual_cards is not None and actual_cards < count:
                raise ConflictError(f"{_count(count, 'card')} {'is' if count == 1 else 'are'} already recorded in this pack"
                                    + (f", {now.held} of them to be decided" if now and now.held else ""))
            if closed:
                tx.open.units[str(pack)] = UnitInfo(size=actual_cards, closed=True)
            else:
                tx.open.units.pop(str(pack), None)
            draft.put_transaction(tx)
            return {"id": tx.id}

        return self.ledger.run("close pack" if closed else "reopen pack", change,
                               summary=f"{'Closed' if closed else 'Opened again'} pack {pack}", request_id=request_id,
                               payload=[opening_id, pack, closed, actual_cards], entity="opening")

    def change(self, opening_id: str, data: OpeningChange, *, request_id: Optional[str] = None) -> Outcome:
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            info, given = tx.open, data.model_fields_set
            pulls = [p for p in draft.pulls().values() if p.opening_id == tx.id]
            if "packs" in given:
                used = max([*(p.unit for p in pulls), *(h.unit for h in draft.holds().values() if h.opening_id == tx.id)], default=0)
                taken = sum(1 for p in pulls if p.whole_unit)
                if data.packs is not None and data.packs < used + taken:
                    raise ConflictError(f"cards are already recorded in pack {used}"
                                        + (f" and {_count(taken, 'pack')} taken out unopened" if taken else ""))
                info.units_total = data.packs
            if "cards_per_pack" in given:
                info.unit_size = data.cards_per_pack
            if "language" in given:
                info.plan["language"] = data.language
            if data.contents_from_product and not self._list_from_product(draft, tx):
                raise ConflictError("the product has no list of contents yet; enter it there first")
            if data.name is not None:
                info.plan["product_name"] = data.name.strip() or info.plan.get("product_name")
            if data.method is not None:
                info.method = data.method
            if "unrecorded_cards" in given:
                info.unrecorded_cards = data.unrecorded_cards
            if "pack_value" in given:
                info.unit_valuation = None if data.pack_value is None else self._value(None, tx.date, data.pack_value)
                self._price_pack(draft, tx)
            if "unrecorded_value" in given:
                info.unrecorded_value = None if data.unrecorded_value is None else parse_amount(data.unrecorded_value)
            if data.date is not None and data.date != tx.date:
                lot = draft.book().lots[tx.lines[0].sources[0].lot]
                if data.date < lot.date:
                    raise ConflictError(f"the product was bought on {lot.date}, after {data.date}")
                if info.finished_on and data.date > info.finished_on:
                    raise ConflictError(f"the opening was finished on {info.finished_on}, before {data.date}")
                tx.date = data.date
                if info.unit_valuation and info.unit_valuation.set_by == "market":
                    info.unit_valuation = None
                self._price_pack(draft, tx)
                for pull in pulls:  # another opening day means other opening-day values
                    if pull.item.kind == "card" and (pull.valuation is None or pull.valuation.set_by == "market"):
                        pull = pull.model_copy(deep=True)
                        pull.valuation = self._value(pull.item, tx.date, None)
                        draft.put("pull", pull.id, pull)
            draft.put_transaction(tx)
            return {"id": tx.id}

        return self.ledger.run("change opening", change, summary="Corrected an opening", request_id=request_id,
                               payload=[opening_id, data, sorted(data.model_fields_set)], entity="opening")

    def tick_fixed(self, opening_id: str, slots: Optional[Dict[str, int]] = None, *,
                   request_id: Optional[str] = None) -> Outcome:
        """Record cards from the list of fixed contents without scanning them (default: all that are left). Only in the
        ledger; ``OpeningScanner.tick`` also puts the copies into a collection."""
        return self.ledger.run("tick contents", self.ticking(opening_id, slots), summary=lambda r: f"Ticked off {_count(len(r['pull_ids']), 'card')}",
                               request_id=request_id, payload=[opening_id, slots], entity="opening", action="create")

    def ticking(self, opening_id: str, slots: Optional[Dict[str, int]] = None,
                copy_of: Optional[Callable[[ItemRef, int, Optional[str]], Tuple[ItemRef, str]]] = None) -> Callable[[Draft], Dict[str, Any]]:
        """The change :meth:`tick_fixed` makes; also a part of a combined operation. ``copy_of(item, number, language of the
        opened product)`` names the copy that goes into a collection, and its ``source_ref``."""
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            state = self._state(draft, tx)
            if not tx.open.plan.get("fixed_cards") and self._list_from_product(draft, tx):
                draft.put_transaction(tx)
                state = self._state(draft, tx)
            entries = {e["slot"]: e for e in tx.open.plan.get("fixed_cards") or []}
            if not entries:
                raise ConflictError("no list of contents is known for this product")
            added = []
            for slot, wanted in (slots if slots is not None else {s: e["quantity"] for s, e in entries.items()}).items():
                if slot not in entries:
                    raise NotFoundError(f"no entry {slot} on the list of contents")
                left = entries[slot]["quantity"] - state.slot_counts[slot]
                if slots is not None and wanted > left:
                    raise StateChanged(f"only {left} left of {entries[slot]['item']['label']}")
                for _ in range(min(wanted, left)):
                    pull = Pull(id=new_id("p-"), seq=draft.seq, order=len(added), opening_id=tx.id, item=entries[slot]["item"], unit=0,
                                slot=slot, assigned_by="checklist", reasons=["Ticked off the list of contents."],
                                created_at=draft.now)
                    language = tx.open.plan.get("language")
                    if copy_of is not None:
                        pull.item, pull.source_ref = copy_of(pull.item, len(added), same_language(language))
                    elif language:
                        pull.item.facets.setdefault("language", language)
                    pull.valuation = self._value(pull.item, tx.date, None)
                    draft.put("pull", pull.id, pull)
                    added.append(pull.id)
            return {"id": tx.id, "pull_ids": added}

        return change

    @staticmethod
    def _list_from_product(draft: Draft, tx: Transaction) -> bool:
        """Use the product's list of contents, entered after this copy was opened. Cards already recorded
        as fixed contents take their places on it."""
        product = draft.all("product", SealedProduct).get(tx.open.plan.get("product_id") or "")
        if product is None or not product.fixed_cards:
            return False
        tx.open.plan["fixed_cards"] = _contents(product)
        tx.open.fixed_total, tx.open.fixed_slots = product.fixed_total, True
        mine = sorted((p for p in draft.pulls().values() if p.opening_id == tx.id), key=lambda p: (p.seq, p.order))
        state = OpeningState.build(tx, [p for p in mine if p.unit != 0])
        for pull in mine:
            if pull.unit == 0 and not pull.whole_unit:
                pull = pull.model_copy(deep=True, update={"slot": state.free_slot(_card_of(pull))[1]})
                draft.put("pull", pull.id, pull)
                state.pulls.append(pull)
                state.slot_counts[pull.slot] += 1
        return True

    # ------------------------------------------------------------------ unopened packs
    def take_packs(self, opening_id: str, packs: int, *, product_id: Optional[str] = None,
                   request_id: Optional[str] = None) -> Outcome:
        """Take packs nobody opened out of a product, as sealed packs in stock with their share of the cost."""
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            return {"id": tx.id, "pull_ids": self._take(draft, tx, packs, product_id)}

        return self.ledger.run("take packs", change, summary=f"Took {_count(packs, 'unopened pack')} out of a product",
                               request_id=request_id, payload=[opening_id, packs, product_id], entity="opening")

    def _take(self, draft: Draft, tx: Transaction, packs: int, product_id: Optional[str]) -> List[str]:
        progress = self._state(draft, tx).progress
        if tx.open.plan.get("product_type") in ("case", "booster_pack"):
            raise ConflictError(f"{tx.lines[0].item.label} has no packs to take out")
        if progress.units_unopened is None:
            raise MissingValues(["packs"])
        if not 1 <= packs <= progress.units_unopened:
            raise ConflictError(f"only {_count(progress.units_unopened, 'pack')} not opened yet")
        used = max((u.unit for u in progress.units), default=0)
        if used > progress.units_total - packs:
            raise ConflictError(f"cards are recorded in pack {used}; move them to an earlier pack first")
        product = self._pack_product(draft, tx, product_id)
        ids = []
        for order in range(packs):
            pull = Pull(id=new_id("p-"), seq=draft.seq, order=order, opening_id=tx.id, unit=0, whole_unit=True,
                        item=product.item(tx.open.plan.get("language")), assigned_by="owner", created_at=draft.now)
            draft.put("pull", pull.id, pull)
            ids.append(pull.id)
        return ids

    @staticmethod
    def known_packs(products: Mapping[str, SealedProduct], tx: Transaction) -> List[SealedProduct]:
        """Booster packs this product can contain: the one linked to it, otherwise all of its sets and size."""
        plan = tx.open.plan
        box = products.get(plan.get("product_id") or "")
        if box is not None and box.contains_product_id in products:
            return [products[box.contains_product_id]]
        return [p for p in products.values() if p.type == "booster_pack" and plan.get("set_codes")
                and set(p.set_codes) == set(plan["set_codes"]) and p.cards_per_pack in (None, tx.open.unit_size)]

    @staticmethod
    def _pack_product(draft: Draft, tx: Transaction, product_id: Optional[str]) -> SealedProduct:
        """The product a loose pack is: named by the owner, known from before, or created."""
        products = draft.all("product", SealedProduct)
        box, plan = products.get(tx.open.plan.get("product_id") or ""), tx.open.plan
        if product_id is not None:
            pack = draft.get("product", product_id, SealedProduct)
            if pack.type != "booster_pack":
                raise ConflictError(f"{pack.name} is not a booster pack")
        else:
            same = OpeningService.known_packs(products, tx)
            if len(same) > 1:
                raise ConflictError("several booster packs fit (" + ", ".join(p.name for p in same) + "); name one")
            if same:
                pack = same[0]
            else:
                name = f"{box.name if box else tx.lines[0].item.label}: single pack"
                pack = SealedProduct(id=new_id("sp-"), name=name[:200], type="booster_pack", set_codes=plan["set_codes"],
                                     packs_per_box=1, cards_per_pack=tx.open.unit_size, fixed_count=0,
                                     origin={"set_codes": "box", "cards_per_pack": "box", "packs_per_box": "product type",
                                             "fixed_count": "product type"})
                draft.put("product", pack.id, pack)
        if box is not None and box.contains_product_id is None:
            draft.put("product", box.id, box.model_copy(update={
                "contains_product_id": pack.id, "origin": {**box.origin, "contains_product_id": "packs taken out"}}))
        return pack

    def return_packs(self, opening_id: str, packs: int, *, request_id: Optional[str] = None) -> Outcome:
        """Put packs back that were taken out by mistake and are still in stock."""
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            lots = draft.book().lots
            free = [p for p in draft.pulls().values() if p.opening_id == tx.id and p.whole_unit and lots[p.id].remaining]
            if not 1 <= packs <= len(free):
                raise ConflictError(f"{_count(len(free), 'pack')} of this product can be put back")
            for pull in sorted(free, key=lambda p: (p.seq, p.order), reverse=True)[:packs]:
                draft.remove("pull", pull.id)
            return {"id": tx.id}

        return self.ledger.run("return packs", change, summary=f"Put {_count(packs, 'unopened pack')} back into a product",
                               request_id=request_id, payload=[opening_id, packs], entity="opening")

    # ------------------------------------------------------------------ prices
    def update_prices(self, opening_id: str, *, resettle: bool = False, request_id: Optional[str] = None) -> Outcome:
        """Look up opening-day prices that were not known. A finished opening changes only with ``resettle``."""
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            if tx.open.finished and not resettle:
                raise ConflictError("this opening is finished; settling it again has to be asked for")
            before = tx.open.model_copy(deep=True)
            self._size_from_product(draft, tx)
            found = self._fill_prices(draft, tx)
            if tx.open != before:
                draft.put_transaction(tx)
            return {"id": tx.id, "pull_ids": found}

        return self.ledger.run("settle again" if resettle else "update prices", change,
                               summary=lambda r: f"Found the opening-day price of {_count(len(r['pull_ids']), 'card')}",
                               request_id=request_id, payload=[opening_id, resettle], entity="opening")

    def refresh_prices(self) -> int:
        """After new prices came in: replace estimates in every running opening. Returns how many cards."""
        waiting = {p.opening_id for p in self.ledger.records("pull", Pull).values() if _no_price(p)}
        running = [tx.id for tx in self.ledger.records("tx", Transaction).values()
                   if tx.type == "open" and not tx.open.finished and (tx.id in waiting or (
                       tx.open.unit_valuation is not None and tx.open.unit_valuation.amount is None))]
        return sum(len(self.update_prices(opening_id).result["pull_ids"]) for opening_id in running)

    def _fill_prices(self, draft: Draft, tx: Transaction) -> List[str]:
        found = []
        self._price_pack(draft, tx)
        for pull in draft.pulls().values():
            if pull.opening_id == tx.id and _no_price(pull):
                value = self._value(pull.item, tx.date, None)
                if value.amount is not None:
                    draft.put("pull", pull.id, pull.model_copy(update={"valuation": value}))
                    found.append(pull.id)
        return sorted(found)

    # ------------------------------------------------------------------ ending
    def finish(self, opening_id: str, data: Optional["FinishOpening"] = None, *, accept_unrecorded: bool = False,
               date: Optional[str] = None, request_id: Optional[str] = None) -> Outcome:
        """Settle the opening. ``data.packs`` says what became of packs that were not recorded, ``data.packs_left``
        the same with one answer for all of them.

        ``kept``: they go into stock as loose packs. ``sold``, ``given_away`` and ``lost``: the same,
        and they leave again in this operation. ``not_scanned``: they were opened, but nobody
        recorded their cards; they keep their share of the cost, visibly.
        """
        given = data or FinishOpening(packs_left="not_scanned" if accept_unrecorded else None,
                                      accept_missing_cards=accept_unrecorded, accept_unknown_split=accept_unrecorded, date=date)
        day = given.date or date_type.today().isoformat()

        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            if tx.open.finished:
                raise StateChanged("this opening is already finished")
            if given.cards_per_pack is not None:
                tx.open.unit_size = given.cards_per_pack
            self._size_from_product(draft, tx)
            progress = self._state(draft, tx).progress
            if day < tx.date:
                raise ConflictError(f"the opening began on {tx.date}, it cannot be finished on {day}")
            packs, cards = progress.units_unopened, progress.cards_not_recorded
            if cards is None:
                if given.missing_cards is not None:
                    tx.open.unrecorded_cards = given.missing_cards
                cards = tx.open.unrecorded_cards
            if (packs != 0 and given.packs_left is None and given.packs is None) or ((cards != 0 or progress.undecided) and not given.accept_missing_cards):
                raise IncompleteOpening(packs, cards, progress.undecided)
            if progress.undecided:
                draft.warnings.append(f"{_count(progress.undecided, 'card')} still to be decided in Review. The cost is shared again "
                                      "as soon as you decide.")
            if cards is None:
                draft.warnings.append("Nobody knows how many cards of the recorded packs are missing, so the recorded cards "
                                      "carry the whole cost of those packs. Enter the number to correct that.")
            result: Dict[str, Any] = {"id": tx.id, "packs_not_recorded": packs, "cards_not_recorded": cards}
            if packs is None and given.packs_left != "not_scanned":
                raise MissingValues(["packs"])
            became = self._became(packs or 0, given)
            if became.taken:
                result["pull_ids"] = self._take(draft, tx, became.taken, given.pack_product_id)
                result["packs_not_recorded"] = became.not_scanned
                gone = self._packs_gone(draft, tx, result["pull_ids"][became.kept:], became, given.sold_for, day)
                if gone:
                    result["transaction_ids"] = gone
            self._fill_prices(draft, tx)
            tx.open.finished, tx.open.finished_on = True, day
            draft.put_transaction(tx)
            if draft.book().openings[tx.id].split_rule == "unknown":
                if not given.accept_unknown_split:
                    raise MissingValues(["cards_per_pack"])
                draft.warnings.append("The cards per pack are unknown, so the cost cannot be shared between the promos and the "
                                      "packs. The total is right; the cost of each card and pack is shown as unknown. Enter the "
                                      "cards per pack to correct that.")
            return result

        return self.ledger.run("finish opening", change, summary="Finished an opening", request_id=request_id,
                               payload=[opening_id, given], entity="opening")

    @staticmethod
    def _became(packs: int, given: "FinishOpening") -> ClosedPacks:
        if given.packs is None:
            return ClosedPacks(**{_ONE_ANSWER[given.packs_left]: packs}) if packs and given.packs_left else ClosedPacks()
        said = given.packs.taken + given.packs.not_scanned
        if said != packs:
            raise StateChanged(f"{_count(packs, 'pack')} not opened yet, but the answer is for {said}")
        return given.packs

    @staticmethod
    def _packs_gone(draft: Draft, tx: Transaction, pull_ids: List[str], became: ClosedPacks, sold_for: Optional[Amount], day: str) -> List[str]:
        """The packs that left leave the stock again, one entry for each reason."""
        if became.sold and sold_for is None:
            raise ValueError("say what the packs were sold for (0 is possible)")
        out, left = [], list(pull_ids)
        for reason, count in (("sold", became.sold), ("given_away", became.given_away), ("lost", became.lost)):
            mine, left = left[:count], left[count:]
            if not mine:
                continue
            sold = reason == "sold"
            line = Line(id="1", item=draft.pulls()[mine[0]].item, quantity=count, sources=[Source(lot=i, quantity=1) for i in mine],
                        amount=parse_amount(sold_for, BASE_CURRENCY) if sold else None, reason=None if sold else reason)
            gone = Transaction(id=new_id("tx-"), type="sell" if sold else "adjust", date=max(day, tx.date), lines=[line],
                               next_line=2, note=f"Unopened packs of {tx.open.plan.get('product_name') or ''}".strip())
            draft.put_transaction(gone)
            out.append(gone.id)
        return out

    def reopen(self, opening_id: str, *, request_id: Optional[str] = None) -> Outcome:
        def change(draft: Draft) -> Dict[str, Any]:
            tx = self._opening(draft, opening_id)
            if not tx.open.finished:
                raise StateChanged("this opening is still running")
            tx.open.finished, tx.open.finished_on = False, None
            draft.put_transaction(tx)
            return {"id": tx.id}

        return self.ledger.run("reopen opening", change, summary="Continued a finished opening", request_id=request_id,
                               payload=opening_id, entity="opening")

    def cancel(self, opening_id: str, *, request_id: Optional[str] = None) -> Outcome:
        """The product was not opened after all: back to sealed, its cards become ordinary cards."""
        def change(draft: Draft) -> Dict[str, Any]:
            found = draft.transactions().get(opening_id)
            if found is None or found.type != "open":
                raise NotFoundError(f"opening {opening_id} not found")
            mine = {p.id: p for p in draft.pulls().values() if p.opening_id == opening_id}
            packs = {p.item.key for p in mine.values() if p.whole_unit} | {self._linked_pack(draft, found)}
            self._release(draft, mine)
            self._drop(draft, {h.source_ref for h in draft.holds().values() if h.opening_id == opening_id})
            draft.remove("tx", opening_id)
            self._drop_unused_packs(draft, packs - {None})
            return {"id": opening_id, "released": len(mine)}

        return self.ledger.run("cancel opening", change, summary=lambda r: f"Cancelled an opening, released {_count(r['released'], 'card')}",
                               request_id=request_id, payload=opening_id, entity="opening", action="delete")

    @staticmethod
    def _linked_pack(draft: Draft, tx: Transaction) -> Optional[str]:
        box = draft.all("product", SealedProduct).get(tx.open.plan.get("product_id") or "")
        return box.contains_product_id if box and box.origin.get("contains_product_id") == "packs taken out" else None

    @staticmethod
    def _drop_unused_packs(draft: Draft, ids: Iterable[str]) -> None:
        """Remove the single packs that taking packs out had made and that no entry knows any more."""
        products = draft.all("product", SealedProduct)
        used = {line.item.key for tx in draft.transactions().values() for line in tx.lines if line.item}
        used |= {pull.item.key for pull in draft.pulls().values()}
        for pack_id in ids:
            pack = products.get(pack_id)
            if pack is None or pack_id in used or not pack.name.endswith(": single pack") or pack.origin.get("set_codes") != "box":
                continue  # one that was there before, has another name by now, or has a history
            draft.remove("product", pack_id)
            for box in products.values():
                if box.contains_product_id == pack_id:
                    origin = {key: value for key, value in box.origin.items() if key != "contains_product_id"}
                    draft.put("product", box.id, box.model_copy(update={"contains_product_id": None, "origin": origin}))

    # ------------------------------------------------------------------ reading
    def name_of(self, opening_id: str) -> str:
        tx = self.view(opening_id).transaction
        return tx.open.plan.get("product_name") or tx.lines[0].item.label

    def view(self, opening_id: str) -> OpeningView:
        found = self.views([opening_id])
        if not found:
            raise NotFoundError(f"opening {opening_id} not found")
        return found[0]

    def views(self, ids: Optional[List[str]] = None, *, running: Optional[bool] = None) -> List[OpeningView]:
        """Openings, the one used last first."""
        with self.ledger.journal.lock:
            transactions = self.ledger.records("tx", Transaction)
            pulls = self.ledger.records("pull", Pull)
            holds = sorted(self.ledger.records("hold", Hold).values(), key=lambda h: (h.unit, h.seq))
            book = self.ledger.book()
            products = self.ledger.records("product", SealedProduct)
        wanted = {tx.id: tx for tx in transactions.values() if tx.type == "open" and (ids is None or tx.id in ids)
                  and (running is None or tx.open.finished != running)}
        grouped: Dict[str, List[Pull]] = defaultdict(list)
        for pull in pulls.values():
            if pull.opening_id in wanted:
                grouped[pull.opening_id].append(pull)
        out = []
        for tx in wanted.values():
            mine = sorted(grouped[tx.id], key=lambda p: (p.unit, p.seq, p.order))
            product = products.get(tx.open.plan.get("product_id") or "")
            out.append(OpeningView(tx, book.openings[tx.id], mine, {p.id: book.lots[p.id].cost for p in mine},
                                   {p.id: book.lots[p.id].used > 0 for p in mine},
                                   {p.id for p in mine if book.lots[p.id].estimated}, [h for h in holds if h.opening_id == tx.id],
                                   self._closed(products, tx, book.openings[tx.id]), product and product.picture))
        return sorted(out, key=lambda v: max([v.transaction.seq, *(p.seq for p in v.pulls), *(h.seq for h in v.holds)]), reverse=True)


    @classmethod
    def _closed(cls, products: Mapping[str, SealedProduct], tx: Transaction, result: OpeningResult) -> Optional[PackValue]:
        left = 0 if tx.open.finished else result.progress.units_unopened
        today = date_type.today().isoformat()
        return cls.pack_value(products, tx, left, today, lambda item: prices.price_adapter.quote(item, today)) if left else None

    @classmethod
    def pack_value(cls, products: Mapping[str, SealedProduct], tx: Transaction, left: int, day: str,
                   quote: Callable[[ItemRef], Valuation]) -> PackValue:
        """What ``left`` closed packs would bring: loose packs if they have a price, else a share of the closed product."""
        for pack in cls.known_packs(products, tx):
            each = quote(pack.item(tx.open.plan.get("language")))
            if each.amount is not None:
                return PackValue(_times(each, lambda cents: cents * left), False)
        whole, total = quote(tx.lines[0].item), tx.open.units_total
        if whole.amount is None or not total:
            return PackValue(Valuation(as_of=day), False)
        return PackValue(_times(whole, lambda cents: portion(cents, total, 0, left)), True)


def _times(value: Valuation, change: Callable[[int], int]) -> Valuation:
    return value.model_copy(update={name: None if getattr(value, name) is None else change(getattr(value, name))
                                    for name in ("amount", "low", "high")})


def _contents(product: SealedProduct) -> List[Dict[str, Any]]:
    return [{"slot": str(i), "item": c.item.model_dump(mode="json"), "quantity": c.quantity}
            for i, c in enumerate(product.fixed_cards)]


def _no_price(pull: Pull) -> bool:
    return pull.item.kind == "card" and (pull.valuation is None or (
        pull.valuation.amount is None and pull.valuation.set_by == "market"))


def _arrived(transactions: Dict[str, Transaction]) -> Dict[Optional[str], str]:
    """Scans that were recognised as ordered copies -> the lot they belong to."""
    return {ref: f"{tx.id}:{line.id}" for tx in transactions.values() for line in tx.lines for ref in line.arrived}


def _order_names(transactions: Dict[str, Transaction]) -> Dict[str, str]:
    return {tx.id: tx.counterparty or " ".join(p for p in (tx.platform, tx.reference) if p)
            for tx in transactions.values() if tx.type == "buy"}


def _left(orders: List[OrderedCopy], placed: Dict[str, int]) -> List[OrderedCopy]:
    for order in orders:
        order.copies -= placed[order.lot_id]
    return [order for order in orders if order.copies > 0]


def _card_of(pull: Pull) -> CardInput:
    info, edition = pull.item.info, pull.item.facets.get("edition")
    return CardInput(card_id=info["card_id"], variant_id=info["variant_id"], set_code=info["set_code"],
                     name=pull.item.label.removesuffix(info["set_code"]).strip(), rarity=info.get("rarity") or "",
                     image_id=info.get("image_id"), language=pull.item.facets.get("language"),
                     condition=pull.item.facets.get("condition"),
                     first_edition=None if edition is None else edition == "1st")


opening_service = OpeningService(ledger_service)
