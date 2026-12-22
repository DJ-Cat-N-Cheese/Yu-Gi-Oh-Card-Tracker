"""Which opened product does a scanned card belong to? Pure functions, nothing is written.

A product *fits* when it is being opened, contains the card's set (or lists the card
itself), was sold in the card's language, and still has room for a card. Then:

* the owner said which product they are scanning into, or exactly one fitting product has a
  pack in progress: ``auto``. A copy of the same printing that was ordered and has not been
  confirmed as received is mentioned (``orders``), so the owner can correct it with one tap;
* neither, but such an ordered copy exists: ``choose``, the likelier answer ``preselected``;
* neither, and one product fits: ``auto``; several fit: ``choose``;
* a language that is not known or unlike the cards before: ``choose``;
* the owner chose a product and the card does not fit it (full, finished, another set):
  ``choose``, with the reason. Never silently another product;
* the scan was taken out of a product before: ``choose``, never claimed again by itself;
* no fit: ``none``, an ordinary card. ``orders`` and ``closed`` say whether it could be an
  ordered copy or come from a product that is still marked as sealed. Never automatic.

Copies that were received or counted long ago play no role: the scanned card is another
physical card, and nothing recorded earlier is ever taken away from it.

``likelihood`` orders the candidates and helps explain them. It is a rule of thumb, not a
measured probability, and it never decides about ``auto``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Literal, Optional, Tuple

from src.services.ledger.book import Lot, Progress, opening_progress
from src.services.ledger.model import Hold, OpenInfo, Pull, Transaction
from src.services.sealed.yugioh import CardInput, code_language, same_language, same_printing, set_prefix

Decision = Literal["auto", "choose", "none", "assigned", "from_order"]
TICKED = "tick:"  # start of the ``source_ref`` of a card that was ticked off instead of scanned
LEARN_LANGUAGE_AFTER = 3  # recorded cards that agree before they speak for the box


@dataclass
class OpeningState:
    """One running opening as the matcher sees it."""

    id: str
    name: str
    info: OpenInfo
    progress: Progress
    last_used: int  # journal position of the last card or of the start
    slot_counts: Counter = field(default_factory=Counter)
    languages: Counter = field(default_factory=Counter)
    pulls: List[Pull] = field(default_factory=list)
    held: Counter = field(default_factory=Counter)  # places kept for cards that are not identified yet, by pack

    @classmethod
    def build(cls, tx: Transaction, pulls: Iterable[Pull], holds: Iterable[Hold] = ()) -> "OpeningState":
        mine, waiting = list(pulls), list(holds)
        held = Counter(h.unit for h in waiting)
        return cls(
            id=tx.id, name=str(tx.open.plan.get("product_name") or tx.lines[0].item.label), info=tx.open,
            progress=opening_progress(tx.open, mine, held), last_used=max([tx.seq, *(p.seq for p in mine), *(h.seq for h in waiting)]), held=held,
            slot_counts=Counter(p.slot for p in mine if p.slot is not None),
            languages=Counter(p.item.facets["language"] for p in mine
                              if p.item.facets.get("language") and not p.whole_unit), pulls=mine)

    @property
    def language(self) -> Optional[str]:
        return same_language(self.info.plan.get("language"))

    def free_slot(self, card: CardInput) -> Tuple[bool, Optional[str]]:
        """(the fixed contents list this card, a slot that is still free)."""
        listed, wanted = False, card.item()
        for entry in self.info.plan.get("fixed_cards") or []:
            if entry["item"]["key"] == wanted.key or same_printing(entry["item"].get("info") or {}, wanted.info):
                listed = True
                if self.slot_counts[entry["slot"]] < entry["quantity"]:
                    return True, entry["slot"]
        return listed, None


@dataclass
class Candidate:
    opening_id: str
    name: str
    unit: int  # 0: fixed contents or promo
    slot: Optional[str]
    likelihood: float
    reasons: List[str]
    cautions: List[str]
    units_unopened: Optional[int]
    cards_left: Optional[int]


@dataclass
class Rejection:
    opening_id: str
    name: str
    reason: str


@dataclass
class Suggestion:
    decision: Decision
    opening_id: Optional[str] = None  # assigned, or suggested for "choose"
    unit: Optional[int] = None
    slot: Optional[str] = None
    candidates: List[Candidate] = field(default_factory=list)
    rejected: List[Rejection] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    pull_id: Optional[str] = None
    orders: List["OrderedCopy"] = field(default_factory=list)
    preselected: Optional[Literal["opening", "order"]] = None  # for "choose"
    closed: List["ClosedProduct"] = field(default_factory=list)
    twin_id: Optional[str] = None  # the same printing is already recorded in this very pack
    note: str = ""  # for "choose": what speaks against the first candidate, for people
    ticked: Optional[str] = None  # this opened product has the card ticked off, and its copy is in a collection already


@dataclass
class OrderedCopy:
    """Copies of this printing that were bought and not confirmed as received."""

    lot_id: str
    transaction_id: str
    name: str
    date: str
    copies: int
    seq: int
    likelihood: float = 0.0


@dataclass
class ClosedProduct:
    """A product in stock, still sealed as far as is known, that could contain the card."""

    product_id: str
    name: str
    language: Optional[str]
    copies: int
    lot_id: str


def twin(state: OpeningState, card: CardInput, unit: Optional[int]) -> Optional[Pull]:
    """The same printing in the same pack: possible, but more often one card scanned twice."""
    wanted = card.item()
    return next((p for p in state.pulls if unit and p.unit == unit and not p.whole_unit and (
        p.item.key == wanted.key or same_printing(p.item.info, wanted.info))), None)


def ticked_off(state: OpeningState, card: CardInput) -> bool:
    """Every copy of this card is on record, and one was ticked off with its copy put into a collection: a scan of it
    is most likely that copy."""
    listed, slot = state.free_slot(card)
    wanted = card.item()
    return listed and slot is None and any(p.source_ref and p.source_ref.startswith(TICKED) and (
        p.item.key == wanted.key or same_printing(p.item.info, wanted.info)) for p in state.pulls)


def place(state: OpeningState, card: CardInput) -> Tuple[Optional[int], Optional[str], str]:
    """Where the card would go: (unit, slot, reason). Unit ``None``: it does not fit, and why."""
    listed, slot = state.free_slot(card)
    if slot is not None:
        return 0, slot, "It is on the list of fixed contents and not ticked off yet."
    if listed:
        return None, None, "Every copy of this card in this product is already recorded."
    prefix = set_prefix(card.set_code)
    if prefix not in (state.info.plan.get("set_codes") or []):
        return None, None, f"It does not contain cards of {prefix}."
    if state.progress.current_unit is not None:
        return state.progress.current_unit, None, f"The product contains packs of {prefix}."
    if state.progress.complete:
        return None, None, "Every card of this product is already recorded."
    if state.info.units_total == 0 and state.info.fixed_slots:
        return None, None, "The card is not on its list of contents."
    if state.info.units_total == 0 and not state.progress.fixed.done:
        return 0, None, f"The product contains cards of {prefix}."
    return None, None, "Every pack of this product is already recorded."


def _language_check(state: OpeningState, card: CardInput, chosen: bool,
                    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """(rejection, caution, reason)."""
    mine = card_language(card)
    if state.language:
        if mine is None:
            note = f"The language of the card is not known; the product is {state.language}."
            return (None, None, note) if chosen else (None, note, None)
        if mine != state.language:
            return f"The product is {state.language}, the card is {mine}.", None, None
        return None, None, f"Language {mine} matches."
    if mine and sum(state.languages.values()) >= LEARN_LANGUAGE_AFTER and mine not in state.languages:
        usual = state.languages.most_common(1)[0][0]
        return None, f"The cards recorded so far are {usual}, this one is {mine}.", None
    return None, None, None


def language_refusal(state: OpeningState, card: CardInput) -> Optional[str]:
    return _language_check(state, card, True)[0]


def card_language(card: CardInput) -> Optional[str]:
    return code_language(card.set_code) or same_language(card.language)


def ordered_copies(card: CardInput, lots: Iterable[Lot], names: Dict[str, str]) -> List[OrderedCopy]:
    """Lots with copies on their way that could be this card, oldest order first."""
    item, language, out = card.item(), card_language(card), []
    for lot in lots:
        other = lot.item
        speaks = same_language(other.facets.get("language"))
        if lot.expected < 1 or other.kind != "card" or (speaks and language and speaks != language):
            continue
        if other.key == item.key or same_printing(other.info, item.info):
            out.append(OrderedCopy(lot.id, lot.transaction_id, names.get(lot.transaction_id) or "an order", lot.date,
                                   lot.expected, lot.seq))
    return sorted(out, key=lambda o: (o.date, o.seq))


def suggest(card: CardInput, states: Iterable[OpeningState], orders: Iterable[OrderedCopy] = (),
            preferred_id: Optional[str] = None, closed: Iterable[ClosedProduct] = (),
            released: bool = False) -> Suggestion:
    """``orders``: from :func:`ordered_copies`; ``closed``: sealed products that could contain the card;
    ``released``: this scan was assigned before and taken out again."""
    fits: List[Tuple[OpeningState, Candidate, bool]] = []
    rejected: List[Rejection] = []
    expected, sealed = list(orders), list(closed)
    running = list(states)
    last = max(running, key=lambda s: s.last_used, default=None)
    for state in running:
        unit, slot, reason = place(state, card)
        if unit is None:
            rejected.append(Rejection(state.id, state.name, reason))
            continue
        chosen = state.id == preferred_id
        refusal, caution, match = _language_check(state, card, chosen)
        if refusal:
            rejected.append(Rejection(state.id, state.name, refusal))
            continue
        reasons = [reason] + ([match] if match else [])
        weight = 1.0
        progress = state.progress
        started = next((u for u in progress.units if u.unit == unit), None)
        in_progress = bool(unit and started is not None and (started.count or started.held))
        if in_progress:
            size = f" of {started.size}" if started.size else ""
            waiting = f", {started.held} to be decided" if started.held else ""
            reasons.append(f"Pack {unit} is in progress ({started.count}{size} cards{waiting}).")
            weight += 2
        elif unit:
            total = f" of {progress.units_total}" if progress.units_total else ""
            reasons.append(f"Pack {unit}{total} would be next.")
        if state is last:
            reasons.append("It is the product used last.")
            weight += 1
        if chosen:
            reasons.insert(0, "You are scanning into this product.")
            weight += 20
        fits.append((state, Candidate(state.id, state.name, unit, slot, weight, reasons, [caution] if caution else [],
                                      progress.units_unopened, progress.cards_left), in_progress))
    refused = None  # why the card is not simply recorded in the product the owner chose
    if preferred_id is not None and not any(c.opening_id == preferred_id for _, c, _ in fits):
        why = next((r for r in rejected if r.opening_id == preferred_id), None)
        refused = f"You are scanning into {why.name}, but: {why.reason}" if why else \
            "The product you are scanning into is not open (any more)."
    if not fits:
        reasons = [refused] if refused else []
        ticked = next((s.name for s in running if ticked_off(s, card)), None)
        if ticked:
            reasons.append(f"It is ticked off in {ticked}, so your collection has it already.")
        reasons.append("No opened product with cards left fits this card.")
        if expected:
            reasons.append(_order_note(expected))
        reasons += [f"{c.name} is still marked as sealed and could contain it." for c in sealed]
        _share(expected, 1.0)
        return Suggestion("choose" if refused else "none", rejected=rejected, reasons=reasons, orders=expected, closed=sealed,
                          note=refused or "", ticked=ticked,
                          preselected="order" if refused and expected else None)

    fits.sort(key=lambda f: (f[1].opening_id == preferred_id, f[2], f[0].last_used), reverse=True)
    state, best, busy = fits[0]
    known = best.opening_id == preferred_id or (busy and sum(1 for f in fits if f[2]) == 1)
    clear = known or (len(fits) == 1 and not expected)
    order_first = False
    weight = 0.0
    if expected:  # whatever was recorded later is the likelier explanation; a rule of thumb
        order_first = not known and max(o.seq for o in expected) > state.last_used
        weight = best.likelihood * (0.1 if known else 1.5 if order_first else 0.5)
    total = sum(c.likelihood for _, c, _ in fits) + weight + 0.5
    for _, candidate, _ in fits:
        candidate.likelihood = round(candidate.likelihood / total, 2)
    _share(expected, weight / total)
    candidates = [candidate for _, candidate, _ in fits]
    decision: Decision = "auto" if clear and not best.cautions and not refused and not released else "choose"
    reasons = [refused] if refused else []
    if released:
        reasons.append("You took this scan out of an opened product before.")
    reasons += best.reasons + best.cautions
    double = twin(state, card, best.unit)
    if double is not None:
        reasons.append(f"The same printing is already in pack {best.unit}; was the card scanned twice?")
    if expected:
        reasons.append(_order_note(expected))
    if len(fits) > 1 and not known:
        reasons.append(f"{len(candidates)} opened products fit; please check.")
    first = "order" if order_first else None if released else "opening"
    return Suggestion(decision, best.opening_id, best.unit, best.slot, candidates, rejected, reasons, orders=expected,
                      preselected=None if decision == "auto" else first, closed=sealed,
                      twin_id=double.id if double else None,
                      note=refused or ("You took this card out before." if released else " ".join(best.cautions)))


def _order_note(orders: List[OrderedCopy]) -> str:
    count = sum(o.copies for o in orders)
    return f"Also expected from an order: {count} {'copy' if count == 1 else 'copies'} ({orders[0].name}, {orders[0].date})."


def _share(orders: List[OrderedCopy], total: float) -> None:
    copies = sum(o.copies for o in orders)
    for order in orders:
        order.likelihood = round(total * order.copies / copies, 2)
