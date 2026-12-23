"""Questions about scanned cards (``/api/v1/review``, docs/ScanSession.md). Answers go to the scan session."""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import Path, Query, Response

from src.api import common
from src.api import models_review as m
from src.api.common import _io_bound, make_router
from src.api.models_scan import PossiblePrinting, ScanUndone, ScanUndoRequest
from src.api.routes_scan_session import PICTURE, answers, item_out, of_device, one_step, picture_response
from src.services import scanning
from src.services.review_desk import Answer, status_of
from src.services.scan_session import ScanItem, SessionError

router = make_router("review", of_device)
ITEM_ID = Path(..., max_length=120)
ASKS = {
    "card": "Which card is this?", "printing": "Which set code is printed on it?", "rarity": "Which rarity is it?",
    "artwork": "Which artwork does it show?", "language": "In which language is it printed?", "edition": "Is it a 1st Edition?",
    "possible_copy": "Is this one more copy, or the same card again?", "product": "Which product is it from?",
}


def _asks(item: ScanItem) -> str:
    other = scanning.scan_session.state.items.get(item.copy_of or "") if item.question == "possible_copy" and item.edited else None
    if other is None:
        return ASKS[item.question or "card"]
    return f"The card {'before' if other.order < item.order else 'after'} it is the same. One more copy?"  # an answer made them equal


def _fields(item: ScanItem) -> Dict[str, Any]:
    desk, question = scanning.review_desk, item.question or "card"
    return dict(item_out(item).model_dump(), status=status_of(item), asks=m.ReviewQuestion(field=question, text=_asks(item)), note=item.product_note or item.note,
                read_code=item.read_code, looks_first=item.looks_first, from_import=item.from_import, confidence=desk.confidence(item), can_accept=desk.can_accept(item))


def _details(item_id: str) -> m.ReviewDetails:
    desk = scanning.review_desk
    item = desk.question(item_id)
    choices, best = desk.choices(item)
    other = scanning.scan_session.state.items.get(item.copy_of or "")
    return m.ReviewDetails(
        **_fields(item), choices=[PossiblePrinting(**choice.public()) for choice in choices], likely=desk.likely(item),
        suggested=m.ReviewSuggested(choice_id=best.id if best else None, **desk.offered(item, best)),
        pictured=item_out(other) if other and item.question == "possible_copy" else None)


def _answer(request: m.ReviewAnswer, quantity: Optional[int] = None) -> Answer:
    said = request.model_dump(exclude={"revision", "quantity", "storage"})
    return Answer(**said, storage=request.storage or None, storage_given="storage" in request.model_fields_set, quantity=quantity)


@router.get("/review/items", response_model=m.ReviewList)
@answers
async def list_review_items(
    state: Literal["pending", "skipped", "resolved", "discarded", "all"] = "pending",
    reason: Optional[m.QuestionField] = Query(None, description="What is asked"), source: Optional[Literal["scan", "import"]] = None,
    q: str = Query("", max_length=200), limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
) -> m.ReviewList:
    """Oldest first, with the number of cards per question and source. No card is `skipped` any more; those that were are `pending`."""
    def work() -> m.ReviewList:
        found, counts = scanning.review_desk.list(status=None if state == "all" else state, question=reason, source=source, q=q)
        totals = scanning.scan_session.counts()
        return m.ReviewList(total=len(found), pending=totals["needs_review"], skipped=totals["skipped"], by_question=counts["question"],
                            by_source=counts["source"], items=[m.ReviewItem(**_fields(item)) for item in found[offset:offset + limit]])

    return await _io_bound(work)


@router.get("/review/groups", response_model=m.ReviewGroups)
@answers
async def list_review_groups() -> m.ReviewGroups:
    """Waiting cards with the same question, to answer them together. The largest group first."""
    await common.card_database()
    return m.ReviewGroups(groups=[m.ReviewGroup(**group) for group in await _io_bound(scanning.review_desk.groups)])


@router.get("/review/items/{item_id}", response_model=m.ReviewDetails)
@answers
async def get_review_item(item_id: str = ITEM_ID) -> m.ReviewDetails:
    """One question with the printings to choose from."""
    await common.card_database()
    return await _io_bound(_details, item_id)


@router.get("/review/items/{item_id}/frame", response_class=Response, responses=PICTURE)
@answers
async def get_review_frame(item_id: str = ITEM_ID) -> Response:
    """The camera picture. Private: browsers must not store it."""
    return picture_response(await _io_bound(scanning.scan_session.frame, item_id))


@router.post("/review/items/{item_id}/resolve", response_model=m.ReviewAnswered)
@answers
async def resolve_review_item(request: m.ResolveRequest, item_id: str = ITEM_ID) -> m.ReviewAnswered:
    """Answer a question. `422 <part>_needed` names what still has to be said; nothing unclear is accepted silently."""
    await common.card_database()

    def work() -> m.ReviewAnswered:
        items = scanning.review_desk.resolve([item_id], _answer(request, request.quantity), seen={item_id: request.revision})
        return m.ReviewAnswered(items=[item_out(item) for item in items])

    return await one_step(work)


@router.post("/review/items/{item_id}/skip", response_model=m.ReviewItem, deprecated=True)
@answers
async def skip_review_item(item_id: str = ITEM_ID) -> m.ReviewItem:
    """Outdated: does nothing any more. The card stays open, and is not saved until it is answered."""
    return await one_step(lambda: m.ReviewItem(**_fields(scanning.review_desk.skip(item_id))))


@router.post("/review/items/{item_id}/discard", response_model=m.ReviewItem)
@answers
async def discard_review_item(request: m.DiscardRequest, item_id: str = ITEM_ID) -> m.ReviewItem:
    """No card, or the same one again. Can be opened again."""
    def work() -> m.ReviewItem:
        scanning.review_desk.discard([item_id], {item_id: request.revision})
        return m.ReviewItem(**_fields(scanning.review_desk.question(item_id)))

    return await one_step(work)


@router.post("/review/items/{item_id}/reopen", response_model=m.ReviewItem)
@answers
async def reopen_review_item(item_id: str = ITEM_ID) -> m.ReviewItem:
    """Ask about a discarded card again."""
    return await one_step(lambda: m.ReviewItem(**_fields(scanning.review_desk.reopen(item_id))))


@router.post("/review/batch", response_model=m.ReviewBatchDone)
@answers
async def change_review_items(request: m.ReviewBatch) -> m.ReviewBatchDone:
    """Answer, accept or discard several cards: all or none, one undo step."""
    await common.card_database()

    def work() -> m.ReviewBatchDone:
        desk, seen = scanning.review_desk, {item.id: item.revision for item in request.items or ()}
        ids = list(seen)
        if request.action == "discard":
            changed = desk.discard(ids, seen)
            return m.ReviewBatchDone(changed=changed, items=[], undo_id=desk.session.undo_id(ids[0]))
        if request.action == "one_more_copy":
            items = desk.one_more(ids, seen)
        elif request.action == "resolve":
            if request.answer is None:
                raise SessionError("answer_needed", "There is no answer.", status=422, field="answer")
            items = desk.resolve(ids, _answer(request.answer), seen=seen)
        else:
            items = desk.accept_safe(ids or None, request.min_confidence, seen or None)
        return m.ReviewBatchDone(changed=len(items), items=[item_out(item) for item in items],
                                 undo_id=desk.session.undo_id(items[0].id) if items else None)

    return await one_step(work)


@router.delete("/review/frames", response_model=m.ReviewPicturesDeleted)
@answers
async def delete_review_frames(completed: bool = Query(..., description="Has to be true: only those of answered questions can be deleted")) -> m.ReviewPicturesDeleted:
    """Delete the camera pictures of answered questions for good. The cards stay."""
    if not completed:
        raise SessionError("only_completed", "Pictures of open questions are kept.", status=422, field="completed")
    return m.ReviewPicturesDeleted(deleted=await _io_bound(scanning.scan_session.delete_finished_pictures))


@router.post("/review/undo", response_model=ScanUndone)
@answers
async def undo_review(request: ScanUndoRequest) -> ScanUndone:
    """Take back an answer or a discard; with an `id` any step, as `/scan/session/undo` does."""
    return ScanUndone(**await _io_bound(scanning.scan_session.undo, request.id, "review"))
