"""Suggestions for a deck, written by an assistant and applied, or not, by a person.

They are part of the details of the deck (``deck_library``), so they follow it everywhere: another name or folder,
deletion and its Undo, and the backup. A suggestion never changes the deck by itself, and everything here can be
taken back. ``reason`` and ``asked`` are somebody else's words: plain text, nothing more.
"""

from __future__ import annotations

import contextlib
import logging
import time
import unicodedata
import uuid
from collections import Counter
from typing import Any, Dict, Iterator, List, Literal, Mapping, Optional, Sequence, Tuple

from pydantic import BaseModel, Field, ValidationError

from src.core.actor_context import get_current_actor
from src.core.audit import audit
from src.core.models import Deck
from src.core.persistence import RevisionError
from src.services.deck_library import DeckLibraryService, _deck_key, _suggestion_rows
from src.services.deck_summary import Catalog

logger = logging.getLogger(__name__)

Section = Literal["main", "extra", "side"]
SECTION_NAMES = {"main": "Main Deck", "extra": "Extra Deck", "side": "Side Deck"}
MAX_TEXT = 400
MAX_CHANGES = 20
MAX_AT_ONCE = 10
MAX_OPEN = 30
MAX_DECIDED = 20
MAX_COPIES = 3


class DeckChange(BaseModel):
    """Copies of one card that come, go or change their place."""

    card_id: int = Field(..., ge=1, le=2**31)
    copies: int = Field(1, ge=1, le=MAX_COPIES)
    from_section: Optional[Section] = None
    to_section: Optional[Section] = None


class Suggestion(BaseModel):
    """As it is stored."""

    id: str
    asked: str = ""
    reason: str = ""
    changes: List[DeckChange] = Field(..., min_length=1)
    by: str = ""
    by_key: bool = False
    at: float
    revision: str  # of the deck it was made for
    state: Literal["open", "applied", "dismissed"] = "open"
    decided_at: Optional[float] = None
    event: Optional[str] = None  # correlation id of the decision
    before: Optional[Dict[Section, List[int]]] = None  # the deck, before it was applied
    after_revision: Optional[str] = None
    together: List[str] = []  # open suggestions that were made for the same deck and still fit it afterwards


class DeckChangedSince(ValueError):
    """The deck is not the one the suggestion, or its Undo, was meant for."""


class TooMany(ValueError):
    pass


def plain_text(text: str) -> str:
    """One line without control characters and signs that turn or hide text."""
    text = " ".join(str(text or "").split())
    return "".join(sign for sign in text if unicodedata.category(sign) not in ("Cc", "Cf", "Cs", "Co", "Cn"))[:MAX_TEXT].strip()


def stored(details: Mapping[str, Any]) -> List[Suggestion]:
    """The suggestions of a deck, oldest first. One that cannot be read costs neither the others nor the notes."""
    found = []
    for row in _suggestion_rows(details):
        try:
            found.append(Suggestion.model_validate(row))
        except ValidationError as exc:
            logger.warning("A suggestion for a deck cannot be read: %s", exc)
    return found


def _sections(deck: Deck) -> Dict[Section, List[int]]:
    return {"main": list(deck.main), "extra": list(deck.extra), "side": list(deck.side)}


def carried_out(deck: Deck, changes: Sequence[DeckChange], catalog: Catalog) -> Dict[Section, List[int]]:
    """The cards of the deck after ``changes``; ``ValueError`` says in a sentence why that is not possible."""
    cards = _sections(deck)

    def name(card_id: int) -> str:
        return catalog.name(catalog.card_id(card_id)) or f"Card {card_id}"

    for change in changes:
        if change.from_section is None:
            continue
        section = cards[change.from_section]
        there = section.count(change.card_id)
        if there < change.copies:
            where = SECTION_NAMES[change.from_section]
            raise ValueError(f"{name(change.card_id)} is not in the {where}" if there == 0
                             else f"There {'is' if there == 1 else 'are'} only {there} {name(change.card_id)} in the {where}")
        for _ in range(change.copies):
            del section[len(section) - 1 - section[::-1].index(change.card_id)]
    for change in changes:
        if change.to_section is None:
            continue
        section = cards[change.to_section]
        last = len(section) - section[::-1].index(change.card_id) if change.card_id in section else len(section)
        section[last:last] = [change.card_id] * change.copies

    def copies(of: Mapping[Section, List[int]]) -> Counter:
        return Counter(catalog.card_id(card) for section in of.values() for card in section)

    had = copies(_sections(deck))
    for card, count in copies(cards).items():
        if count > MAX_COPIES and count > had[card]:
            raise ValueError(f"There would be {count} {name(card)}, more than {MAX_COPIES}")
    return cards


def _check(deck: Deck, changes: Sequence[DeckChange], catalog: Catalog) -> None:
    for change in changes:
        if change.from_section == change.to_section:
            raise ValueError("Each change needs from_section, to_section, or two different ones")
        card = catalog.cards.get(catalog.card_id(change.card_id))
        if change.to_section and card is None:
            raise ValueError(f"The card catalog does not know {change.card_id}")
        if card is not None and change.to_section in ("main", "extra") and card.is_extra_deck != (change.to_section == "extra"):
            raise ValueError(f"{card.name} does not belong in the {SECTION_NAMES[change.to_section]}")
    if carried_out(deck, changes, catalog) == _sections(deck):
        raise ValueError("This changes nothing")


class DeckSuggestions:
    def __init__(self, library: DeckLibraryService):
        self.library = library

    def _load(self, folder: str, filename: str) -> Tuple[str, str, Deck, List[Suggestion]]:
        folder, filename = self.library._existing(folder, filename)
        details = self.library._load_metadata()["decks"].get(_deck_key(folder, filename)) or {}
        return folder, filename, self.library.persistence.load_deck(filename, folder), stored(details)

    def _save(self, folder: str, filename: str, suggestions: List[Suggestion]) -> None:
        decided = sorted((one for one in suggestions if one.state != "open"), key=lambda one: one.decided_at or 0)
        forgotten = {one.id for one in decided[:-MAX_DECIDED]}
        rows = [one.model_dump(exclude_defaults=True) for one in suggestions if one.id not in forgotten]
        self.library.update_details(filename, folder, {"suggestions": rows})

    def of(self, folder: str, filename: str) -> Tuple[Deck, List[Suggestion]]:
        with self.library._lock:
            _, _, deck, suggestions = self._load(folder, filename)
            return deck, suggestions

    def find(self, suggestion_id: str) -> Optional[Tuple[str, str, Deck, Suggestion]]:
        """A suggestion wherever its deck is by now."""
        with self.library._lock:
            for key, details in self.library._load_metadata()["decks"].items():
                if any(row.get("id") == suggestion_id for row in _suggestion_rows(details)):
                    folder, _, filename = key.rpartition("/")
                    try:
                        folder, filename, deck, suggestions = self._load(folder or "main", filename)
                    except (OSError, ValueError):
                        return None
                    return next(((folder, filename, deck, one) for one in suggestions if one.id == suggestion_id), None)
        return None

    def add(self, folder: str, filename: str, asked: str, wanted: Sequence[Tuple[str, Sequence[DeckChange]]],
            catalog: Catalog, revision: Optional[str] = None) -> None:
        """All of them or none. One with the same changes as an open one is not added again."""
        with self.library._names_locked():
            folder, filename, deck, suggestions = self._load(folder, filename)
            if revision is not None and revision != deck._revision:
                raise RevisionError(filename, deck._revision)
            is_open = [one for one in suggestions if one.state == "open"]
            known = [one.changes for one in is_open if one.revision == deck._revision]
            actor, now, new = get_current_actor(), time.time(), []
            for reason, changes in wanted:
                _check(deck, changes, catalog)
                if list(changes) in known:
                    continue
                known.append(list(changes))
                new.append(Suggestion(id=uuid.uuid4().hex, asked=plain_text(asked), reason=plain_text(reason), changes=list(changes),
                                      by=plain_text(actor.name), by_key=actor.kind == "api_key", at=now, revision=deck._revision or ""))
            if len(is_open) + len(new) > MAX_OPEN:
                raise TooMany(f"This deck has {len(is_open)} open suggestions, and {MAX_OPEN} is the most. "
                              "Apply or dismiss some of them first")
            if new:
                self._save(folder, filename, suggestions + new)
                self._record(folder, filename, "update", f"Added {len(new)} {'suggestion' if len(new) == 1 else 'suggestions'} for", new)

    def apply(self, folder: str, filename: str, suggestion_id: str, revision: str, although_changed: bool, catalog: Catalog) -> None:
        """Change the deck as suggested. ``revision`` is the deck the person sees."""
        with self._deciding(folder, filename, suggestion_id, "open") as (folder, filename, deck, suggestions, one, event):
            if revision != deck._revision:
                raise RevisionError(filename, deck._revision)
            if one.revision != deck._revision and not although_changed:
                raise DeckChangedSince("The deck was changed since this was suggested")
            before, made_for = _sections(deck), one.revision
            deck.main, deck.extra, deck.side = carried_out(deck, one.changes, catalog).values()
            self.library.persistence.save_deck(deck, filename, folder, expected=[revision])
            one.state, one.decided_at, one.event = "applied", time.time(), event
            one.before, one.after_revision = before, deck._revision
            # The others were made together with it. That this one was applied does not make them old.
            together = [other for other in suggestions if other.state == "open" and other.revision == made_for == revision]
            one.together = [other.id for other in together]
            for other in together:
                other.revision = deck._revision or ""
            self._save_or_put_back(folder, filename, suggestions, before)
            self._record(folder, filename, "update", "Applied a suggestion to", [one], decided=True)

    def dismiss(self, folder: str, filename: str, suggestion_id: str) -> None:
        with self._deciding(folder, filename, suggestion_id, "open") as (folder, filename, _, suggestions, one, event):
            one.state, one.decided_at, one.event = "dismissed", time.time(), event
            self._save(folder, filename, suggestions)
            self._record(folder, filename, "update", "Dismissed a suggestion for", [one], decided=True)

    def undo(self, folder: str, filename: str, suggestion_id: str) -> None:
        """Take a decision back: the suggestion is open again, and the deck as it was before."""
        with self._deciding(folder, filename, suggestion_id, "applied", "dismissed") as (folder, filename, deck, suggestions, one, _):
            undone, was = one.event, one.state
            if one.state == "applied":
                problem = undo_problem(deck, one)
                if problem:
                    raise DeckChangedSince(problem)
                now, after = _sections(deck), deck._revision
                old = one.before or now
                deck.main, deck.extra, deck.side = (list(old.get(name) or []) for name in ("main", "extra", "side"))
                self.library.persistence.save_deck(deck, filename, folder, expected=[after or ""])
                one.revision = deck._revision or ""
                for other in suggestions:
                    if other.id in one.together and other.state == "open" and other.revision == after:
                        other.revision = deck._revision or ""
            else:
                now = _sections(deck)
            one.state, one.decided_at, one.event, one.before, one.after_revision, one.together = "open", None, None, None, None, []
            self._save_or_put_back(folder, filename, suggestions, now)
            self._record(folder, filename, "undo",
                         "Undone: a suggestion was applied to" if was == "applied" else "Brought back a suggestion for", [one], undone=undone)

    @contextlib.contextmanager
    def _deciding(self, folder: str, filename: str, suggestion_id: str, *states: str) -> Iterator[Tuple[str, str, Deck, List[Suggestion], Suggestion, str]]:
        """Lock the deck and find the suggestion, which has to be in one of ``states``."""
        with self.library._names_locked():
            folder, filename, deck, suggestions = self._load(folder, filename)
            one = next((one for one in suggestions if one.id == suggestion_id), None)
            if one is None:
                raise FileNotFoundError("This suggestion is not there any more")
            if one.state not in states:
                raise DeckChangedSince({"applied": "This suggestion was applied already", "dismissed": "This suggestion was dismissed",
                                        "open": "This suggestion is open; there is nothing to undo"}[one.state])
            yield folder, filename, deck, suggestions, one, audit.current_correlation_id() or ""

    def _save_or_put_back(self, folder: str, filename: str, suggestions: List[Suggestion], cards: Mapping[Section, List[int]]) -> None:
        """The deck is saved already. It must not stay changed if that cannot be written down."""
        try:
            self._save(folder, filename, suggestions)
        except Exception:
            deck = self.library.persistence.load_deck(filename, folder)
            if _sections(deck) != cards:
                deck.main, deck.extra, deck.side = (list(cards[name]) for name in ("main", "extra", "side"))
                self.library.persistence.save_deck(deck, filename, folder)
            raise

    @staticmethod
    def _record(folder: str, filename: str, action: str, text: str, which: List[Suggestion], *, decided: bool = False,
                undone: Optional[str] = None) -> None:
        key = _deck_key(folder, filename)
        shown = [one.model_dump(include={"asked", "reason", "changes", "by"}, exclude_defaults=True) for one in which]
        audit.record("deck", key, action, before={"correlation_id": undone} if action == "undo" else None, after={"suggestions": shown},
                     summary=f"{text} deck {key}", metadata={"suggestion": which[0].id} if decided else {"suggestions": [one.id for one in which]})


def apply_problem(deck: Deck, one: Suggestion, catalog: Catalog) -> Optional[str]:
    """Why an open suggestion does not fit the deck any more."""
    try:
        carried_out(deck, one.changes, catalog)
    except ValueError as exc:
        return str(exc)
    return None


def undo_problem(deck: Deck, one: Suggestion) -> Optional[str]:
    if one.state == "applied" and (one.before is None or deck._revision != one.after_revision):
        return "The deck was changed since, so this cannot be undone in one step"
    return None
