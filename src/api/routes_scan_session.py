"""The scan session: camera pictures in, recognised cards out, saved as one step (docs/ScanSession.md).

Reading needs the scope ``read``, everything else ``write`` (the rule of the ``scan`` router this one is part of).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Literal, Mapping, Optional, Set, Tuple, TypeVar

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response, status
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from src.api import common
from src.api import models_scan as m
from src.api.auth import Principal, get_principal, scope_allows
from src.api.common import _io_bound
from src.api.errors import ApiError
from src.api.routes_undo import guarded
from src.api.routes_storage import MAX_IMAGE_BYTES, _sniff
from src.services import lab_camera, scan_api, scanning
from src.services.scan_filing import InProduct
from src.services.scan_saving import saving_error
from src.services.scan_session import ScanItem, SessionError, acting_device



async def of_device(x_device_id: Optional[str] = Header(None, max_length=64, description="The page's own `device_id`: what it does here is offered to it for the undo")) -> None:
    acting_device.set(x_device_id)


router = APIRouter(dependencies=[Depends(of_device)])
T = TypeVar("T")
_follow_ups: Set[Any] = set()  # so that they are not collected before they are done
MAX_CAPTURE_BODY = MAX_IMAGE_BYTES + 64 * 1024  # with the other part and the form around both
PICTURE = {200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}, "description": "JPEG"}}
CAPTURE_ID = Path(..., pattern=r"^[A-Za-z0-9_.:-]{1,128}$")


def answers(route: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """What the services refuse, in the shape of every API error."""

    @wraps(route)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return await route(*args, **kwargs)
        except SessionError as error:
            raise ApiError(error.status, str(error), error.code, field=error.field, current=error.current) from None
        except OSError as error:
            raise ApiError(507, f"Nothing was saved: {error.strerror or 'the disk refused it'}.", "not_saved") from error

    return wrapped


def picture_response(data: Optional[bytes]) -> Response:
    if data is None:
        raise ApiError(404, "There is no picture.", "not_found")
    kind = {"png": "image/png", "webp": "image/webp"}.get(_sniff(data) or "", "image/jpeg")
    return Response(data, media_type=kind, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


async def one_step(work: Callable[[], T]) -> T:
    """Run what a person did. Every ``undo_id`` in the answer is that of this step, or null if nothing changed."""
    def run() -> T:
        with scanning.scan_session.one_step():
            return work()

    return await _io_bound(run)


def one_step_of(work: Callable[[], T]) -> Callable[[], T]:
    """As :func:`one_step`, for work that may also be refused by the ledger."""
    def run() -> T:
        with scanning.scan_session.one_step():
            return work()

    return run


def products_of(items: Iterable[ScanItem]) -> Dict[str, InProduct]:
    """Where the cards that were saved by themselves are recorded now."""
    return scanning.opening_filer.places() if any(item.filed for item in items) else {}


def item_out(item: ScanItem, places: Optional[Mapping[str, InProduct]] = None) -> m.ScanItemOut:
    place = (products_of([item]) if places is None else places).get(item.id) if item.filed else None
    session, url = scanning.scan_session, f"/api/v1/scan/items/{item.id}/frame"
    return m.ScanItemOut(
        **item.model_dump(include=set(m.ScanItemOut.model_fields) - {"open", "fits", "evidence", "derived", "for_all", "product", "seen_again"}), seen_again=next(iter(item.seen_again), None), product=m.ItemProduct(**vars(place)) if place else None, undo_id=session.undo_id(item.id), open=item.open_parts if item.state != "ready" else [],
        fits=m.FittingPrinting(**fits.model_dump()) if (fits := item.fits()) else None,
        derived=[part for part in item.derived if part in item.certain], for_all=list(item.for_all), evidence=list(item.evidence), frame_url=url if session.has_frame(item) else None,
        card_url=f"{url}?view=card" if session.has_frame(item, card=True) else None)


def session_out(device_id: Optional[str]) -> m.ScanSessionOut:
    session, filer, target = scanning.scan_session, scanning.opening_filer, scanning.where_cards_go()
    products = m.ScanProducts(scanning_into=filer.openings.scanning_into(), waiting=len(filer.waiting()), still_closed=[
        m.ClosedProduct(**{**vars(one), "item_ids": list(one.item_ids)}) for one in filer.still_closed()],
        filed=sum(item.filed and item.state == "saved" and not item.leaving for item in session.state.items.values()))
    with session.lock:
        state, camera = session.state, session.camera_now()
        return m.ScanSessionOut(
            revision=state.revision, settings=m.ScanSettings(**state.settings.model_dump()), target=m.ScanTarget(**target._asdict()), counts=m.ScanCounts(**session.counts()),
            engine=m.ScanEngineState(**session.core.status(), readers=session.core.readers()),
            camera=m.ScanCameraState(name=camera.name, this_device=camera.id == device_id) if camera else None,
            pictures=[m.WaitingPicture(capture_id=c.id, state=c.state, received_at=c.received_at, problem=c.problem,
                                       picture_url=f"/api/v1/scan/captures/{c.id}/picture")
                      for c in state.captures.values()],
            products=products, can_save=scanning.scan_saver.available(), undo=[m.ScanUndoStep(**step) for step in session.undo_list(device=device_id)],
            asks_about_older=session.asks_about_older, notice=session.notice)


DEVICE = Query(None, max_length=64, description="The page's own `device_id`, to know whether it holds the camera")


@router.get("/scan/session", response_model=m.ScanSessionOut)
@answers
async def get_session(device_id: Optional[str] = DEVICE) -> m.ScanSessionOut:
    """Settings, counts, engine, camera and undo of the one session of this installation."""
    return await _io_bound(session_out, device_id)


@router.patch("/scan/session", response_model=m.ScanSessionOut)
@answers
async def change_session(change: m.ScanSessionChange, device_id: Optional[str] = DEVICE, principal: Principal = Depends(get_principal)) -> m.ScanSessionOut:
    """Change settings. Pausing turns the card that is still being read into a question. `second_look` needs the scope
    `admin`: it downloads a program and runs it."""
    changes = change.changes()
    # The second look downloads a model and runs it for the whole server: the role of an administrator, with a credential
    # strong enough (multi-user).
    if "second_look" in changes and (not scope_allows(principal.scope, "admin") or getattr(principal, "role", "admin") != "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only an administrator of the server can switch the second look")
    if changes.get("collection"):
        changes["collection"] = common.safe_collection_filename(str(changes["collection"]))

    def work() -> m.ScanSessionOut:
        if changes:
            scanning.scan_session.update_settings(changes)
        return session_out(device_id).model_copy(update={"undo_id": scanning.scan_session.made_now()})

    return await one_step(work)


def second_look_out() -> m.SecondLookOut:
    return m.SecondLookOut(**vars(scanning.second_look.state()))


@router.get("/scan/second-look", response_model=m.SecondLookOut)
async def get_second_look() -> m.SecondLookOut:
    """How the second look at hard cards is doing. It is switched with `second_look` in `PATCH /scan/session`."""
    return await _io_bound(second_look_out)


@router.delete("/scan/second-look", response_model=m.SecondLookOut, dependencies=common.ADMIN)
@answers
async def delete_second_look() -> m.SecondLookOut:
    """Switch it off and delete its files. It can be downloaded again."""
    def work() -> m.SecondLookOut:
        if scanning.scan_session.state.settings.second_look:
            scanning.scan_session.update_settings({"second_look": False})
        try:
            scanning.second_look.delete()
        except OSError as error:
            raise ApiError(409, f"The files were not deleted: {error.strerror or 'the disk refused it'}.", "not_deleted") from error
        return second_look_out()

    return await _io_bound(work)


@router.delete("/scan/session", response_model=m.ScanCleared)
@answers
async def clear_session(everything: bool = Query(False, description="Open questions, cards still being read and waiting pictures too")) -> m.ScanCleared:
    """Empty the list. Open questions and unread pictures stay, unless `everything`. Saved cards stay in the collection. Can be undone."""
    def work() -> m.ScanCleared:
        session = scanning.scan_session
        removed, undo_id = session.delete_all() if everything else session.clear()
        counts = session.counts()
        return m.ScanCleared(removed=removed, in_review=counts["needs_review"], undo_id=undo_id)

    return await _io_bound(work)


@router.post("/scan/session/older", response_model=m.ScanSessionOut)
@answers
async def decide_older_cards(request: m.OlderCards) -> m.ScanSessionOut:
    """After a damaged session: take over what still stands on the older scan page and in its review queue, or leave it."""
    def work() -> m.ScanSessionOut:
        with scanning.scan_session.lock:
            if not scanning.scan_session.asks_about_older:
                raise SessionError("nothing_to_decide", "There is nothing to take over.")
            scanning.scan_session.take_over(leave=request.action == "leave")
        return session_out(None)

    return await _io_bound(work)


@router.post("/scan/session/camera", response_model=m.ScanCameraState)
@answers
async def take_camera(request: m.CameraRequest) -> m.ScanCameraState:
    """Become the device that sends pictures. `409 camera_in_use` if another one is, unless `take_over`."""
    camera = await _io_bound(scanning.scan_session.take_camera, request.device_id, request.name, request.take_over)
    return m.ScanCameraState(name=camera.name, this_device=True)


@router.delete("/scan/session/camera", status_code=status.HTTP_204_NO_CONTENT)
@answers
async def release_camera(device_id: m.DeviceId = Query(...)) -> Response:
    """The page is closed. Nothing happens if another device has the camera."""
    await _io_bound(scanning.scan_session.release_camera, device_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/scan/session/commit", response_model=m.ScanSaved)
@answers
async def save_session(request: m.ScanSaveRequest) -> m.ScanSaved:
    """Save the ready cards that were shown to a collection and take them off the list, as one step that can be undone as one.

    `409 session_changed` names the cards that are no longer as they were shown; then nothing is saved. Open questions
    stay. `503 operation_pending`: the save is certain or being checked and finishes by itself; the cards are locked
    until then, so nothing is counted twice.
    """
    session = scanning.scan_session
    target = await _io_bound(scanning.where_cards_go)
    chosen = request.collection or target.collection
    if not chosen or target.collection is None and await _io_bound(scanning.opening_filer.waiting):
        raise ApiError(422, f"{common.collection_gone(target.gone).detail} Choose where the cards go." if target.gone else "Choose a collection first.",
                       "collection_needed", field="collection")
    filename = common.safe_collection_filename(chosen)

    def work() -> m.ScanSaved:
        try:
            done = scanning.scan_saver.save(filename, seen={item.id: item.revision for item in request.items})
        except Exception as error:
            raise saving_error(error) from error
        counts = session.counts()
        return m.ScanSaved(**done.result, operation_id=done.operation_id, in_review=counts["needs_review"],
                       warnings=list(done.warnings))

    saved = await _io_bound(work)
    if session.state.new_printings:  # the save is done; the catalog follows on its own
        task = asyncio.create_task(scanning.add_new_printings())
        _follow_ups.add(task)
        task.add_done_callback(_follow_ups.discard)
    return saved


@router.post("/scan/session/undo", response_model=m.ScanUndone)
@answers
async def undo_session(request: m.ScanUndoRequest) -> m.ScanUndone:
    """Take back one step in the scan list. With an `id` also one made in Review. A save is undone with its
    `operation_id` instead."""
    return m.ScanUndone(**await _io_bound(scanning.scan_session.undo, request.id, "scan"))


@router.get("/scan/session/export", response_model=m.ScanSessionExport)
@answers
async def export_session() -> Any:
    """The unsaved cards as a JSON file."""
    items = await _io_bound(lambda: [item_out(i) for i in scanning.scan_session.state.items.values() if i.state not in ("saved", "removed")])
    now = datetime.now(timezone.utc)
    body = m.ScanSessionExport(exported_at=now.isoformat(timespec="seconds").replace("+00:00", "Z"), items=items)
    return Response(body.model_dump_json(indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="scans-{now:%Y-%m-%d}.json"'})


# --------------------------------------------------------------------------- pictures
def _too_large() -> ApiError:
    return ApiError(413, "The picture is larger than 10 MB.", "too_large", field="frame")


async def _picture_form(request: Request) -> Tuple[bytes, str]:
    """``frame`` and ``meta``. Counted while it arrives: a larger upload is refused before it is kept anywhere."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_CAPTURE_BODY:
        raise _too_large()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_CAPTURE_BODY:
            raise _too_large()
    parts: List[Any] = [{"type": "http.request", "body": bytes(body), "more_body": False}]

    async def replay() -> Any:
        return parts.pop() if parts else {"type": "http.disconnect"}

    try:
        async with Request(request.scope, replay).form(max_files=1, max_fields=1) as form:
            frame, meta = form.get("frame"), form.get("meta")
            if isinstance(meta, str) and frame is not None and not isinstance(frame, str):
                return await frame.read(), meta
    except HTTPException as error:
        raise ApiError(422, f"This form cannot be read: {error.detail}", "validation_failed") from None
    missing = "frame" if isinstance(meta, str) else "meta"
    raise ApiError(422, f"Send the form parts frame (the picture) and meta. Missing: {missing}.", "validation_failed", field=missing)


@router.post("/scan/captures", response_model=m.CaptureAnswer, status_code=status.HTTP_202_ACCEPTED,
             openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
                 "type": "object", "required": ["frame", "meta"], "properties": {
                     "frame": {"type": "string", "format": "binary", "description": "JPEG, PNG or WebP, at most 10 MB"},
                     "meta": {"type": "string", "description": "JSON: `CaptureMeta`"}}}}}}})
@answers
async def send_capture(request: Request) -> m.CaptureAnswer:
    """Take in one camera picture. `accepted` means it is stored and will be read; what it showed follows as the events
    `item.changed` and `capture.done`. Sending the same `capture_id` again changes nothing."""
    data, meta = await _picture_form(request)
    try:
        about = m.CaptureMeta.model_validate(json.loads(meta))
    except ValidationError as error:
        first = error.errors()[0]
        raise ApiError(422, f"meta: {first['msg']}", "validation_failed", field=".".join(map(str, ("meta", *first["loc"])))) from None
    except ValueError:
        raise ApiError(422, "meta is not valid JSON.", "validation_failed", field="meta") from None
    if len(data) > MAX_IMAGE_BYTES:
        raise _too_large()
    if _sniff(data) not in ("jpg", "png", "webp"):
        raise ApiError(415, "Send a JPEG, PNG or WebP picture.", "unsupported_media_type", field="frame")
    try:
        scan_api.check_dimensions(data)
    except scan_api.ImageTooLarge as error:
        raise ApiError(413, str(error), "too_large", field="frame") from None
    except scan_api.InvalidImage as error:
        raise ApiError(422, str(error), "invalid_picture", field="frame") from None
    fields = about.model_dump(exclude={"capture_id", "device_id", "trigger", "place", "recording", "browser_ms"}, exclude_none=True)
    fields["auto"] = about.trigger == "auto"  # nobody asked for this picture, so it can be left out when the card is clear
    if about.trigger == "file":
        fields["file"] = True  # no other picture of the card follows
    if about.place:
        fields["place"] = about.place.model_dump(exclude_unset=True)  # its null is an answer: no storage, no slot
    return m.CaptureAnswer(**await _io_bound(_submit, about, data, fields))


def _submit(about: m.CaptureMeta, data: bytes, fields: Dict[str, Any]) -> Dict[str, Any]:
    def submit() -> Dict[str, Any]:
        return scanning.scan_session.submit(about.capture_id, data, fields, about.device_id)

    if about.recording is None or about.browser_ms is None:
        return submit()
    answered = lab_camera.begin_capture(about.capture_id, data, about.rotation or 0, recording=about.recording, browser_ms=about.browser_ms,
                                        trigger=about.trigger or "auto", force=about.force)
    try:
        answer = submit()
    except Exception:
        answered("not_taken")
        raise
    answered(None if answer["accepted"] else answer["reason"])
    return answer


def _capture_status(capture_id: str) -> m.CaptureStatus:
    state = scanning.scan_session.state
    capture, result = state.captures.get(capture_id), state.results.get(capture_id)
    if capture:
        return m.CaptureStatus(capture_id=capture_id, state=capture.state, reason=capture.problem)
    if result is None:
        raise SessionError("not_found", "This picture is not known, or it was read long ago.", status=404)
    return m.CaptureStatus(capture_id=capture_id, state="done", **result.model_dump(exclude={"digest"}))


@router.get("/scan/captures/{capture_id}", response_model=m.CaptureStatus)
@answers
async def get_capture(capture_id: str = CAPTURE_ID) -> m.CaptureStatus:
    """What became of a picture, for a page that missed the event."""
    return await _io_bound(_capture_status, capture_id)


@router.get("/scan/captures/{capture_id}/picture", response_class=Response, responses=PICTURE)
@answers
async def get_capture_picture(capture_id: str = CAPTURE_ID) -> Response:
    """A picture that waits or could not be read."""
    return picture_response(await _io_bound(scanning.scan_session.capture_picture, capture_id))


@router.post("/scan/captures/{capture_id}", response_model=m.CaptureStatus)
@answers
async def decide_capture(request: m.CaptureAction, capture_id: str = CAPTURE_ID) -> m.CaptureStatus:
    """What to do with a picture that was not read: try again, ask in Review, or discard. One that still waits can only
    be discarded. Asking and discarding can be undone."""
    session = scanning.scan_session
    action = {"try_again": session.try_again, "ask": session.ask_about, "discard": session.discard_capture}[request.action]

    def work() -> m.CaptureStatus:
        action(capture_id)
        return _capture_status(capture_id).model_copy(update={"undo_id": session.made_now()})

    return await one_step(work)


# --------------------------------------------------------------------------- cards
SORT = {"order": lambda i: i.order, "name": lambda i: ((i.name or "~").casefold(), i.order), "set_code": lambda i: (i.set_code or "~", i.order),
        "rarity": lambda i: (i.rarity or "~", i.order)}


@router.get("/scan/items", response_model=m.ScanItemList)
@answers
async def list_items(
    state: Optional[List[m.ItemState]] = Query(None, description="Default: reading, needs_review and ready"),
    filed: bool = Query(False, description="Also cards that were saved by themselves while a product is being opened"),
    q: str = Query("", max_length=200, description="Words in name, set code, rarity or storage"),
    sort: Literal["order", "name", "set_code", "rarity"] = "order", descending: bool = False,
    limit: int = Query(500, ge=1, le=5000), offset: int = Query(0, ge=0),
) -> m.ScanItemList:
    """The cards of the session, one per physical card."""
    states, words = set(state or ("reading", "needs_review", "ready")), q.casefold().split()

    def work() -> m.ScanItemList:
        found = [i for i in scanning.scan_session.state.items.values() if (i.state in states or filed and i.filed and i.state == "saved" and not i.leaving)
                 and all(w in " ".join(filter(None, (i.name, i.set_code, i.rarity, i.storage))).casefold() for w in words)]
        found.sort(key=SORT[sort], reverse=descending)
        shown = found[offset:offset + limit]
        places = products_of(shown)
        return m.ScanItemList(total=len(found), items=[item_out(i, places) for i in shown])

    return await _io_bound(work)


@router.get("/scan/printings", response_model=m.ScanPrintings)
@answers
async def list_printings(card_id: int = Query(..., gt=0)) -> m.ScanPrintings:
    """Every printing of a card, to correct a scanned one."""
    await common.card_database()
    found = await _io_bound(scanning.review_desk.printings.choices, card_id)
    return m.ScanPrintings(printings=[m.PossiblePrinting(**printing.public()) for printing in found])


@router.patch("/scan/items/{item_id}", response_model=m.ScanItemOut)
@answers
async def change_item(change: m.ScanItemChange, item_id: str = Path(..., max_length=120)) -> m.ScanItemOut:
    """Correct a card. `409 needs_review`: it has an open question, so only condition and place can be changed here."""
    changes = change.changes()
    if change.printing_id or change.set_code:
        await common.card_database()

    def work() -> m.ScanItemOut:
        if change.printing_id:
            changes.update(scanning.review_desk.corrected(item_id, change.printing_id, change.card_id, change.image_id, change.language))
        elif change.set_code and change.rarity:
            changes.update(scanning.review_desk.corrected_by_code(item_id, change.set_code, change.rarity, change.card_id, change.image_id, change.language,
                                                                  change.not_in_catalog))
        if scanning.scan_session.item(item_id).filed:
            if changes.get("new_printing"):
                raise SessionError("saved_already", "This card is saved already. Add the printing to the card first, then choose it here.", field="set_code")
            if change.more_copies:
                raise SessionError("saved_already", "This card is saved already. Add one more copy instead.", field="more_copies")
            return item_out(scanning.opening_filer.correct(item_id, change.revision, changes)[0])
        return item_out(scanning.scan_session.edit([item_id], changes, seen={item_id: change.revision}, more_copies=change.more_copies)[0])

    return await guarded(one_step_of(work))


@router.get("/scan/items/{item_id}/products", response_model=m.ProductChoices)
@answers
async def list_products_of_item(item_id: str = Path(..., max_length=120)) -> m.ProductChoices:
    """From which opened product this card could be. For a card that is recorded already: where it could go instead."""
    def work() -> m.ProductChoices:
        found = scanning.opening_filer.suggestion(scanning.scan_session.item(item_id))
        return m.ProductChoices(preselected=found.preselected, orders=[m.OrderChoice(lot_id=o.lot_id, name=o.name, date=o.date) for o in found.orders], products=[
            m.ProductChoice(opening_id=c.opening_id, name=c.name, pack=c.unit, reasons=c.reasons, cautions=c.cautions, packs_unopened=c.units_unopened)
            for c in found.candidates])

    return await guarded(work)


@router.post("/scan/items/product", response_model=m.ProductSaid)
@answers
async def say_product(request: m.ItemsProduct) -> m.ProductSaid:
    """From which opened product cards are, all or none of them. Saved ones are moved there, or released; the others are
    saved with it. `null`: from none; then they stay in the list, or in the collection."""
    def work() -> m.ProductSaid:
        operation = scanning.opening_filer.say({item.id: item.revision for item in request.items}, request.opening_id, pack=request.pack,
                                               order_lot_id=request.order_lot_id)
        return m.ProductSaid(operation_id=operation, undo_id=None if operation else scanning.scan_session.made_now())

    return await guarded(one_step_of(work))


@router.post("/scan/items/{item_id}/take-out", response_model=m.TakenOut)
@answers
async def take_item_out(seen: m.SeenRevision, item_id: str = Path(..., max_length=120)) -> m.TakenOut:
    """A card that was saved by itself and should not have been, for example scanned twice: out of the collection and its pack."""
    return m.TakenOut(operation_id=await guarded(scanning.opening_filer.take_out, item_id, seen.revision))


@router.post("/scan/items/batch", response_model=m.ScanItemsChanged)
@answers
async def change_items(request: m.ScanItemsBatch) -> m.ScanItemsChanged:
    """Change or remove several cards: all or none, and one undo step."""
    def work() -> m.ScanItemsChanged:
        session, seen = scanning.scan_session, {item.id: item.revision for item in request.items}
        if request.action != "change":
            return m.ScanItemsChanged(changed=session.remove(list(seen), seen=seen, again=request.action == "take_again"), items=[], undo_id=session.undo_id(next(iter(seen))))
        items = session.edit(list(seen), request.changes(), seen=seen)
        return m.ScanItemsChanged(changed=len(items), undo_id=session.undo_id(items[0].id), items=[item_out(i) for i in items])

    return await one_step(work)


@router.post("/scan/items/{item_id}/copy", response_model=m.ScanItemOut, status_code=status.HTTP_201_CREATED)
@answers
async def copy_item(item_id: str = Path(..., max_length=120),
                    seen_again: Optional[str] = Query(None, max_length=120, description="The `seen_again` of the card, if that was this copy. It is counted once: "
                                                                                       "said again, nothing changes and the answer is the card itself")) -> m.ScanItemOut:
    """One more copy: a card of its own with its own id."""
    return await one_step(lambda: item_out(scanning.scan_session.add_copy(item_id, seen_again)))


@router.get("/scan/items/{item_id}/frame", response_class=Response, responses=PICTURE)
@answers
async def get_item_frame(item_id: str = Path(..., max_length=120), view: Literal["camera", "card", "row"] = "camera") -> Response:
    """The camera picture of a card, the straightened card, or a small one of it for a row of a list. Private: browsers must not store it."""
    session = scanning.scan_session
    return picture_response(await (_io_bound(session.small_frame, item_id) if view == "row" else _io_bound(session.frame, item_id, view == "card")))
