"""Which sealed products belong to which set. Only what is sure: a wrong product under a set is worse than a missing one.

Two things say it, and neither goes by a part of a name:

* **The cards.** Cardmarket files every product under an *expansion*, together with the single cards in it. If those
  cards belong to one set only (:func:`market_links.match_expansions`), so do the products. A reprint can hold the very
  same cards, so the names must not speak against it, unless there are many cards.
* **The name.** All its words, without those of the packaging, are the name of exactly one set, and the cards do not
  speak against it. This counts more than the cards: several decks can share one expansion.

A product of "Alpha Set: Special Edition" is also one of "Alpha Set", if both have the same code. Asian editions, opened
products, value boxes, tickets and lots are left out, and so is everything that two sets could be meant by.
"""

from __future__ import annotations

import html
import re
from collections import defaultdict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from src.core import field_log
from src.services.catalog_sets import SetMatcher
from src.services.market_links import FEW_CARDS, FOREIGN, NAMED, NAMED_OVERLAP, PACKAGING, label_similarity, name_key, words

# Opened ones, and boxes with products of several sets.
LEFT_OUT = re.compile(r"\bnon-sealed\b|\bsingle cards\b|\bvalue box\b", re.I)
NO_PRODUCTS = ("Yugioh Event Tickets", "Yugioh Lot")
EDITION = {"special", "super", "deluxe", "advance", "edition"}
MANY_CARDS = 3 * FEW_CARDS  # so many equal cards are proof enough where the shop calls the set something else

Words = Tuple[str, ...]


def _words(name: str) -> Words:
    """The words in any order, each as often as it is there: "Starter Deck: Lantern" is "Lantern Starter Deck"."""
    text = html.unescape(name or "")
    return tuple(sorted(word for part in re.split(r"[\s:/-]+", text) for word in words(part)))


def is_sealed(product: Mapping[str, Any]) -> bool:
    name = product["name"]
    return product.get("categoryName") not in NO_PRODUCTS and not FOREIGN.search(name) and not LEFT_OUT.search(name)


def _names_agree(labels: Sequence[str], set_name: str) -> bool:
    """Whether a product is called like the set, or one of the two only says more than the other."""
    name = html.unescape(set_name)
    wanted = words(name)
    if label_similarity(labels, name) >= NAMED:
        return True
    return any(len(have) > 1 and (have <= wanted or wanted <= have) for have in (words(PACKAGING.sub(" ", label)) for label in labels))


def _is_edition_of(name: str, main: str) -> bool:
    """"Alpha Set: Special Edition" of "Alpha Set". An anniversary edition is a set of its own."""
    whole, less = set(_words(name)), set(_words(main))
    return less < whole and "edition" in whole - less <= EDITION


def products_of_sets(sealed: Sequence[Mapping[str, Any]], singles: Sequence[Mapping[str, Any]],
                     sets: Mapping[Tuple[str, str], Mapping[str, Any]], expansions: Mapping[Tuple[str, str], Sequence[int]],
                     registry: Sequence[Mapping[str, Any]]) -> Dict[int, List[str]]:
    """Product -> ids of its sets. ``sets`` and ``expansions``: the cards and the Cardmarket expansions of (set name,
    prefix), ``registry``: all sets of the catalog."""
    listed: Dict[int, List[Mapping[str, Any]]] = defaultdict(list)
    for product in sealed:
        if is_sealed(product):
            listed[product["idExpansion"]].append(product)
    cards_in: Dict[int, Set[str]] = defaultdict(set)
    for single in singles:
        if single["idExpansion"] in listed:
            cards_in[single["idExpansion"]].add(name_key(single["name"]))

    known, matcher = {str(one.get("id") or one["code"]): one for one in registry if one.get("code") and one.get("name")}, SetMatcher(registry)
    called: Dict[Words, Set[str]] = defaultdict(set)
    parts: Dict[str, List[str]] = defaultdict(list)
    same_code: Dict[str, List[str]] = defaultdict(list)
    for ref, one in known.items():
        same_code[str(one["code"]).upper()].append(ref)
        for name in [one["name"], *(one.get("names") or [])]:
            called[_words(name)].add(ref)
    for refs in same_code.values():
        for part in refs:
            parts[part] = [main for main in refs if _is_edition_of(known[part]["name"], known[main]["name"])]

    cards_of: Dict[str, Set[str]] = defaultdict(set)
    held: Dict[int, Set[Optional[str]]] = defaultdict(set)
    for (name, prefix), cards in sets.items():
        ref = matcher.exact(prefix, name)
        if ref:
            cards_of[ref].update(cards)
        possible = expansions.get((name, prefix)) or ()
        for expansion in possible:
            shared = len(cards_in[expansion].intersection(cards)) if expansion in listed else 0
            sure = len(possible) == 1 and (shared >= MANY_CARDS or _names_agree([p["name"] for p in listed.get(expansion, ())], name))
            held[expansion].add(ref if sure else None)

    def named(product: Mapping[str, Any]) -> Optional[str]:
        found = called.get(_words(product["name"])) or called.get(_words(PACKAGING.sub(" ", product["name"]))) or set()
        if len(found) != 1:
            return None
        ref = next(iter(found))
        theirs, ours = cards_in.get(product["idExpansion"]) or set(), cards_of.get(ref) or set()
        return ref if not theirs or not ours or len(theirs & ours) >= NAMED_OVERLAP * min(len(theirs), len(ours)) else None

    result: Dict[int, List[str]] = {}
    why = {"by_name": 0, "by_cards": 0}  # no product or set in the log; the same input gives the same answer
    for expansion, products in listed.items():
        by_cards = next(iter(held[expansion])) if len(held.get(expansion, ())) == 1 else None
        for product in products:
            by_name = named(product)
            ref = by_name or by_cards
            if ref:
                why["by_name" if by_name else "by_cards"] += 1
                result[product["idProduct"]] = [ref, *parts[ref]]
    _log_reasons(why)
    return result


_logged: Dict[str, int] = {}


def _log_reasons(why: Dict[str, int]) -> None:
    """Once, and again when the numbers change: how many products were put under a set, and why."""
    if why != _logged:
        _logged.update(why)
        field_log.write("set-products", **why)
