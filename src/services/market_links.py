"""Which Cardmarket product and which TCGplayer product is which printing.

Neither source names both sides, so the link is worked out and says how sure it is:

* A Cardmarket *expansion* is matched to a set by the cards it contains, and by the name its sealed products
  carry ("... (Korean) Booster Box" is not the English set).
* One product and one rarity of a card in that set: ``exact``.
* As many products as rarities: the products of a card are taken in the order of their numbers, and the rarities of a set
  in one order. Cardmarket documents neither; both are worked out from product numbers and prices, and they have
  exceptions: versions that were added later, a second artwork, products that are no version of the set, and sets whose
  product numbers follow no order at all. Which order it is differs from set to set and is read from the prices of all
  its cards: a rarity that is dearer in the US must be dearer at Cardmarket too. If very clear prices show several cards
  that differ, only the prices of a card itself count in that set (:func:`_numbered`). A number alone proves nothing.
  Two rarities that cost about the same are told apart by versions that somebody
  stated: a typed-in page address names number and rarity ("-V2-Ultra-Rare"), a recorded link a product. One card alone
  only says something about itself; two that agree say it about the set.
* A link counts as proven (``price order``) when the version is told apart from every other one of the card, by the set
  or by clear prices of the card itself. A card whose own prices or whose place in the list speak against the order of
  the set gets nothing from the set; very clear prices give it an order of its own.
* An unconfirmed link keeps the products it can still be, by number. One is only called the likeliest if there is evidence for it.

A link the owner or an assistant recorded wins over all of this. TCGplayer names number and rarity, so
its links are exact or missing.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from itertools import combinations, islice
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlencode

from src.core import rarities
from src.services.catalog_sets import name_key as set_key

# Where the search for the order of a set starts, see _set_order. It is no knowledge: sets differ from it, so it neither
# proves nor suggests a version.
ORDER = ("Common", "Short Print", "Rare", "Super Rare", "Ultra Rare", "Secret Rare", "Platinum Secret Rare",
         "Quarter Century Secret Rare", "Prismatic Collector's Rare", "Collector's Rare", "Prismatic Ultimate Rare",
         "Ultimate Rare", "Ghost Rare", "Starlight Rare", "Grand Master Rare")
OVERLAP, MARGIN = 0.8, 0.1  # shared cards of set and expansion, and the lead over the next set
FEW_CARDS = 5  # a promo with one or two cards looks like many others
NAMED, NAMED_OVERLAP = 0.7, 0.6  # with a fitting name fewer shared cards are enough: many sets are listed incompletely
CLEAR_GAP = 2.0  # a price gap in the US that shows an order
SAME_PRICE = 1.5  # versions this close may be confused without harm
VOTES, AGREEMENT = 5, 0.95  # cards of a set that show the order of two rarities, and how many of them must agree
VERSIONED = 610_000  # from this product on versions carry number and rarity in their address; an older set has "-V-1"
OWN_GAP = 3.0  # between all versions of a card, in the US and at Cardmarket: then its prices alone say which is which
WORTH = 1.0  # and the dearer one costs at least this much: differences of a few cents turn from month to month
EVIDENCE = 4.0  # how clearly the prices of a whole set must speak for the order of two rarities (see _strength)
LEANING = 3.0  # the same, to say that one version is likelier: such a sum is chance in less than 1 of 300 cases
NEIGHBOURS = 2  # listed products on each side that show whether a version stands where the set has this rarity
FOREIGN = re.compile(r"\((?:[^)]*\b)?(korean|japanese|ocg|asian|chinese)\b[^)]*\)", re.I)

EXACT, ORDERED, RECORDED, OPEN = "exact", "price order", "recorded", "unconfirmed"

# TCGplayer's own names for rarities the catalog calls otherwise. Only used when the catalog's name finds nothing.
TCG_NAMES = {"Collector's Rare": "Prismatic Collector's Rare", "Ultimate Rare": "Prismatic Ultimate Rare",
             "Duel Terminal Normal Parallel Rare": "Duel Terminal Technology Common",
             "Duel Terminal Ultra Parallel Rare": "Duel Terminal Technology Ultra Rare"}

Printing = Tuple[int, str, str]  # card id, set code, rarity

SAME_VERSION = {"Short Print": "Common", "Super Short Print": "Common"}  # printed less often, but the same version

SHOP = "https://www.cardmarket.com/en/YuGiOh/Products"  # only given to people as a link, the app never opens it


def product_page(product: int, path: Optional[str] = None) -> str:
    """``path``: of its normal page, see :func:`page_paths`. The address with the number also works, but Cardmarket sends
    people through a check first."""
    return f"{SHOP}/Singles/{path}" if path else f"{SHOP}?{urlencode({'idProduct': product})}"


def search_page(*wanted: str) -> str:
    return f"{SHOP}/Search?{urlencode({'searchString': ' '.join(wanted)})}"


def slug(name: str) -> str:
    """A name as Cardmarket writes it in its addresses: "I:P Masquerena" -> "IP-Masquerena"."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return "-".join(re.sub(r"[^A-Za-z0-9\s-]", "", text).replace("-", " ").split())


TYPED = re.compile(r"^https://(?:www\.)?cardmarket\.com/[^?#]*/Products/Singles/(?P<set>[^/?#]+)/(?P<card>[^/?#]+)")
VERSION = re.compile(r"^(?P<card>.+)-V-?(?P<number>\d{1,2})-(?P<rarity>[A-Za-z0-9-]+)$")


def typed_versions(pages: Iterable[Optional[str]]) -> Set[Tuple[str, str, int, str]]:
    """What page addresses that somebody typed in say about versions: (set, card, number, rarity). It counts for the card
    in the address, whatever printing it was typed in for."""
    found = set()
    for page in pages:
        address = TYPED.match(page or "")
        version = VERSION.match(address["card"]) if address else None
        rarity = rarities.find(version["rarity"]) if version else None
        if address and version and rarity:
            found.add((address["set"].lower(), name_key(version["card"]), int(version["number"]), rarity.name))
    return found


# What the addresses that were compared show about the way Cardmarket writes them. Outside of it none is made up: a wrong
# one leads to an empty page, the one with the product number always to the right one.
WRITTEN = re.compile(r"[A-Za-z0-9 ,!:'\"/&()-]+")  # every other sign was in no name
NOT_AS_WRITTEN = re.compile(r"neo-spacian", re.I)  # "NeoSpacian-..."
IN_ADDRESSES = frozenset(("Common", "Super Rare", "Ultra Rare", "Secret Rare", "Platinum Secret Rare", "Quarter Century Secret Rare",
                          "Starlight Rare"))


def page_paths(sets: Mapping[Tuple[str, str], Mapping[str, Mapping[str, List[Printing]]]], products: Sequence[Mapping[str, Any]],
               sealed: Sequence[Mapping[str, Any]], expansions: Mapping[Tuple[str, str], Sequence[int]],
               links: Mapping[Printing, Link], typed: Iterable[Optional[str]] = ()) -> Dict[int, str]:
    """Product -> the end of its normal page address, "<set>/<card>" or "<set>/<card>-V<number>-<rarity>".

    Only for a certain link, and only if Cardmarket's name of the set is known: from a page address somebody typed in
    (``typed``), or because its sealed products are called like the set. The V number is the place of the product, so it
    is only used where the product numbers of the set follow one order of rarities (:func:`_same_order`)."""
    known = {match["set"].lower(): match["set"] for match in (TYPED.match(page or "") for page in typed) if match}
    listed: Dict[int, Dict[str, List[Tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))
    for product in products:
        listed[product["idExpansion"]][name_key(product["name"])].append((product["idProduct"], product["name"]))
    labels: Dict[int, Set[str]] = defaultdict(set)
    for product in sealed:
        labels[product["idExpansion"]].add(slug(PACKAGING.sub(" ", product["name"])).lower())
    paths: Dict[int, str] = {}
    for key, cards in sets.items():
        possible, name = expansions.get(key) or [], slug(key[0])
        if len(possible) != 1 or not WRITTEN.fullmatch(key[0]) or not (name.lower() in known or name.lower() in labels[possible[0]]):
            continue
        name = known.get(name.lower(), name)
        in_order = _same_order(cards, links)
        for card, by_rarity in cards.items():
            found = sorted(listed[possible[0]].get(card, ()))
            for rarity, group in by_rarity.items():
                link = links.get(group[0])
                if not link or not link.confirmed:
                    continue
                place = next((i for i, (product, _) in enumerate(found) if product == link.products[0]), None)
                if place is None or not all(WRITTEN.fullmatch(written) and not NOT_AS_WRITTEN.search(written) for _, written in found):
                    continue
                path = f"{name}/{slug(found[place][1])}"
                if len(found) == 1:
                    paths[link.products[0]] = path
                elif card in in_order and min(found)[0] >= VERSIONED and rarity in IN_ADDRESSES:
                    paths[link.products[0]] = f"{path}-V{place + 1}-{slug(rarity)}"
    return paths


def _same_order(cards: Mapping[str, Mapping[str, List[Printing]]], links: Mapping[Printing, Link]) -> Set[str]:
    """The cards whose certain products stand in an order of rarities that another card of the set has too. None, if more
    than a few cards of the set have another order: then its product numbers do not go with the versions."""
    lines = {}
    for card, by_rarity in cards.items():
        certain = [(link.products[0], rarity) for rarity, group in by_rarity.items() if (link := links.get(group[0])) and link.confirmed]
        if len(by_rarity) > 1:
            lines[card] = list(combinations([rarity for _, rarity in sorted(certain)], 2))
    seen = Counter(pair for pairs in lines.values() for pair in pairs)
    odd = {card for card, pairs in lines.items() if any(seen[b, a] >= seen[a, b] for a, b in pairs)}
    if len(odd) > (1 - AGREEMENT) * sum(map(bool, lines.values())):
        return set()
    return {card for card, pairs in lines.items() if card not in odd and pairs and all(seen[pair] > 1 for pair in pairs)}


def name_key(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\((v\.?\s*\d+|[^()]*(rare|version|art|artwork))[^()]*\)", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


@dataclass(frozen=True)
class Link:
    """``products``: the product, or for an unconfirmed link all that are possible, by number. ``guess``: the first
    is the likeliest, see :func:`_suggested`.
    ``settles``: for each of them, how many other cards of the set get fewer possible products if a person keeps it.
    ``disputed``: what people stated contradicts each other, or what is known of the set."""

    products: Tuple[int, ...]
    method: str
    guess: bool = False
    settles: Tuple[int, ...] = field(default=(), compare=False)
    disputed: bool = field(default=False, compare=False)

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


@dataclass(frozen=True)
class _Card:
    """A card with as many products as rarities in one set."""

    printings: Mapping[str, List[Printing]]
    products: List[int]  # in the order Cardmarket entered them
    us: Mapping[str, float]
    regular: bool  # its products stand where the set has these versions, and its rarities are not in doubt
    doubtful: bool  # see _doubtful
    stated: Mapping[str, int]  # rarity -> place in ``products``, by a recorded product
    typed: Mapping[str, int]  # the same from the V number in an address: only right where numbers and versions go together


def _line(order: Sequence[str], card: _Card) -> List[str]:
    return [r for r in order if r in card.printings]


def _fits(line: Sequence[str], card: _Card) -> bool:
    return all(line[place] == rarity for rarity, place in card.stated.items())


def _shown(card: _Card, known: Set[Tuple[str, str]]) -> Set[Tuple[str, str]]:
    """The pairs of its own rarities, first one first, that the stated versions of a card prove. The first version stands
    before all others; one in the middle only says something once it is known which ones stand on one side of it. Nothing,
    if it contradicts what is ``known``."""
    found: Set[Tuple[str, str]] = set()
    if len(set(card.stated.values())) < len(card.stated):
        return found
    for rarity, place in card.stated.items():
        others = {r for r in card.printings if r != rarity}
        before = {r for r in others if (r, rarity) in known or card.stated.get(r, place) < place}
        after = {r for r in others if (rarity, r) in known or card.stated.get(r, place) > place}
        room = len(others) - place
        if before & after or len(before) > place or len(after) > room:
            return set()
        if len(before) == place:
            after = others - before
        elif len(after) == room:
            before = others - after
        found.update({(r, rarity) for r in before}, {(rarity, r) for r in after})
    return found


def _set_order(cards: Sequence[_Card], europe: Prices) -> Tuple[List[str], Votes]:
    """The order of rarities in one set, and for every pair how many cards show it (for, against)."""
    names = sorted({r for card in cards for r in card.printings}, key=_rank)

    alike: Dict[frozenset[str], List[_Card]] = defaultdict(list)  # cards with the same rarities have the same line
    for card in cards:
        alike[frozenset(card.printings)].append(card)
    said: Dict[Any, Tuple[int, int]] = {}

    def say(kind: frozenset[str], a: str, i: int, b: str, j: int) -> Tuple[int, int]:
        """How many of these cards show by their prices that ``a`` is product ``i`` and ``b`` product ``j``, or the reverse."""
        if (kind, a, i, b, j) not in said:
            both = [(here, there) for card in alike[kind] if (there := _gap(card.us.get(a), card.us.get(b), CLEAR_GAP))
                    and (here := _gap(europe.get(card.products[i]), europe.get(card.products[j]), SAME_PRICE))]
            agree = sum(here == there for here, there in both)
            said[kind, a, i, b, j] = agree, len(both) - agree
        return said[kind, a, i, b, j]

    def count(order: Sequence[str]) -> Tuple[int, Votes]:
        votes: Votes = {}
        wrong = 0
        for kind, same in alike.items():
            line = [r for r in order if r in kind]
            wrong += sum(not _fits(line, card) for card in same if card.stated)
            for (i, a), (j, b) in combinations(enumerate(line), 2):
                agree, contrary = say(kind, a, i, b, j)
                if agree or contrary:
                    before = votes.get((a, b), (0, 0))
                    votes[a, b] = [before[0] + agree, before[1] + contrary]
        return wrong, votes

    stated = Counter(pair for card in cards for pair in _shown(card, set()))

    def against(order: Sequence[str], counted: Tuple[int, Votes]) -> int:
        """What speaks against an order: cards whose prices or stated versions show another one, and every pair that
        stands the other way round than at the start, so that a single card never turns it. Two cards on which it was stated do."""
        turned = sum(names.index(a) > names.index(b) and stated[a, b] < 2 for a, b in combinations(order, 2))
        return counted[0] + sum(v[1] for v in counted[1].values()) + turned

    def search(order: List[str]) -> Tuple[List[str], Tuple[int, Votes]]:
        counted = count(order)
        for _ in range(len(names) ** 2):  # move one rarity as long as that explains more
            best = None
            for start in range(len(order)):
                for end in range(len(order)):
                    if start == end:
                        continue
                    trial = order[:start] + order[start + 1:]
                    trial.insert(end, order[start])
                    tried = count(trial)
                    if against(trial, tried) < against(*(best or (order, counted))):
                        best = (trial, tried)
            if best is None:
                break
            order, counted = best
        return order, counted

    # From both ends, because moving one at a time can end where nothing gets better although another order is right.
    found = min((search(names), search(names[::-1])), key=lambda one: against(*one))
    return found[0], found[1][1]


def _strength(cards: Sequence[_Card], order: Sequence[str], europe: Prices) -> Dict[Tuple[str, str], float]:
    """How clearly the prices of all cards together show that ``a`` stands before ``b`` and not the other way round:
    the sum of (US ratio x European ratio) in logarithms, in units of its own spread. Swapped versions turn its sign, and
    many small differences count as well as a few large ones."""
    found: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    for card in cards:
        prices = [(r, card.us.get(r), europe.get(p)) for r, p in zip(_line(order, card), card.products)]
        for (a, us_a, eu_a), (b, us_b, eu_b) in combinations(prices, 2):
            if us_a and us_b and eu_a and eu_b:
                found[a, b].append(math.log(us_b / us_a) * math.log(eu_b / eu_a))
    return {pair: sum(values) / (math.sqrt(sum(v * v for v in values)) or 1.0) for pair, values in found.items()}


def _steady(votes: Votes, pair: Tuple[str, str]) -> bool:
    agree, against = votes.get(pair, (0, 0))
    return agree >= AGREEMENT * (agree + against)


def _by_prices(cards: Sequence[_Card], order: Sequence[str], votes: Votes, europe: Prices) -> Set[Tuple[str, str]]:
    """The pairs of rarities whose order the prices prove for the whole set."""
    strength, sure = _strength(cards, order, europe), set()
    for pair in combinations(order, 2):
        (agree, against), shown, steady = votes.get(pair, (0, 0)), strength.get(pair, 0.0), _steady(votes, pair)
        if (steady or against == 1) and shown >= EVIDENCE or steady and agree >= VOTES and shown > 0:
            sure.add(pair)
    return sure


def _numbered(cards: Sequence[_Card], order: Sequence[str], europe: Prices) -> bool:
    """Whether the product numbers of a set follow one order of rarities, as far as very clear prices of its cards show.
    In some sets they do not, although the versions do: then the number of a product says nothing about its version."""
    fits = against = 0
    for card in cards:
        line = _line(order, card)
        shown = {_told_apart(card, line, i, j, europe, OWN_GAP, OWN_GAP, WORTH) for i, j in combinations(range(len(line)), 2)}
        against += False in shown
        fits += False not in shown and True in shown
    return against <= (1 - AGREEMENT) * (fits + against)


def _by_statements(cards: Sequence[_Card], order: Sequence[str], votes: Votes, known: Set[Tuple[str, str]], europe: Prices) -> Tuple[Set[Tuple[str, str]], Set[Tuple[str, str]]]:
    """``known`` and the pairs that stated versions prove for the whole set, and those on which statements contradict each
    other. Two different cards have to show the same order, one of them by its prices or both by statements, and none
    another one."""
    stated, sure = [(i, card) for i, card in enumerate(cards) if card.stated], set(known)
    priced: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
    for number, card in enumerate(cards) if stated else ():
        line = _line(order, card)
        for i, j in combinations(range(len(line)), 2):
            if _told_apart(card, line, i, j, europe):
                priced[line[i], line[j]].add(number)
    while True:
        shown: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
        for number, card in stated:
            for pair in _shown(card, sure):
                shown[pair].add(number)
        more = {pair for pair in combinations(order, 2) if pair not in sure and pair in shown and pair[::-1] not in shown
                and not votes.get(pair, (0, 0))[1] and len(shown[pair] | priced[pair]) > 1}
        if not more:
            return sure, {pair for pair in shown if pair[::-1] in shown}
        sure |= more


def _card_line(card: _Card, order: Sequence[str], europe: Prices) -> List[str]:
    """The rarities of a card in the order of its products: that of its set, but what was stated for the card itself or
    what its very clear prices show comes first."""
    line = _line(order, card)
    if _fits(line, card) or len(set(card.stated.values())) < len(card.stated):
        return _own_line(card, europe) or line
    rest, at = (r for r in line if r not in card.stated), {place: r for r, place in card.stated.items()}
    return _own_line(card, europe) or [at.get(place) or next(rest) for place in range(len(line))]


def _own_line(card: _Card, europe: Prices) -> Optional[List[str]]:
    """The only order that the card's own prices allow, if they are so clear."""
    names, products = sorted(card.printings, key=lambda r: card.us.get(r) or 0), sorted(card.products, key=lambda p: europe.get(p) or 0)
    us, eu = [card.us.get(r) or 0 for r in names], [europe.get(p) or 0 for p in products]
    if card.doubtful or any(b < WORTH or not _gap(a, b, OWN_GAP) for prices in (us, eu) for a, b in zip(prices, prices[1:])):
        return None
    line = [names[products.index(p)] for p in card.products]
    return line if _fits(line, card) else None


def _regular(products: Sequence[int], listing: Sequence[int], at: Mapping[int, int], owner: Mapping[int, Tuple[str, int]],
             rarity_at: Mapping[int, str]) -> bool:
    """Whether the versions of a card were entered like those of the others: all in a row, or each one among products of
    the same rarity or the same place. A version that was added later stands somewhere else, and its place says nothing."""
    if at[products[-1]] - at[products[0]] == len(products) - 1:
        return True
    for product in products:
        card, place = owner[product]
        near: List[int] = []
        for step in (-1, 1):
            side = (q for q in (listing[i] for i in range(at[product] + step, len(listing) if step > 0 else -1, step)) if owner.get(q, ("", 0))[0] != card)
            near += islice(side, NEIGHBOURS)
        same = sum(1 for q in near if q in owner and (owner[q][1] == place or rarity_at.get(q) == rarity_at.get(product)))
        if same * 2 < len(near):
            return False
    return True


def cardmarket_links(sets: Mapping[Tuple[str, str], Mapping[str, Mapping[str, List[Printing]]]],
                     products: Sequence[Mapping[str, Any]], expansions: Mapping[Tuple[str, str], Sequence[int]],
                     europe: Prices, us: Mapping[Printing, float], recorded: Mapping[Printing, int] = MappingProxyType({}),
                     versions: Iterable[Tuple[str, str, int, str]] = (),
                     american: Mapping[str, Set[str]] = MappingProxyType({}),
                     before: Mapping[Printing, int] = MappingProxyType({})) -> Dict[Printing, Link]:
    """``europe``: price by Cardmarket product, ``us``: price by printing, both only used to check an order.
    ``recorded``: products people stated, ``versions``: see :func:`typed_versions`, ``american``: the rarities TCGplayer
    has for a number. ``before``: the products that were proven last time; a proof stays until something contradicts
    it, so that a set near the limit does not change from week to week."""
    listed: Dict[int, Dict[str, List[int]]] = defaultdict(lambda: defaultdict(list))
    for product in products:
        listed[product["idExpansion"]][name_key(product["name"])].append(product["idProduct"])
    typed: Dict[Tuple[str, str], List[Tuple[int, str]]] = defaultdict(list)
    for set_slug, card, number, rarity in versions:
        typed[set_slug, card].append((number, rarity))
    links: Dict[Printing, Link] = {}
    for key, cards in sets.items():
        possible, groups = expansions.get(key) or [], []
        for card, by_rarity in cards.items():
            found = sorted(p for e in possible for p in listed[e].get(card, ()))
            printings = [p for group in by_rarity.values() for p in group]
            if not found:
                continue
            if len(possible) == 1 and len(found) == len(by_rarity) == 1:
                links.update((p, Link((found[0],), EXACT)) for p in printings)
                continue
            links.update((p, Link(tuple(found), OPEN)) for p in printings)
            if len(possible) == 1 and len(found) == len(by_rarity) == len(_plain(by_rarity)) and not any(rarities.is_junk(r) for r in by_rarity):
                groups.append((card, by_rarity, found))
        if groups:
            links.update(_ordered(groups, cards, listed[possible[0]], typed, slug(key[0]).lower(), europe, us, recorded, american, before))
    return links


def _ordered(groups: Sequence[Tuple[str, Mapping[str, List[Printing]], List[int]]], cards: Mapping[str, Mapping[str, Any]],
             listed: Mapping[str, Sequence[int]], typed: Mapping[Tuple[str, str], Sequence[Tuple[int, str]]], set_slug: str,
             europe: Prices, us: Mapping[Printing, float], recorded: Mapping[Printing, int],
             american: Mapping[str, Set[str]], before: Mapping[Printing, int]) -> Dict[Printing, Link]:
    """The links of one set's cards that have as many products as rarities."""
    def read(card: str, by_rarity: Mapping[str, List[Printing]], found: List[int], regular: bool) -> _Card:
        prices = {r: next((us[p] for p in group if us.get(p)), 0.0) for r, group in by_rarity.items()}
        by_address = {r: n - 1 for n, r in typed.get((set_slug, card), ()) if r in by_rarity and 0 < n <= len(found)}
        stated = {r: found.index(recorded[p]) for r, group in by_rarity.items() for p in group if recorded.get(p) in found}
        doubtful = _doubtful(by_rarity, american)
        return _Card(by_rarity, found, prices, regular and not doubtful, doubtful, stated, by_address)

    order, _ = _set_order([read(*group, True) for group in groups], europe)
    listing = sorted(p for found in listed.values() for p in found)
    at = {p: i for i, p in enumerate(listing)}
    owner = {p: (card, i) for card in cards for i, p in enumerate(sorted(listed.get(card, ())))}
    rarity_at = {p: r for _, by_rarity, found in groups for p, r in zip(found, [r for r in order if r in by_rarity])}
    rarity_at.update({listed[card][0]: next(iter(by_rarity)) for card, by_rarity in cards.items()
                      if len(by_rarity) == 1 and len(listed.get(card, ())) == 1})
    ready = [read(*group, _regular(group[2], listing, at, owner, rarity_at)) for group in groups]
    now = _settled(ready, europe)
    ready = now.cards
    backed = _backed(now.votes, now.sure)
    kept = [i for i, (card, line) in enumerate(zip(ready, now.lines)) if now.open[i] and now.numbered
            and _trusted(card, line, now.sure, backed, europe)
            and not any(_told_apart(card, line, a, b, europe) is False for a, b in combinations(range(len(line)), 2))
            and all(before.get(p) == product for rarity, product in zip(line, card.products) for p in card.printings[rarity])]
    now = replace(now, open=[[] if i in kept else pairs for i, pairs in enumerate(now.open)])
    extra: Dict[Any, List[int]] = {}
    turns: Dict[Any, bool] = {}  # whether one more statement changes the order: for every card of the same rarities alike
    contrary = Counter(pair for card in ready for pair in _shown(card, now.sure) if now.order.index(pair[0]) > now.order.index(pair[1]))
    contrary.update({(b, a): against for (a, b), (_, against) in now.votes.items() if against})

    def turned(kept: Sequence[_Card], at_card: int) -> bool:
        said = (frozenset(kept[at_card].printings), tuple(sorted(kept[at_card].stated.items())))
        if said not in turns:
            turns[said] = _set_order(kept, europe)[0] != now.order
        return turns[said]

    def settles(at_card: int, rarity: str, product: int) -> int:
        """How many other cards of the set get fewer possible versions if a person keeps this product for this rarity."""
        card = ready[at_card]
        place = card.products.index(product)
        line = _line(now.order, card)
        # Worked out once for cards that are alike: in everything their own prices show too, or a card could be counted
        # for one that it does not help.
        shown = tuple(_told_apart(card, line, i, j, europe) for i, j in combinations(range(len(line)), 2))
        own = _own_line(card, europe)
        same = (tuple(line), tuple(sorted(card.stated.items())), rarity, place, card.regular, card.doubtful, shown, own and tuple(own))
        if same not in extra:
            kept = [*ready[:at_card], replace(card, stated={**card.stated, rarity: place}), *ready[at_card + 1:]]
            if line[place] == rarity:  # the order stays, only more of it may be certain
                sure = _by_statements(kept, now.order, now.votes, now.by_prices, europe)[0] if now.numbered else now.sure
                after = [_open_pairs(c, line, sure, now.votes, europe) for c, line in zip(ready, now.lines)]
            # It can be the second card for another order, or tip one where little else holds it.
            elif any(contrary[pair] for pair in _shown(kept[at_card], now.sure)) or turned(kept, at_card):
                then = _settled(kept, europe)
                after = then.open
                after[at_card] = _open_pairs(card, _card_line(card, then.order, europe), then.sure, then.votes, europe)  # as if it were another card
            else:
                after = now.open
            extra[same] = [i for i, pairs in enumerate(after)
                           if _possible(len(now.lines[i]), pairs) < _possible(len(now.lines[i]), now.open[i])]
        return len(extra[same]) - (at_card in extra[same])

    links: Dict[Printing, Link] = {}
    for number, (card, line, open_pairs) in enumerate(zip(ready, now.lines, now.open)):
        group_of = _groups(len(line), open_pairs)
        fits = _fits(_line(now.order, card), card)
        disputed = {r for pair in combinations(line, 2) if pair in now.disputed for r in pair}
        if not fits and (not _shown(card, now.sure) or any(_told_apart(card, line, i, j, europe) is False for i, j in combinations(range(len(line)), 2))):
            disputed = set(line)
        for i, rarity in enumerate(line):
            others = [card.products[j] for j in range(len(line)) if group_of[j] == group_of[i] and j != i]
            guess = bool(others) and _suggested(card, line, now, europe)
            found = (card.products[i], *others) if guess else tuple(sorted((card.products[i], *others)))
            link = Link(found, OPEN if others else ORDERED, guess, tuple(settles(number, rarity, p) for p in found) if others else (),
                        rarity in disputed and (bool(others) or not fits))
            links.update((p, link) for p in card.printings[rarity])
    return links


@dataclass(frozen=True)
class _Settled:
    cards: Sequence[_Card]
    numbered: bool  # what is known of some cards may be said of others, see _numbered
    order: List[str]
    votes: Votes
    by_prices: Set[Tuple[str, str]]
    sure: Set[Tuple[str, str]]
    disputed: Set[Tuple[str, str]]
    strength: Dict[Tuple[str, str], float]  # see _strength
    lines: List[List[str]]  # of every card: its rarities in the order of its products
    open: List[List[Tuple[int, int]]]  # of every card: the places in this line that cannot be told apart


def _settled(cards: Sequence[_Card], europe: Prices) -> _Settled:
    order, votes = _set_order(cards, europe)
    by_prices = _by_prices(cards, order, votes, europe) if _numbered(cards, order, europe) else set()
    if by_prices and any(card.typed for card in cards):  # the numbers go with the versions: the addresses can be used
        return _settled([replace(card, stated={**card.typed, **card.stated}, typed={}) for card in cards], europe)
    sure, disputed = _by_statements(cards, order, votes, by_prices, europe)
    if not by_prices:  # nothing shows that the numbers of this set follow one order, so statements stay with their cards
        sure = set()
    lines = [_card_line(card, order, europe) for card in cards]
    return _Settled(cards, bool(by_prices), order, votes, by_prices, sure, disputed, _strength(cards, order, europe), lines, [_open_pairs(c, line, sure, votes, europe) for c, line in zip(cards, lines)])


def _backed(votes: Votes, sure: Set[Tuple[str, str]]) -> Set[Tuple[str, str]]:
    """The pairs that are certain, or that clear prices of at least two cards show and of none contradict. For any other
    pair the order of the set is only where the search started, and one card's prices are too little to say it is right."""
    return sure | {pair for pair, (agree, against) in votes.items() if agree > 1 and not against}


def _trusted(card: _Card, line: Sequence[str], sure: Set[Tuple[str, str]], backed: Set[Tuple[str, str]], europe: Prices) -> bool:
    """Whether nothing about the card itself speaks against what is known of its set."""
    return card.regular and _fits(line, card) and all(
        (line[j], line[i]) not in sure and not ((line[i], line[j]) in backed and _told_apart(card, line, i, j, europe) is False)
        for i, j in combinations(range(len(line)), 2))


def _open_pairs(card: _Card, line: Sequence[str], sure: Set[Tuple[str, str]], votes: Votes, europe: Prices) -> List[Tuple[int, int]]:
    if line == _own_line(card, europe):
        return []
    backed = _backed(votes, sure)
    trusted, stated = _trusted(card, line, sure, backed, europe), {r for r, place in card.stated.items() if line[place] == r}

    def known(i: int, j: int) -> bool:
        own, pair = _told_apart(card, line, i, j, europe), (line[i], line[j])
        if own and pair in backed:
            return True
        return own is not False and (line[i] in stated or line[j] in stated or trusted and pair in sure)

    return [(i, j) for i, j in combinations(range(len(line)), 2) if not known(i, j)]


def _groups(size: int, open_pairs: Sequence[Tuple[int, int]]) -> List[int]:
    """Which places of a card's line cannot be told apart, also through a third one: the same number for those."""
    group_of = list(range(size))
    for i, j in open_pairs:
        old, new = group_of[j], group_of[i]
        group_of = [new if g == old else g for g in group_of]
    return group_of


def _possible(size: int, open_pairs: Sequence[Tuple[int, int]]) -> int:
    """How many versions too many a card has to choose from, over all its rarities."""
    return sum(n * (n - 1) for n in Counter(_groups(size, open_pairs)).values())


def _suggested(card: _Card, line: Sequence[str], now: _Settled, europe: Prices) -> bool:
    """Whether the possible versions of a card may be offered with the likeliest one first: only if the prices of its own
    set lean clearly to one side for every pair that is open. Where the search started is no evidence."""
    opened = next(pairs for one, pairs in zip(now.cards, now.open) if one is card)
    return now.numbered and _trusted(card, line, now.sure, _backed(now.votes, now.sure), europe) and all(
        (pair := (line[i], line[j])) in now.sure or now.strength.get(pair, 0.0) >= LEANING and _steady(now.votes, pair) for i, j in opened)


def _plain(names: Iterable[str]) -> Set[str]:
    return {SAME_VERSION.get(n, n) for n in names}


def _doubtful(by_rarity: Mapping[str, List[Printing]], american: Mapping[str, Set[str]]) -> bool:
    """TCGplayer knows other rarities for the same number: then one of the two lists is wrong, and counting is no proof."""
    mine: Dict[str, Set[str]] = defaultdict(set)
    for rarity, group in by_rarity.items():
        for _, code, _ in group:
            mine[code.upper()].add(rarity)
    return any(code in american and _plain(american[code]) != _plain(names) for code, names in mine.items())


def _told_apart(card: _Card, line: Sequence[str], i: int, j: int, europe: Prices, gap: float = SAME_PRICE, us_gap: float = CLEAR_GAP,
                worth: float = 0.0) -> Optional[bool]:
    """Whether the card's own prices show that version ``i`` is not version ``j``. False: they speak for a swap."""
    ours, theirs = (europe.get(card.products[i]) or 0, europe.get(card.products[j]) or 0), (card.us.get(line[i]) or 0, card.us.get(line[j]) or 0)
    here, there = _gap(*ours, gap), _gap(*theirs, us_gap)
    return here == there if here and there and min(max(ours), max(theirs)) >= worth else None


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
                    code = printing[1].upper()
                    found = known.get((code, rarity)) or known.get((code, TCG_NAMES.get(rarity, rarity)), [])
                    if len(found) > 1:
                        found = [f for f in found if f[1] == wanted] or found
                    if found:
                        links[printing] = tuple(sorted(f[0] for f in found))
    return links


def tcgplayer_rarities(products: Sequence[Sequence[Any]]) -> Dict[str, Set[str]]:
    """Number -> its rarities at TCGplayer, by the names of the catalog."""
    ours = {theirs: name for name, theirs in TCG_NAMES.items()}
    found: Dict[str, Set[str]] = defaultdict(set)
    for _, _, _, number, rarity in products:
        if number and rarity:
            known = rarities.find(rarity)
            name = known.name if known else str(rarity)
            found[str(number).strip().upper()].add(ours.get(name, name))
    return dict(found)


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
