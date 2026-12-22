"""Whole new decks that an assistant proposes, and that a person takes or not.

A proposal is not a deck: it is in no list, no folder and no count before a person takes it. It has no deck whose
details it could be kept with (as ``deck_suggestions`` are), so all of them are in one hidden file beside the decks,
which is in every backup. ``name``, ``asked`` and ``reason`` are somebody else's words: plain text, nothing more.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
import uuid
from collections import Counter
from typing import Any, Dict, Iterator, List, Literal, Mapping, Optional, Sequence, Tuple

from pydantic import BaseModel, ValidationError

from src.core.actor_context import get_current_actor
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core.models import Deck
from src.services import deck_rules
from src.services.deck_library import DeckLibraryService, _deck_key, _has_details, deck_library_service
from src.services.deck_suggestions import SECTION_NAMES, SECTIONS, AlreadyDecided, DeckChangedSince, DeckSuggestions, Section, TooMany, _sections, plain_text
from src.services.deck_summary import Catalog
from src.services.deck_undo import CannotUndo, Operation, split

logger = logging.getLogger(__name__)

FILENAME = ".deck_proposals.json"
MAX_OPEN = 10
MAX_DECIDED = 20
MAX_NAME = 120


class ProposalsUnreadable(ValueError):
    """The file is there but cannot be read right now. Nothing may be written over it."""


class Unfinished(BaseModel):
    """A decision on its way: written down before the deck is saved or removed."""

    to: Literal["applied", "open"]
    at: float
    event: str


class Proposal(BaseModel):
    """As it is stored."""

    id: str
    name: str
    asked: str = ""
    reason: str = ""
    cards: Dict[Section, List[int]]
    by: str = ""
    by_key: bool = False
    at: float
    state: Literal["open", "applied", "dismissed"] = "open"
    decided_at: Optional[float] = None
    event: Optional[str] = None  # correlation id of the decision
    folder: str = ""  # of the deck that was made of it
    filename: str = ""
    undo_id: Optional[str] = None  # what ``deck_undo`` takes the new deck back with
    again: Optional[Dict[str, Any]] = None  # what it had while a deck was made of it, in case the undo is taken back
    unfinished: Optional[Unfinished] = None


def _check(cards: Mapping[Section, Sequence[int]], catalog: Catalog) -> None:
    """``ValueError`` with everything no list of cards may have. Too few cards are fine: it is a draft."""
    if not any(cards.values()):
        raise ValueError("The deck has no cards")
    problems = []
    for one in deck_rules.check(Deck(name="", **{name: list(cards[name]) for name in SECTIONS}), None, catalog.cards, catalog.alt_art).problems:
        name = catalog.name(one.card_id) if one.card_id else None
        where = SECTION_NAMES.get(one.section or "", "")
        if one.code == "unknown_card":
            problems.append(f"The card catalog does not know {one.card_id}")
        elif one.code == "too_many":
            problems.append(f"There would be {one.found} {name or one.card_id}, more than {one.allowed}")
        elif one.code == "wrong_section":
            problems.append(f"{name} does not belong in the {where}")
        elif one.code == "too_many_cards":
            problems.append(f"The {where} would have {one.found} cards, more than {one.allowed}")
    if problems:
        raise ValueError("; ".join(problems[:20]))


def _reopen(one: Proposal, library: DeckLibraryService) -> None:
    one.unfinished = None
    if one.undo_id and not library.undo.stands(one.undo_id):  # else the undo was cut off before it was written down
        one.again = one.model_dump(include={"undo_id", "event", "decided_at", "folder", "filename"})
    one.state, one.decided_at, one.event, one.folder, one.filename, one.undo_id = "open", None, None, "", "", None


class DeckProposals:
    def __init__(self, library: DeckLibraryService):
        self.library = library
        self.path = os.path.join(library.persistence.decks_dir, FILENAME)

    # ------------------------------------------------------------------ the file
    def _load(self) -> List[Proposal]:
        try:
            with open(self.path, "rb") as handle:
                content = handle.read()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise ProposalsUnreadable("The proposed decks cannot be read right now. Try again in a moment") from exc
        try:
            rows = json.loads(content)["proposals"]
            found = [Proposal.model_validate(row) for row in rows]
        except (ValueError, TypeError, KeyError, RecursionError) as exc:  # a ValidationError is a ValueError
            found = self._usable(content)
            aside = f"{self.path[:-len('.json')]}.damaged-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.json"
            try:
                os.replace(self.path, aside)
                self._save(found)
            except OSError as failed:
                raise ProposalsUnreadable("The proposed decks cannot be read right now. Try again in a moment") from failed
            logger.error("The proposed decks are damaged (%s); the file is kept as %s", type(exc).__name__, os.path.basename(aside))
        undone = self.library.undo.undone() if any(one.undo_id for one in found) else set()
        again = [one for one in found if one.state == "open" and one.again and self.library.undo.stands(one.again["undo_id"])]
        if again or any(one.unfinished or one.undo_id in undone for one in found):
            for one in again:  # the undo was taken back, so the deck is there again
                one.state = "applied"
                for name, value in (one.again or {}).items():
                    setattr(one, name, value)
                one.again = None
            for one in found:
                if one.undo_id in undone:  # the deck was taken back from the history
                    _reopen(one, self.library)
            self._after_a_stop(found)
        return found

    @staticmethod
    def _usable(content: bytes) -> List[Proposal]:
        found = []
        with contextlib.suppress(ValueError, TypeError, KeyError, RecursionError):
            for row in json.loads(content)["proposals"]:
                with contextlib.suppress(ValidationError):
                    found.append(Proposal.model_validate(row))
        return found

    def _save(self, proposals: List[Proposal]) -> None:
        decided = sorted((one for one in proposals if one.state != "open"), key=lambda one: one.decided_at or 0)
        forgotten = {one.id for one in decided[:-MAX_DECIDED]}
        rows = [one.model_dump(exclude_defaults=True) for one in proposals if one.id not in forgotten]
        self.library.persistence._atomic_write_text(self.path, lambda f: json.dump({"version": 1, "proposals": rows}, f, ensure_ascii=False))

    def _save_later(self, proposals: List[Proposal]) -> None:
        """The change is made and the decks tell so; a full disk must not turn it into a failure."""
        try:
            self._save(proposals)
        except OSError as exc:
            logger.warning("A decision about a proposed deck is written down later: %s", exc)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with self.library._names_locked(), lock_for(self.path):
            yield

    # ------------------------------------------------------------------ what can be done
    def all(self) -> List[Proposal]:
        """Open ones first, the newest at the top, then the latest decisions."""
        with self._locked():
            return sorted(self._load(), key=lambda one: (one.state != "open", -(one.decided_at or one.at)))

    def add(self, name: str, asked: str, reason: str, cards: Mapping[Section, Sequence[int]], catalog: Catalog) -> Proposal:
        """One with the same cards as an open one is not added again."""
        cards = {section: list(cards.get(section) or []) for section in SECTIONS}
        _check(cards, catalog)
        with self._locked():
            proposals = self._load()
            is_open = [one for one in proposals if one.state == "open"]
            same = next((one for one in is_open if all(Counter(one.cards.get(s) or []) == Counter(cards[s]) for s in SECTIONS)), None)
            if same:
                return same
            if len(is_open) >= MAX_OPEN:
                raise TooMany(f"There are {len(is_open)} proposed decks, and {MAX_OPEN} is the most. Take or dismiss some of them first")
            actor = get_current_actor()
            one = Proposal(id=uuid.uuid4().hex, name=plain_text(name)[:MAX_NAME].strip() or "New deck", asked=plain_text(asked),
                           reason=plain_text(reason), cards=cards, by=plain_text(actor.name), by_key=actor.kind == "api_key", at=time.time())
            self._save(proposals + [one])
            self._record(one, "create", "Proposed a new deck")
            return one

    def apply(self, proposal_id: str, filename: str, folder: str) -> Tuple[str, str]:
        """Make a deck of it; ``(folder, filename)``. It never replaces one: ``FileExistsError``."""
        with self._deciding(proposal_id, "open") as (proposals, one, event):
            files = self.library.persistence
            folder, filename = files.normalize_deck_group(folder), files.new_deck_filename(filename)
            if files.deck_name_is_taken(folder, filename):
                raise FileExistsError("A deck with this name is already in the folder")
            one.folder, one.filename = folder, filename
            one.unfinished = Unfinished(to="applied", at=time.time(), event=event)
            self._save(proposals)
            try:
                with self.library.undo.operation(f"Made the proposed deck {filename[:-4]}"):
                    self.library.add_deck(Deck(name=filename[:-4], **one.cards), filename, folder)
            except BaseException:
                self._drop(proposals, one)
                raise
            self._finish(one)
            self._save_later(proposals)
            return folder, filename

    def dismiss(self, proposal_id: str) -> None:
        with self._deciding(proposal_id, "open") as (proposals, one, event):
            one.state, one.decided_at, one.event, one.again = "dismissed", time.time(), event, None
            self._save(proposals)
            self._record(one, "update", "Dismissed the proposed deck")

    def undo_problem(self, one: Proposal) -> Optional[str]:
        """Why the deck that was made of it cannot be taken back."""
        if one.state != "applied":
            return None
        made = self._made(one)
        if made:
            return self.library.undo.problem(made)
        deck = self._deck_of(one)
        details = self.library._load_metadata()["decks"].get(_deck_key(one.folder, one.filename)) or {}
        if deck is None or deck != one.cards or _has_details(details):
            return "The deck was changed, renamed, moved or deleted since, so this cannot be undone in one step"
        return None

    def undo(self, proposal_id: str) -> None:
        """The proposal is open again. If a deck was made of it and is still the same, it is gone."""
        with self._deciding(proposal_id, "applied", "dismissed") as (proposals, one, event):
            problem = self.undo_problem(one)
            if problem:
                raise DeckChangedSince(problem)
            if one.state == "dismissed":
                undone = one.event
                one.state, one.decided_at, one.event = "open", None, None
                self._save(proposals)
                self._record(one, "undo", "Brought back the proposed deck", undone=undone)
                return
            made = self._made(one)
            if made:
                one.folder, one.filename = split(self.library.undo.name_now(made, _deck_key(one.folder, one.filename)))
            one.unfinished = Unfinished(to="open", at=time.time(), event=event)
            self._save(proposals)
            try:
                if made:
                    self.library.undo.undo(made.id or "")
                elif self.library.bulk_delete_decks([(one.folder, one.filename)])["errors"]:
                    raise ProposalsUnreadable("The deck could not be removed, so nothing was changed. Try again in a moment")
            except BaseException as exc:
                self._drop(proposals, one)
                if isinstance(exc, CannotUndo):
                    raise DeckChangedSince(str(exc)) from exc
                raise
            self._finish(one, told=made is not None)
            self._save_later(proposals)

    def finish_all(self) -> None:
        with self._locked():
            self._load()

    # ------------------------------------------------------------------ inside
    @contextlib.contextmanager
    def _deciding(self, proposal_id: str, *states: str) -> Iterator[Tuple[List[Proposal], Proposal, str]]:
        with self._locked(), audit.batch() as event:
            proposals = self._load()
            one = next((one for one in proposals if one.id == proposal_id), None)
            if one is None:
                raise FileNotFoundError("This proposed deck is not there any more")
            if one.state not in states:
                raise AlreadyDecided({"applied": "A deck was made of this already", "dismissed": "This proposed deck was dismissed",
                                        "open": "This proposed deck is open; there is nothing to undo"}[one.state])
            yield proposals, one, event

    def _made(self, one: Proposal) -> Optional[Operation]:
        """The lasting undo of the deck that was made of it, unless the record of it is gone."""
        return next((change for change in self.library.undo.of_event(one.event or "") if change.id == one.undo_id), None) if one.undo_id else None

    def place_of(self, one: Proposal) -> Optional[Tuple[str, str]]:
        """Where the deck that was made of it is by now."""
        made = self._made(one)
        return split(self.library.undo.name_now(made, _deck_key(one.folder, one.filename))) if made else (one.folder, one.filename) if one.filename else None

    def _deck_of(self, one: Proposal) -> Optional[Dict[Section, List[int]]]:
        try:
            return _sections(self.library.persistence.load_deck(one.filename, one.folder))
        except FileNotFoundError:
            return None

    def _drop(self, proposals: List[Proposal], one: Proposal) -> None:
        one.unfinished = None
        if one.state == "open":
            one.folder = one.filename = ""
        self._save_later(proposals)

    def _finish(self, one: Proposal, *, told: bool = False) -> None:
        step, undone = one.unfinished, one.event
        assert step is not None
        one.unfinished = None
        if step.to == "applied":
            one.state, one.decided_at, one.event, one.again = "applied", step.at, step.event, None
            key = _deck_key(one.folder, one.filename)
            one.undo_id = next((change.id for change in reversed(self.library.undo.of_event(step.event)) if not change.undoes
                                and any(part["k"] == "new" and part["deck"] == key for part in change.parts)), None)
            if not told:
                self._record(one, "update", "Made a deck of the proposed deck", event=step.event)
        else:
            _reopen(one, self.library)
            if not told:
                self._record(one, "undo", "Undone: a deck was made of the proposed deck", undone=undone, event=step.event)

    def _after_a_stop(self, proposals: List[Proposal]) -> None:
        """The decks say whether a decision that was cut off was carried out. The name was free, so the deck that is
        there is the one that was made of the proposal."""
        for one in [one for one in proposals if one.unfinished]:
            step = one.unfinished
            assert step is not None
            if (self._deck_of(one) is not None) != (step.to == "applied"):
                self._drop(proposals, one)
                continue
            known = audit.query(correlation_id=step.event, limit=200)["items"]
            key, made = _deck_key(one.folder, one.filename), step.to == "applied"
            if not any(entry.get("entity_type") == "deck" and entry.get("entity_id") == key for entry in known):
                audit.record("deck", key, "create" if made else "delete", before=None if made else one.cards, after=one.cards if made else None,
                             summary=f"{'Created' if made else 'Deleted'} deck {key}", correlation_id=step.event)
            self._finish(one, told=any(entry["action"] == "update" and (entry.get("metadata") or {}).get("proposal") == one.id if made else
                                       entry["action"] == "undo" and entry.get("entity_id") in (one.id, key) for entry in known))
        self._save_later(proposals)

    @staticmethod
    def _record(one: Proposal, action: str, text: str, *, undone: Optional[str] = None, event: Optional[str] = None) -> None:
        shown: Dict[str, Any] = one.model_dump(include={"name", "asked", "reason", "cards", "by"}, exclude_defaults=True)
        audit.record("deck_proposal", one.id, action, before={"correlation_id": undone} if action == "undo" else None, after=shown,
                     summary=f"{text} {one.name}", metadata={"proposal": one.id}, correlation_id=event)


def finish_interrupted() -> None:
    """At the start of the app: decisions that a stop cut off between two files."""
    DeckSuggestions(deck_library_service).finish_all()
    DeckProposals(deck_library_service).finish_all()
