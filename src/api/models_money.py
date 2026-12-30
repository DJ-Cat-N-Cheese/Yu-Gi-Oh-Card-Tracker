"""Typed requests and answers of ``/api/v1/money``: one list of everything that cost or brought in money.

Money is a decimal string with its currency next to it; ``null`` means unknown, never zero.
"""

from __future__ import annotations

from datetime import date as date_type
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from src.api.ledger_views import ChangeOut, eur
from src.core.persistence import CollectionFile
from src.services.changed_orders import OrderChanges
from src.services.ledger.model import ItemRef
from src.services.ledger.money import convert, format_amount
from src.services.ledger.service import Amount, LineInput, TransactionInput
from src.services.order_changes import MAX_CHANGES, OrderChange, OrderWanted, Preview
from src.services.order_times import Moments, days_in_transit, days_until_sent
from src.services.sealed.items import named
from src.services.sellers import Seller, SellerList, seller_id
from src.services.money_entries import Entry, EntryLine, EntryList, EntryType, SaleOptions, State, Taken, Totals, Use, mark_of, shown_name

DESCRIBE_STATE = ("`counted`; `not_moved`: still in the old list, counted here but not in the results yet; `no_date`: only a note, its date or "
                  "its items are missing; `undone`: its import was undone. The last two are in no sum")


class FirstItem(BaseModel):
    """What the row shows a picture and a name of."""

    item: Optional[ItemRef]
    label: str
    quantity: int
    image_id: Optional[int]
    reason: Optional[str] = Field(description="Of an `adjust`: opening_balance, found, missing, not_sent, cancelled, lost, damaged, given_away, refund")


class EntryRow(BaseModel):
    id: str = Field(description="Of the order, or of the transaction where there is no order")
    transaction_id: Optional[str] = Field(description="Its id in the ledger; null: the ledger does not count it")
    type: EntryType
    state: State = Field(description=DESCRIBE_STATE)
    date: Optional[str]
    platform: str
    counterparty: str
    currency: str
    total: Optional[str] = Field(description="Paid, or received before the owner's own costs. The total somebody entered counts, "
                                             "also if it is not the sum of the parts. null: a price is missing")
    paid: Optional[str] = Field(description="`total` less what came back for a purchase, on whatever day. null: one of the two is not known")
    original_total: Optional[str] = Field(description="Purchases that were changed: the total before, as the document says it. null: not changed, or not known")
    known: str = Field(description="Sum of the parts whose amount is known")
    costs: str = Field(description="Postage, fees and other costs of the owner in it; of a purchase less discounts")
    without_price: int = Field(description="Lines")
    no_rate: bool = Field(description="Another currency than EUR and no exchange rate: it is missing in the results")
    lines: int
    copies: int
    cards: int
    first: Optional[FirstItem]
    on_the_way: int = Field(description="Copies")
    not_received: int = Field(description="Copies on their way, and those that never came as long as no money back is recorded")
    taken_out: int = Field(description="Copies that arrived by a scan and whose card was taken out of the collection again. They still count as received")
    cost: Optional[str] = Field(description="Sales and losses: what these copies had cost, EUR. null: not known for all of them")
    result: Optional[str] = Field(description="Sales and losses, EUR, after fees")

    @classmethod
    def fields(cls, entry: Entry) -> dict:
        def money(minor: Optional[int]) -> Optional[str]:
            return format_amount(minor, entry.currency)

        lead = entry.lines[0] if entry.lines else None
        return dict(
            id=entry.id, transaction_id=entry.transaction.id if entry.transaction else None, type=entry.type, state=entry.state, date=entry.date,
            platform=entry.platform, counterparty=entry.counterparty, currency=entry.currency, total=money(entry.total), paid=money(entry.paid),
            original_total=money(entry.changes.original_total), known=money(entry.known),
            costs=money(entry.costs), without_price=entry.without_price, no_rate=entry.no_rate, lines=len(entry.lines), copies=entry.copies,
            cards=sum(line.quantity for line in entry.lines if line.item and line.item.kind == "card"),
            first=lead and FirstItem(item=lead.item, label=lead.label, quantity=lead.quantity, reason=lead.reason, image_id=_image(lead)),
            on_the_way=sum(line.expected for line in entry.lines), not_received=entry.not_received,
            taken_out=sum(line.taken_out for line in entry.lines), cost=eur(entry.cost), result=eur(entry.result))


def _image(line: EntryLine) -> Optional[int]:
    return line.item.info.get("image_id") if line.item else None


class CurrencyTotals(BaseModel):
    """Everything the filters leave, in one currency. Amounts of two currencies are never added up."""

    currency: str
    orders: int
    copies: int
    bought: str
    expenses: str
    sold: str = Field(description="Before fees and postage")
    sale_costs: str
    money_back: str = Field(description="Refunds, and money for copies that never came or were lost")
    opening_amounts: str
    stated_difference: str = Field(description="Part of the sums that is only in totals somebody entered, in no line: the results do not have it")
    without_price: int = Field(description="Entries of which a price is missing: the sums hold the rest of them")

    @classmethod
    def of(cls, currency: str, totals: Totals) -> "CurrencyTotals":
        def money(name: str) -> str:
            return format_amount(totals.money[name], currency) or ""

        return cls(currency=currency, orders=totals.entries["buy"], copies=totals.copies, bought=money("buy"), expenses=money("expense"), sold=money("sell"),
                   sale_costs=money("sale_costs"), money_back=money("adjust"), opening_amounts=money("opening_amount"), stated_difference=money("stated_difference"),
                   without_price=sum(totals.without_price.values()))


class EntryCounts(BaseModel):
    """Entries with the platform, dates and search of the request, whatever type was asked for."""

    all: int
    buy: int
    sell: int
    expense: int
    adjust: int
    not_received: int = Field(description="Purchases with copies that did not come and for which no money back is recorded")
    unknown: int = Field(description="A date, a price or an exchange rate is missing")
    not_moved: int = Field(description="In the old list, whatever the filters: `GET /ledger/old-orders` shows what moving them does")


class EntriesOut(BaseModel):
    entries: List[EntryRow]
    total: int = Field(description="Entries that match")
    totals: List[CurrencyTotals]
    counts: EntryCounts
    platforms: List[str] = Field(description="Those in use")
    without_date: int = Field(description="Left out by `from` and `to` only because they have no date")

    @classmethod
    def of(cls, found: EntryList) -> "EntriesOut":
        return cls(entries=[EntryRow(**EntryRow.fields(entry)) for entry in found.entries], total=found.total, platforms=found.platforms,
                   totals=[CurrencyTotals.of(currency, totals) for currency, totals in sorted(found.totals.items(), key=lambda t: (t[0] != "EUR", t[0]))],
                   counts=EntryCounts(**{name: found.counts[name] for name in EntryCounts.model_fields}), without_date=found.without_date)


class TakenOut(BaseModel):
    """Copies of a sale or loss and where they came from."""

    lot_id: Optional[str]
    entry_id: Optional[str] = Field(description="The purchase or opening. null: nobody recorded one")
    origin: Optional[Literal["buy", "open", "adjust"]]
    date: Optional[str]
    quantity: int
    cost: Optional[str]

    @classmethod
    def of(cls, taken: Taken) -> "TakenOut":
        lot = taken.lot
        return cls(lot_id=lot and lot.id, entry_id=lot and lot.transaction_id, origin=lot and lot.origin, date=lot and lot.date,
                   quantity=taken.quantity, cost=eur(taken.cost))


class GoneOut(BaseModel):
    """What became of ordered copies that did not come, and money that came back for them."""

    entry_id: str
    reason: Literal["not_sent", "missing", "cancelled", "refund"]
    date: str
    copies: int = Field(description="0: only money")
    amount: Optional[str] = Field(description="That came back. null: nothing is recorded")
    currency: str
    note: str


class ChangedOut(BaseModel):
    """What a line was before the order was changed."""

    kind: Literal["changed", "replaced", "added", "amount"]
    date: str
    quantity: int
    was: Optional[ItemRef] = Field(description="What had been ordered")
    was_amount: Optional[str]
    amount: Optional[str] = Field(description="Of `amount`: by how much the line became dearer, or cheaper")
    note: str


class LineDetail(BaseModel):
    id: str
    item: Optional[ItemRef]
    label: str
    image_id: Optional[int]
    quantity: int
    amount: Optional[str]
    unit_amount: Optional[str] = Field(description="null: unknown, or the amount cannot be divided evenly")
    share_of_extras: Optional[str] = Field(description="Postage and fees less discounts, EUR. null: cannot be shared yet")
    reason: Optional[str]
    expected: int
    never_came: int
    taken_out: int
    link: Dict[str, str]
    sources: List[TakenOut]
    unknown_quantity: int
    collection: Optional[str]
    added_to_collection: bool
    gone: List[GoneOut] = Field(description="Purchases: by day")
    changes: List[ChangedOut] = Field(description="Purchases: what somebody changed about this line since it was ordered")
    removable: int = Field(description="Copies that `DELETE /purchases/{id}?remove_cards=true` looks for in the collection: put there by this order, not sold")
    in_stock: int = Field(description="Sealed copies of this line that the owner has: `DELETE /purchases/{id}` keeps them unless `remove_cards=true`")

    @classmethod
    def of(cls, line: EntryLine, currency: str, changes: OrderChanges) -> "LineDetail":
        even = line.amount is not None and line.quantity and line.amount % line.quantity == 0
        return cls(id=line.id, item=line.item, label=line.label, image_id=_image(line), quantity=line.quantity, amount=format_amount(line.amount, currency),
                   unit_amount=format_amount(line.amount // line.quantity, currency) if even else None, share_of_extras=eur(line.extras),
                   reason=line.reason, expected=line.expected, never_came=line.never_came, taken_out=line.taken_out, link=line.link, sources=[TakenOut.of(s) for s in line.sources],
                   unknown_quantity=line.unknown_quantity, collection=line.collection, added_to_collection=line.added, removable=line.removable, in_stock=line.in_stock,
                   gone=[GoneOut(**{**one._asdict(), "amount": format_amount(one.amount, one.currency)}) for one in line.gone],
                   changes=[ChangedOut(kind=one.kind, date=one.date, quantity=one.quantity, was=one.was and named(one.was), was_amount=format_amount(one.was_amount, currency),
                                       amount=format_amount(one.amount, currency), note=one.note) for one in changes.changes if one.line == line.id])


class UseOut(BaseModel):
    id: str
    type: Literal["sell", "adjust", "open"]
    date: str
    label: str
    copies: int
    reason: Optional[str]

    @classmethod
    def of(cls, use: Use) -> "UseOut":
        return cls(**use._asdict())


class ExtraDetail(BaseModel):
    kind: Literal["shipping", "fee", "discount", "other"]
    amount: str = Field(description="As the ledger holds it: positive costs you, negative brings in or saves money")
    note: str
    date: Optional[str] = Field(None, description="If it was not paid with the rest")


class MomentsOut(BaseModel):
    """When a purchase was ordered, paid, sent and arrived: a day, or a day with the time as the document prints it. null: not known."""

    ordered: Optional[str]
    paid: Optional[str]
    sent: Optional[str]
    arrived: Optional[str]
    tracking: Optional[str]
    days_until_sent: Optional[int] = Field(description="From the payment, or from the order if the payment is not known")
    days_in_transit: Optional[int]

    @classmethod
    def of(cls, moments: Moments) -> "MomentsOut":
        return cls(**moments.model_dump(), days_until_sent=days_until_sent(moments), days_in_transit=days_in_transit(moments))


class EntryDetail(EntryRow):
    revision: Optional[int] = Field(description="Send it back with a change")
    reference: Optional[str]
    note: str
    received_on: Optional[str]
    moments: Optional[MomentsOut] = Field(description="Purchases only")
    goes_into: Optional[str] = Field(description="Purchases with cards on their way: the collection that the import chose, if it still exists")
    seller_id: Optional[str] = Field(description="Purchases with a seller: for `GET /money/sellers/{id}`")
    fx_rate: Optional[str]
    fx_source: Optional[Literal["ecb", "hand", "typed"]] = Field(description="Of the exchange rate: the list (ECB, or entered there by hand), or typed "
                                                                             "for this entry. null: not known")
    fx_day: Optional[str] = Field(description="Day of a rate from the list; it can be before the entry")
    total_eur: Optional[str] = Field(description="With the rate of the day. null: no rate, or a price is missing")
    items: str = Field(description="Sum of the lines with a known amount")
    postage: str
    fees: str
    other_costs: str
    discounts: str
    postage_received: str
    extras: List[ExtraDetail]
    stated_total: Optional[str] = Field(description="The total somebody entered, if it is not `known`")
    stated_difference: Optional[str] = Field(description="stated_total less `known`: in no line, so the results do not have it")
    refunded: Optional[str] = Field(description="Purchases: what came back for it, on whatever day. null: some of it in another currency")
    line_list: List[LineDetail]
    collections: List[str]
    documents: List[str] = Field(description="Names of the PDFs, in the order of `GET /money/entries/{id}/documents/{number}`, counted from 0")
    prices_given: int = Field(description="Purchases: copies that were in the collection before its import and still have the price it gave them; `DELETE /purchases/{id}?restore_prices=true` takes it back")
    prices_changed: int = Field(description="Purchases: the same, but their price was changed since, so it stays")
    used_by: List[UseOut] = Field(description="Sales, losses and openings with copies of this purchase")
    taken_from: List[str] = Field(description="Sales and losses: what stays as it is if only this entry is changed or deleted")

    @classmethod
    def of(cls, entry: Entry, uses: List[Use], taken_from: List[str]) -> "EntryDetail":
        def money(minor: Optional[int]) -> Optional[str]:
            return format_amount(minor, entry.currency)

        tx = entry.transaction
        rate = tx.fx_rate if tx else None
        return cls(
            **EntryRow.fields(entry), revision=tx.revision if tx else mark_of(entry.order) if entry.order else None, reference=entry.reference, note=entry.note, received_on=entry.received_on,
            goes_into=entry.goes_into,
            seller_id=seller_id(entry.platform, entry.counterparty) if entry.type == "buy" and entry.counterparty.strip() else None,
            moments=MomentsOut.of(entry.moments) if entry.type == "buy" else None,
            fx_rate=rate, fx_source=tx.fx_source if tx else None, fx_day=tx.fx_day if tx else None, total_eur=None if entry.total is None else eur(convert(entry.total, entry.currency, rate)),
            items=money(sum(line.amount or 0 for line in entry.lines)), postage=money(entry.postage), fees=money(entry.fees), other_costs=money(entry.other),
            discounts=money(entry.discounts), postage_received=money(entry.postage_received),
            extras=[ExtraDetail(kind=e.kind, amount=money(e.amount), note=e.note, date=e.date) for e in tx.extras] if tx else [
                ExtraDetail(kind=kind, amount=money(amount), note="") for kind, amount in (("shipping", entry.postage), ("fee", entry.fees)) if amount],
            stated_total=money(entry.stated), stated_difference=None if entry.stated is None else money(entry.stated - entry.known),
            refunded=money(entry.refunded),
            line_list=[LineDetail.of(line, entry.currency, entry.changes) for line in entry.lines], collections=entry.collections,
            documents=[shown_name(name, entry.id) for name in entry.documents], prices_given=entry.prices_given, prices_changed=entry.prices_changed, used_by=[UseOut.of(use) for use in uses], taken_from=taken_from)


class EntryChange(ChangeOut):
    entry: EntryDetail
    added: int = Field(0, description="Cards that went into a collection with it")


class EntryInput(TransactionInput):
    """The whole entry, as the page shows it."""

    lines: List[LineInput] = Field(max_length=5000, description="At least one. Only an old order that never had items may stay without; "
                                                                "it then stays a note that counts nowhere")
    received_on: Optional[date_type] = Field(None, description="Purchases: when it arrived")
    moments: Optional[Moments] = Field(None, description="Purchases: when it was ordered, paid, sent and arrived, and the tracking code, all as they are "
                                                         "to be. Without it they stay; the day of the entry and `received_on` count either way")
    stated_total: Optional[Amount] = Field(None, description="Purchases: a total that is not the sum of the parts. Leave the field out if nobody "
                                                             "touched it; null takes it away")


class OrderChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: OrderWanted
    changes: List[OrderChange] = Field(min_length=1, max_length=MAX_CHANGES, description="In this order; each sees what the ones before it did")
    answers: Dict[str, str] = Field(default_factory=dict, max_length=MAX_CHANGES * 4, description="To the `questions` of the answer before: {question id: choice id}")
    token: Optional[str] = Field(None, max_length=100, description="Of the preview the person agreed to. Without it nothing is saved")


class QuestionChoice(BaseModel):
    id: str
    words: str


class QuestionOut(BaseModel):
    id: str
    change: Optional[int] = Field(description="Which of `changes`, counted from 0. null: the order, or all of them")
    words: str
    choices: List[QuestionChoice]


class ChangeStep(BaseModel):
    change: int
    words: List[str] = Field(description="What it does to the order, the collection and the money")


class OrderPreview(BaseModel):
    """What the changes do, in words. `token` null: answer the questions first."""

    entry_id: Optional[str]
    title: str
    steps: List[ChangeStep]
    questions: List[QuestionOut]
    warnings: List[str]
    currency: str
    original_total: Optional[str] = Field(description="As the document says it")
    total_before: Optional[str]
    total: Optional[str]
    refunded: Optional[str] = Field(description="What came back, also before")
    paid: Optional[str] = Field(description="`total` less `refunded`")
    token: Optional[str]

    @classmethod
    def of(cls, found: Preview) -> "OrderPreview":
        amounts = {name: format_amount(getattr(found, name), found.currency) for name in ("original_total", "total_before", "total", "refunded", "paid")}
        return cls(entry_id=found.order_id, title=found.title, steps=[ChangeStep(change=s.change, words=s.words) for s in found.steps],
                   questions=[QuestionOut(id=q.id, change=q.change, words=q.words, choices=[QuestionChoice(**c._asdict()) for c in q.choices]) for q in found.questions],
                   warnings=found.warnings, currency=found.currency, token=found.token, **amounts)


class OrderChangeOut(BaseModel):
    """`saved` false: only looked at, see `preview`."""

    saved: bool
    preview: Optional[OrderPreview]
    result: Optional[EntryChange]


class ArrivedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    received_on: date_type
    lines: Optional[Dict[str, int]] = Field(None, description="Line id -> copies that arrived; default: everything")
    collection: Optional[CollectionFile] = Field(None, max_length=200, description=(
        "The cards that arrived go there too, as one operation with one undo; `goes_into` of the entry says where the import meant them to. "
        "Without it they only count as received"))


class SaleChoiceOut(BaseModel):
    lot_id: str
    origin: Literal["buy", "open", "adjust"]
    date: str
    bought_from: str
    available: int
    cost: Optional[str] = Field(description="Of the copies asked for, or of as many as there are, EUR")
    result: Optional[str] = Field(description="After fees and postage; null: the cost or the price is unknown, or there are too few copies")


class StackOut(BaseModel):
    """What `apply_to.entries` of a sale takes."""

    quantity: int
    condition: str
    language: str
    first_edition: bool
    storage: Optional[str]
    position: Optional[str]


class SaleOptionsOut(BaseModel):
    choices: List[SaleChoiceOut] = Field(description="Oldest first; without a choice the ledger takes them in this order")
    on_the_way: int = Field(description="Copies that were ordered and have not arrived; they cannot be sold yet")
    stacks: List[StackOut] = Field(description="Where such copies lie in `collection`")

    @classmethod
    def of(cls, found: SaleOptions) -> "SaleOptionsOut":
        return cls(on_the_way=found.on_the_way, choices=[
            SaleChoiceOut(lot_id=c.lot.id, origin=c.lot.origin, date=c.lot.date, bought_from=c.bought_from, available=c.available, cost=eur(c.cost), result=eur(c.result))
            for c in found.choices], stacks=[StackOut(quantity=s.quantity, condition=s.condition, language=s.language, first_edition=s.first_edition,
                                                      storage=s.storage_location, position=s.storage_position) for s in found.stacks])




class SellerSpent(BaseModel):
    """In one currency. Amounts of two currencies are never added up."""

    currency: str
    amount: str = Field(description="Sum of what is known, less what came back")
    without_price: int = Field(description="Orders of which a price is missing: the sum is then not all of it")


class SellerOut(BaseModel):
    id: str
    platform: str
    name: str
    names: List[str] = Field(description="As written on the orders; several if they were joined")
    orders: int
    copies: int
    spent: List[SellerSpent]
    first_order: Optional[str]
    last_order: Optional[str]
    days_until_sent: Optional[int] = Field(description="Usually, from the payment. null: not known for any order")
    days_until_sent_of: int = Field(description="From how many orders")
    days_in_transit: Optional[int]
    days_in_transit_of: int
    not_received: int = Field(description="Copies that are missing, were not sent or were cancelled, or for which something else was sent")
    on_the_way: int

    @classmethod
    def of(cls, seller: Seller) -> "SellerOut":
        (sent, sent_of), (transit, transit_of), days = seller.usual("sent"), seller.usual("transit"), seller.days
        return cls(id=seller.id, platform=seller.platform, name=seller.name, names=seller.names, orders=len(seller.orders), copies=seller.copies,
                   spent=[SellerSpent(currency=currency, amount=format_amount(known, currency) or "", without_price=missing)
                          for currency, (known, missing) in sorted(seller.spent.items(), key=lambda t: (t[0] != "EUR", t[0]))],
                   first_order=days[0] if days else None, last_order=days[-1] if days else None, days_until_sent=sent, days_until_sent_of=sent_of,
                   days_in_transit=transit, days_in_transit_of=transit_of, not_received=seller.not_received, on_the_way=seller.on_the_way)


class SellersOut(BaseModel):
    sellers: List[SellerOut]
    alike: List[List[str]] = Field(description="Groups of ids whose names differ only in how they are written. Nothing is joined by itself")
    orders_without_seller: int

    @classmethod
    def of(cls, found: SellerList) -> "SellersOut":
        return cls(sellers=[SellerOut.of(seller) for seller in found.sellers], alike=[[seller.id for seller in group] for group in found.alike],
                   orders_without_seller=found.without_name)


class SellerGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sellers: List[str] = Field(min_length=2, max_length=50, description="Ids, all of one platform")


class SellerJoin(SellerGroup):
    name: Optional[str] = Field(None, max_length=200, description="Which of the names is shown; without it that with the most orders")


class SellerChange(ChangeOut):
    sellers: SellersOut
