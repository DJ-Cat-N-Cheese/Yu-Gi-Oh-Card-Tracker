"""What saving a draft would do, row by row, computed from the draft and the present state.

Pure functions. Nothing here is stored: whenever collection, products or purchases change,
the next look at the draft shows the new result, and ``base`` changes with it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

from src.core import rarities
from src.core.models import Collection, CollectionEntry, StorageDefinition, language_key
from src.core.stack_cost import MAX_STACK, TOO_MANY, entry_cost
from src.services.import_drafts.model import ORDERS, Draft, Row
from src.services.import_drafts.reader import product_type
from src.services.import_drafts.stacks import (WORDS, RateBasis, StackKey, UsedRate, differences, euros, fill_in, kept_values, other_values, partly_said, rate_of,
                                               replaced, slot, without_rate)
from src.services.ledger.model import ItemRef
from src.services.ledger.money import BASE_CURRENCY, MoneyError, portion, split
from src.services.sealed.products import ProductInput, SealedProduct
from src.services.sealed.yugioh import GAME, CardInput

Status = Literal["new", "adds_to_existing", "changes", "skipped", "needs_decision", "unread", "saved"]
STATUSES = ("new", "adds_to_existing", "changes", "skipped", "needs_decision", "unread", "saved")
UNRESOLVED = ("needs_decision", "unread")


Spot = Tuple[Optional[str], Optional[str], int]  # storage, slot (None: there is only one stack; "": the one without a slot), copies


@dataclass
class RowPlan:
    row: Row
    status: Status
    reason: str
    storage: Optional[str] = None  # where the copies go, after defaults and mapping
    before: Optional[int] = None  # copies in the stack (or sealed in stock) before and after
    after: Optional[int] = None
    item: Optional[ItemRef] = None
    product: Optional[SealedProduct] = None
    products: List[SealedProduct] = field(default_factory=list)  # alternatives
    extras: Optional[int] = None  # this row's share of shipping and fees
    rates: Dict[str, UsedRate] = field(default_factory=dict)  # "unit" and "market", if they are in another currency
    equal: List[int] = field(default_factory=list)  # other open rows with the very same question
    # Cards only, of the copies that came:
    found: int = 0  # so many are in the collection; copies that a row before stands for do not count again
    unpriced: int = 0  # of those, nobody has said what they cost
    similar: int = 0  # if some were not found: copies of the same printing in another condition, language, edition or storage
    places: List[Tuple[Optional[str], int]] = field(default_factory=list)  # storage and copies of ``found``
    choose: List[Spot] = field(default_factory=list)  # the rest has a price and can be in one of these
    others: List[Spot] = field(default_factory=list)  # one place was taken because it has just as many; these have some too
    take: Dict[int, Tuple[int, int]] = field(default_factory=dict)  # by ``id`` of an entry: copies without and with a price
    replaces: int = 0  # so many get another price if prices are replaced
    there: int = 0  # they are not added: they get their price and date
    added: int = 0  # these go into the collection
    refund_share: Optional[int] = None  # what the copies that never arrived cost, as a suggestion
    code: Optional[str] = None  # see :func:`reason_code`

    @property
    def cost(self) -> Optional[int]:
        return None if self.row.line_amount is None else self.row.line_amount + (self.extras or 0)


@dataclass
class Present:
    """How many cards of an order the collection has already, for the question whether they are the same ones."""

    copies: int = 0  # cards of the order that came
    found: int = 0
    unpriced: int = 0  # of ``found``, without a price
    rows: int = 0  # with at least one copy that was found
    replaces: int = 0  # copies whose price ``overwrite_prices`` replaces
    unclear: int = 0  # rows where somebody has to say which copies are meant before their price is replaced


@dataclass
class Money:
    articles: int = 0  # every row with a price, left-out rows included
    unknown_price_rows: int = 0
    other_currency_rows: int = 0  # not in the sums, which are in the currency of the order
    extras: int = 0  # shipping and fees
    others: int = 0  # tips and other amounts
    total: int = 0
    ordered_total: Optional[int] = None  # before anything was changed; None: a price is missing
    left_out: int = 0
    not_received: int = 0
    refunded: int = 0
    adds_up: Optional[bool] = None  # None: the document states no totals
    difference: Optional[int] = None  # stated - calculated


@dataclass
class RateUse:
    """The prices of one currency that are converted for the same reason. ``eur`` and ``day``: if all have the same."""

    currency: str
    basis: RateBasis  # see ``stacks.UsedRate``
    prices: int
    eur: Optional[str]
    day: Optional[str]


@dataclass
class Saves:
    """Exactly what saving does, for the button. Accessories and copies on their way are never in ``copies``."""

    copies: int = 0  # cards and sealed products that will be owned afterwards and were not before
    cards: int = 0
    sealed: int = 0
    removed: int = 0  # cards taken out (replace, subtract)
    removed_stacks: int = 0  # from how many stacks; ``Plan.removals`` names them
    expected: int = 0  # ordered copies recorded as still on their way
    prices: int = 0  # stacks whose price or date is set; when everything is replaced: whose values change
    new_prices: int = 0  # copies whose purchase price becomes another one, or that get their first
    kept_storages: int = 0  # replace: storages the source does not name; they stay, without cards
    lost_prices: Dict[str, int] = field(default_factory=dict)  # by currency: prices that stay empty without an exchange rate
    rates: List[RateUse] = field(default_factory=list)  # how prices in other currencies become euro
    accessories: int = 0  # recorded with the purchase only
    new_products: int = 0
    new_storages: int = 0
    purchase: bool = False
    open_rows: int = 0  # rows without a decision: not saved
    left_out: int = 0  # rows the owner left out


@dataclass
class Removal:
    """A stack that holds fewer copies after saving, whether a row names it or not."""

    card_id: int
    variant_id: str
    name: str
    set_code: str
    rarity: str
    condition: str
    language: str
    first_edition: bool
    storage: Optional[str]
    before: int
    after: int


@dataclass
class Plan:
    rows: List[RowPlan]
    counts: Dict[str, int]
    kinds: Dict[str, int]
    saves: Saves
    money: Money
    copies_before: int
    copies_after: int
    new_storages: List[str]
    warnings: List[str]
    block_reason: Optional[str]
    duplicate_of: Optional[str]
    base: str
    removals: List[Removal] = field(default_factory=list)
    present: Present = field(default_factory=Present)
    duplicate_day: Optional[str] = None
    new_dates: Dict[str, str] = field(default_factory=dict)  # what the order that is there already does not know yet
    # replace and prices_only: what each stack holds afterwards. No entry: it is not touched, or with replace it goes.
    stacks: Dict[StackKey, List[CollectionEntry]] = field(default_factory=dict)
    known_again: Optional[str] = None  # the order was deleted, and its cards are still there: in words


@dataclass
class State:
    """What the plan depends on besides the draft."""

    collection: Optional[Collection] = None
    collection_problem: Optional[str] = None
    products: Dict[str, SealedProduct] = field(default_factory=dict)
    sealed_stock: Dict[Tuple[str, Optional[str]], int] = field(default_factory=dict)  # without copies on their way
    duplicate_of: Optional[str] = None
    duplicate_day: Optional[str] = None  # recognised without its number
    saved_before: bool = False  # the same file was saved by another import
    known_again: Optional[str] = None  # it was deleted since, and its cards are still there: in words
    new_dates: Dict[str, str] = field(default_factory=dict)
    # Per printing ("card/variant"), for an order whose cards are there already:
    owned: Dict[str, int] = field(default_factory=dict)  # copies in all collections
    bought: Dict[str, int] = field(default_factory=dict)  # those the ledger knows the origin of


def normal(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", name.lower()))


def find_products(row: Row, products: Iterable[SealedProduct]) -> Tuple[Optional[SealedProduct], List[SealedProduct]]:
    """(the one product with exactly this name, others that could be meant). A type that
    contradicts the document is never chosen automatically."""
    wanted, words, kind = normal(row.name), set(normal(row.name).split()), product_type(row)
    exact, scored = [], []
    for product in products:
        name = normal(product.name)
        if name == wanted:
            exact.append(product)
        theirs = set(name.split())
        score = len(words & theirs) / (len(words | theirs) or 1) + (0.3 if row.code and row.code in product.set_codes else 0)
        if score >= 0.4:
            scored.append((-score, product.name, product.id, product))
    chosen = exact[0] if len(exact) == 1 and kind in ("other", exact[0].type) else None
    return chosen, [entry[3] for entry in sorted(scored, key=lambda e: e[:3])[:10]]


def proposed_product(row: Row) -> ProductInput:
    """A product to create from the line. Its contents stay open; they are asked for when it is opened."""
    return ProductInput(name=(row.name.strip() or row.source_text.strip() or "Unnamed")[:200], type=product_type(row), set_codes=[row.code] if row.code else [])


def question_of(row: Row) -> Optional[Tuple[Any, ...]]:
    """What is open about the printing of a row: the same for rows that one answer can count for."""
    if row.kind != "card" or row.printing is not None or not row.alternatives or row.saved or row.excluded:
        return None
    return (row.language, row.version_hint, row.code, row.problem, *(p.variant_id for p in row.alternatives))


def card_input(row: Row) -> CardInput:
    p = row.printing
    return CardInput(card_id=p.card_id, variant_id=p.variant_id, name=p.name or row.name, set_code=p.set_code, rarity=p.rarity,
                     image_id=p.image_id, language=row.language, condition=row.condition, first_edition=row.first_edition)


def _list(names: List[str]) -> str:
    text = " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))
    return text[:1].upper() + text[1:]


def definition_of(row: Row) -> Optional[StorageDefinition]:
    """How a file describes a storage. ``None``: its text was cut because it is very long."""
    try:
        return StorageDefinition(**{**json.loads(row.source_text), "name": row.storage})
    except (ValueError, TypeError):
        return None


def _count(number: int, one: str = "copy", many: str = "copies") -> str:
    return f"{number} {one if number == 1 else many}"


class _Planner:
    def __init__(self, draft: Draft, state: State) -> None:
        self.draft, self.state, self.options = draft, state, draft.options
        self.stacks: Dict[StackKey, int] = Counter()
        self.new_prices = 0  # copies that get a price as a part of their stack
        self.parts: set = set()  # the stacks of these
        self.prices: Dict[StackKey, List[Any]] = defaultdict(list)
        self.stack_rows: Dict[StackKey, List[RowPlan]] = defaultdict(list)  # replace and prices_only: one result per stack
        self.entries: Dict[StackKey, List[CollectionEntry]] = defaultdict(list)  # as they are now; shared, never changed
        self.after: Dict[StackKey, List[CollectionEntry]] = {}  # the same, as they will be
        self.alike: Dict[Tuple[Any, ...], List[StackKey]] = defaultdict(list)  # the same copies, whatever the storage
        self.printed: Dict[Tuple[Any, ...], List[StackKey]] = defaultdict(list)  # the same printing
        self.kept: Dict[Tuple[int, str, str, int], List[str]] = defaultdict(list)
        self.places: Dict[int, List[StackKey]] = {}  # prices_only: the stacks of each row
        self.revalued: Dict[StackKey, List[str]] = {}
        self.claims: Dict[bool, Dict[Tuple[int, bool], int]] = {False: Counter(), True: Counter()}  # copies that rows stand for; True: of rows that say it
        self.new_copies: Dict[str, int] = Counter()  # rows of an order so far, by printing
        self.definitions: Dict[str, StorageDefinition] = {}
        self.storages: set = set()
        self.names: Dict[Tuple[int, str], Tuple[str, str, str]] = {}
        if state.collection is not None:
            self.definitions = {s.name: s for s in state.collection.storage_definitions}
            self.storages = set(self.definitions)
            for card in state.collection.cards:
                for variant in card.variants:
                    self.names[card.card_id, variant.variant_id] = card.name, variant.set_code, variant.rarity
                    if state.known_again and variant.image_id and variant.set_code and variant.rarity:
                        self.kept[card.card_id, variant.set_code.upper(), rarities.key(variant.rarity), variant.image_id].append(variant.variant_id)
                    for entry in variant.entries:
                        key = (card.card_id, variant.variant_id, entry.condition, language_key(entry.language), entry.first_edition,
                               entry.storage_location or None)
                        self.stacks[key] += entry.quantity
                        self.prices[key].append([entry.purchase_price, entry.market_value, entry.quantity, entry.purchase_date,
                                                 entry.priced_quantity, entry.storage_position, entry.scanned_at])
                        if not self.entries[key]:
                            self.alike[key[:5]].append(key)
                            self.printed[key[:2]].append(key)
                        self.entries[key].append(entry)
        self.before = dict(self.stacks)
        self.sealed = dict(state.sealed_stock)
        self.replaced: Dict[StackKey, int] = Counter()
        self.listed_storages: set = set()  # defined in the file itself
        self.unknown_storages: Dict[str, None] = {}

    def storage(self, row: Row, adds: bool = False) -> Tuple[Optional[str], Optional[str]]:
        """(storage, problem). ``adds``: copies of the row go there in any mode."""
        name = row.storage or self.options.default_storage
        if not name or name in self.storages or (self.options.mode in ("subtract", "prices_only") and not adds):
            return name or None, None  # these modes only touch copies that exist
        policy = self.options.missing_storages
        if policy == "create" or name in self.listed_storages:
            return name, None
        self.unknown_storages[name] = None
        if policy == "unassigned":
            return None, None
        if policy == "map" and name in self.options.storage_map:
            target = self.options.storage_map[name]
            if target is None or target in self.storages or target == name:  # its own name: create it
                return target, None
            return None, f"The storage {target} does not exist."
        return None, f"The storage {name} does not exist; choose where these copies go."

    def touched(self) -> List[Any]:
        """Every stack that saving adds to, lowers, removes or prices, with what it holds now. If any of this
        changes meanwhile, what the owner saw is no longer what saving would do."""
        after = self.replaced if self.options.mode == "replace" else self.stacks
        priced = self.stack_rows if self.options.mode in ("add", "prices_only") else ()
        keys = {key for key in {**self.before, **after} if self.before.get(key, 0) != after.get(key, 0)} | set(priced) \
            | (set(self.replaced) if self.options.mode == "replace" else set())
        return sorted(([list(key), self.before.get(key, 0), after.get(key, 0), self.prices.get(key, [])] for key in keys), key=repr)

    def removals(self) -> List[Removal]:
        after = self.replaced if self.options.mode == "replace" else self.stacks
        return sorted((Removal(key[0], key[1], *self.names[key[:2]], *key[2:], count, after.get(key, 0))
                       for key, count in self.before.items() if after.get(key, 0) < count),
                      key=lambda r: (r.name.lower(), r.set_code, r.rarity, r.storage or "", r.condition, r.language, r.first_edition))

    def date(self, row: Row) -> Optional[str]:
        """The day the copies were bought, if the file says it."""
        return row.purchase_date or self.draft.order.date

    def left(self, row: Row) -> Optional[str]:
        """What happened to copies that never arrived, in words."""
        parts = [f"{getattr(row, field)} {word}" for field, word in
                 (("missing", "missing"), ("not_sent", "not sent"), ("cancelled", "cancelled")) if getattr(row, field)]
        return f"{_count(row.arrived)} of {row.quantity} arrived ({', '.join(parts)})." if parts else None

    def plan(self, row: Row) -> RowPlan:
        if row.saved:
            return RowPlan(row, "saved", "Saved.")
        if row.excluded:
            return RowPlan(row, "skipped", self.left_out(row))
        if row.kind == "unread":
            return RowPlan(row, "unread", row.problem)
        if row.kind == "storage":
            if self.options.mode in ("subtract", "prices_only"):
                return RowPlan(row, "skipped", "Storages are not needed for this.")
            exists = row.storage in self.storages
            self.listed_storages.add(row.storage)
            if exists and self.options.mode == "replace" and definition_of(row) not in (None, self.definitions.get(row.storage or "")):
                return RowPlan(row, "changes", "Its layout becomes that of the file.")
            return RowPlan(row, "skipped" if exists else "new", "This storage exists already." if exists else "New storage.")
        if row.quantity < 1:
            return RowPlan(row, "needs_decision", "Enter how many copies.")
        return self.card(row) if row.kind == "card" else self.sealed_product(row) if row.kind == "sealed" else self.accessory(row)

    def left_out(self, row: Row) -> str:
        if self.options.mode != "replace" or row.kind not in ("card", "unread"):
            return "Left out by you."
        if row.printing is None:
            return "Left out by you; copies of this card that no other row names will be removed."
        return "Left out by you."  # ``settle`` says what happens to its stack

    @staticmethod
    def key(row: Row, storage: Optional[str]) -> StackKey:
        p = row.printing
        return p.card_id, p.variant_id, row.condition or "Near Mint", row.language or "EN", row.first_edition, storage

    def settle(self, plans: Iterable[RowPlan]) -> None:
        """Rows about the same stack get one common result, once all of them are known."""
        plans = list(plans)
        if self.options.mode in ("add", "prices_only"):
            # Rows that name their copies share them. Any other row speaks for the whole stack.
            for rows in self.stack_rows.values():
                whole = [plan for plan in rows if not self.names_copies(plan.row)]
                if not whole:
                    continue
                if len(whole) < len(rows):
                    for plan in rows:
                        plan.status = "needs_decision"
                        plan.reason = "One row says how many of these copies are meant and another speaks for all of them; say it for both, or leave one out."
                    continue
                for said in ({p.row.unit_amount for p in rows}, {p.row.market_amount for p in rows}, {self.date(p.row) for p in rows}):
                    if len(said - {None}) > 1:
                        for plan in rows:
                            plan.status = "needs_decision"
                            plan.reason = f"{len(rows)} rows give different prices or dates for the same copies; leave out all but one."
            for plan in plans:
                if plan.row.id in self.places and plan.status != "needs_decision":
                    self.fill_in(plan)
        elif self.options.mode == "replace":
            for key, rows in self.stack_rows.items():
                before, after = self.before.get(key, 0), self.replaced.get(key, 0)
                present = self.entries.get(key, [])
                if after > max(before, MAX_STACK):
                    for plan in rows:  # ``limit`` says so
                        plan.status = "new"
                    continue
                self.after[key] = replaced(self.draft, present, [p.row for p in rows], key[5])
                values = other_values(present, self.after[key]) if before and after else []
                stays = kept_values(self.draft, present, [p.row for p in rows]) if before and after else []
                partly = partly_said(self.draft, [p.row for p in rows], stays)
                nowhere = [WORDS[name] for name in stays if name not in partly]
                if values:
                    self.revalued[key] = values
                where = f" in {key[5]}" if key[5] else ""
                together = f" {len(rows)} rows together." if len(rows) > 1 else ""
                for plan in rows:
                    plan.before, plan.after = before, after
                    plan.status = "changes" if values else "skipped" if before == after else "changes" if before else "new"
                    says = [f"{before} becomes {after}{where}." if before else f"New{where}."] if before != after else []
                    says += [f"{_list(values)} as in the file."] if values else []
                    says += [f"{_list(nowhere)} not said, so kept."] if nowhere else []
                    says += [f"Not every row has a {WORDS[name]}, so the old one is kept." for name in partly]
                    plan.reason = (" ".join(says) or "Stays as it is.") + together
                    if before and not after:
                        plan.reason = f"{_count(before)}{where} will be removed."
                    plan.reason = " ".join(filter(None, [self.left(plan.row), plan.reason]))
            for plan in plans:
                if plan.row.excluded and plan.row.printing is not None and plan.row.kind == "card":
                    known = dict(self.unknown_storages)
                    key = self.key(plan.row, self.storage(plan.row)[0])
                    self.unknown_storages = known  # a row left out asks no question about its storage
                    before, after = self.before.get(key, 0), self.replaced.get(key, 0)
                    if before and after < before:
                        plan.before, plan.after = before, after
                        where = f" in {key[5]}" if key[5] else ""
                        plan.reason = f"Left out by you; {_count(before - after)}{where} will be removed."

    def limit(self, plans: Iterable[RowPlan]) -> None:
        """Rows that would make a stack larger than one can be."""
        now = self.replaced if self.options.mode == "replace" else self.stacks
        for plan in plans:
            if plan.item is None or plan.status not in SAVED or plan.row.printing is None:
                continue
            key = self.key(plan.row, plan.storage)
            if now.get(key, 0) > max(self.before.get(key, 0), MAX_STACK):
                plan.status, plan.reason = "needs_decision", TOO_MANY

    def there(self, row: Row) -> int:
        """How many copies of the row are in the collection already, by what somebody said."""
        said = row.there if row.there is not None else row.arrived if self.options.mode == "prices_only" else 0
        return min(said, row.arrived) if self.options.mode in ("add", "prices_only") else 0

    def names_copies(self, row: Row) -> bool:
        """Whether the price is about so many copies, and not about each one that is there."""
        return self.options.record_purchase or row.there is not None or row.priced_quantity is not None

    def spot(self, key: StackKey, entry: CollectionEntry) -> Tuple[Optional[str], Optional[str]]:
        return key[5], None if len(self.entries[key]) == 1 else slot(entry) or ""

    def same_copies(self, row: Row) -> List[StackKey]:
        wanted, p = self.key(row, None)[:5], row.printing
        # A re-import can name the same kept printing by a new internal id. Only a unique
        # match including the artwork is safe. The stack itself keeps its original id.
        if self.state.known_again and wanted[:2] not in self.names and p.image_id:
            matches = self.kept.get((p.card_id, p.set_code.upper(), rarities.key(p.rarity), p.image_id), [])
            if len(matches) == 1:
                wanted = (p.card_id, matches[0], *wanted[2:])
        return [key for key in self.alike[wanted] if row.storage in (None, key[5]) and self.before.get(key)]

    def look(self, row: Row, out: RowPlan) -> None:
        """Which of its copies are there: first those without a price, then those that have one. Exactly these get the price
        of a purchase, so what is shown is what is saved. If the ones with a price could be several, somebody has to say it."""
        left, claims = out.there or row.arrived, self.claims[bool(out.there)]
        keys, price = self.same_copies(row), euros(self.draft, row, "unit")
        places: Dict[StackKey, int] = Counter()

        def free(entry: CollectionEntry, priced: bool) -> int:
            cost = entry_cost(entry).priced
            return (cost if priced else entry.quantity - cost) - claims[id(entry), priced]

        stacks = [(key, entry) for key in keys for entry in self.entries[key]]

        def take(among: List[Tuple[StackKey, CollectionEntry]], priced: bool) -> int:
            missing = left
            for key, entry in among:
                count = min(missing, free(entry, priced))
                claims[id(entry), priced] += count
                missing, places[key] = missing - count, places[key] + count
                if out.there and count:
                    took = out.take.get(id(entry), (0, 0))
                    out.take[id(entry)] = (took[0], took[1] + count) if priced else (count, took[1])
            return missing

        whole, left = left, take(stacks, False)
        out.unpriced = whole - left
        for place in row.place or ():  # said by a person: of those that have a price, the ones there
            left = take([(key, entry) for key, entry in stacks if key[5] == place.storage and place.position in (None, slot(entry) or "")], True)
        others: Dict[Tuple[Optional[str], Optional[str]], int] = Counter()
        for key, entry in stacks:
            others[self.spot(key, entry)] += free(entry, True)
        others = {spot: count for spot, count in others.items() if count}
        exact = [spot for spot, count in others.items() if count == left]
        if left and others:
            if sum(others.values()) <= left or len(others) == 1:
                left = take(stacks, True)
            elif len(exact) == 1:
                left = take([one for one in stacks if self.spot(*one) == exact[0]], True)
                out.others = [(*spot, count) for spot, count in others.items() if spot != exact[0]]
            else:
                out.choose, left = [(*spot, count) for spot, count in others.items()], 0
        if row.priced_quantity is not None and out.there:  # its price covers only some: copies that have one count first
            covered, taken = row.part(out.there).priced, dict(out.take)
            for one, (_, has) in taken.items():
                out.take[one] = 0, min(has, covered)
                covered -= out.take[one][1]
            for one, (empty, _) in taken.items():
                out.take[one] = min(empty, covered), out.take[one][1]
                covered -= out.take[one][0]
        if price is not None:
            out.replaces = sum(out.take.get(id(entry), (0, 0))[1] for _, entry in stacks if entry_cost(entry).unit != price)
        out.found = whole - left
        out.places = [(key[5], count) for key, count in places.items() if count]
        if left:
            out.similar = sum(self.before[key] for key in self.printed[self.key(row, None)[:2]] if key not in keys)

    def too_few(self, key: StackKey, wanted: int) -> str:
        """Not enough of them where the row takes from: says where the others lie."""
        storage, others = key[5], Counter()
        for other in self.alike[key[:5]]:
            if other[5] != storage:
                others[other[5]] += self.stacks.get(other, 0)
        others = +others  # only places that hold some
        where = f" in {storage}" if storage else " without a storage" if others else ""
        said = f"Only {_count(self.stacks.get(key, 0))}{where}, not {wanted}."
        if not others:
            return said
        places = [f"{_count(count)} {f'in {name}' if name else 'without a storage'}" for name, count in sorted(others.items(), key=lambda one: one[0] or "")]
        return f"{said} {'In storages' if not storage else 'Elsewhere'}: {', '.join(places)}."

    def add_rest(self, row: Row, out: RowPlan, key: StackKey) -> RowPlan:
        """The copies that are not there yet, besides those that only get their price."""
        out.added = row.arrived - out.there if self.options.arrived else 0
        out.storage, before = key[5], self.stacks.get(key, 0)
        self.stacks[key] = before + out.added
        out.after = (out.before or 0) + out.added
        if row.id not in self.places:
            out.status = "adds_to_existing" if before else "new"
        out.reason = f"Adds {_count(out.added)}{f' in {key[5]}' if key[5] else ''}."
        return out

    def priced(self, row: Row, out: RowPlan) -> RowPlan:
        """The copies a row gives a price to: in the storage it names, otherwise wherever they are."""
        row = row.part(out.there)
        where, bought = f" in {row.storage}" if row.storage else "", self.options.record_purchase
        found = self.same_copies(row)
        out.storage, out.before = row.storage, sum(self.before[key] for key in found)
        out.after = out.before
        twice = self.known(row, out.item.identity[2]) if bought and out.item is not None else None
        if twice:
            out.status, out.reason = "needs_decision", twice
        elif not found:
            out.status, out.reason = "skipped", (f"Not found{where}. Only the purchase is recorded." if bought else
                                                 f"You have no such copy{where}, so there is nothing to price.")
        elif row.unit_amount is None and row.market_amount is None and self.date(row) is None:
            out.status, out.reason = "skipped", "The file gives no price."
        else:
            out.status, self.places[row.id] = "changes", found
            for key in found:
                self.stack_rows[key].append(out)
        return out  # ``settle`` says the rest

    def known(self, row: Row, printing: str) -> Optional[str]:
        """Copies whose purchase is recorded already must not be paid for a second time."""
        there, known = self.state.owned.get(printing, 0), self.state.bought.get(printing, 0)
        if known and row.arrived > max(0, there - known) - self.new_copies[printing]:
            return (f"What {known} of your {_count(there)} cost is recorded already. " if known < there else
                    f"What your {_count(there)} cost is recorded already. ") + "Leave this row out, or undo that entry first."
        self.new_copies[printing] += row.arrived
        return None

    def fill_in(self, plan: RowPlan) -> None:
        """Say what a row sets, and keep it for saving."""
        row, keys, bought = plan.row.part(plan.there), self.places[plan.row.id], self.names_copies(plan.row)
        copies = {key: self.after.get(key) or [entry.model_copy() for entry in self.entries[key]] for key in keys}
        now = [entry for key in keys for entry in self.entries[key]]
        done = fill_in(self.draft, row, [entry for entries in copies.values() for entry in entries], now, [plan.take.get(id(entry), (0, 0)) for entry in now] if bought else None)
        found = f"{plan.found} of {_count(row.arrived)} found. " if bought and plan.found < row.arrived else ""
        no_day = f" {'The others get no date' if done.date else 'No date'}: equal copies in one place share one." if done.not_dated else ""
        if bought and row.unit_amount is not None:
            self.new_prices += done.price
            self.parts.update(keys)
        if bought and plan.choose and self.options.overwrite_prices:
            no_day = f" The price of {_count(row.priced - sum(map(sum, plan.take.values())))} is kept: choose which ones are meant.{no_day}"
        if not done.price and not done.date:
            plan.status = "skipped" if not plan.added else plan.status
            says = plan.reason
            plan.reason = found + ("The price stays empty without a rate." if without_rate(self.draft, row, "unit") else
                                   "A price is recorded already and is kept." if row.unit_amount is not None else "" if no_day else
                                   "A date is recorded already and is kept.") + no_day
            plan.reason = " ".join(filter(None, [plan.reason.strip(), says]))
            return
        where = f" in {keys[0][5]}" if len(keys) == 1 and keys[0][5] else ""
        sets = f"price and date of {_count(done.price)}" if done.price == done.date else \
            " and the ".join(f"{name} of {_count(count)}" for name, count in (("price", done.price), ("date", done.date)) if count)
        plan.reason = " ".join(filter(None, [f"{found}Sets the {sets}{where}.{no_day}", plan.reason]))
        for key, entries in copies.items():
            values = differences(self.entries[key], entries)
            if values:
                self.after[key], self.revalued[key] = entries, values

    def accessory(self, row: Row) -> RowPlan:
        item = ItemRef(kind="accessory", game=GAME, key=normal(row.name)[:200] or "accessory", label=row.name)
        if not self.options.record_purchase:
            return RowPlan(row, "skipped", "Accessories are only kept as part of a purchase.", item=item)
        return RowPlan(row, "new", "Recorded with the purchase; not part of the collection.", item=item)

    def sealed_product(self, row: Row) -> RowPlan:
        products = self.state.products
        chosen, others = find_products(row, products.values())
        if row.product_id:
            chosen = products.get(row.product_id)
        if chosen is None and row.new_product is None:
            problem = "The chosen product does not exist any more." if row.product_id else \
                "Choose the product, or create it." if others else "This product is not known yet; create it."
            return RowPlan(row, "needs_decision", problem, products=others)
        bought_before = self.options.mode == "prices_only" and self.options.record_purchase
        if self.options.mode != "add" and not bought_before:
            return RowPlan(row, "skipped", "Sealed products can only be added.", product=chosen, products=others)
        if bought_before and chosen is not None and self.sealed.get((chosen.id, row.language)):
            there = self.sealed[chosen.id, row.language]
            return RowPlan(row, "needs_decision", f"{_count(there)} sealed in stock already. Leave this row out if it is about {'it' if there == 1 else 'them'}.",
                           product=chosen, products=others)
        if chosen is None:
            item, key = ItemRef(kind="sealed", game=GAME, key="new", label=row.new_product.name), None
            before = 0
        else:
            item, key = chosen.item(row.language), (chosen.id, row.language)
            before = self.sealed.get(key, 0)
        arriving = row.arrived if self.options.arrived else 0
        if key:
            self.sealed[key] = before + arriving
        reason = "New product, sealed." if chosen is None else f"{_count(before)} sealed in stock already." if before else "Sealed, first copy."
        return self.arrival(row, RowPlan(row, "adds_to_existing" if before else "new", reason, None, before, before + arriving,
                                         item, chosen, others))

    def arrival(self, row: Row, plan: RowPlan) -> RowPlan:
        lost = self.left(row)
        if not self.options.arrived:
            plan.reason = f"On its way: {_count(row.arrived)} expected." + (f" {lost}" if lost else "")
        elif lost:
            plan.reason = f"{lost} {plan.reason}"
        if row.arrived == 0:
            plan.status, plan.reason = "skipped", (lost or "") + (" Only the purchase is recorded." if self.options.record_purchase else "")
        return plan

    def card(self, row: Row) -> RowPlan:
        if row.printing is None:
            hint = f" The document says {row.version_hint}." if row.version_hint else ""
            return RowPlan(row, "needs_decision", (row.problem or "Choose the printing.") + hint)
        item = card_input(row).item()
        there = self.there(row)
        storage, problem = self.storage(row, adds=there < row.arrived)
        if problem:
            return RowPlan(row, "needs_decision", problem, item=item)
        mode = self.options.mode
        key = self.key(row, storage)
        where = f" in {storage}" if storage else ""
        before = self.stacks.get(key, 0)
        out = RowPlan(row, "new", "", storage, before, before, item)
        if mode in ("add", "prices_only"):
            out.there = there
            self.look(row, out)
            if not row.arrived and self.options.record_purchase:
                return self.arrival(row, out)
            if there or (mode == "prices_only" and row.arrived == 0):
                self.priced(row, out)
                return self.add_rest(row, out, key) if row.arrived > there and out.status != "needs_decision" else out
        if mode == "subtract":
            if before < row.arrived:
                out.status, out.reason = "needs_decision", self.too_few(key, row.arrived)
                return out
            self.stacks[key] = out.after = before - row.arrived
            out.status, out.reason = "changes", f"Takes away {_count(row.arrived)}{where}."
            return out
        if mode == "replace":
            self.replaced[key] += row.arrived
            self.stack_rows[key].append(out)
            return out  # ``settle`` says the rest
        arriving = row.arrived if self.options.arrived else 0
        self.stacks[key], out.added = before + arriving, arriving
        out.after = before + arriving
        out.status = "adds_to_existing" if before else "new"
        out.reason = f"Added to {_count(before)}{where}." if before else f"New{where}."
        return self.arrival(row, out)


def _present(draft: Draft, rows: List[RowPlan]) -> Present:
    out = Present()
    for p in rows if draft.kind in ORDERS and draft.state == "ready" else ():
        if p.row.kind == "card" and p.row.printing is not None and not p.row.excluded:
            out.copies, out.found, out.unpriced, out.rows = out.copies + p.row.arrived, out.found + p.found, out.unpriced + p.unpriced, out.rows + bool(p.found)
            out.replaces, out.unclear = out.replaces + p.replaces, out.unclear + bool(p.choose)
    return out


def _share(total: int, plans: List[RowPlan]) -> None:
    amounts = [p.row.line_amount for p in plans]
    for plan, share in zip(plans, split(total, amounts if any(amounts) else [p.row.quantity for p in plans])):
        plan.extras = share


def _money(draft: Draft, rows: List[RowPlan]) -> Money:
    """Totals, and each row's share of shipping and fees by the ledger's own rule."""
    order, out = draft.order, Money()
    rows = [p for p in rows if not (p.row.added and p.row.excluded)]  # taken back: the document does not name it either
    foreign = [p for p in rows if p.row.unit_currency not in (None, order.currency)]
    own = [p for p in rows if p.row.kind != "storage" and p.row.unit_currency in (None, order.currency)]
    priced = [p for p in own if p.row.line_amount is not None]
    out.unknown_price_rows, out.other_currency_rows = len(own) - len(priced), len(foreign)
    out.extras, out.others = order.shipping + order.fees, order.other_costs
    amounts = [p.row.line_amount for p in priced]
    if priced and not out.unknown_price_rows and not foreign:  # the ledger spreads them only once every price is known
        # Tips and other amounts are about what is kept. A row left out takes only its part of the postage and fees with it.
        _share(out.extras, priced)
        kept, gone = [p for p in priced if not p.row.excluded], [p for p in priced if p.row.excluded]
        if kept and (gone or out.others):  # the ledger will not see the rows left out: spread the rest as it will do
            _share(out.extras + out.others - sum(p.extras for p in gone), kept)
    for plan in priced:
        row = plan.row
        if row.lost and row.quantity:
            plan.refund_share = portion(row.line_amount, row.quantity, row.arrived, row.quantity)
            if not row.excluded and row.refunded is None:  # otherwise what came back is entered
                out.not_received += plan.refund_share
        if row.excluded:
            out.left_out += plan.cost
    out.articles = sum(amounts)
    out.total = out.articles + out.extras + out.others
    out.refunded = sum(p.row.refunded or 0 for p in rows if not p.row.excluded) + order.came_back
    # The totals of the document are about what had been ordered, not about what came.
    ordered = [p.row.ordered_amount for p in own]
    articles = sum(amount or 0 for amount in ordered)
    out.ordered_total = None if None in ordered or foreign else articles + out.extras
    if order.stated_articles is not None:
        out.difference = order.stated_articles - articles
    if order.stated_total is not None and not out.difference:
        out.difference = order.stated_total - articles - out.extras
    out.adds_up = None if out.difference is None else out.difference == 0 and not out.unknown_price_rows and not foreign
    return out


BASE_PART = 16


def only_rates_differ(one: str, other: str) -> bool:
    """Whether two ``Plan.base`` save the same, only converted with other exchange rates."""
    return one[:BASE_PART] == other[:BASE_PART] and one != other


def make_plan(draft: Draft, state: State) -> Plan:
    planner = _Planner(draft, state)
    # Storages first: rows after them may refer to them.
    done = {row.id: planner.plan(row) for row in sorted(draft.rows, key=lambda r: r.kind != "storage")}
    rows = [done[row.id] for row in draft.rows]
    planner.settle(rows)
    planner.limit(rows)
    questions: Dict[Any, List[int]] = defaultdict(list)
    for p in rows:
        if question_of(p.row):
            questions[question_of(p.row)].append(p.row.id)
    for p in rows:
        p.equal = [other for other in questions.get(question_of(p.row), ()) if other != p.row.id]
    for p in rows if draft.state == "ready" else ():
        p.rates = _used(draft, p.row)
    if draft.state == "committed":  # its copies are in the collection already
        for p in rows:
            p.before = p.after = None
    money = _money(draft, rows)
    counts = {status: 0 for status in STATUSES}
    counts.update(Counter(p.status for p in rows))
    kinds = dict(Counter(p.row.kind for p in rows))
    warnings = list(draft.warnings)
    if money.adds_up is False:
        unread = [p.row.source_text for p in rows if p.row.kind == "unread" and not p.row.excluded]
        warnings.append("The articles do not add up to the totals of the document." + (
            f" {'This line was' if len(unread) == 1 else f'{len(unread)} lines were'} not read: {'; '.join(text[:120] for text in unread[:3])}" if unread else ""))
    if draft.options.record_purchase and any(p.row.purchase_date not in (None, draft.order.date) for p in rows if not p.row.excluded):
        warnings.append("Some rows name another day; the purchase as a whole gets the date of the order.")
    if draft.csv and draft.state == "needs_columns":
        warnings.append("The columns of this file are not known; say which one holds the card.")
    if state.known_again:
        warnings.insert(0, state.known_again)
    total_before = sum(planner.before.values())
    mode = draft.options.mode
    if draft.state == "committed":
        planner.replaced, planner.stacks = planner.before, planner.before  # type: ignore[assignment]
    after = sum(planner.replaced.values()) if mode == "replace" else sum(planner.stacks.values())
    if mode == "replace":
        gone = sum(1 for key, count in planner.before.items() if count and not planner.replaced.get(key))
        if gone:
            warnings.append(f"{gone} entries of the collection are not among these rows and would be removed.")
    saves = _saves(draft, planner, rows, counts)
    removals = planner.removals()
    saves.removed_stacks = len(removals)
    storages = _new_storages(planner, rows)
    saves.new_storages = len(storages)
    block = _block_reason(draft, state, planner, counts, saves, rows, money)
    for plan in rows:
        plan.code = reason_code(plan, draft.options)
    # First what is saved, then the rates it is converted with, so that a refusal can name what changed.
    digest = "".join(hashlib.sha256(json.dumps(part).encode()).hexdigest()[:BASE_PART] for part in (
        [[p.row.id, p.status, p.reason, p.before, p.after, p.storage, p.there, p.added, p.product.model_dump(mode="json") if p.product else None]
         for p in rows]
        + [planner.touched(), total_before, after, block, state.duplicate_of, state.saved_before, storages, state.new_dates, *([state.known_again] if state.known_again else [])], [[p.row.id, p.rates] for p in _priced(draft, rows) if p.rates]))
    return Plan(rows, counts, kinds, saves, money, total_before, after, storages, warnings, block, state.duplicate_of, digest, removals, _present(draft, rows),
                state.duplicate_day, state.new_dates, planner.after, state.known_again)


# --------------------------------------------------------------------------- what is saved

MAX_PURCHASE_ROWS = 5000
SAVED = ("new", "adds_to_existing", "changes")


def _new_storages(planner: _Planner, rows: List[RowPlan]) -> List[str]:
    names = [p.row.storage if p.row.kind == "storage" else p.storage for p in rows
             if p.status in SAVED and (p.row.kind == "storage" or (planner.options.arrived and (p.added or planner.options.mode == "replace")))]
    return [] if planner.options.mode == "subtract" else \
        list(dict.fromkeys(n for n in names if n and n not in planner.storages))


def _saves(draft: Draft, planner: _Planner, rows: List[RowPlan], counts: Dict[str, int]) -> Saves:
    options, out = draft.options, Saves(open_rows=sum(counts[s] for s in UNRESOLVED), purchase=draft.options.record_purchase,
                                        left_out=sum(1 for p in rows if p.row.excluded and not p.row.saved))
    saved = [p for p in rows if p.status in SAVED]
    out.lost_prices, out.prices = _lost_prices(draft, rows), len(planner.revalued)
    out.rates = _rates_used(draft, rows)
    if options.mode in ("add", "prices_only"):
        out.new_prices = planner.new_prices + sum(entry.quantity for key in planner.revalued if key not in planner.parts for old, entry in zip(planner.entries[key], planner.after[key])
                             if entry_cost(old) != entry_cost(entry))
    if options.mode == "replace":
        named = {key[5] for key, count in planner.replaced.items() if count} | planner.listed_storages
        out.kept_storages = 0 if draft.state == "committed" else len(planner.storages - named)
        for key in {**planner.before, **planner.replaced}:
            change = planner.replaced.get(key, 0) - planner.before.get(key, 0)
            out.cards, out.removed = out.cards + max(change, 0), out.removed + max(-change, 0)
    elif options.mode == "subtract":
        out.removed = sum(p.row.arrived for p in saved if p.row.kind == "card")
    elif options.arrived:
        out.cards = sum(p.added for p in saved if p.row.kind == "card")
        out.sealed = sum(p.row.arrived for p in saved if p.row.kind == "sealed")
    else:
        out.expected = sum(p.row.arrived for p in saved if p.row.kind in ("card", "sealed"))
    out.copies = out.cards + out.sealed
    out.accessories = sum(p.row.arrived for p in saved if p.row.kind == "accessory")
    out.new_products = len({normal(p.row.new_product.name) for p in saved
                            if p.row.kind == "sealed" and p.product is None and p.row.new_product})
    return out


def _priced(draft: Draft, rows: List[RowPlan]) -> List[RowPlan]:
    """The rows to be saved whose prices count."""
    return [] if draft.options.mode == "subtract" else [
        p for p in rows if p.row.kind in ("card", "sealed", "accessory") and not p.row.excluded and not p.row.saved and p.status not in UNRESOLVED]


def _lost_prices(draft: Draft, rows: List[RowPlan]) -> Dict[str, int]:
    """Prices of the rows to be saved that no exchange rate is known for."""
    out: Dict[str, int] = Counter()
    for p in _priced(draft, rows):
        out.update(filter(None, (without_rate(draft, p.row, what) for what in ("unit", "market"))))
    return dict(sorted(out.items()))


def _used(draft: Draft, row: Row) -> Dict[str, UsedRate]:
    if row.saved:
        return {}  # with the rate of then
    found = {what: rate_of(draft, row, what) for what in ("unit", "market") if getattr(row, f"{what}_amount") is not None
             and (getattr(row, f"{what}_currency") or draft.order.currency) != BASE_CURRENCY}
    return {what: used for what, used in found.items() if used}


def _rates_used(draft: Draft, rows: List[RowPlan]) -> List[RateUse]:
    groups: Dict[Tuple[str, str], List[UsedRate]] = defaultdict(list)
    for p in _priced(draft, rows):
        for used in p.rates.values():
            groups[used.currency, used.basis].append(used)
    return [RateUse(currency, basis, len(uses), *(values.pop() if len(values) == 1 else None for values in ({u.eur for u in uses}, {u.day for u in uses})))
            for (currency, basis), uses in sorted(groups.items())]


class Blocked(str):
    """Why an import cannot be saved, with a code where a page asks about it in a place of its own."""

    code: str

    def __new__(cls, code: str, sentence: str) -> "Blocked":
        made = super().__new__(cls, sentence)
        made.code = code
        return made


def reason_code(plan: "RowPlan", options: "Options") -> Optional[str]:
    """What a page must know about the sentence of a row without reading it."""
    row = plan.row
    if plan.status == "skipped" and row.excluded:
        # "left_out" only where the sentence says nothing more: else copies go, and the page has to show that.
        return "left_out" if plan.reason == "Left out by you." else "left_out_removes"
    if plan.status in ("new", "adds_to_existing") and row.kind in ("card", "sealed") and (not options.arrived or row.arrived < row.quantity):
        return "arrival"
    if plan.status == "needs_decision" and row.kind == "card" and row.printing is None and not row.version_hint \
            and (row.problem or "").endswith("printings fit; choose one."):
        return "printings_fit"
    return None


def _block_reason(draft: Draft, state: State, planner: _Planner, counts: Dict[str, int],
                  saves: Saves, rows: List[RowPlan], money: Money) -> Optional[str]:
    options, order = draft.options, draft.order
    if draft.state == "committed":
        return "This import was already saved."
    if draft.state == "needs_columns":
        return "Say first which column holds the card."
    if options.record_purchase and state.duplicate_of:
        return Blocked("recorded", f"The order {order.reference} is already recorded." if order.reference else "This order is already recorded.")
    if options.collection is None:
        return "Choose the collection."
    if state.collection_problem:
        return state.collection_problem
    if counts["saved"] and (options.record_purchase or options.mode == "replace"):
        return "A part of these rows is saved already, which does not fit this choice; undo that first."
    if saves.open_rows and options.mode == "replace":
        return "Decide the open rows first; replacing the collection would remove their copies."
    if options.missing_storages == "stop" and planner.unknown_storages:
        return "These storages do not exist: " + ", ".join(planner.unknown_storages)
    if "currency" in order.unclear:
        return Blocked("currency", "Say in which currency the prices without a sign are.")
    if not options.arrived and any(p.there for p in rows if not p.row.excluded):
        return "Only copies that have arrived can get their price."
    if saves.lost_prices and not options.without_prices:
        count, currencies = sum(saves.lost_prices.values()), " and ".join(saves.lost_prices)
        return Blocked("rate", f"{count} {'price is' if count == 1 else 'prices are'} in {currencies}. Enter the rate, or import without {'it' if count == 1 else 'them'}.")
    if any(p.row.unit_currency not in (None, order.currency) for p in rows if not p.row.excluded and (options.record_purchase or p.row.kind == "sealed")):
        return "These prices are in several currencies, and a purchase has one. " + (
            "Import them without recording a purchase." if options.record_purchase else "Leave the sealed products out and import them on their own.")
    if options.record_purchase:
        if options.mode not in ("add", "prices_only"):
            return "A purchase can only be recorded when copies are added or get their price."
        if options.mode == "prices_only" and not options.arrived:
            return "Only copies that have arrived can get their price."
        if order.date is None:
            return "Enter the date of the purchase."
        if len(draft.rows) - saves.left_out > MAX_PURCHASE_ROWS:
            return f"A purchase can have {MAX_PURCHASE_ROWS} rows at most; leave rows out or split the file."
        if order.came_back and any(p.row.line_amount is None for p in rows if not p.row.excluded and p.row.kind in ("card", "sealed", "accessory")):
            return "Enter the missing prices first: nobody can say yet for which cards the money came back."
        if money.total - money.left_out < money.refunded:
            return "More money came back than was paid."
        if any(day and day < order.date for day in (*(one.date for one in order.amounts), *(p.row.refunded_on for p in rows if p.row.refunded))):
            return "Money came back, or a tip was paid, before the day of the order. Correct one of the dates."
        if order.unclear:
            return f"Enter the {' and the '.join(order.unclear)}: the document cannot be read for certain."
    elif not options.arrived:
        return "Copies on their way can only be recorded as a purchase."
    if state.known_again and options.mode == "add" and not options.again:
        return Blocked("known_again", f"{state.known_again} Say whether they are to be added a second time.")
    if (state.duplicate_of or state.saved_before) and draft.kind in ORDERS and options.mode == "add" and not options.again:
        return Blocked("again", "This order was saved before, so its cards may be there already.")
    if saves.open_rows and (options.record_purchase or draft.kind in ORDERS):
        return "Decide the open row first: match it or leave it out." if saves.open_rows == 1 else \
            f"Decide the {saves.open_rows} open rows first: match them or leave them out."
    if not any(counts[s] for s in SAVED) and not saves.removed \
            and not (options.record_purchase and counts["skipped"]):
        return "There is nothing to save."
    if options.record_purchase and not any(p.row.kind in ("card", "sealed", "accessory") and not p.row.excluded for p in rows):
        return "Every row is left out, so there is nothing to save."
    return None


__all__ = ["MoneyError", "Plan", "RowPlan", "State", "make_plan", "proposed_product"]
