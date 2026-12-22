"""What a deck consists of, whether it is allowed, and what of it is owned (docs/DeckBuilder.md).

One calculation for the deck list, the deck page and agents. Alternate artworks count as their card everywhere.
Nothing here says how good a deck is; every sentence is counted from the cards.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from src.core import vocabulary
from src.core.models import ApiCard, Deck
from src.services import deck_export, deck_rules
from src.services.deck_analytics import is_hand_trap_card, opening_hand_probability
from src.services.deck_rules import SECTIONS, BanList
from src.services.market_values import references
from src.services.shown_price import ShownPrices, card_prices

KEY_CARDS = 6
HAND = 5
CURRENCY = "EUR"
# With three copies of one card there is no theme yet.
MAIN_ARCHETYPE_FROM = 4
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Catalog:
    cards: Mapping[int, ApiCard]
    alt_art: Mapping[int, int]  # passcode of an alternate artwork -> passcode of its card

    def card_id(self, passcode: int) -> int:
        return self.alt_art.get(passcode, passcode)

    def name(self, card_id: int) -> Optional[str]:
        card = self.cards.get(card_id)
        return card.name if card else None


def catalog_of(cards: Iterable[ApiCard]) -> Catalog:
    by_id = {card.id: card for card in cards}
    # An artwork whose number is a card of its own is that card.
    alt_art = {image: card for image, card in deck_export.alt_art_lookup(by_id.values()).items() if image not in by_id}
    return Catalog(by_id, alt_art)


@dataclass(frozen=True)
class Price:
    amount: Decimal
    exact: bool  # False: only a price of the card is known, not of one of its printings
    state: str = "normal"  # as in every list (``shown_price``)


class Prices:
    """The cheapest printing of each card, in EUR. Keep it for one request only."""

    def __init__(self, prices: ShownPrices, catalog: Catalog) -> None:
        self._table, self._catalog = prices.table(card_prices(catalog.cards.values())), catalog
        self._known: Dict[int, Optional[Price]] = {}

    def of(self, card_id: int) -> Optional[Price]:
        if card_id not in self._known:
            self._known[card_id] = self._cheapest(card_id)
        return self._known[card_id]

    def _cheapest(self, card_id: int) -> Optional[Price]:
        """Of the printings with a value; a mere offer or a price of the card counts only if there is none."""
        card = self._catalog.cards.get(card_id)
        found = [self._table.of(ref) for ref in references([card])] if card and card.card_sets else [self._table.of_card(card_id)]
        priced = [shown for shown in found if shown.cents is not None]
        if not priced:
            return None
        best = min(priced, key=lambda shown: (shown.of_card, shown.state == "offer_only", shown.cents))
        return Price(Decimal(best.cents or 0) / 100, not best.of_card, best.state)


def _sum(copies: Mapping[int, int], prices: Prices) -> Dict[str, Any]:
    """What these copies cost at the cheapest printing. ``unpriced`` copies are not in the amount.
    ``general``: it contains a price that is only known for the card, so it is shown as "from"."""
    amount, unpriced, general = Decimal(0), 0, False
    for card_id, count in copies.items():
        price = prices.of(card_id)
        if price is None:
            unpriced += count
        else:
            amount += price.amount * count
            general = general or not price.exact
    nothing_known = unpriced > 0 and unpriced == sum(copies.values())
    return {"amount": None if nothing_known else str(amount.quantize(CENT)), "currency": CURRENCY, "unpriced": unpriced, "general": general}


def _price(price: Optional[Price]) -> Optional[Dict[str, Any]]:
    return {"amount": f"{price.amount:.2f}", "currency": CURRENCY, "exact": price.exact, "state": price.state} if price else None


def _archetypes(main: List[int], extra: List[int], catalog: Catalog) -> List[Dict[str, Any]]:
    """In the Main and Extra Deck; the catalog knows one archetype per card."""
    found: Dict[str, Dict[str, Any]] = {}
    for section, ids in (("main", main), ("extra", extra)):
        for card_id, count in Counter(ids).items():
            card = catalog.cards.get(card_id)
            if card and card.archetype:
                entry = found.setdefault(card.archetype, {"name": card.archetype, "cards": set(), "main": 0, "extra": 0})
                entry["cards"].add(card_id)
                entry[section] += count
    result = [{**entry, "cards": len(entry["cards"]), "copies": entry["main"] + entry["extra"]} for entry in found.values()]
    return sorted(result, key=lambda entry: (-entry["copies"], entry["name"].lower()))


def _curve(main: List[int], extra: List[int], catalog: Catalog) -> List[Dict[str, Any]]:
    found: Dict[Tuple[str, int], Dict[str, int]] = {}
    for section, ids in (("main", main), ("extra", extra)):
        for card_id in ids:
            card = catalog.cards.get(card_id)
            if card is None or vocabulary.card_kind(card.type) != "monster":
                continue
            kind, value = (("link", card.linkval) if "Link" in card.type
                           else ("rank" if "XYZ" in card.type.upper() else "level", card.level))
            if value is not None:
                found.setdefault((kind, value), {"main": 0, "extra": 0})[section] += 1
    order = ("level", "rank", "link")
    return [{"kind": kind, "value": value, **counts}
            for (kind, value), counts in sorted(found.items(), key=lambda item: (order.index(item[0][0]), item[0][1]))]


def _key_cards(sections: Mapping[str, List[int]], passcodes: Mapping[int, int], archetypes: List[Dict[str, Any]],
               cover: Optional[int], catalog: Catalog) -> List[Dict[str, Any]]:
    """The chosen cover, the most frequent archetype, the Extra Deck, then the rest; each by copies."""
    played = Counter(sections["main"] + sections["extra"])
    top = archetypes[0]["name"] if archetypes and archetypes[0]["copies"] >= MAIN_ARCHETYPE_FROM else None

    def rank(card_id: int) -> Tuple[int, int, str, int]:
        card = catalog.cards.get(card_id)
        group = (0 if top and card and card.archetype == top else 1 if card_id in sections["extra"]
                 else 2 if card else 3)
        return group, -played[card_id], (card.name if card else "").lower(), card_id

    chosen = catalog.card_id(cover) if cover is not None else None
    ordered = sorted(played, key=rank)
    if chosen is not None:
        ordered = [chosen, *(card_id for card_id in ordered if card_id != chosen)]
    return [{
        "card_id": card_id, "name": catalog.name(card_id), "copies": played[card_id],
        "image_id": cover if card_id == chosen else passcodes.get(card_id, card_id),
    } for card_id in ordered[:KEY_CARDS]]


def key_passcodes(main: Iterable[int], extra: Iterable[int], catalog: Catalog, cover: Optional[int] = None) -> List[int]:
    """The artworks that stand for a deck, the same as in ``key_cards`` of its summary."""
    played = {"main": list(main), "extra": list(extra)}
    sections = {name: [catalog.card_id(passcode) for passcode in ids] for name, ids in played.items()}
    passcodes: Dict[int, int] = {}
    for name, ids in played.items():
        for passcode, card_id in zip(ids, sections[name]):
            passcodes.setdefault(card_id, passcode)
    archetypes = _archetypes(sections["main"], sections["extra"], catalog)
    return [card["image_id"] for card in _key_cards(sections, passcodes, archetypes, cover, catalog)]


def _automatic_text(sections: Mapping[str, List[int]], counts: Mapping[str, int], archetypes: List[Dict[str, Any]],
                    catalog: Catalog) -> str:
    """At most two sentences, built from the numbers only. Empty as long as there is too little to count."""
    monsters = [card for card_id in sections["main"]
                if (card := catalog.cards.get(card_id)) and vocabulary.card_kind(card.type) == "monster"]
    sentences: List[str] = []
    races = Counter(card.race for card in monsters if card.race).most_common(1)
    if races and len(monsters) >= 5 and races[0][1] * 2 > len(monsters):
        sentences.append(f"Mostly {races[0][0]} monsters, {races[0][1]} of {len(monsters)}.")
    elif counts["main"] >= 5 and counts["spells"] > counts["monsters"]:
        sentences.append("More spells than monsters.")
    elif counts["main"] and (not archetypes or archetypes[0]["copies"] < MAIN_ARCHETYPE_FROM):
        sentences.append(f"No archetype has more than {MAIN_ARCHETYPE_FROM - 1} cards.")

    high = sum(1 for card in monsters if (card.level or 0) >= 8)
    if not sections["extra"] and counts["main"]:
        sentences.append("No Extra Deck." if sections["side"] else "No Extra Deck and no Side Deck.")
    elif high >= 5:
        sentences.append(f"{high} of level 8 or higher.")
    elif counts["extra"] >= 5:
        groups: Counter = Counter()
        for card_id in sections["extra"]:
            card = catalog.cards.get(card_id)
            for word, label in (("Link", "Link"), ("XYZ", "Xyz"), ("Synchro", "Synchro"), ("Fusion", "Fusion")):
                if card and word in card.type:
                    groups[label] += 1
                    break
        for label, count in groups.most_common(1):
            if count * 2 > counts["extra"]:
                sentences.append(f"{count} of {counts['extra']} Extra Deck cards are {label} monsters.")
    return " ".join(sentences[:2])


def _legality(deck: Deck, ban_list: Optional[BanList], catalog: Catalog) -> Dict[str, Any]:
    result = deck_rules.check(deck, ban_list, catalog.cards, catalog.alt_art)
    genesys = None
    if ban_list and result.points is not None:
        genesys = {"points": result.points, "limit": ban_list.max_points}
    return {
        "banlist": ban_list.name if ban_list else None, "family": ban_list.family if ban_list else None,
        "date": ban_list.date if ban_list else None, "state": result.state, "genesys": genesys,
        "reason": result.reason,
        "problems": [{"code": problem.code, "card_id": problem.card_id, "found": problem.found,
                      "name": catalog.name(problem.card_id) if problem.card_id is not None else None,
                      "allowed": problem.allowed, "section": problem.section} for problem in result.problems],
    }


def summarize(deck: Deck, catalog: Catalog, *, ban_list: Optional[BanList] = None,
              owned_map: Optional[Mapping[int, int]] = None, prices: Optional[Prices] = None,
              cover: Optional[int] = None, with_cards: bool = False) -> Dict[str, Any]:
    """Everything the pages show about ``deck`` (``DeckSummary`` in ``src/api/models_decks.py``).

    ``owned_map``: owned copies by the card's own passcode; ``None`` if no collection was chosen, then nothing
    is said about owning. ``cover``: only if the owner chose one. ``with_cards`` adds a line per card and the
    value of the whole deck, which the deck list does not need.
    """
    passcodes: Dict[int, int] = {}  # the artwork the deck uses of a card
    sections: Dict[str, List[int]] = {}
    for name in SECTIONS:
        sections[name] = [catalog.card_id(passcode) for passcode in getattr(deck, name)]
        for passcode, card_id in zip(getattr(deck, name), sections[name]):
            passcodes.setdefault(card_id, passcode)
    main, extra = sections["main"], sections["extra"]
    needed = Counter(card_id for ids in sections.values() for card_id in ids)

    kinds = Counter(vocabulary.card_kind(catalog.cards[card_id].type) if card_id in catalog.cards else "unknown"
                    for card_id in main)
    counts = {
        "main": len(main), "extra": len(extra), "side": len(sections["side"]), "monsters": kinds["monster"],
        "spells": kinds["spell"], "traps": kinds["trap"],
        "unknown": sum(count for card_id, count in needed.items() if card_id not in catalog.cards),
    }
    hand_traps = sorted(({"card_id": card_id, "name": catalog.name(card_id), "copies": count}
                         for card_id, count in Counter(main).items() if is_hand_trap_card(catalog.cards.get(card_id))),
                        key=lambda entry: (-entry["copies"], str(entry["name"]).lower()))
    hand_trap_count = sum(entry["copies"] for entry in hand_traps)
    archetypes = _archetypes(main, extra, catalog)

    def chance(successes: int) -> Optional[float]:
        return round(opening_hand_probability(len(main), successes, HAND), 4) if len(main) >= HAND else None

    result: Dict[str, Any] = {
        "counts": counts, "archetypes": archetypes,
        "main_archetype": (archetypes[0]["name"] if archetypes and archetypes[0]["copies"] >= MAIN_ARCHETYPE_FROM
                           else None),
        "curve": _curve(main, extra, catalog), "hand_traps": {"copies": hand_trap_count, "cards": hand_traps},
        "opening_hand": {"cards": HAND, "monster": chance(kinds["monster"]),
                         "spell_or_trap": chance(kinds["spell"] + kinds["trap"]), "hand_trap": chance(hand_trap_count)},
        "key_cards": _key_cards(sections, passcodes, archetypes, cover, catalog),
        "legality": _legality(deck, ban_list, catalog), "card_ids": list(needed),
        "automatic_text": _automatic_text(sections, counts, archetypes, catalog),
        "owned": None, "missing": [], "missing_cost": None, "value": None, "cards": None,
    }

    missing: Dict[int, int] = {}
    if owned_map is not None:
        missing = {card_id: count - owned_map.get(card_id, 0) for card_id, count in needed.items()
                   if owned_map.get(card_id, 0) < count}
        total, lacking = sum(needed.values()), sum(missing.values())
        result["owned"] = {"needed": total, "owned": total - lacking, "missing": lacking,
                           "share": round((total - lacking) / total, 4) if total else None}
        by_name = sorted(missing, key=lambda card_id: (catalog.name(card_id) or "", card_id))
        result["missing"] = [{"card_id": card_id, "name": catalog.name(card_id), "quantity": missing[card_id],
                              "price": _price(prices.of(card_id)) if prices else None} for card_id in by_name]
        if prices:
            result["missing_cost"] = _sum(missing, prices)
    if with_cards:
        rules = deck_rules.Rules(ban_list, catalog.cards, catalog.alt_art)
        copies = {name: Counter(ids) for name, ids in sections.items()}
        result["cards"] = [{
            "card_id": card_id, "name": catalog.name(card_id), **{name: copies[name][card_id] for name in SECTIONS},
            "owned": owned_map.get(card_id, 0) if owned_map is not None else None,
            "missing": missing.get(card_id, 0) if owned_map is not None else None,
            "allowed": rules.allowed(card_id), "points": rules.points(card_id),
            "price": _price(prices.of(card_id)) if prices else None,
        } for card_id in needed]
        if prices:
            result["value"] = _sum(needed, prices)
    return result
