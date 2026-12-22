"""One printing, one id: which line of the catalog an id means.

The id of a printing is made from card, set code, rarity and artwork. A copy that was saved without a picture number, or
whose line has an id of its own in the catalog, so has another id than the catalog, and a price can be recorded under that.
Prices, purchases, sales, opened cards and the copies held all ask here whenever they are read, so that they never count one
printing as two. What is stored is never rewritten.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, FrozenSet, List, Tuple

from src.core import rarities
from src.core.utils import generate_variant_id
from src.services.ledger.model import ItemRef
from src.services.market_values import CardRef
from src.services.shown_price import as_in_catalog


class PrintingIds:
    """``catalog``: gives the card service. The id of a card or printing that it does not know stands for itself."""

    def __init__(self, catalog: Callable[[], Any]) -> None:
        self._catalog = catalog
        self._known: Tuple[Any, Dict[str, FrozenSet[str]], Dict[str, Dict[str, str]]] = (None, {}, {})
        self._keys: Dict[str, Tuple[Any, int, str]] = {}  # item key: the catalog's card, its state, the printing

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

    def printing_key(self, item: ItemRef) -> str:
        """The same text for every item that is the same printing: card, code, rarity and artwork, whatever its id.

        Nothing is guessed. A German and an English code stay two printings. A copy without a picture number is the only
        artwork the catalog has with this code and rarity, and the main one if the catalog has none; if several fit, it stays
        a printing of its own. The item's own key: not a printing, or not known."""
        card_id, _, variant_id = item.key.partition("/")
        if item.kind != "card" or not variant_id:
            return item.key
        card, lines = self._lines(card_id)
        if card is None:
            return item.key
        state, known = self._catalog().times_shown.get("en", 0), self._keys.get(item.key)
        if known is not None and known[0] is card and known[1] == state:  # one id is one printing, whatever is told about it
            return known[2]
        line = next((one for one in lines if one.variant_id == variant_id), None)
        if line is None and not item.info.get("set_code"):
            meant = self.of(card_id, variant_id)
            line = next((one for one in lines if one.variant_id == meant), None)
        if line is not None:
            code, rarity, image = line.set_code, line.set_rarity, line.image_id
        elif item.info.get("set_code"):
            code, rarity, image = str(item.info["set_code"]), str(item.info.get("rarity") or ""), item.info.get("image_id")
        else:
            return item.key  # not remembered: another item may say more about this id
        code, rarity, main = code.strip().upper(), rarities.key(rarity), card.card_images[0].id if card.card_images else None
        if not image and line is None:
            artworks = {one.image_id or main for one in lines if (one.set_code.strip().upper(), rarities.key(one.set_rarity)) == (code, rarity)}
            image = main if not artworks else artworks.pop() if len(artworks) == 1 else "?"
        key = f"{card_id}/{code}|{rarity}|{image or main}"
        self._keys[item.key] = (card, state, key)
        return key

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


def _catalog() -> Any:
    from src.services.ygo_api import ygo_service

    return ygo_service


printing_ids = PrintingIds(_catalog)
