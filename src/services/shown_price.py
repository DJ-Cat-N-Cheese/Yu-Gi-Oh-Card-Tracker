"""The price that a list, a deck or a chart shows for a printing: the combined price (:mod:`price_rule`), everywhere.

As long as no market prices were collected, and for a printing that is newer than the last calculation, the prices
recorded before are used (:meth:`PricingService.market_price_info`). What then still has no price shows the one of the card,
marked ``card``: it belongs to the cheapest printing, so nothing adds it to what a collection is worth.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Container, Dict, Iterable, Mapping, Optional, Set, Tuple

from src.core import rarities
from src.core.utils import normalize_set_code
from src.services.market_values import CardRef, PriceBook, Value
from src.services.price_rule import cents

STATES = ("none", "normal", "medium", "low", "offer_only", "converted", "card")


@dataclass(frozen=True)
class Shown:
    """Whole cents. ``offer_only``: ``cents`` is the lowest offer, not a value."""

    cents: Optional[int]
    state: str
    low: Optional[int] = None
    high: Optional[int] = None
    date: Optional[str] = None
    source: str = ""

    @property
    def of_card(self) -> bool:
        """Only known for the card, not for this printing."""
        return self.state == "card"


NO_PRICE = Shown(None, "none")


def card_prices(cards: Iterable[Any]) -> Dict[int, int]:
    """Cardmarket's price of each card in the catalog, which is in euros. ``set_price`` and the others are in dollars."""
    found = {card.id: cents(card.card_prices[0].cardmarket_price) for card in cards if card.card_prices}
    return {card_id: price for card_id, price in found.items() if price}


def as_in_catalog(card: Optional[Any], ref: CardRef) -> CardRef:
    """The printing of the catalog that a copy in a collection is, chosen as the app does it: same number and rarity, then the
    same artwork (without a number the main one), then the same region.
    A copy that was saved without a picture number has another id than its printing."""
    wanted, best, best_score = (normalize_set_code(ref.set_code.strip().upper()), rarities.key(ref.rarity)), None, -1
    main = card.card_images[0].id if getattr(card, "card_images", None) else None
    for printing in (card.card_sets or []) if card else []:
        code, same_art = printing.set_code.strip().upper(), (printing.image_id or main) == (ref.image_id or main)
        if (normalize_set_code(code), rarities.key(printing.set_rarity)) != wanted \
                or not same_art and None not in (printing.image_id, ref.image_id):
            continue
        score = 2 * same_art + (code == ref.set_code.strip().upper())
        if score > best_score:
            best, best_score = printing, score
    return CardRef(ref.card_id, best.set_code, best.set_rarity, best.image_id, best.variant_id or "") if best else ref


class ShownPrices:
    """``pricing``: the recorded prices. Without ``book`` only those are used. Reads files: not on the event loop.
    ``owned``: the copies of the collections; ``owned_stamp`` changes with them."""

    def __init__(self, pricing: Any, book: Optional[PriceBook] = None,
                 owned: Callable[[], Iterable[CardRef]] = tuple, owned_stamp: Callable[[], Any] = tuple) -> None:
        self.pricing, self.book, self.owned, self._owned_stamp = pricing, book, owned, owned_stamp
        self._rows: Tuple[Optional[str], Dict[Tuple[int, str, str], int], Dict[str, int]] = (None, {}, {})

    def stamp(self) -> Tuple[Any, ...]:
        """Changes with every price. Before prices were collected also with the collections, which alone then say which
        copies the catalog lacks."""
        return (PriceBook.changed_at(self.pricing.history.path), self.book and PriceBook.changed_at(self.book.current_path),
                None if self._collected() else self._owned_stamp())

    def _collected(self) -> Optional[Mapping[str, Any]]:
        document = self.book.current() if self.book else None
        return document if document and (document["price_date"] or "converted" in document["printings"]["state"]) else None

    def table(self, of_cards: Mapping[int, int]) -> "PriceTable":
        """The prices of this moment; all answers of one request come from the same calculation.
        ``of_cards``: see :func:`card_prices`."""
        document = self._collected()
        if not document:
            return PriceTable(self, of_cards, None, {}, None, {})
        if self._rows[0] != document["version"]:
            columns = document["printings"]
            keys = zip(columns["card_id"], columns["set_code"], columns["rarity"])
            self._rows = (document["version"], {key: row for row, key in enumerate(keys)},
                          {key: row for row, key in enumerate(document.get("sealed", {}).get("id", ()))})
        return PriceTable(self, of_cards, document["printings"], self._rows[1], document.get("sealed"), self._rows[2])


class PriceTable:
    def __init__(self, prices: ShownPrices, of_cards: Mapping[int, int], columns: Optional[Mapping[str, Any]],
                 rows: Mapping[Tuple[int, str, str], int], sealed: Optional[Mapping[str, Any]], sealed_rows: Mapping[str, int]) -> None:
        self._prices, self._of_cards, self._columns, self._rows = prices, of_cards, columns, rows
        self._sealed, self._sealed_rows = sealed, sealed_rows

    def of(self, ref: CardRef) -> Shown:
        row = self._rows.get(ref.printing)
        if self._columns is None or row is None:
            return self._recorded(ref.card_id, ref.variant_id or None)
        found = self._columns
        if found["value"][row] is None or not found["confirmed"][row]:
            stated = self._prices.book.stated(ref) if self._prices.book else None  # may be newer than the calculation
            if stated:
                return of_value(stated)
        value = found["value"][row]
        if value is None and found["offer"][row] is None:
            return self._general(ref.card_id)
        return _in_row(found, row)

    def of_sealed(self, number: int) -> Shown:
        """For a closed product, by Cardmarket's number."""
        row = self._sealed_rows.get(f"cm-{number}")
        return NO_PRICE if self._sealed is None or row is None else _in_row(self._sealed, row)

    def unlisted(self, listed: Container[Tuple[int, str, str]]) -> Iterable[Tuple[Tuple[int, str, str], Shown]]:
        """The printings with a price that ``listed`` does not name: those that only collections have."""
        for key in self._rows:
            if key not in listed:
                shown = self.of(CardRef(*key))
                if shown.cents is not None and not shown.of_card:
                    yield key, shown
        seen: Set[Tuple[int, str, str]] = set()
        for ref in self._prices.owned():  # what no collected price names can have one recorded by hand
            key = ref.printing
            if key not in listed and key not in self._rows and key not in seen:
                shown = self.of(ref)
                if shown.cents is not None and not shown.of_card:
                    seen.add(key)
                    yield key, shown

    def of_card(self, card_id: int) -> Shown:
        """For a card whose printings are not known."""
        return self._recorded(card_id, None)

    def _recorded(self, card_id: int, variant_id: Optional[str]) -> Shown:
        info = self._prices.pricing.market_price_info(card_id, variant_id) or {}
        amount = cents(info.get("price"))
        if amount is None:
            return self._general(card_id)
        state = "card" if info.get("card_level") else "offer_only" if info.get("source") == "cardmarket-offer" else "normal"
        return Shown(amount, state, date=str(info.get("date") or "")[:10] or None, source=info.get("source") or "")

    def _general(self, card_id: int) -> Shown:
        known = self._of_cards.get(card_id)
        return Shown(known, "card") if known else NO_PRICE


def _source(state: str) -> str:
    return "tcgplayer" if state == "converted" else "cardmarket"


def _in_row(found: Mapping[str, Any], row: int) -> Shown:
    value, state = found["value"][row], found["state"][row]
    amount = found["offer"][row] if value is None else value
    return NO_PRICE if amount is None else Shown(amount, state, found["low"][row], found["high"][row], found["date"][row], _source(state))


def of_value(value: Value) -> Shown:
    price, state = value.price, value.price.state
    amount = cents(price.lowest_offer if price.value is None else price.value)
    source = _source(state) if value.source == "cardmarket" else value.source
    return NO_PRICE if amount is None else Shown(amount, state, cents(price.low), cents(price.high), value.price_date, source)
