"""Which Cardmarket product and which TCGplayer product is which printing.

Neither source names both sides, so the link is worked out and says how sure it is:

* A Cardmarket *expansion* is matched to a set by the cards it contains, and by the name its sealed products
  carry ("... (Korean) Booster Box" is not the English set).
* One product and one rarity of a card in that set: ``exact``.
* As many products as rarities: Cardmarket numbers the versions in a rarity order that is the same within a set, but
  not in all sets. The order is read from the prices: a rarity that is clearly dearer in the US must be dearer at
  Cardmarket too. A link counts as proven (``price order``) when that holds against every other version whose price
  differs, for the card itself or for the set as a whole. Otherwise it stays unconfirmed.
* Everything else, and every unconfirmed link, keeps the whole group of possible products.

A link the owner or an assistant recorded wins over all of this. TCGplayer names number and rarity, so
its links are exact or missing.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlencode, urlsplit

from src.core import rarities
from src.services.catalog_sets import name_key as set_key

# The usual order of Cardmarket's versions (V.1, V.2, ...). Only a starting point, see _set_order.
ORDER = ("Common", "Short Print", "Rare", "Super Rare", "Ultra Rare", "Secret Rare", "Platinum Secret Rare",
         "Quarter Century Secret Rare", "Prismatic Collector's Rare", "Collector's Rare", "Prismatic Ultimate Rare",
         "Ultimate Rare", "Ghost Rare", "Starlight Rare", "Grand Master Rare")
OVERLAP, MARGIN = 0.8, 0.1  # shared cards of set and expansion, and the lead over the next set
FEW_CARDS = 5  # a promo with one or two cards looks like many others
NAMED, NAMED_OVERLAP = 0.7, 0.6  # with a fitting name fewer shared cards are enough: many sets are listed incompletely
CLEAR_GAP = 2.0  # a price gap in the US that shows an order
SAME_PRICE = 1.5  # versions this close may be confused without harm
VOTES, AGREEMENT = 5, 0.95  # cards of a set that show the order of two rarities, and how many of them must agree
FOREIGN = re.compile(r"\((?:[^)]*\b)?(korean|japanese|ocg|asian|chinese)\b[^)]*\)", re.I)

EXACT, ORDERED, RECORDED, OPEN = "exact", "price order", "recorded", "unconfirmed"

Printing = Tuple[int, str, str]  # card id, set code, rarity

SHOP = "https://www.cardmarket.com/en/YuGiOh/Products"  # only given to people as a link, the app never opens it


def product_page(product: int) -> str:
    return f"{SHOP}?{urlencode({'idProduct': product})}"


def search_page(*wanted: str) -> str:
    return f"{SHOP}/Search?{urlencode({'searchString': ' '.join(wanted)})}"


def is_shop_page(url: Optional[str]) -> bool:
    """Whether an address that somebody typed in leads to Cardmarket, and nowhere else."""
    try:
        parts = urlsplit(url or "")
        return parts.scheme == "https" and parts.netloc.lower() in ("cardmarket.com", "www.cardmarket.com")
    except ValueError:
        return False


def name_key(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\((v\.?\s*\d+|[^()]*(rare|version|art|artwork))[^()]*\)", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


@dataclass(frozen=True)
class Link:
    """``products``: the product, or for an unconfirmed link all that are possible."""

    products: Tuple[int, ...]
    method: str

    @property
    def confirmed(self) -> bool:
        return self.method != OPEN


def sets_of(cards: Iterable[Any], source_names: Mapping[Tuple[str, str], str] = MappingProxyType({})) -> Dict[Tuple[str, str], Dict[str, Dict[str, List[Printing]]]]:
    """(set name, prefix) -> card -> rarity -> printings. ``source_names``: of sets that somebody gave another name."""
    sets: Dict[Tuple[str, str], Dict[str, Dict[str, List[Printing]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for card in cards:
        for printing in card.card_sets or []:
            known = rarities.find(printing.set_rarity)
            row = (int(card.id), printing.set_code, printing.set_rarity)
            prefix = printing.set_code.split("-")[0]
            same = sets[(source_names.get((prefix, set_key(printing.set_name)), printing.set_name), prefix)][name_key(card.name)][
                known.name if known else printing.set_rarity]
            if row not in same:
                same.append(row)
    return sets


PACKAGING = re.compile(r"\(\d+x? [^()]*\)|\b(booster box|boosters?|cases?|display|special edition|deluxe edition|"
                       r"super edition|mini box|\d-pack tuckbox|tuckbox|blister|card pack)\b", re.I)


def words(name: str) -> Set[str]:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower().replace("'", "")
    return set(re.findall(r"[a-z0-9]+", text))


def label_similarity(labels: Iterable[str], set_name: str) -> float:
    """How well the names of an expansion's sealed products fit a set name (1 = the same words)."""
    wanted, best = words(set_name), 0.0
    for label in labels:
        have = words(PACKAGING.sub(" ", label))
        if have and wanted:
            best = max(best, len(have & wanted) / len(have | wanted))
    return best


def match_expansions(products: Sequence[Mapping[str, Any]], sealed: Sequence[Mapping[str, Any]],
                     sets: Mapping[Tuple[str, str], Mapping[str, Any]]) -> Dict[Tuple[str, str], List[int]]:
    """Set -> its expansion, or all that are possible when it cannot be decided."""
    cards_of: Dict[int, Set[str]] = defaultdict(set)
    for product in products:
        cards_of[product["idExpansion"]].add(name_key(product["name"]))
    labels: Dict[int, List[str]] = defaultdict(list)
    for product in sealed:
        labels[product["idExpansion"]].append(product["name"])
    holding: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
    for key, cards in sets.items():
        for card in cards:
            holding[card].add(key)
    possible: Dict[int, Dict[Tuple[str, str], Tuple[float, float]]] = {}
    for expansion, cards in cards_of.items():
        names = labels.get(expansion) or []
        if names and all(FOREIGN.search(n) for n in names):
            continue
        fits = {}
        for key, hits in Counter(key for card in cards for key in holding.get(card, ())).items():
            overlap = hits / len(cards | set(sets[key]))
            label = label_similarity(names, key[0]) if overlap >= 0.2 else 0.0
            if (overlap >= OVERLAP and hits >= FEW_CARDS) or (label >= NAMED and hits >= NAMED_OVERLAP * min(len(cards), len(sets[key]))):
                fits[key] = (label, overlap)
        possible[expansion] = _best(fits)
    found: Dict[Tuple[str, str], Dict[int, Tuple[float, float]]] = defaultdict(dict)
    for expansion, fits in possible.items():
        for key, score in fits.items():
            found[key][expansion] = score
    return {key: sorted(_best(fits)) for key, fits in found.items()}


def _best(fits: Mapping[Any, Tuple[float, float]]) -> Dict[Any, Tuple[float, float]]:
    """The one that fits clearly best: by name if a name fits, else by cards; all of them if none leads."""
    if len(fits) < 2:
        return dict(fits)
    top = max(label for label, _ in fits.values())
    if top >= NAMED:
        fits = {k: v for k, v in fits.items() if v[0] == top}
    most = max(overlap for _, overlap in fits.values())
    return {k: v for k, v in fits.items() if v[1] > most - MARGIN}


Prices = Mapping[int, float]
Votes = Dict[Tuple[str, str], List[int]]


def _rank(rarity: str) -> Tuple[int, int]:
    return (ORDER.index(rarity), 0) if rarity in ORDER else (len(ORDER), -rarities.order(rarity))


def _gap(a: Optional[float], b: Optional[float], at_least: float) -> int:
    """1 if ``b`` is clearly dearer, -1 if ``a`` is, else 0."""
    if not a or not b:
        return 0
    return 1 if b >= a * at_least else -1 if a >= b * at_least else 0


def _set_order(groups: Sequence[Tuple[List[str], List[int], Mapping[str, float]]], europe: Prices) -> Tuple[List[str], Votes]:
    """The order of rarities in one set, and for every pair how many cards show it (for, against)."""
    names = sorted({r for present, _, _ in groups for r in present}, key=_rank)

    def count(order: Sequence[str]) -> Votes:
        votes: Votes = defaultdict(lambda: [0, 0])
        position = {r: i for i, r in enumerate(order)}
        for present, products, us in groups:
            line = sorted(present, key=position.__getitem__)
            for (i, a), (j, b) in combinations(enumerate(line), 2):
                here, there = _gap(europe.get(products[i]), europe.get(products[j]), SAME_PRICE), _gap(us.get(a), us.get(b), CLEAR_GAP)
                if here and there:
                    votes[a, b][here != there] += 1
        return votes

    order, votes = names, count(names)
    for _ in range(len(names) ** 2):  # move one rarity as long as that explains more prices
        best = None
        for start in range(len(order)):
            for end in range(len(order)):
                if start == end:
                    continue
                trial = order[:start] + order[start + 1:]
                trial.insert(end, order[start])
                counted = count(trial)
                gain = sum(v[1] for v in votes.values()) - sum(v[1] for v in counted.values())
                if gain > 0 and (best is None or gain > best[0]):
                    best = (gain, trial, counted)
        if best is None:
            break
        _, order, votes = best
    return order, votes


def cardmarket_links(sets: Mapping[Tuple[str, str], Mapping[str, Mapping[str, List[Printing]]]],
                     products: Sequence[Mapping[str, Any]], expansions: Mapping[Tuple[str, str], Sequence[int]],
                     europe: Prices, us: Mapping[Printing, float]) -> Dict[Printing, Link]:
    """``europe``: price by Cardmarket product, ``us``: price by printing, both only used to check an order."""
    listed: Dict[int, Dict[str, List[int]]] = defaultdict(lambda: defaultdict(list))
    for product in products:
        listed[product["idExpansion"]][name_key(product["name"])].append(product["idProduct"])
    links: Dict[Printing, Link] = {}
    for key, cards in sets.items():
        possible, ordered = expansions.get(key) or [], []
        for card, by_rarity in cards.items():
            found = sorted(p for e in possible for p in listed[e].get(card, ()))
            printings = [p for group in by_rarity.values() for p in group]
            if not found:
                continue
            if len(possible) == 1 and len(found) == len(by_rarity) == 1:
                links.update((p, Link((found[0],), EXACT)) for p in printings)
                continue
            links.update((p, Link(tuple(found), OPEN)) for p in printings)
            if len(possible) == 1 and len(found) == len(by_rarity):
                prices = {r: next((us[p] for p in group if us.get(p)), 0.0) for r, group in by_rarity.items()}
                ordered.append((by_rarity, found, prices))
        if ordered:
            order, votes = _set_order([(list(b), f, u) for b, f, u in ordered], europe)
            for by_rarity, found, prices in ordered:
                line = [r for r in order if r in by_rarity]
                for i, rarity in enumerate(line):
                    if all(_proven(line, i, j, found, europe, prices, votes) for j in range(len(line)) if j != i):
                        links.update((p, Link((found[i],), ORDERED)) for p in by_rarity[rarity])
    return links


def _proven(line: Sequence[str], i: int, j: int, products: Sequence[int], europe: Prices, us: Mapping[str, float],
            votes: Votes) -> bool:
    """Whether version ``i`` cannot be version ``j`` of the same card."""
    i, j = min(i, j), max(i, j)
    a, b = europe.get(products[i]), europe.get(products[j])
    if not a or not b:
        return False
    here, there = _gap(a, b, SAME_PRICE), _gap(us.get(line[i]), us.get(line[j]), CLEAR_GAP)
    if here and there:
        return here == there
    if not here:
        return True
    agree, against = votes.get((line[i], line[j]), (0, 0))
    return agree >= VOTES and agree >= AGREEMENT * (agree + against)


def tcgplayer_links(sets: Mapping[Tuple[str, str], Mapping[str, Mapping[str, List[Printing]]]],
                    products: Sequence[Sequence[Any]], groups: Mapping[str, str]) -> Dict[Printing, Tuple[int, ...]]:
    """By number and rarity. Several products (artworks, a reprint with the same numbers) are narrowed by set name."""
    known: Dict[Tuple[str, str], List[Tuple[int, str]]] = defaultdict(list)
    for product, group, _, number, rarity in products:
        if number:
            found = rarities.find(rarity)
            known[str(number).strip().upper(), found.name if found else str(rarity)].append(
                (product, name_key(groups.get(str(group), ""))))
    links = {}
    for (set_name, _), cards in sets.items():
        wanted = name_key(set_name)
        for by_rarity in cards.values():
            for rarity, printings in by_rarity.items():
                for printing in printings:
                    found = known.get((printing[1].upper(), rarity), [])
                    if len(found) > 1:
                        found = [f for f in found if f[1] == wanted] or found
                    if found:
                        links[printing] = tuple(sorted(f[0] for f in found))
    return links


CASE = re.compile(r"^(?P<name>.+?)\s+Case \((?P<boxes>\d+) Booster Boxes\)$")


def sealed_rows(sealed: Sequence[Mapping[str, Any]], products: Sequence[Sequence[Any]]) -> List[Dict[str, Any]]:
    """Every sealed product with its TCGplayer twin (only when the names have the same words and there is one) and,
    for a case, the box it contains."""
    theirs: Dict[frozenset, List[int]] = defaultdict(list)
    for product, _, name, number, _ in products:
        if not number:
            theirs[frozenset(words(re.sub(r"\[[^\]]*\]", " ", name)))].append(product)
    by_name = {(p["idExpansion"], p["name"]): p["idProduct"] for p in sealed}
    own = Counter(frozenset(words(p["name"])) for p in sealed)
    rows = []
    for product in sealed:
        key = frozenset(words(product["name"]))
        twins = theirs.get(key, []) if own[key] == 1 else []
        case = CASE.match(product["name"])
        box = by_name.get((product["idExpansion"], f"{case['name']} Booster Box")) if case else None
        rows.append({"id": product["idProduct"], "name": product["name"], "category": product.get("categoryName") or "",
                     "tcgplayer": twins[0] if len(twins) == 1 else None,
                     "contains": [box, int(case["boxes"])] if box else None})
    return rows
