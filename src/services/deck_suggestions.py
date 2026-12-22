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
from src.core import audit_snapshots
from src.core.audit import audit
from src.core.models import Deck
from src.core.persistence import RevisionError
from src.services.deck_library import DeckLibraryService, _deck_key, _suggestion_rows
from src.services.deck_summary import Catalog
from src.services.deck_undo import CannotUndo

logger = logging.getLogger(__name__)

Section = Literal["main", "extra", "side"]
SECTIONS: Tuple[Section, ...] = ("main", "extra", "side")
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


class Unfinished(BaseModel):
    """A decision on its way: written down before the deck is saved, gone when the suggestion has its new state."""

    to: Literal["applied", "open"]
    cards: Dict[Section, List[int]]  # the deck has these once it is saved
    before: Dict[Section, List[int]]
    revision: str  # of the deck before
    at: float
    event: str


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
    undo_id: Optional[str] = None  # what ``deck_undo`` takes the change of the deck back with
    again: Optional[Dict[str, Any]] = None  # what it had while it was applied, in case the undo is taken back
    unfinished: Optional[Unfinished] = None
    together: List[str] = []  # open suggestions that were made for the same deck and still fit it afterwards


class DeckChangedSince(ValueError):
    """The deck is not the one the suggestion, or its Undo, was meant for."""


class AlreadyDecided(DeckChangedSince):
    """Somebody was faster. Trying again cannot help."""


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
    """The cards of the deck after ``changes``; ``ValueError`` names every change that is not possible."""
    cards = _sections(deck)

    def name(card_id: int) -> str:
        return catalog.name(catalog.card_id(card_id)) or f"Card {card_id}"

    problems: List[str] = []
    for change in changes:
        if change.from_section is None:
            continue
        section = cards[change.from_section]
        there = section.count(change.card_id)
        if there < change.copies:
            where = SECTION_NAMES[change.from_section]
            problems.append(f"{name(change.card_id)} is not in the {where}" if there == 0
                            else f"There {'is' if there == 1 else 'are'} only {there} {name(change.card_id)} in the {where}")
            continue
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
            problems.append(f"There would be {count} {name(card)}, more than {MAX_COPIES}")
    if problems:
        raise ValueError("; ".join(problems))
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


def _reopen(suggestions: List[Suggestion], one: Suggestion, deck: Deck, library: DeckLibraryService) -> None:
    """The deck does not have it any more. If it has other new cards, the suggestion was made for an older deck."""
    now, same, one.unfinished = deck._revision or "", _sections(deck) == one.before, None
    for other in suggestions:
        if same and other.id in one.together and other.state == "open" and other.revision == one.after_revision:
            other.revision = now
    if one.undo_id and not library.undo.stands(one.undo_id):  # else the undo was cut off before it was written down
        one.again = one.model_dump(include={"undo_id", "event", "decided_at", "before", "together"})
    one.state, one.decided_at, one.event, one.before, one.after_revision, one.undo_id, one.together = "open", None, None, None, None, None, []
    one.revision = now if same else ""


def _taken_back(library: DeckLibraryService, suggestions: List[Suggestion]) -> List[Suggestion]:
    """Applied ones whose change of the deck was undone from the history or in the deck."""
    if not any(one.undo_id and one.state == "applied" for one in suggestions):
        return []
    undone = library.undo.undone()
    return [one for one in suggestions if one.state == "applied" and one.undo_id in undone]


def _applied_again(library: DeckLibraryService, suggestions: List[Suggestion]) -> List[Suggestion]:
    """Those whose undo was taken back: the deck has their change again."""
    return [one for one in suggestions if one.state == "open" and one.again and library.undo.stands(one.again["undo_id"])]


class DeckSuggestions:
    def __init__(self, library: DeckLibraryService):
        self.library = library

    def _load(self, folder: str, filename: str) -> Tuple[str, str, Deck, List[Suggestion]]:
        folder, filename, exists = self.library.persistence.resolve_deck(filename, folder)
        if not exists:
            raise FileNotFoundError("Deck not found")
        details = self.library._load_metadata()["decks"].get(_deck_key(folder, filename)) or {}
        deck, suggestions = self.library.persistence.load_deck(filename, folder), stored(details)
        if any(one.unfinished for one in suggestions) or _taken_back(self.library, suggestions) or _applied_again(self.library, suggestions):
            self._after_a_stop(folder, filename, deck, suggestions)
        return folder, filename, deck, suggestions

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
            cards = carried_out(deck, one.changes, catalog)
            self._change_deck(folder, filename, deck, suggestions, one, Unfinished(
                to="applied", cards=cards, before=_sections(deck), revision=revision, at=time.time(), event=event))

    def dismiss(self, folder: str, filename: str, suggestion_id: str) -> None:
        with self._deciding(folder, filename, suggestion_id, "open") as (folder, filename, _, suggestions, one, event):
            one.state, one.decided_at, one.event, one.again = "dismissed", time.time(), event, None
            self._save(folder, filename, suggestions)
            self._record(folder, filename, "update", "Dismissed a suggestion for", [one], decided=True)

    def undo(self, folder: str, filename: str, suggestion_id: str) -> Optional[str]:
        """Take a decision back: the suggestion is open again, and the deck as it was before. With what the change of
        the deck can be undone itself, if there was one."""
        with self._deciding(folder, filename, suggestion_id, "applied", "dismissed") as (folder, filename, deck, suggestions, one, event):
            problem = undo_problem(deck, one)
            if problem:
                raise DeckChangedSince(problem)
            if one.state == "applied":
                now = _sections(deck)
                return self._change_deck(folder, filename, deck, suggestions, one, Unfinished(
                    to="open", cards=one.before or now, before=now, revision=deck._revision or "", at=time.time(), event=event))
            undone = one.event
            one.state, one.decided_at, one.event = "open", None, None
            self._save(folder, filename, suggestions)
            self._record(folder, filename, "undo", "Brought back a suggestion for", [one], undone=undone)
            return None

    def _change_deck(self, folder: str, filename: str, deck: Deck, suggestions: List[Suggestion], one: Suggestion, step: Unfinished) -> Optional[str]:
        """The deck and its suggestions are two files. What is about to happen is written down first, so after a stop
        at any point the cards of the deck say whether it did (:meth:`_finish`)."""
        one.unfinished = step
        self._save(folder, filename, suggestions)
        deck.main, deck.extra, deck.side = (list(step.cards[name]) for name in SECTIONS)
        told = False
        try:
            if step.to == "open" and one.undo_id and self.library.undo.has(one.undo_id):
                operation = self.library.undo.undo(one.undo_id)
                deck, told = self.library.persistence.load_deck(filename, folder), True
            else:
                with self.library.undo.operation(f"{'Applied' if step.to == 'applied' else 'Took back'} a suggestion for {filename[:-4]}") as operation:
                    self.library.save_cards(deck, filename, folder, expected=[step.revision])
        except BaseException as exc:
            one.unfinished = None
            with contextlib.suppress(OSError):  # still there it does no harm: the deck does not have these cards
                self._save(folder, filename, suggestions)
            if isinstance(exc, CannotUndo):
                raise DeckChangedSince(str(exc)) from exc
            raise
        self._finish(folder, filename, deck, suggestions, one, step, told=told)
        self._save_later(folder, filename, suggestions)
        return operation.id

    def _finish(self, folder: str, filename: str, deck: Deck, suggestions: List[Suggestion], one: Suggestion, step: Unfinished,
                *, told: bool = False) -> None:
        """The deck has the cards: the history gets its entry, unless it was ``told``, and the suggestion its new state."""
        one.unfinished = None
        if step.to == "open":
            undone = one.event
            _reopen(suggestions, one, deck, self.library)
            if not told:
                self._record(folder, filename, "undo", "Undone: a suggestion was applied to", [one], undone=undone, event=step.event)
            return
        # The others were made together with it. That this one was applied does not make them old.
        together = [other for other in suggestions if other.state == "open" and other is not one and other.revision == one.revision == step.revision]
        one.state, one.decided_at, one.event, one.again = "applied", step.at, step.event, None
        one.before, one.after_revision, one.together = step.before, deck._revision or "", [other.id for other in together]
        key = _deck_key(folder, filename)
        one.undo_id = next((change.id for change in reversed(self.library.undo.of_event(step.event)) if not change.undoes
                            and any(part["k"] == "cards" and part["deck"] == key for part in change.parts)), None)
        for other in together:
            other.revision = one.after_revision
        if not told:
            self._record(folder, filename, "update", "Applied a suggestion to", [one], decided=True, event=step.event)

    def _save_later(self, folder: str, filename: str, suggestions: List[Suggestion]) -> None:
        """The change is made and what is on the disk tells so; a full disk must not turn it into a failure."""
        try:
            self._save(folder, filename, suggestions)
        except (OSError, ValueError) as exc:
            logger.warning("A decision about a suggestion is written down later: %s", exc)

    def _after_a_stop(self, folder: str, filename: str, deck: Deck, suggestions: List[Suggestion]) -> None:
        """Finish or drop what was cut off between the two files, and follow an undo that was made for the deck itself."""
        for one in _taken_back(self.library, suggestions):
            _reopen(suggestions, one, deck, self.library)
        for one in _applied_again(self.library, suggestions):
            for other in suggestions:
                if other.id in one.again["together"] and other.state == "open" and other.revision == one.revision:
                    other.revision = deck._revision or ""
            one.state, one.after_revision = "applied", deck._revision or ""
            for name, value in one.again.items():
                setattr(one, name, value)
            one.again = None
        for one in [one for one in suggestions if one.unfinished]:
            step, key = one.unfinished, _deck_key(folder, filename)
            if _sections(deck) != step.cards:
                one.unfinished = None
                continue
            known = audit.query(correlation_id=step.event, entity_type="deck", limit=200)["items"]
            if not any(entry.get("entity_id") == key and entry.get("after") == step.cards for entry in known):
                audit_snapshots.record_deck_save(key, step.before, step.cards, correlation_id=step.event)
            told = any((entry.get("metadata") or {}).get("suggestion") == one.id if step.to == "applied" else
                       entry["action"] == "undo" and entry.get("entity_id") == key for entry in known)
            self._finish(folder, filename, deck, suggestions, one, step, told=told)
        self._save_later(folder, filename, suggestions)

    def finish_all(self) -> None:
        """At the start of the app, before anybody changes one of the decks, and after an undo."""
        with self.library._names_locked():
            for key, details in list(self.library._load_metadata()["decks"].items()):
                if any(row.get("unfinished") or row.get("undo_id") or row.get("again") for row in _suggestion_rows(details)):
                    folder, _, filename = key.rpartition("/")
                    try:
                        self._load(folder or "main", filename)
                    except (OSError, ValueError) as exc:
                        logger.warning("An unfinished decision about a suggestion stays: %s", exc)

    @contextlib.contextmanager
    def _deciding(self, folder: str, filename: str, suggestion_id: str, *states: str) -> Iterator[Tuple[str, str, Deck, List[Suggestion], Suggestion, str]]:
        """Lock the deck and find the suggestion, which has to be in one of ``states``."""
        with self.library._names_locked():
            folder, filename, deck, suggestions = self._load(folder, filename)
            one = next((one for one in suggestions if one.id == suggestion_id), None)
            if one is None:
                raise FileNotFoundError("This suggestion is not there any more")
            if one.state not in states:
                raise AlreadyDecided({"applied": "This suggestion was applied already", "dismissed": "This suggestion was dismissed",
                                        "open": "This suggestion is open; there is nothing to undo"}[one.state])
            with audit.batch() as event:
                yield folder, filename, deck, suggestions, one, event

    @staticmethod
    def _record(folder: str, filename: str, action: str, text: str, which: List[Suggestion], *, decided: bool = False,
                undone: Optional[str] = None, event: Optional[str] = None) -> None:
        key = _deck_key(folder, filename)
        shown = [one.model_dump(include={"asked", "reason", "changes", "by"}, exclude_defaults=True) for one in which]
        audit.record("deck", key, action, before={"correlation_id": undone} if action == "undo" else None, after={"suggestions": shown},
                     correlation_id=event, summary=f"{text} deck {key}", metadata={"suggestion": which[0].id} if decided else {"suggestions": [one.id for one in which]})


def apply_problem(deck: Deck, one: Suggestion, catalog: Catalog) -> Optional[str]:
    """Why an open suggestion does not fit the deck any more."""
    try:
        carried_out(deck, one.changes, catalog)
    except ValueError as exc:
        return str(exc)
    return None


def follow_undo(library: DeckLibraryService) -> None:
    """After an undo of a deck: the suggestion that made the change waits again, also in the counts of the deck list."""
    try:
        DeckSuggestions(library).finish_all()
    except (OSError, ValueError) as exc:  # the undo is made; they follow when the deck is opened
        logger.warning("The suggestions follow an undo later: %s", exc)


def undo_problem(deck: Deck, one: Suggestion) -> Optional[str]:
    if one.state == "applied" and (one.before is None or deck._revision != one.after_revision):
        return "The deck was changed since, so this cannot be undone in one step"
    return None
