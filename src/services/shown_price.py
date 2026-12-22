"""The price that a list, a deck or a chart shows for a printing: the combined price (:mod:`price_rule`), everywhere.

As long as no market prices were collected, and for a printing that is newer than the last calculation, the prices
recorded before are used (:meth:`PricingService.market_price_info`). What then still has no price shows the one of the card,
marked ``card``: it belongs to the cheapest printing, so nothing adds it to what a collection is worth.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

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

    @property
    def of_card(self) -> bool:
        """Only known for the card, not for this printing."""
        return self.state == "card"


NO_PRICE = Shown(None, "none")


def card_prices(cards: Iterable[Any]) -> Dict[int, int]:
    """Cardmarket's price of each card in the catalog, which is in euros. ``set_price`` and the others are in dollars."""
    found = {card.id: cents(card.card_prices[0].cardmarket_price) for card in cards if card.card_prices}
    return {card_id: price for card_id, price in found.items() if price}


class ShownPrices:
    """``pricing``: the recorded prices. Without ``book`` only those are used. Reads files: not on the event loop."""

    def __init__(self, pricing: Any, book: Optional[PriceBook] = None) -> None:
        self.pricing, self.book = pricing, book
        self._rows: Tuple[Optional[str], Dict[Tuple[int, str, str], int]] = (None, {})

    def stamp(self) -> Tuple[Any, ...]:
        """Changes with every price."""
        return PriceBook.changed_at(self.pricing.history.path), self.book and PriceBook.changed_at(self.book.current_path)

    def table(self, of_cards: Mapping[int, int]) -> "PriceTable":
        """The prices of this moment; all answers of one request come from the same calculation.
        ``of_cards``: see :func:`card_prices`."""
        document = self.book.current() if self.book else None
        if not document or not (document["price_date"] or "converted" in document["printings"]["state"]):
            return PriceTable(self, of_cards, None, {})
        if self._rows[0] != document["version"]:
            columns = document["printings"]
            keys = zip(columns["card_id"], columns["set_code"], columns["rarity"])
            self._rows = (document["version"], {key: row for row, key in enumerate(keys)})
        return PriceTable(self, of_cards, document["printings"], self._rows[1])


class PriceTable:
    def __init__(self, prices: ShownPrices, of_cards: Mapping[int, int], columns: Optional[Mapping[str, Any]],
                 rows: Mapping[Tuple[int, str, str], int]) -> None:
        self._prices, self._of_cards, self._columns, self._rows = prices, of_cards, columns, rows

    def of(self, ref: CardRef) -> Shown:
        row = self._rows.get(ref.printing)
        if self._columns is None or row is None:
            return self._recorded(ref.card_id, ref.variant_id or None)
        found = self._columns
        if found["value"][row] is None or not found["confirmed"][row]:
            stated = self._prices.book.stated(ref) if self._prices.book else None  # may be newer than the calculation
            if stated:
                return _of_value(stated)
        value = found["value"][row]
        if value is None and found["offer"][row] is None:
            return self._general(ref.card_id)
        return Shown(found["offer"][row] if value is None else value, found["state"][row], found["low"][row], found["high"][row],
                     found["date"][row])

    def of_card(self, card_id: int) -> Shown:
        """For a card whose printings are not known."""
        return self._recorded(card_id, None)

    def _recorded(self, card_id: int, variant_id: Optional[str]) -> Shown:
        info = self._prices.pricing.market_price_info(card_id, variant_id) or {}
        amount = cents(info.get("price"))
        if amount is None:
            return self._general(card_id)
        state = "card" if info.get("card_level") else "offer_only" if info.get("source") == "cardmarket-offer" else "normal"
        return Shown(amount, state, date=str(info.get("date") or "")[:10] or None)

    def _general(self, card_id: int) -> Shown:
        known = self._of_cards.get(card_id)
        return Shown(known, "card") if known else NO_PRICE


def _of_value(value: Value) -> Shown:
    price = value.price
    return Shown(cents(price.value), price.state, cents(price.low), cents(price.high), value.price_date)
