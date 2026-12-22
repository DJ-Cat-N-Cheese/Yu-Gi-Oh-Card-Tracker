"""One printing, one id: which line of the catalog an id means.

The id of a printing is made from card, set code, rarity and artwork. A copy that was saved without a picture number, or
whose line has an id of its own in the catalog, so has another id than the catalog, and a price can be recorded under that.
The price history asks here whenever it is read; what is stored is never rewritten.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, FrozenSet, List, Tuple

from src.core.utils import generate_variant_id
from src.services.market_values import CardRef
from src.services.shown_price import as_in_catalog


class PrintingIds:
    """``catalog``: gives the card service. The id of a card or printing that it does not know stands for itself."""

    def __init__(self, catalog: Callable[[], Any]) -> None:
        self._catalog = catalog
        self._known: Tuple[Any, Dict[str, FrozenSet[str]], Dict[str, Dict[str, str]]] = (None, {}, {})

    def stamp(self) -> Any:
        """Changes with the catalog: whoever keeps an index by id has to build it again."""
        service = self._catalog()
        return id(service), service.times_shown.get("en", 0)

    def of(self, card_id: Any, variant_id: str) -> str:
        """The catalog's id for the printing with this id."""
        card_id, stamp = str(card_id), self.stamp()
        if self._known[0] != stamp:
            self._known = (stamp, {}, {})
        _, listed, others = self._known
        if card_id not in listed:
            listed[card_id] = frozenset(line.variant_id for line in self._lines(card_id)[1] if line.variant_id)
        if variant_id in listed[card_id]:  # nearly always; the other names are only made when they are needed
            return variant_id
        if card_id not in others:
            others[card_id] = self._names(card_id)
        return others[card_id].get(variant_id, variant_id)

    def _lines(self, card_id: str) -> Tuple[Any, List[Any]]:
        card = self._catalog().get_card(int(card_id)) if card_id.isdecimal() else None
        return card, (card.card_sets or []) if card else []

    def _names(self, card_id: str) -> Dict[str, str]:
        """The other ids that a printing of the card can have, each with the catalog's."""
        card, lines = self._lines(card_id)
        found: Dict[str, str] = {}
        for line in lines:
            if not (line.set_code or "").strip():
                continue
            for image in {None, line.image_id, *(image.id for image in card.card_images or [])}:
                meant = as_in_catalog(card, CardRef(card.id, line.set_code, line.set_rarity, image)).variant_id
                if meant:
                    found[generate_variant_id(card.id, line.set_code, line.set_rarity, image)] = meant
        return found
