"""Which cards a collection has, and how many copies no other deck uses.

A deck is a list, not a box: nobody writes down in which deck a copy is. So copies are counted as if every saved deck
were built, and ``free`` is what is left then.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable, List, Mapping, Optional

from src.core.models import Deck
from src.services.deck_summary import Catalog


@dataclass(frozen=True)
class Copies:
    card_id: int
    name: Optional[str]
    type: Optional[str]
    archetype: Optional[str]
    owned: int
    in_decks: int

    @property
    def free(self) -> int:
        return max(0, self.owned - self.in_decks)


def count(owned: Mapping[int, int], decks: Iterable[Deck], catalog: Catalog, *, query: str = "", archetype: str = "",
          card_type: str = "", card_ids: Iterable[int] = (), only_free: bool = False) -> List[Copies]:
    """The owned cards, by name. ``card_ids`` are answered even if none is owned."""
    used = Counter(catalog.card_id(card) for deck in decks for card in [*deck.main, *deck.extra, *deck.side])
    asked = {catalog.card_id(card) for card in card_ids}
    rows = []
    for card_id in asked or owned:
        card = catalog.cards.get(card_id)
        name, kind, theme = (card.name, card.type, card.archetype) if card else (None, None, None)
        if (query.lower() not in (name or "").lower() or archetype.lower() not in (theme or "").lower()
                or card_type.lower() not in (kind or "").lower()):
            continue
        row = Copies(card_id, name, kind, theme, owned.get(card_id, 0), used[card_id])
        if row.free or not only_free:
            rows.append(row)
    return sorted(rows, key=lambda row: ((row.name or "").lower(), row.card_id))
