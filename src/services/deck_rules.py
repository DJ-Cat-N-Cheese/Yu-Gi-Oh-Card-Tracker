"""Ban lists as deck pages use them, and whether a deck is allowed under one.

A deck can name a list by its file (``TCG_2026-10-19``: always this one) or by its family (``TCG``: the newest
dated list, so the deck follows the official list). Counting always uses the card's own passcode: an alternate
artwork is the same card, in the deck and in the list.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

from src.core import ydk
from src.core.models import ApiCard, Deck
from src.services import banlist_service as banlists

logger = logging.getLogger(__name__)

SECTIONS = ("main", "extra", "side")
MAX_COPIES = 3
MIN_MAIN = 40
MAX_CARDS = {"main": 60, "extra": 15, "side": 15}
OFFICIAL = ("TCG", "OCG", "Goat", "Genesys")
LIMITS = {"forbidden": 0, "banned": 0, "limited": 1, "semi-limited": 2, "unlimited": MAX_COPIES}
_DATED = re.compile(r"^(?P<family>.+)_(?P<date>\d{4}-\d{2}-\d{2})$")


@dataclass(frozen=True)
class BanList:
    name: str  # file name without .json
    family: str
    kind: str  # "limits" or "points"
    date: Optional[str] = None
    date_seen: bool = False  # the day it was first seen: no source says from when it counts
    own: bool = False  # made by the owner, not downloaded
    newest: bool = True  # of its family
    max_points: Optional[int] = None
    limits: Mapping[int, int] = field(default_factory=dict)  # passcode as in the file -> copies
    points: Mapping[int, int] = field(default_factory=dict)
    unclear: Optional[str] = None  # why the app cannot call a deck allowed under it

    @property
    def cards(self) -> int:
        return len(self.points if self.kind == "points" else self.limits)


@dataclass(frozen=True)
class Problem:
    code: str  # too_many, not_allowed, not_in_format, too_many_points, wrong_section, too_few_cards, too_many_cards, unknown_card
    found: int
    allowed: Optional[int] = None
    card_id: Optional[int] = None
    section: Optional[str] = None


@dataclass(frozen=True)
class Legality:
    state: str  # legal, not_legal, within_limits, not_checked
    problems: Tuple[Problem, ...] = ()
    points: Optional[int] = None
    reason: Optional[str] = None  # what was not checked, if the state is not a clear yes or no


def split_name(name: str) -> Tuple[str, Optional[str]]:
    match = _DATED.match(name)
    return (match["family"], match["date"]) if match else (name, None)


def is_official(name: str) -> bool:
    """Whether a list of this name, with or without a date, would pass for an official one."""
    return split_name(name)[0].strip().lower() in {family.lower() for family in OFFICIAL}


def limit_of(value: str) -> Optional[int]:
    """Copies for ``Forbidden``, ``Semi Limited`` and so on; ``None``: not understood."""
    return LIMITS.get("-".join(value.lower().replace("-", " ").split()))


def usual_word(value: str) -> str:
    """How today's app, which compares whole words, spells the limit in ``value``."""
    return {0: "Forbidden", 1: "Limited", 2: "Semi-Limited", 3: "Unlimited"}[limit_of(value) or 0]


def points_of(value: str) -> Optional[int]:
    return int(value) if value.isascii() and value.isdigit() and len(value) < 6 else None


def _read(path: str, name: str) -> BanList:
    with open(path, encoding="utf-8") as file:
        content = json.load(file)
    if not isinstance(content, dict):
        raise ValueError("not a ban list")
    family, date = split_name(name)
    stored = content.get("cards")
    by_points = content.get("type") == "genesys"
    values: Dict[int, int] = {}
    unknown: List[str] = []
    for key, entry in (stored if isinstance(stored, dict) else {}).items():
        text = str(entry).strip()
        value = points_of(text) if by_points else limit_of(text)
        card = ydk.card_id(str(key))
        if card is None or value is None:
            unknown.append(f"{key}: {text}"[:60])
        else:
            values[card] = value
    unclear = None
    if unknown:
        unclear = f"{len(unknown)} of {len(stored)} entries of the list are not understood, for example \"{unknown[0]}\""
    elif not values:
        unclear = "The list has no cards"
    most = content.get("max_points", 100) if by_points else None
    if by_points and (isinstance(most, bool) or not isinstance(most, int)):
        most, unclear = None, unclear or "The list does not say how many points a deck may have"
    own = date is None or family not in OFFICIAL
    return BanList(name, family, "points" if by_points else "limits", date, content.get("date_is") == "seen", own, max_points=most, unclear=unclear,
                   **{"points" if by_points else "limits": values})


class BanLists:
    """Reads the files again only when they change."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: Dict[str, Tuple[Tuple[int, int], BanList]] = {}

    def all(self) -> List[BanList]:
        """Every readable list: by family, newest first."""
        found: Dict[str, Tuple[Tuple[int, int], BanList]] = {}
        folder = banlists.BANLIST_DIR
        with self._lock:
            for file in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                if not file.endswith(".json") or file.startswith("."):
                    continue
                path = os.path.join(folder, file)
                try:
                    stat = os.stat(path)
                    stamp = (stat.st_mtime_ns, stat.st_size)
                    kept = self._kept.get(path)
                    found[path] = kept if kept and kept[0] == stamp else (stamp, _read(path, file[:-len(".json")]))
                except (OSError, ValueError, TypeError) as error:
                    logger.warning("The ban list %s could not be read: %s", file, error)
            self._kept = found
        lists = sorted((entry for _, entry in found.values()), key=lambda entry: entry.date or "", reverse=True)
        lists.sort(key=lambda entry: entry.family.lower())
        newest: Dict[str, str] = {}
        for entry in lists:
            newest.setdefault(entry.family, entry.name)
        return [BanList(**{**entry.__dict__, "newest": newest[entry.family] == entry.name}) for entry in lists]


ban_lists = BanLists()


def find(choice: str, lists: List[BanList]) -> Optional[BanList]:
    """The list with this file name, or else the newest of this family.

    ``TCG`` always is the official one, also if somebody saved a list of their own under that name.
    """
    if choice in OFFICIAL:
        lists = [entry for entry in lists if not entry.own] or lists
    exact = next((entry for entry in lists if entry.name == choice), None)
    return exact or next((entry for entry in lists if entry.family == choice and entry.newest), None)


def by_card(values: Mapping[int, int], alt_art: Mapping[int, int]) -> Dict[int, int]:
    """The list by the cards' own passcodes. A value given for the card itself wins over one for an artwork."""
    result = {alt_art.get(card, card): value for card, value in values.items() if card in alt_art}
    result.update({card: value for card, value in values.items() if card not in alt_art})
    return result


class Rules:
    """How many copies and points of a card a list allows; without a list, the three copies of every deck."""

    def __init__(self, ban_list: Optional[BanList], cards: Mapping[int, ApiCard], alt_art: Mapping[int, int]) -> None:
        self._cards = cards
        self.by_points = ban_list is not None and ban_list.kind == "points"
        self._limits = by_card(ban_list.limits, alt_art) if ban_list else {}
        self._points = by_card(ban_list.points, alt_art) if ban_list else {}

    def allowed(self, card_id: int) -> int:
        return self._limits.get(card_id, MAX_COPIES) if self.in_format(card_id) else 0

    def in_format(self, card_id: int) -> bool:
        """The points format is played without Link and Pendulum cards. That is its rule, not a ban of the list."""
        card = self._cards.get(card_id)
        return not (self.by_points and card and ("Link" in card.type or "Pendulum" in card.type))

    def points(self, card_id: int) -> Optional[int]:
        return self._points.get(card_id, 0) if self.by_points else None


def check(deck: Deck, ban_list: Optional[BanList], cards: Mapping[int, ApiCard],
          alt_art: Mapping[int, int]) -> Legality:
    """What is wrong with ``deck``.

    Wrong sections, sizes and more than three copies are named without a list too, but only a list makes a deck
    "legal", and only if everything it asks for was checked. Otherwise ``reason`` says what was not.
    """
    sections = {name: [alt_art.get(card, card) for card in getattr(deck, name)] for name in SECTIONS}
    copies = Counter(card for ids in sections.values() for card in ids)
    problems: List[Problem] = []

    rules = Rules(ban_list, cards, alt_art)
    total_points = None
    if ban_list and rules.by_points:
        total_points = sum((rules.points(card) or 0) * count for card, count in copies.items())
        if ban_list.max_points is not None and total_points > ban_list.max_points:
            problems.append(Problem("too_many_points", total_points, ban_list.max_points))
    for card, count in copies.items():
        allowed = rules.allowed(card)
        if count > allowed:
            code = "not_in_format" if not rules.in_format(card) else "not_allowed" if allowed == 0 else "too_many"
            problems.append(Problem(code, count, allowed, card))

    unknown = [card for card in copies if card not in cards]
    problems += [Problem("unknown_card", copies[card], card_id=card) for card in unknown]
    for name, belongs_in_extra in (("main", False), ("extra", True)):
        for card, count in Counter(sections[name]).items():
            if card in cards and cards[card].is_extra_deck != belongs_in_extra:
                problems.append(Problem("wrong_section", count, 0, card, name))
    for name in SECTIONS:
        if len(sections[name]) > MAX_CARDS[name]:
            problems.append(Problem("too_many_cards", len(sections[name]), MAX_CARDS[name], section=name))
    if len(sections["main"]) < MIN_MAIN:
        problems.append(Problem("too_few_cards", len(sections["main"]), MIN_MAIN, section="main"))

    state, reason = "legal", None
    if ban_list is None:
        state = "not_checked"
    elif any(problem.code != "unknown_card" for problem in problems):
        state = "not_legal"
    elif unknown:
        state, reason = "not_checked", "The deck has cards the catalog does not know"
    elif ban_list.unclear:
        state, reason = "not_checked", ban_list.unclear
    else:
        reason = _pool_not_checked(ban_list, [cards[card] for card in copies])
        state = "within_limits" if reason else "legal"
    return Legality(state, tuple(problems), total_points, reason)


def _pool_not_checked(ban_list: BanList, cards: List[ApiCard]) -> Optional[str]:
    """Which cards a format has at all is known only as far as the catalog knows printings, which are those of
    the TCG. A list of the owner's own sets its own rules, so there is nothing more to check."""
    if ban_list.own:
        return None
    if ban_list.family in ("Goat", "OCG"):
        return f"The app does not know which cards belong to {ban_list.family}"
    unprinted = [card.name for card in cards if not card.card_sets]
    if unprinted:
        more = f" and {len(unprinted) - 1} more" if len(unprinted) > 1 else ""
        return f"No printing in the TCG is known for {unprinted[0]}{more}"
    return None
