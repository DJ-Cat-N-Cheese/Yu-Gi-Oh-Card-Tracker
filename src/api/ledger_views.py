"""Typed responses of the ledger, sealed product and opening routes.

Money is a decimal string (``"12.34"``) with its currency next to it; ``null`` means
unknown, never zero.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from src.services.ledger.book import SPLIT_RULES, Lot, UnitProgress
from src.services.ledger.model import ItemRef, Pull, Transaction, Valuation
from src.services.ledger.money import BASE_CURRENCY, format_amount, portion
from src.services.ledger.repair import RepairLine
from src.services.ledger.results import COPIES, UNKNOWN, PackValue, ResultLine
from src.services.results_service import Acquired, ItemResults, Left, OpeningAmount, Overlap
from src.services.sealed.events import OpeningEvent
from src.services.sealed.items import named, only_number
from src.services.sealed.matching import Suggestion
from src.services.sealed.openings import AssignResult, OpeningView
from src.services.sealed.products import FixedCard, SealedProduct, Stock, revision_of
from src.services.shown_price import Shown


def eur(minor: Optional[int]) -> Optional[str]:
    return format_amount(minor, BASE_CURRENCY)


class PriceSourceOut(BaseModel):
    source: str
    price_type: Optional[str] = None
    date: Optional[str] = None
    amount: Optional[str] = None


class PriceOut(BaseModel):
    """A market value with everything it rests on."""

    amount: Optional[str]
    currency: str = BASE_CURRENCY
    as_of: str
    price_date: Optional[str]
    low: Optional[str]
    high: Optional[str]
    sources: List[PriceSourceOut]
    confidence: Literal["high", "medium", "low", "none"]
    rule: str
    set_by: Literal["market", "owner"]
    notes: List[str]

    @classmethod
    def of(cls, value: Optional[Valuation]) -> Optional["PriceOut"]:
        if value is None:
            return None
        return cls(amount=eur(value.amount), as_of=value.as_of, price_date=value.price_date, low=eur(value.low),
                   high=eur(value.high), confidence=value.confidence, rule=value.rule, set_by=value.set_by,
                   notes=value.notes, sources=[PriceSourceOut(
                       source=s.get("source", ""), price_type=s.get("price_type"), date=s.get("date"),
                       amount=eur(s.get("amount"))) for s in value.sources])


class LotOut(BaseModel):
    id: str
    item: ItemRef
    date: str
    origin: Literal["buy", "open", "adjust"]
    transaction_id: str
    quantity: int
    remaining: int
    cost: Optional[str]
    remaining_cost: Optional[str]
    currency: str = BASE_CURRENCY
    cost_status: Literal["known", "provisional", "unknown"]
    estimated: bool  # a pulled card without a price (its cost rests on the median), or part of an opening amount
    expected: int  # ordered copies not confirmed as received
    unknown_reason: Optional[str]

    @classmethod
    def of(cls, lot: Lot) -> "LotOut":
        status = "unknown" if lot.cost is None else "provisional" if lot.provisional else "known"
        return cls(id=lot.id, item=named(lot.item), date=lot.date, origin=lot.origin, transaction_id=lot.transaction_id,
                   quantity=lot.quantity, remaining=lot.remaining, cost=eur(lot.cost),
                   remaining_cost=eur(lot.remaining_cost), cost_status=status, estimated=lot.estimated,
                   expected=lot.expected,
                   unknown_reason=lot.unknown_reason if lot.cost is None else None)


class SourceOut(BaseModel):
    lot: str
    quantity: int


class LineOut(BaseModel):
    id: str
    item: Optional[ItemRef]
    quantity: int
    amount: Optional[str]
    lot_id: Optional[str]
    sources: List[SourceOut]
    unknown_quantity: int
    reason: Optional[str]
    label: str
    link: Dict[str, str]
    expected: int  # ordered copies not confirmed as received


class ExtraOut(BaseModel):
    kind: str
    amount: str
    note: str


class TransactionOut(BaseModel):
    id: str
    revision: int
    type: Literal["buy", "sell", "open", "expense", "adjust"]
    date: str
    currency: str
    fx_rate: Optional[str]
    fx_source: Optional[Literal["ecb", "hand", "typed"]]
    fx_day: Optional[str]
    lines: List[LineOut]
    extras: List[ExtraOut]
    total: Optional[str]
    lines_without_price: int
    extras_not_spread: bool  # shipping, fees and discounts wait until every line has a price
    platform: str
    reference: Optional[str]
    counterparty: str
    note: str
    created_at: str
    updated_at: str

    @classmethod
    def of(cls, tx: Transaction, lots: Dict[str, Lot]) -> "TransactionOut":
        def money(minor: Optional[int]) -> Optional[str]:
            return format_amount(minor, tx.currency)

        amounts = [line.amount for line in tx.lines]
        extras = sum(e.amount for e in tx.extras) * (-1 if tx.type == "sell" else 1)
        lines = []
        for line in tx.lines:
            lot_id = f"{tx.id}:{line.id}"
            lines.append(LineOut(
                id=line.id, item=line.item and named(line.item), quantity=line.quantity, amount=money(line.amount),
                lot_id=lot_id if lot_id in lots else None, unknown_quantity=line.unknown_quantity, reason=line.reason,
                sources=[SourceOut(lot=s.lot, quantity=s.quantity) for s in line.sources], label="" if line.item and only_number(line.label.strip(), line.item) else line.label,
                link=line.link, expected=line.expected))
        return cls(id=tx.id, revision=tx.revision, type=tx.type, date=tx.date, currency=tx.currency,
                   fx_rate=tx.fx_rate, fx_source=tx.fx_source, fx_day=tx.fx_day, lines=lines,
                   extras=[ExtraOut(kind=e.kind, amount=money(e.amount), note=e.note) for e in tx.extras],
                   lines_without_price=amounts.count(None),
                   extras_not_spread=tx.type == "buy" and None in amounts and bool(extras),
                   total=None if None in amounts else money(sum(amounts) + extras), platform=tx.platform,
                   reference=tx.reference, counterparty=tx.counterparty, note=tx.note, created_at=tx.created_at,
                   updated_at=tx.updated_at)


class ChangeOut(BaseModel):
    """What every write returns besides the changed thing itself."""

    operation_id: Optional[str]  # for POST /ledger/undo; null: nothing had to change
    replayed: bool = False  # the same Idempotency-Key was used before; nothing was done again
    warnings: List[str] = []


class TransactionChange(ChangeOut):
    transaction: TransactionOut


class RemovedOut(ChangeOut):
    id: str
    kept_sealed: int = 0  # sealed products of the removed purchase that stay on the shelf, at an unknown cost


class TransactionList(BaseModel):
    transactions: List[TransactionOut]


class LotList(BaseModel):
    lots: List[LotOut]


class BalanceOut(BaseModel):
    """Where every known cent of cost is. ``difference`` is ``"0.00"`` unless there is a bug."""

    currency: str = BASE_CURRENCY
    acquired: str
    not_spread: str  # shipping and fees (less discounts) of orders in which a price is missing
    discounts_waiting: str  # "-4.00": the same where the discounts are larger. Not part of `acquired` yet
    not_shared: str  # opened products whose cost cannot be shared: the cards per pack are unknown
    refunded: str
    in_stock: str
    on_the_way: str  # ordered copies not confirmed as received
    sold: str
    lost: str
    unopened_packs: str
    unrecorded_cards: str
    difference: str
    unknown_cost_copies: int  # copies still owned whose cost is unknown
    not_spread_unknown: int  # orders whose waiting shipping, fees and discounts have no exchange rate either


class LedgerStatus(BaseModel):
    """``missing_entries``: nothing is damaged, but entries that were saved once are not in the file. Bring
    them back with the repair (``include_later``), or accept it: ``POST /ledger/missing/accept``."""

    state: Literal["ok", "missing_entries", "damaged", "newer"]
    entries: int  # that can be read
    line: Optional[int] = None
    reason: str = ""
    missing: List["RepairLineOut"] = []
    missing_token: Optional[str] = None  # names exactly this list


class CandidateEntryOut(BaseModel):
    operation_id: str
    summary: str
    at: str


class RepairLineOut(BaseModel):
    seq: int
    status: Literal["restored", "lost", "unproven", "removed", "missing"]
    summary: str
    at: str
    note: str
    operation_id: str
    candidates: List[CandidateEntryOut]  # entries of the history that could belong here; `choose` one, or accept the row

    @classmethod
    def of(cls, line: RepairLine) -> "RepairLineOut":
        return cls(**{**vars(line), "candidates": [vars(c) for c in line.candidates]})


class RepairOut(BaseModel):
    state: Literal["ok", "damaged", "newer"]
    mode: Literal["restore", "cut"]
    line: Optional[int]
    reason: str
    token: str
    can_save: bool
    needs_acceptance: bool  # something is lost, removed or cannot be proven
    entries_kept: int
    changed: List[RepairLineOut]
    missing: List[RepairLineOut]  # saved once, but not in this file; ``include_later`` adds them
    problems: List[str]  # why the result would not add up; then only ``mode=cut`` helps
    balance: Dict[str, str]  # the balance after the repair


class OperationOut(BaseModel):
    id: str
    at: str
    name: str
    summary: str
    actor: str
    undone: bool
    undoes: Optional[str]
    records_changed: int


class OperationList(BaseModel):
    operations: List[OperationOut]


class UndoOut(ChangeOut):
    undone_operation_id: str
    summary: str


# --------------------------------------------------------------------------- sealed products


class StockOut(BaseModel):
    sealed: int
    expected: int  # ordered copies on their way; not in ``sealed`` or in the costs
    opening: int
    opened: int
    sold: int
    gone: int
    known_cost: Optional[str]  # null: the cost of no copy is known
    unknown_cost_copies: int
    currency: str = BASE_CURRENCY
    lots: List[LotOut]


class OfferOut(BaseModel):
    amount: str
    currency: str = BASE_CURRENCY
    date: Optional[str]


class ProductOut(BaseModel):
    product: SealedProduct
    revision: str  # send it back with a change, so that nobody else's is overwritten
    missing: List[str]  # contents that must be entered before a copy can be opened
    stock: StockOut
    price: Optional[PriceOut]
    offer: Optional[OfferOut] = Field(None, description="The cheapest offer of one copy, only where no price is known. To show, not to count: it is in no sum")

    price_state: Optional[Literal["normal", "medium", "low", "converted", "card"]] = Field(
        None, description="How sure `price` is, as the page of its set says it; null: as `price.confidence` says")

    @classmethod
    def of(cls, row: Stock, offer: Optional[Shown] = None, state: Optional[str] = None) -> "ProductOut":
        return cls(price_state=state, offer=OfferOut(amount=eur(offer.cents), date=offer.date) if offer else None, product=row.product, revision=revision_of(row.product), missing=row.product.missing_values(), price=PriceOut.of(row.price),
                   stock=StockOut(sealed=row.sealed, expected=row.expected, opening=row.opening, opened=row.opened, sold=row.sold,
                                  gone=row.gone, known_cost=eur(row.known_cost),
                                  unknown_cost_copies=row.unknown_cost_copies,
                                  lots=[LotOut.of(lot) for lot in row.lots]))


class ProductList(BaseModel):
    products: List[ProductOut]


class ProductChange(ChangeOut):
    product: ProductOut


class FixedCardProposal(BaseModel):
    """Cards the catalog knows for a deck. A proposal: the catalog has no copy counts."""

    cards: List[FixedCard]  # entries for ``fixed_cards`` of the product
    listed: int
    note: str


# --------------------------------------------------------------------------- openings


class PackOut(BaseModel):
    pack: int
    recorded: int
    size: Optional[int]
    missing: Optional[int]
    undecided: int  # scanned, waiting in Review; they keep their places (part of `missing`)
    status: Literal["in_progress", "full", "closed"]  # full: no room for another card, some can still be undecided

    @classmethod
    def of(cls, unit: UnitProgress) -> "PackOut":
        status = "closed" if unit.closed else "full" if unit.full else "in_progress"
        return cls(pack=unit.unit, recorded=unit.count, size=unit.size, missing=unit.missing, undecided=unit.held, status=status)


SplitRule = Literal["none", "value", "cards", "fullest_pack", "unknown"]


class ClosedPacksOut(BaseModel):
    """What the packs still closed are worth today, all together. ``amount`` null: nobody knows."""

    amount: Optional[str]
    currency: str = BASE_CURRENCY
    price_date: Optional[str]
    confidence: Literal["high", "medium", "low", "none"]
    by_share: bool  # no price for a loose pack: a share of the price of the closed product

    @classmethod
    def of(cls, closed: Optional[PackValue]) -> Optional["ClosedPacksOut"]:
        if closed is None:
            return None
        value = closed.value
        return cls(amount=eur(value.amount), price_date=value.price_date, confidence=value.confidence, by_share=closed.by_share)


class PacksOut(BaseModel):
    total: Optional[int]  # without the packs taken out
    taken_out: int  # unopened packs that are now loose packs in stock (or sold)
    done: int
    unopened: Optional[int]
    current: Optional[int]  # where the next card goes; null: every pack is full
    cards_per_pack: Optional[int]
    started: List[PackOut]
    closed_worth: Optional[ClosedPacksOut]  # null: none is closed, it is finished, or nobody knows how many


class CardCountOut(BaseModel):
    recorded: int
    expected: Optional[int]
    left: Optional[int]  # can still be recorded; null: a pack size is unknown
    not_recorded: Optional[int]  # missing from started packs
    undecided: int  # scanned, waiting in Review (part of `left` and `not_recorded`)


class OpeningCostOut(BaseModel):
    """``total`` = ``recorded_cards`` + ``unopened_packs`` + ``not_recorded_cards`` + ``taken_packs``, or
    ``not_shared`` while ``split_rule`` is ``unknown`` (then the others are null)."""

    currency: str = BASE_CURRENCY
    total: Optional[str]
    recorded_cards: Optional[str]
    fixed_contents: Optional[str]  # the part of the fixed contents and promos (within the other figures)
    pack_value: Optional[PriceOut]  # a loose pack on opening day; decides the part of the packs, if known
    unopened_packs: Optional[str]
    not_recorded_cards: Optional[str]
    taken_packs: Optional[str]
    not_shared: Optional[str]  # "0.00" as soon as the cost can be shared; else ask for `cards_per_pack`
    split_rule: SplitRule = Field(description="What shared the cost between the fixed contents and the packs. " + "; ".join(
        f"{name}: {meaning}" for name, meaning in SPLIT_RULES.items()))
    provisional: bool
    method: Literal["value", "equal"]
    shared_by: Literal["value", "equal"]  # "equal" also when no card has a price
    cards_without_price: int
    estimated_value: Optional[str]  # assumed for each card without a price (median); null: not needed
    cards_with_low_confidence: int


class OpeningResultOut(BaseModel):
    """Is it worth it so far? Opening-day values against the cost of the packs opened."""

    currency: str = BASE_CURRENCY
    pulled_value: Optional[str]  # cards with a known price only; null: no card has one
    opened_packs_cost: Optional[str]
    difference: Optional[str]  # pulled_value - opened_packs_cost
    to_cover: Optional[str]  # still missing until the cards are worth the whole product
    uncertain_cards: int  # without a price, or with one of low confidence

    @classmethod
    def of(cls, view: OpeningView) -> "OpeningResultOut":
        result, progress = view.result, view.result.progress
        cards = [p for p in view.pulls if not p.whole_unit]  # a pack taken out unopened is not something pulled
        priced = [p.valuation.amount for p in cards if p.valuation and p.valuation.amount is not None]
        pulled = sum(priced) if priced or not cards else None
        opened = to_cover = None
        if result.cost is not None:
            whole = result.cost - (result.taken_cost or 0)
            total = progress.units_total
        if result.cost is not None and result.split_rule != "unknown":
            to_cover = None if pulled is None else max(0, whole - pulled)
            fixed = result.fixed_cost or 0
            opened = whole if not total else fixed + portion(whole - fixed, total, 0, progress.units_started)
        return cls(pulled_value=eur(pulled), opened_packs_cost=eur(opened), to_cover=eur(to_cover),
                   difference=None if opened is None or pulled is None else eur(pulled - opened),
                   uncertain_cards=result.unpriced_cards + result.low_confidence_cards)


class PullOut(BaseModel):
    id: str
    opening_id: str
    item: ItemRef
    pack: int
    source_ref: Optional[str]
    assigned_by: Literal["auto", "owner", "agent", "checklist"]
    reasons: List[str]
    value: Optional[PriceOut]
    estimated: bool = False  # no price that day: value and cost share are assumed (median)
    cost: Optional[str] = None
    sold: bool = False
    created_at: str

    @classmethod
    def of(cls, pull: Pull, cost: Optional[int] = None, sold: bool = False, estimated: bool = False) -> "PullOut":
        return cls(id=pull.id, opening_id=pull.opening_id, item=pull.item, pack=pull.unit, source_ref=pull.source_ref,
                   assigned_by=pull.assigned_by, reasons=pull.reasons, value=PriceOut.of(pull.valuation),
                   cost=eur(cost), sold=sold, estimated=estimated, created_at=pull.created_at)


class ContentOut(BaseModel):
    slot: str
    item: ItemRef
    quantity: int
    recorded: int


class OpeningOut(BaseModel):
    id: str
    product_id: Optional[str]
    picture: Optional[str]  # file of the product's own picture, see `GET /sealed/products/{id}/image`
    name: str
    type: Optional[str]
    language: Optional[str]
    set_codes: List[str]
    opened_on: str
    status: Literal["running", "complete", "finished"]  # complete: every card recorded, not settled yet
    finished_on: Optional[str]
    packs: PacksOut
    cards: CardCountOut
    fixed: Optional[PackOut]  # fixed contents and promos; null if the product has none
    cost: OpeningCostOut
    result: OpeningResultOut


class UndecidedOut(BaseModel):
    """A scanned card that keeps its place in a pack until it is decided. No copy, no cost."""

    source_ref: str
    pack: int
    reason: str
    created_at: str


class OpeningDetail(OpeningOut):
    undecided: List[UndecidedOut]
    contents: List[ContentOut]  # the list of fixed contents, to tick off
    pulls: List[PullOut]
    taken_packs: List[PullOut]


def opening_out(view: OpeningView, detail: bool = False) -> OpeningOut:
    tx, progress, result = view.transaction, view.result.progress, view.result
    info, plan = tx.open, tx.open.plan
    status = "finished" if info.finished else "complete" if progress.complete and progress.recorded else "running"
    fields: Dict[str, Any] = dict(
        id=tx.id, product_id=plan.get("product_id"), picture=view.picture, name=plan.get("product_name") or "", type=plan.get("product_type"),
        language=plan.get("language"), set_codes=plan.get("set_codes") or [], opened_on=tx.date, status=status,
        finished_on=info.finished_on,
        packs=PacksOut(total=progress.units_total, taken_out=progress.units_taken, done=progress.units_done, unopened=progress.units_unopened,
                       current=progress.current_unit, cards_per_pack=progress.unit_size,
                       started=[PackOut.of(u) for u in progress.units], closed_worth=ClosedPacksOut.of(view.closed)),
        cards=CardCountOut(recorded=progress.recorded, expected=progress.expected, left=progress.cards_left,
                           not_recorded=result.unrecorded_cards, undecided=progress.undecided),
        fixed=None if info.fixed_total == 0 and not progress.fixed.count else PackOut.of(progress.fixed),
        cost=OpeningCostOut(total=eur(result.cost), recorded_cards=eur(result.recorded_cost),
                            fixed_contents=eur(result.fixed_cost), pack_value=PriceOut.of(info.unit_valuation),
                            unopened_packs=eur(result.unopened_cost), not_recorded_cards=eur(result.unrecorded_cost),
                            taken_packs=eur(result.taken_cost), not_shared=None if result.cost is None else eur(result.not_shared),
                            split_rule=result.split_rule, provisional=result.provisional, method=info.method,
                            shared_by="value" if result.by_value else "equal", estimated_value=eur(result.estimate),
                            cards_without_price=result.unpriced_cards,
                            cards_with_low_confidence=result.low_confidence_cards),
        result=OpeningResultOut.of(view))
    if not detail:
        return OpeningOut(**fields)
    ticked: Dict[str, int] = {}
    for pull in view.pulls:
        if pull.slot is not None:
            ticked[pull.slot] = ticked.get(pull.slot, 0) + 1
    return OpeningDetail(**fields, undecided=[
        UndecidedOut(source_ref=h.source_ref, pack=h.unit, reason=h.reason, created_at=h.created_at) for h in view.holds], contents=[
        ContentOut(slot=e["slot"], item=e["item"], quantity=e["quantity"], recorded=ticked.get(e["slot"], 0))
        for e in plan.get("fixed_cards") or []],
        pulls=[PullOut.of(p, view.costs[p.id], view.sold[p.id], p.id in view.estimated)
               for p in view.pulls if not p.whole_unit],
        taken_packs=[PullOut.of(p, view.costs[p.id], view.sold[p.id]) for p in view.pulls if p.whole_unit])


class OpeningList(BaseModel):
    openings: List[OpeningOut]


class OpeningChangeOut(ChangeOut):
    opening: OpeningDetail


class CandidateOut(BaseModel):
    opening_id: str
    name: str
    pack: int
    likelihood: float  # orders the candidates; a rule of thumb, not a measured probability
    reasons: List[str]
    cautions: List[str]
    packs_unopened: Optional[int]
    cards_left: Optional[int]


class RejectionOut(BaseModel):
    opening_id: str
    name: str
    reason: str


class OrderedCopyOut(BaseModel):
    lot_id: str  # send it as ``order_lot_id`` to say "it is this one"
    transaction_id: str
    name: str
    date: str
    copies: int
    likelihood: float


class ClosedProductOut(BaseModel):
    """Still marked as sealed, but could contain the card. Ask "Did you open it?" once, then start the opening."""

    product_id: str
    name: str
    language: Optional[str]
    copies: int
    lot_id: str


class SuggestionOut(BaseModel):
    source_ref: Optional[str]
    decision: Literal["auto", "choose", "none", "assigned", "from_order"]
    opening_id: Optional[str]
    pack: Optional[int]
    pull_id: Optional[str]
    reasons: List[str]
    candidates: List[CandidateOut]
    rejected: List[RejectionOut]
    orders: List[OrderedCopyOut]  # also expected from an order, whatever the decision is
    preselected: Optional[Literal["opening", "order"]]  # the likelier answer when the decision is "choose"
    closed_products: List[ClosedProductOut]
    same_in_pack: Optional[str]  # pull id of the same printing in that pack: perhaps scanned twice

    @classmethod
    def of(cls, found: Suggestion, source_ref: Optional[str]) -> "SuggestionOut":
        return cls(source_ref=source_ref, decision=found.decision, opening_id=found.opening_id, pack=found.unit,
                   pull_id=found.pull_id, reasons=found.reasons,
                   candidates=[CandidateOut(opening_id=c.opening_id, name=c.name, pack=c.unit, likelihood=c.likelihood,
                                            reasons=c.reasons, cautions=c.cautions, packs_unopened=c.units_unopened,
                                            cards_left=c.cards_left) for c in found.candidates],
                   rejected=[RejectionOut(opening_id=r.opening_id, name=r.name, reason=r.reason)
                             for r in found.rejected],
                   orders=[OrderedCopyOut(lot_id=o.lot_id, transaction_id=o.transaction_id, name=o.name, date=o.date,
                                          copies=o.copies, likelihood=o.likelihood) for o in found.orders],
                   preselected=found.preselected,
                   closed_products=[ClosedProductOut(product_id=c.product_id, name=c.name, language=c.language,
                                                     copies=c.copies, lot_id=c.lot_id) for c in found.closed],
                   same_in_pack=found.twin_id)


class ScanTargetOut(BaseModel):
    opening_id: Optional[str]


class SuggestionList(BaseModel):
    scanning_into: Optional[str]  # the remembered choice that was used
    suggestions: List[SuggestionOut]  # same order as the request


class AssignResultOut(BaseModel):
    source_ref: Optional[str]
    status: Literal["assigned", "already_assigned", "from_order", "needs_choice", "ordinary", "held"]
    opening_id: Optional[str]
    pack: Optional[int]
    pull_id: Optional[str]
    warnings: List[str]
    same_in_pack: Optional[str]  # the same printing was already in this pack; to undo, release ``pull_id``
    suggestion: Optional[SuggestionOut]

    @classmethod
    def of(cls, result: AssignResult) -> "AssignResultOut":
        return cls(source_ref=result.source_ref, status=result.status, opening_id=result.opening_id, pack=result.pack,
                   pull_id=result.pull_id, warnings=result.warnings, same_in_pack=result.twin_id,
                   suggestion=SuggestionOut.of(result.suggestion, result.source_ref) if result.suggestion else None)


class AssignOut(ChangeOut):
    results: List[AssignResultOut]  # same order as the request
    openings: List[OpeningOut]  # every opening that got a card, with its new counts


class ScanSavedOut(ChangeOut):
    saved: bool
    result: AssignResultOut
    openings: List[OpeningOut]  # the product the card is in now, with its new counts


class CardsChangeOut(ChangeOut):
    pull_ids: List[str]
    openings: List[OpeningOut]


class EventOperation(BaseModel):
    id: str
    name: str
    summary: str
    undoes: Optional[str]
    actor: str
    at: str


class OpeningEventOut(BaseModel):
    type: Literal["hello", "opening.changed", "cards.unassigned", "scan_target.changed", "resync"]
    seq: Optional[int] = None
    operation: Optional[EventOperation] = None
    openings: List[OpeningOut] = []
    removed_opening_ids: List[str] = []
    assigned: List[PullOut] = []
    changed: List[PullOut] = []
    released: List[PullOut] = []
    unassigned: List[AssignResultOut] = []
    scanning_into: Optional[str] = None  # for scan_target.changed; null: no product chosen


def event_out(event: OpeningEvent, views: List[OpeningView]) -> OpeningEventOut:
    costs = {pull_id: cost for view in views for pull_id, cost in view.costs.items()}
    sold = {pull_id: value for view in views for pull_id, value in view.sold.items()}
    estimated = {pull_id for view in views for pull_id in view.estimated}

    def pulls(rows: List[Dict[str, Any]]) -> List[PullOut]:
        return [PullOut.of(Pull(**row), costs.get(row["id"]), sold.get(row["id"], False),
                           row["id"] in estimated) for row in rows]

    found = {view.transaction.id for view in views}
    return OpeningEventOut(
        type=event.type, seq=event.seq, operation=event.operation, openings=[opening_out(v) for v in views],
        removed_opening_ids=[i for i in event.opening_ids if i not in found], assigned=pulls(event.assigned),
        changed=pulls(event.changed), released=pulls(event.released),
        unassigned=event.data if event.type == "cards.unassigned" else [],
        scanning_into=event.data if event.type == "scan_target.changed" else None)


# --------------------------------------------------------------------------- profit and loss


class UnknownOut(BaseModel):
    """Copies whose figure is missing in the sums next to it (expenses count as one)."""

    money_out: int  # bought, but the price or its exchange rate is missing
    money_in: int  # sold or refunded without an exchange rate
    copies_sold: int  # sold, cost unknown: not in `sold_cost` or `realized`
    copies_gone: int
    copies_opened: int
    copies_held: int  # held, cost unknown: not in `held_cost` or `unrealized`
    value_held: int  # held, no price: not in `held_value` or `unrealized`


class ResultLineOut(BaseModel):
    """Sums of one line. ``null``: unknown for every copy concerned. ``"0.00"``: known to be nothing.
    With some copies unknown a sum holds the known ones, and ``unknown`` counts the others."""

    key: str
    label: str
    item: Optional[ItemRef]
    image_id: Optional[int]
    result: Optional[str] = Field(description="realized + lost_result + unrealized - expenses - not_recorded_cost. "
                                              "Always null with a period or by month: then what is held does not belong to it")
    money_out: Optional[str]
    of_which_shipping_fees: Optional[str] = Field(description="Before discounts")
    purchase_discounts: Optional[str] = Field(description="Already taken off money_out, except while a price is missing: then only as "
                                                          "much as shipping and fees")
    of_which_opening_amount: Optional[str]
    money_in: Optional[str] = Field(description="After the owner's fees; refunds included")
    of_which_refunds: Optional[str]
    sale_fees: Optional[str] = Field(description="Fees and postage of sales, already taken off money_in")
    sale_discounts: Optional[str] = Field(description="Already taken off money_in too")
    cost: Optional[str] = Field(description="What this line cost: money_out less refunds, plus the share of opened products "
                                            "that came here, less the products that were opened. All time it equals sold_cost + "
                                            "lost_cost + expenses + held_cost + on_the_way_cost + not_recorded_cost + unassigned_cost")
    from_openings_cost: Optional[str]
    opened_cost: Optional[str]
    sold_cost: Optional[str]
    realized: Optional[str] = Field(description="Sales less the cost of the sold copies; only copies with a known cost")
    lost_cost: Optional[str]
    lost_result: Optional[str] = Field(description="Money back less cost of copies that are lost, damaged, given away or never came")
    expenses: Optional[str]
    held_cost: Optional[str]
    held_cost_unpriced: Optional[str]
    held_value: Optional[str] = Field(description="Today, with every copy that has a price")
    held_value_low: Optional[str]
    held_value_high: Optional[str]
    held_value_unknown_cost: Optional[str] = Field(description="The part of held_value whose cost is unknown")
    unrealized: Optional[str] = Field(description="(held_value - held_value_unknown_cost) - (held_cost - held_cost_unpriced)")
    on_the_way_cost: Optional[str]
    not_recorded_cost: Optional[str] = Field(description="Share of opened packs whose cards are not recorded (yet)")
    unassigned_cost: Optional[str] = Field(description="Paid, but it cannot be shared yet: a price or a pack size is missing")
    copies_bought: int
    copies_sold: int
    copies_opened: int
    copies_gone: int
    copies_held: int
    copies_on_the_way: int
    packs_left: int  # closed packs of products being opened
    copies_not_in_collection: int = Field(description="Cards the ledger knows, but no collection file has. With a choice of collections always 0: copies outside of it are not counted at all")
    unknown: UnknownOut
    provisional: bool  # "so far": an opening is running or a price of an order is missing
    estimated: bool  # an opening amount, a card without an opening-day price, or closed packs valued as a share of the box

    @classmethod
    def of(cls, line: ResultLine) -> "ResultLineOut":
        info = line.item.info if line.item else {}
        return cls(key=line.key, label=line.label, item=line.item and named(line.item), image_id=info.get("image_id"), result=eur(line.result),
                   provisional=line.provisional, estimated=line.estimated,
                   unknown=UnknownOut(**{name: line.unknown.get(name, 0) for name in UNKNOWN}),
                   **{name: eur(value) for name, value in line.money.items()},
                   **{name: line.copies.get(name, 0) for name in COPIES})


class MonthOut(BaseModel):
    month: str
    money_in: Optional[str]
    money_out: Optional[str]
    realized: Optional[str]
    net_so_far: Optional[str]  # put in since the first entry less what came back; known amounts only, null: none is known


class OverlapOut(BaseModel):
    """The same stacks (printing, condition, language, edition, storage) in two of the counted collections."""

    collections: List[str]
    stacks: int
    copies: int = Field(description="They may be counted twice")
    all_of_one: bool = Field(description="Every stack of the smaller file is in the other one: most likely a copy")

    @classmethod
    def of(cls, one: Overlap) -> "OverlapOut":
        return cls(collections=list(one.collections), stacks=one.stacks, copies=one.copies, all_of_one=one.stacks == one.smaller)


class CountedCollections(BaseModel):
    collections: List[str] = Field(description="Files whose cards count as held here. Money and sealed products belong to no file")
    overlaps: List[OverlapOut] = Field(description="Not empty: held copies and values may be doubled. Say so next to the amounts")


class ResultsOut(CountedCollections):
    currency: str = BASE_CURRENCY
    as_of: str
    price_rule: str
    totals: ResultLineOut  # of all lines that match, not only of this page
    lines: List[ResultLineOut]
    total: int  # lines that match
    timeline: List[MonthOut]  # not narrowed by `q`
    notes: List[str]
    prices_from: Optional[str] = Field(description="Day of the oldest price in the value of what is held; null: nothing held has a price")
    prices_to: Optional[str] = Field(description="Day of the newest one")


class AcquiredOut(BaseModel):
    """One purchase of an item, one card out of an opened product, or an opening amount."""

    lot_id: str
    item: ItemRef
    date: str
    origin: Literal["buy", "open", "adjust"]
    transaction_id: str
    platform: str
    reference: Optional[str]
    counterparty: str
    quantity: int
    sold: int
    held: int
    on_the_way: int
    cost: Optional[str]
    cost_each: Optional[str] = Field(description="Rounded, if the cost does not divide evenly")
    shipping_fees: Optional[str] = Field(description="null: unknown, or not from a purchase")
    discount: Optional[str]
    cost_status: Literal["known", "provisional", "unknown"]
    estimated: bool
    unknown_reason: Optional[str]
    opened_product: Optional[str]  # its name, for a card or pack out of an opened product
    pack: Optional[int]

    @classmethod
    def of(cls, one: Acquired) -> "AcquiredOut":
        lot, tx, plain = one.lot, one.transaction, LotOut.of(one.lot)
        return cls(lot_id=lot.id, item=named(lot.item), date=lot.date, origin=lot.origin, transaction_id=tx.id, platform=tx.platform,
                   reference=tx.reference, counterparty=tx.counterparty, quantity=lot.quantity, sold=one.sold, held=lot.on_hand,
                   on_the_way=lot.expected, cost=plain.cost, cost_each=average(lot.cost, lot.quantity),
                   shipping_fees=eur(one.extras and one.extras.fees), discount=eur(one.extras and one.extras.discounts), cost_status=plain.cost_status, estimated=lot.estimated,
                   unknown_reason=plain.unknown_reason,
                   opened_product=tx.lines[0].item.label if lot.origin == "open" else None,
                   pack=one.pull.unit if one.pull and not one.pull.whole_unit else None)


class LeftCopiesOut(BaseModel):
    transaction_id: str
    line_id: str
    lot_id: Optional[str]
    item: ItemRef
    date: str
    type: Literal["sell", "adjust"]
    reason: Optional[str]
    counterparty: str
    quantity: int
    money_in: Optional[str]
    fees: Optional[str]
    discount: Optional[str]
    cost: Optional[str]
    result: Optional[str]
    provisional: bool

    @classmethod
    def of(cls, one: Left) -> "LeftCopiesOut":
        tx = one.transaction
        return cls(transaction_id=tx.id, line_id=one.line_id, lot_id=one.lot.id if one.lot else None, item=named(one.item), date=tx.date,
                   type=tx.type, reason=one.reason, counterparty=tx.counterparty, quantity=one.quantity, money_in=eur(one.money_in),
                   fees=eur(one.extras.fees), discount=eur(one.extras.discounts), cost=eur(one.cost), result=eur(one.result), provisional=one.provisional)


class ItemAverageOut(BaseModel):
    key: str
    copies: int  # acquired copies with a known cost
    copies_unknown: int
    average_cost: Optional[str]


class ItemResultsOut(CountedCollections):
    """``What you paid``. Empty lists: nothing is recorded, which is not the same as free."""

    ref: str
    currency: str = BASE_CURRENCY
    as_of: str
    price_rule: str
    totals: ResultLineOut
    lines: List[ResultLineOut]  # one per printing
    averages: List[ItemAverageOut]  # one per printing with acquired copies
    acquired: List[AcquiredOut]  # newest first
    left: List[LeftCopiesOut]  # sales and losses, newest first
    notes: List[str]

    @classmethod
    def of(cls, ref: str, found: ItemResults) -> "ItemResultsOut":
        lots: Dict[str, List[Lot]] = {}
        for one in found.acquired:
            lots.setdefault(f"{one.lot.item.kind}:{one.lot.item.key}", []).append(one.lot)
        averages = []
        for key, mine in lots.items():
            known = [lot for lot in mine if lot.cost is not None]
            copies = sum(lot.quantity for lot in known)
            averages.append(ItemAverageOut(key=key, copies=copies, copies_unknown=sum(l.quantity for l in mine) - copies,
                                           average_cost=average(sum(l.cost for l in known), copies) if copies else None))
        return cls(ref=ref, as_of=found.day, price_rule=found.price_rule, totals=ResultLineOut.of(found.totals),
                   lines=[ResultLineOut.of(line) for line in found.lines], averages=averages, notes=found.notes,
                   collections=found.collections, overlaps=[OverlapOut.of(one) for one in found.overlaps],
                   acquired=[AcquiredOut.of(one) for one in found.acquired], left=[LeftCopiesOut.of(one) for one in found.left])


def average(cost: Optional[int], copies: int) -> Optional[str]:
    """Half up, for display only."""
    return None if cost is None or not copies else eur((2 * cost + copies) // (2 * copies))


class ShareOut(BaseModel):
    item: ItemRef
    quantity: int
    value_each: Optional[str]  # today; null: no price, `assumed_value` was taken
    amount: str
    lot_id: Optional[str]  # null: so far only the collection knows these copies


class LeftOutOut(BaseModel):
    item: ItemRef
    quantity: int
    reason: str
    transaction_id: str


class OpeningAmountOut(CountedCollections):
    """Preview: what each copy without a cost would get. ``left_out`` stays unknown."""

    amount: str
    currency: str = BASE_CURRENCY
    copies: int
    rows: List[ShareOut]
    left_out: List[LeftOutOut]
    assumed_value: Optional[str]
    notes: List[str]
    token: str  # send it back to save exactly this

    @classmethod
    def of(cls, plan: OpeningAmount) -> "OpeningAmountOut":
        return cls(amount=eur(sum(row.amount for row in plan.rows)), copies=sum(row.quantity for row in plan.rows), token=plan.token,
                   collections=plan.collections, overlaps=[OverlapOut.of(one) for one in plan.overlaps], notes=plan.notes,
                   assumed_value=eur(plan.assumed), left_out=[LeftOutOut(**vars(one)) for one in plan.left_out],
                   rows=[ShareOut(item=named(r.item), quantity=r.quantity, value_each=eur(r.each), amount=eur(r.amount),
                                  lot_id=r.lot.id if r.lot else None) for r in plan.rows])


class OpeningAmountSaved(ChangeOut):
    transaction_ids: List[str]
    copies: int
    copies_left_out: int
