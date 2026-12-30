"""Audit history routes (``/api/v1/history``); see docs/History.md."""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException, Query, status

from src.api import common
from src.api.common import _io_bound, make_router
from src.api.models_history import (
    EventCard, EventCopy, EventDeal, EventDeck, EventFilter, EventLine, EventsHidden, EventSuggestion, EventUndo, EventView, HistoryEntry,
    HistoryEvent, HistoryEventDetail, HistoryEvents, HistoryFull, HistoryPage, HistoryStatus, HistoryTotal,
)
from src.api.routes_undo import UndoEntry, _of_collection, _of_ledger, guarded
from src.core.audit import audit
from src.core.models import ApiCard
from src.services import deck_suggestions, deck_summary, operations as combined
from src.services.history_events import PICTURES, Event, history_events
from src.services.history_lines import Line

logger = logging.getLogger(__name__)
router = make_router("history")


@router.get("/history", response_model=HistoryPage, response_model_exclude_unset=True)
async def list_history(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    actor: Optional[str] = None,
    source: Optional[str] = Query(None, description="Channel or subsystem: ui, api, mcp, import, scan, system"),
    via: Optional[str] = Query(None, description="Request channel when a batch set the source (e.g. mcp)"),
    action: Optional[str] = None,
    since: Optional[str] = Query(None, description="Inclusive ISO date or date-time (UTC if no offset)"),
    until: Optional[str] = Query(None, description="Inclusive ISO date or date-time (UTC if no offset)"),
    q: Optional[str] = Query(None, description="Case-insensitive text search over the whole entry"),
    correlation_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    with_total: bool = Query(False, description="Count every match (slower on large logs)"),
) -> Dict[str, Any]:
    """Newest-first audit history with filters and offset pagination.

    ``total`` is ``null`` when the scan stopped after the page; use
    ``has_more`` for paging or ``with_total=true`` for an exact count.
    """
    try:
        return await _io_bound(
            audit.query,
            entity_type=entity_type,
            entity_id=entity_id,
            actor=actor,
            source=source,
            via=via,
            action=action,
            since=since,
            until=until,
            text=q,
            correlation_id=correlation_id,
            limit=limit,
            offset=offset,
            with_total=with_total,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid filter: {exc}") from exc


def _event(event: Event, every_card: bool = False) -> Dict[str, Any]:
    deal = event.deals[0] if len(event.deals) == 1 else None
    return {
        "id": event.id, "at": event.at, "until": event.until, "kind": event.kind, "source": event.source, "via": event.via,
        "actor": event.actor, "by_key": event.key, "collections": sorted(event.collections), "storages": event.storages, "storage_gone": event.storage_gone,
        "decks": event.decks, "folders": event.folders, "product": event.product,
        "deal": EventDeal(partner=deal["with"], copies=deal["copies"], total=deal["total"], currency=deal["currency"]) if deal else None,
        "added": event.added, "removed": event.removed, "moved": event.moved, "changed": event.altered, "ban_cards": event.ban_cards,
        "cards": _cards(event, every_card),
        "card_count": len(event.cards) + event.more_cards, "summary": "; ".join(event.summaries), "operation": event.operation,
        "entries": event.entries, "undone": event.undone,
    }


def _cards(event: Event, every_card: bool) -> List[EventCard]:
    found, shown = [], [0, 0, 0, 0]
    for (card, image), (name, *copies) in event.cards.items():
        kinds = [at for at, number in enumerate(copies) if number] or [3]
        if every_card or any(shown[at] < PICTURES for at in kinds):
            for at in kinds:
                shown[at] += 1
            added, removed, moved, changed = copies
            found.append(EventCard(card_id=card, image_id=image, name=name, change=added - removed, copies=sum(copies),
                                   added=added, removed=removed, moved=moved, changed=changed))
    return found


def _copy(row: Mapping[str, Any]) -> EventCopy:
    def known(key: str, kind: type) -> Any:  # lines of old changelogs can hold anything
        return row.get(key) if isinstance(row.get(key), kind) else None

    return EventCopy(set_code=known("set_code", str), rarity=known("rarity", str), image_id=known("image_id", int), condition=known("condition", str),
                     language=known("language", str), first_edition=known("first_edition", bool), storage=known("storage_location", str),
                     position=known("storage_position", str))


def _line(line: Line) -> EventLine:
    card = line.row.get("card_id")
    return EventLine(**_copy(line.row).model_dump(), kind=line.kind, copies=line.copies, card_id=card if isinstance(card, int) else None,
                     name=str(line.row.get("name") or card or ""), before=_copy(line.before) if line.before is not None else None)


async def _deck_pictures(events: List[Event]) -> Dict[str, List[EventDeck]]:
    """What stands for the decks of these events. A failure here never costs the history."""
    if not any(event.deck_cards for event in events):
        return {}
    try:
        cards = await common.card_database()
        return await _io_bound(_find_deck_pictures, events, cards)
    except Exception:
        logger.exception("The pictures of the decks in the history could not be found")
        return {}


def _find_deck_pictures(events: List[Event], cards: List[ApiCard]) -> Dict[str, List[EventDeck]]:
    catalog = deck_summary.catalog_of(cards)
    covers = {entry.key: entry.chosen_cover_id for entry in common.deck_library().list_deck_entries()}
    known: Dict[Any, List[int]] = {}  # many small saves of one deck share their cards
    found: Dict[str, List[EventDeck]] = {}
    for event in events:
        for deck, played in event.deck_cards.items():
            key = (deck, id(played))
            if key not in known:
                known[key] = deck_summary.key_passcodes(*played, catalog, covers.get(deck))
            if known[key]:
                found.setdefault(event.id, []).append(EventDeck(deck=deck, pictures=known[key]))
    return found


def _parts_of(event: Event) -> List[EventUndo]:
    """What was done in it and still stands, each with its own undo."""
    parts: Dict[str, EventUndo] = {}

    def add(row: UndoEntry) -> None:
        parts[row.id] = EventUndo(possible=row.possible, reason=row.reason and f"{row.reason[0].upper()}{row.reason[1:]}.", operation_id=row.id)

    for file in sorted(event.collections):
        names = {entry.get("operation_id") or f"{file}#{entry['id']}" for entry in combined.operations.changelog.load_history(file)
                 if event.id in (entry.get("correlation_id"), entry.get("operation_id"))}
        for row in _of_collection(file, 100_000) if names else ():
            if row.id in names:
                add(row)
    if event.ledger_ids:
        names = {combined.operations.ledger.combined_id(one) or one for one in event.ledger_ids}
        for row in _of_ledger(100_000):
            if row.id in names:
                add(row)
    return [*parts.values(), *_deck_parts(event)]


def _deck_parts(event: Event) -> List[EventUndo]:
    undo = common.deck_library().undo
    problems = {one.id: undo.problem(one) for one in undo.of_event(event.id) if one.id and not undo.is_undone(one)}
    return [EventUndo(possible=why is None, reason=f"{why}." if why else "", operation_id=name) for name, why in problems.items()]


def _why_not(event: Event) -> str:
    kinds = event.kinds
    if "deck" in kinds:
        return "This change of a deck cannot be undone from here."
    if "storage" in kinds:
        return "Storages are added, changed and removed on the Storage page. It cannot be undone from here."
    if "collection" in kinds:
        back = " A deleted one is brought back with Deleted collections." if event.collection_gone else ""
        return "New, renamed and deleted collections cannot be undone from here." + back
    if "settings" in kinds:
        return "Settings cannot be undone from here. Change them back in Settings."
    if "update" in kinds and event.by_hand and not event.fetched:
        return "Changes of cards and sets are taken back in the Card catalog, under Changed."
    if "update" in kinds:
        return "Updates of cards, prices and ban lists cannot be undone from here."
    return "This cannot be undone from here."


def _undo_of(event: Event) -> EventUndo:
    """What takes the event back completely, if anything does."""
    if event.undone:
        return EventUndo(possible=False, reason="It was undone already.")
    if "undo" in event.kinds:
        parts = _deck_parts(event) if "deck" in event.kinds else []
        if len(parts) == 1:
            return parts[0]
        return EventUndo(possible=False, reason="This was an undo. Make the change again if you want it back.")
    parts = _parts_of(event)
    if len(parts) > 1:
        where = [file.removesuffix(".json") for file in sorted(event.changed)]
        places = f" in {', '.join(where[:-1])} and {where[-1]}" if len(where) > 1 else ""
        return EventUndo(possible=False, reason=f"These are {len(parts)} changes{places} that were made one after the other. They cannot be undone together.")
    if parts:
        return parts[0]
    if event.ledger_ids:
        return EventUndo(possible=False, reason="It was undone already.")
    if event.restore_ids:
        return EventUndo(possible=True, decks=event.restore_ids)
    if event.suggestion:
        found = deck_suggestions.DeckSuggestions(common.deck_library()).find(event.suggestion)
        if found is None or found[3].event != event.id:
            return EventUndo(possible=False, reason="The deck or the suggestion is not there any more.")
        folder, filename, deck, one = found
        problem = deck_suggestions.undo_problem(deck, one)
        return EventUndo(possible=problem is None, reason=f"{problem}." if problem else "",
                         suggestion=EventSuggestion(folder=folder, filename=filename, id=one.id))
    # Only a change of cards alone can be too old; the other kinds have their own reason.
    if (event.added or event.removed or event.moved or event.altered) and event.kinds.isdisjoint(("deck", "storage", "collection", "settings", "update")):
        return EventUndo(possible=False, reason="This change is too old, or it was made in a way that cannot be undone from here.")
    return EventUndo(possible=False, reason=_why_not(event))


@router.get("/history/events", response_model=HistoryEvents)
async def list_events(
    kind: Optional[EventFilter] = None,
    collection: Optional[str] = Query(None, description="Leaves out what only concerns other collections"),
    before: Optional[str] = Query(None, description="``next`` of the page before"),
    limit: int = Query(40, ge=1, le=200),
    view: EventView = Query("everything", description="cards: only what is about cards and ban lists, if no ``kind`` is given; ``hidden`` counts the rest"),
) -> HistoryEvents:
    """What happened, newest first: one event for everything that was done together."""
    try:
        events, more, hidden = await _io_bound(history_events.page, kind=kind, collection=collection, before=before, limit=limit, only_cards=view == "cards")
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This part of the history is not there any more") from None
    pictures = await _deck_pictures(events)
    return HistoryEvents(events=[HistoryEvent(**_event(event), deck_pictures=pictures.get(event.id, [])) for event in events],
                         hidden=EventsHidden(**hidden), next=events[-1].id if more else None)


@router.get("/history/events/{event_id}", response_model=HistoryEventDetail)
async def get_event(event_id: str) -> HistoryEventDetail:
    """One event with its cards, what happened to each of their copies, and whether it can be undone."""
    event = await _io_bound(history_events.get, event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This event is not in the history")
    pictures = await _deck_pictures([event])
    lines = [_line(line) for line in await _io_bound(history_events.lines, event)]
    return HistoryEventDetail(**_event(event, every_card=True), lines=lines, deck_pictures=pictures.get(event.id, []), undo=await guarded(_undo_of, event))


@router.get("/history/totals", response_model=List[HistoryTotal])
async def list_totals(
    start: List[datetime] = Query(description="Beginning of each period, ascending, with offset; the last one ends now", max_length=100),
    collection: Optional[str] = None,
) -> List[HistoryTotal]:
    """Copies added and removed per period."""
    if any(one.tzinfo is None for one in start) or sorted(start) != start:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="start needs times with an offset, the earliest first")
    starts = [one.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z") for one in start]
    totals = await _io_bound(history_events.totals, starts, collection)
    return [HistoryTotal(start=at, added=added, removed=removed) for at, (added, removed) in zip(starts, totals)]


@router.get("/history/status", response_model=HistoryStatus)
async def history_status() -> Any:
    """Health of the audit log: entries waiting to be written and recent failures."""
    return await _io_bound(audit.status)


@router.get("/history/{entry_id}/full", response_model=HistoryFull, response_model_exclude_unset=True)
async def get_history_entry_full(entry_id: str) -> Dict[str, Any]:
    """The complete before/after of a bulk or delete entry (stored compressed)."""
    entry = await _io_bound(audit.get, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="History entry not found")
    try:
        full = await _io_bound(audit.load_blob, entry)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"Full change could not be read: {exc}") from exc
    if full is None:
        return {"before": entry.get("before"), "after": entry.get("after")}
    return full


@router.get("/history/{entry_id}", response_model=HistoryEntry, response_model_exclude_unset=True)
async def get_history_entry(entry_id: str) -> Dict[str, Any]:
    entry = await _io_bound(audit.get, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="History entry not found")
    return entry
