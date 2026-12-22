"""The camera of the scan lab: its picture and its recordings, in the private folder of the user who runs the scanner.

What is written, and how much of it, is decided in ``scanner/field_preview.py`` and ``scanner/field_recording.py``. Here
it gets an owner that can be away for a while: a browser sends piece by piece, and :data:`QUIET_SECONDS` without news
end what it began.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, Callable, Dict, NamedTuple, Optional

from src.services import background
from src.services.scanner.field_preview import preview
from src.services.scanner.field_recording import Recording, _writer, record_result

logger = logging.getLogger(__name__)

QUIET_SECONDS = 60.0  # a recording waits this long for a connection that broke off
PICTURE_QUIET_SECONDS = 15.0  # an old picture is no use
REMEMBERED = 20
MOST_ASKED = 200


class NotRunning(LookupError):
    """There is no such recording, or it has ended."""


class _Sharing(NamedTuple):
    id: str
    owner: object


_lock = threading.RLock()
_session: Optional[Recording] = None
_ended: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_asked: "OrderedDict[str, Optional[Dict[str, Any]]]" = OrderedDict()  # pictures of the scan page; None: its result is known
_sharing: Optional[_Sharing] = None
_heard = {"recording": 0.0, "picture": 0.0}
_watching = False


def enabled() -> bool:
    return preview.enabled()


def in_order(function: Callable[..., Any], *args: Any) -> Any:
    """On the one thread that writes recordings, after what waits there already. For everything about a recording."""
    return _writer.submit(function, *args).result()


# --------------------------------------------------------------------------- recordings


def start(info: Dict[str, Any], rotation: int) -> str:
    """``OSError`` if it is switched off or has no room, ``BlockingIOError`` if one runs already."""
    global _session
    with _lock:
        if _session is not None:
            raise BlockingIOError("A recording is running")
        session = Recording()
        session.open()
        try:
            session.start(info, rotation)
        except Exception:
            session.close("storage_or_lease")
            raise
        _session = session
        _heard["recording"] = time.monotonic()
        _watch()
    return session.id


def _running(recording: str) -> Recording:
    if _session is None or _session.id != recording:
        raise NotRunning(recording)
    return _session


def append(recording: str, chunk: Dict[str, Any], rotation: int) -> Dict[str, Any]:
    """The next piece of the video. The last one once more is no mistake: its answer was lost."""
    with _lock:
        session = _running(recording)
        _heard["recording"] = time.monotonic()
        if chunk["sequence"] != session.chunks - 1:
            try:
                session.append(chunk, rotation)
            except OSError:
                _end("storage_or_lease")
                raise
        return {"bytes": session.size, "attempts": session.attempts}


def end(recording: str, reason: str) -> Dict[str, Any]:
    with _lock:
        if recording not in _ended:
            _running(recording)
            _end(reason)
        return _ended[recording]


def _end(reason: str) -> None:
    global _session
    session, _session = _session, None
    assert session is not None
    try:
        complete = session.close(reason)
    except OSError:
        logger.warning("The recording could not be finished")
        complete = False
    _ended[session.id] = {"id": session.id, "complete": complete, "reason": session.error or reason, "bytes": session.size,
                          "attempts": session.attempts}
    while len(_ended) > REMEMBERED:
        _ended.popitem(last=False)


def begin_attempt(recording: str, content: bytes, rotation: int, browser_ms: Optional[float]) -> Dict[str, Any]:
    """Keeps a picture the scanner is asked about with the recording it was taken from. For :func:`finish_attempt`."""
    options: Dict[str, Any] = {"rotation": rotation}
    with _lock:
        session = _session
        if session is None or not session.owns_capture({"recording_session": recording, "browser_ms": browser_ms}):
            return options
        attempt = session.begin(options, "manual", {"browser_ms": browser_ms})
        options["field_request"] = uuid.uuid4().hex
        session.finish(attempt, content, None, None, options["field_request"], options)
    return options


def finish_attempt(options: Dict[str, Any], decision: Optional[Dict[str, Any]] = None, failure: Optional[str] = None) -> None:
    record_result(options, SimpleNamespace(**(decision or {})), failure)


# --------------------------------------------------------------------------- pictures of the scan page


def begin_capture(capture: str, content: bytes, rotation: int, *, recording: str, browser_ms: float, trigger: str, force: bool = False) -> Callable[[Optional[str]], None]:
    """A picture of the scan page while its camera is recorded. Call it before the scanner gets the picture, and what it
    returns with the reason if the picture was turned down at once. :func:`finish_capture` has the rest."""
    metrics = {"recording_session": recording, "browser_ms": browser_ms}
    with _lock:
        session = _session
        if capture in _asked or session is None or not session.owns_capture(metrics):
            return lambda _refused: None
        options: Dict[str, Any] = {"rotation": rotation}
        attempt = session.begin(options, trigger, {"browser_ms": browser_ms}, force)
        if attempt is None:
            return lambda _refused: None
        options["field_request"] = capture
        _asked[capture] = options
        while len(_asked) > MOST_ASKED:
            _asked.popitem(last=False)

    def answered(refused: Optional[str]) -> None:
        decision = None if refused is None else SimpleNamespace(accepted=False, reason=refused)
        session.finish(attempt, content, None, decision, capture, options)
        if refused is not None:  # it may be sent again
            with _lock:
                _asked.pop(capture, None)

    return answered


def finish_capture(capture: str, card: Any = None, failure: Optional[str] = None) -> None:
    """What the scanner made of it: a ``CardSeen``, or why it turned the picture down."""
    with _lock:
        options = _asked.get(capture)
        if options is None:
            return
        _asked[capture] = None
    found = {} if card is None else {
        "card_id": card.card_id, "name": card.name, "image_id": card.image_id, "variant_id": card.variant_id, "set_code": card.set_code.value,
        "rarity": card.rarity.value, "language": card.language.value, "first_edition": card.first_edition.value, "auto_accept": card.ready,
        "review_reason": card.reason}
    record_result(options, SimpleNamespace(**found), failure)


# --------------------------------------------------------------------------- the present picture


def share() -> Optional[str]:
    """``None`` if it is switched off or somebody shares already."""
    global _sharing
    with _lock:
        owner = object()
        if not preview.start(owner):
            return None
        _sharing = _Sharing(uuid.uuid4().hex, owner)
        _heard["picture"] = time.monotonic()
        _watch()
        return _sharing.id


def show(shared: str, url: Optional[str], rotation: int) -> bool:
    """``None``: there is no new picture, so the old one goes. False: it is over."""
    with _lock:
        if _sharing is None or _sharing.id != shared:
            return False
        _heard["picture"] = time.monotonic()
        if preview.pause(_sharing.owner) if url is None else preview.save(_sharing.owner, url, rotation):
            return True
        stop_sharing(shared)
        return False


def stop_sharing(shared: str) -> None:
    global _sharing
    with _lock:
        if _sharing is not None and _sharing.id == shared:
            owner, _sharing = _sharing.owner, None
            preview.stop(owner)


# --------------------------------------------------------------------------- nobody there any more


def _watch() -> None:
    global _watching
    if not _watching:
        _watching = True
        threading.Thread(target=_look, name="lab-camera", daemon=True).start()


def _look() -> None:
    while _watching:
        time.sleep(1)
        try:
            in_order(_check, time.monotonic())
        except OSError:
            logger.warning("The private folder of the scan lab could not be written")
        except RuntimeError:  # Python ends
            return


def _check(now: float) -> None:
    global _watching
    with _lock:
        if _session is not None:
            if now - _heard["recording"] > QUIET_SECONDS:
                _end("disconnected")
            elif now > _session.deadline + QUIET_SECONDS:  # the browser ends it in time; this is for one that does not
                _end("duration")
        if _sharing is not None and now - _heard["picture"] > PICTURE_QUIET_SECONDS:
            stop_sharing(_sharing.id)
        _watching = _session is not None or _sharing is not None


def stop() -> None:
    """The app stops. What has arrived of a recording stays, as an incomplete one."""
    def both() -> None:
        with _lock:
            if _session is not None:
                _end("server_stopped")
            if _sharing is not None:
                stop_sharing(_sharing.id)

    in_order(both)


background.register("camera of the scan lab", lambda: None, stop)
