"""Which Cardmarket product and which TCGplayer product is which printing.

Neither source names both sides, so the link is worked out and says how sure it is:

* A Cardmarket *expansion* is matched to a set by the cards it contains, and by the name its sealed products
  carry ("... (Korean) Booster Box" is not the English set).
* One product and one rarity of a card in that set: ``exact``.
* As many products as rarities: Cardmarket enters a set rarity by rarity or card by card, and within a set always in the
  same order of rarities. Which order is read from the prices of all cards of the set: a rarity that is dearer in the US
  must be dearer at Cardmarket too. Two rarities that cost about the same are told apart by a version that somebody
  stated: a typed-in page address names number and rarity ("-V2-Ultra-Rare"), a recorded link a product.
* A link counts as proven (``price order``) when the version is told apart from every other one of the card, by the set
  or by clear prices of the card itself. A card whose own prices or whose place in the list speak against the order of
  the set gets nothing from the set.
* An unconfirmed link keeps the products it can still be, the likeliest first if there is one.

A link the owner or an assistant recorded wins over all of this. TCGplayer names number and rarity, so
its links are exact or missing.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations, islice
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlencode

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
VERSIONED = 610_000  # from this product on versions carry number and rarity in their address; an older set has "-V-1"
EVIDENCE = 4.0  # how clearly the prices of a whole set must speak for the order of two rarities (see _strength)
NEIGHBOURS = 2  # listed products on each side that show whether a version stands where the set has this rarity
FOREIGN = re.compile(r"\((?:[^)]*\b)?(korean|japanese|ocg|asian|chinese)\b[^)]*\)", re.I)

EXACT, ORDERED, RECORDED, OPEN = "exact", "price order", "recorded", "unconfirmed"

# TCGplayer's own names for rarities the catalog calls otherwise. Only used when the catalog's name finds nothing.
TCG_NAMES = {"Collector's Rare": "Prismatic Collector's Rare", "Ultimate Rare": "Prismatic Ultimate Rare",
             "Duel Terminal Normal Parallel Rare": "Duel Terminal Technology Common",
             "Duel Terminal Ultra Parallel Rare": "Duel Terminal Technology Ultra Rare"}

Printing = Tuple[int, str, str]  # card id, set code, rarity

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
    (``typed``), or because its sealed products are called like the set."""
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
                elif min(found)[0] >= VERSIONED and rarity in IN_ADDRESSES:
                    paths[link.products[0]] = f"{path}-V{place + 1}-{slug(rarity)}"
    return paths


def name_key(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\((v\.?\s*\d+|[^()]*(rare|version|art|artwork))[^()]*\)", "", text)
    return re.sub(r"[^a-z0-9]", "", text)


@dataclass(frozen=True)
class Link:
    """``products``: the product, or for an unconfirmed link all that are possible. ``guess``: the first is the likeliest."""

    products: Tuple[int, ...]
    method: str
    guess: bool = False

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
    stated: Mapping[str, int]  # rarity -> place in ``products``


def _line(order: Sequence[str], card: _Card) -> List[str]:
    return [r for r in order if r in card.printings]


def _set_order(cards: Sequence[_Card], europe: Prices) -> Tuple[List[str], Votes]:
    """The order of rarities in one set, and for every pair how many cards show it (for, against)."""
    names = sorted({r for card in cards for r in card.printings}, key=_rank)

    def count(order: Sequence[str]) -> Tuple[int, Votes]:
        votes: Votes = defaultdict(lambda: [0, 0])
        wrong = 0
        for card in cards:
            line, products, us = _line(order, card), card.products, card.us
            wrong += sum(line[place] != rarity for rarity, place in card.stated.items())
            for (i, a), (j, b) in combinations(enumerate(line), 2):
                here, there = _gap(europe.get(products[i]), europe.get(products[j]), SAME_PRICE), _gap(us.get(a), us.get(b), CLEAR_GAP)
                if here and there:
                    votes[a, b][here != there] += 1
        return wrong, votes

    def against(order: Sequence[str], counted: Tuple[int, Votes]) -> int:
        """What speaks against an order: cards whose prices show another one, and every pair that stands the other way
        round than usual, so that a single card does not turn it. A statement counts like two cards: enough where prices
        say nothing, while one wrong click changes no set in which they do."""
        usual = [names.index(r) for r in order]
        return 2 * counted[0] + sum(v[1] for v in counted[1].values()) + sum(a > b for a, b in combinations(usual, 2))

    order, counted = names, count(names)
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
    return order, counted[1]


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


def _decided(cards: Sequence[_Card], order: Sequence[str], votes: Votes, europe: Prices) -> Set[Tuple[str, str]]:
    """The pairs of rarities whose order is certain for the whole set."""
    strength, sure = _strength(cards, order, europe), set()
    fits: Dict[str, bool] = {}
    for card in cards:
        line = _line(order, card)
        for rarity, place in card.stated.items():
            fits[rarity] = fits.get(rarity, True) and line[place] == rarity
    for pair in combinations(order, 2):
        (agree, against), shown = votes.get(pair, (0, 0)), strength.get(pair, 0.0)
        steady = agree >= AGREEMENT * (agree + against)
        if (steady or against == 1) and shown >= EVIDENCE or steady and (agree >= VOTES and shown > 0 or any(fits.get(r) for r in pair)):
            sure.add(pair)
    return sure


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
                     american: Mapping[str, Set[str]] = MappingProxyType({})) -> Dict[Printing, Link]:
    """``europe``: price by Cardmarket product, ``us``: price by printing, both only used to check an order.
    ``recorded``: products somebody stated, ``versions``: see :func:`typed_versions`, ``american``: the rarities TCGplayer
    has for a number."""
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
            if len(possible) == 1 and len(found) == len(by_rarity) and not any(rarities.is_junk(r) for r in by_rarity):
                groups.append((card, by_rarity, found))
        if groups:
            links.update(_ordered(groups, cards, listed[possible[0]], typed, slug(key[0]).lower(), europe, us, recorded, american))
    return links


def _ordered(groups: Sequence[Tuple[str, Mapping[str, List[Printing]], List[int]]], cards: Mapping[str, Mapping[str, Any]],
             listed: Mapping[str, Sequence[int]], typed: Mapping[Tuple[str, str], Sequence[Tuple[int, str]]], set_slug: str,
             europe: Prices, us: Mapping[Printing, float], recorded: Mapping[Printing, int],
             american: Mapping[str, Set[str]]) -> Dict[Printing, Link]:
    """The links of one set's cards that have as many products as rarities."""
    def read(card: str, by_rarity: Mapping[str, List[Printing]], found: List[int], regular: bool) -> _Card:
        prices = {r: next((us[p] for p in group if us.get(p)), 0.0) for r, group in by_rarity.items()}
        stated = {r: n - 1 for n, r in typed.get((set_slug, card), ()) if r in by_rarity and 0 < n <= len(found)}
        stated.update({r: found.index(recorded[p]) for r, group in by_rarity.items() for p in group if recorded.get(p) in found})
        return _Card(by_rarity, found, prices, regular and not _doubtful(by_rarity, american), stated)

    order, _ = _set_order([read(*group, True) for group in groups], europe)
    listing = sorted(p for found in listed.values() for p in found)
    at = {p: i for i, p in enumerate(listing)}
    owner = {p: (card, i) for card in cards for i, p in enumerate(sorted(listed.get(card, ())))}
    rarity_at = {p: r for _, by_rarity, found in groups for p, r in zip(found, [r for r in order if r in by_rarity])}
    rarity_at.update({listed[card][0]: next(iter(by_rarity)) for card, by_rarity in cards.items()
                      if len(by_rarity) == 1 and len(listed.get(card, ())) == 1})
    ready = [read(*group, _regular(group[2], listing, at, owner, rarity_at)) for group in groups]
    order, votes = _set_order(ready, europe)
    sure = _decided(ready, order, votes, europe)
    links: Dict[Printing, Link] = {}
    for card in ready:
        line = _line(order, card)
        pairs = {(i, j): _told_apart(card, line, i, j, europe) for i, j in combinations(range(len(line)), 2)}
        trusted = card.regular and False not in pairs.values() and all(line[place] == r for r, place in card.stated.items())
        open_pairs = [(i, j) for (i, j), own in pairs.items() if not (own or (trusted and own is None and (line[i], line[j]) in sure))]
        group_of = list(range(len(line)))  # versions that cannot be told apart, also through a third one
        for i, j in open_pairs:
            old, new = group_of[j], group_of[i]
            group_of = [new if g == old else g for g in group_of]
        for i, rarity in enumerate(line):
            others = [card.products[j] for j in range(len(line)) if group_of[j] == group_of[i] and j != i]
            guess = bool(others) and trusted and card.products[0] >= VERSIONED  # the usual order was only seen in newer sets
            found = (card.products[i], *others) if guess or not others else tuple(sorted((card.products[i], *others)))
            links.update((p, Link(found, OPEN if others else ORDERED, guess)) for p in card.printings[rarity])
    return links


def _doubtful(by_rarity: Mapping[str, List[Printing]], american: Mapping[str, Set[str]]) -> bool:
    """TCGplayer knows other rarities for the same number: then one of the two lists is wrong, and counting is no proof."""
    plain = lambda names: {"Common" if n in ("Short Print", "Super Short Print") else n for n in names}  # noqa: E731
    mine: Dict[str, Set[str]] = defaultdict(set)
    for rarity, group in by_rarity.items():
        for _, code, _ in group:
            mine[code.upper()].add(rarity)
    return any(code in american and plain(american[code]) != plain(names) for code, names in mine.items())


def _told_apart(card: _Card, line: Sequence[str], i: int, j: int, europe: Prices) -> Optional[bool]:
    """Whether the card's own prices show that version ``i`` is not version ``j``. False: they speak for a swap."""
    here = _gap(europe.get(card.products[i]), europe.get(card.products[j]), SAME_PRICE)
    there = _gap(card.us.get(line[i]), card.us.get(line[j]), CLEAR_GAP)
    return here == there if here and there else None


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
