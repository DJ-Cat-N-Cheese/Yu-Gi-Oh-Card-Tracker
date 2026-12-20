"""Private camera recording, lifecycle and capture-to-result provenance."""
import asyncio
import base64
import io
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from src.services.scanner import field_recording as rec

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Local POSIX field lab")


def packet(sequence=0):
    return dict(sequence=sequence, data=base64.b64encode(b"\x1aE\xdf\xa3" + bytes(1024)).decode(),
                measured_fps=20.1, browser_ms=2345, hidden=True)


def events(session):
    rec._writer.submit(lambda: None).result(timeout=3)
    return list(map(json.loads, (session.directory / "events.jsonl").read_text().splitlines()))


@pytest.fixture
def lab(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setattr(rec.preview, "directory", tmp_path)
    monkeypatch.setattr(rec, "MIN_FREE", 0)
    monkeypatch.setattr(rec, "_pending", {})
    return tmp_path


INFO = dict(container="webm", width=1920, height=1080, source_fps=25, browser_ms=1000, epoch_ms=1700000000000)


@pytest.fixture
def session(lab):
    run = rec.Recording()
    run.open()
    run.start(INFO, 90)
    yield run
    if not run.closed:
        run.close("test")


def jpeg():
    buffer = io.BytesIO()
    Image.new("RGB", (1920, 1080), "blue").save(buffer, "JPEG")
    return buffer.getvalue()


def test_dev_opt_in_and_exclusive_writer(lab):
    lab.chmod(0o755)
    with pytest.raises(OSError):
        rec.Recording().open()
    lab.chmod(0o700)
    first = rec.Recording()
    first.open()
    try:
        with pytest.raises(BlockingIOError):
            rec.Recording().open()
    finally:
        assert not first.close("stop")


def test_ordered_video_rotation_private_permissions_and_seal(session):
    with pytest.raises(ValueError):
        session.append(packet(1), 0)
    with pytest.raises(ValueError):
        session.append(dict(packet(), data="AAAA"), 0)
    session.append(packet(), 90)
    session.append(packet(1), 180)
    assert session.close("stop")
    assert not session.close("stop")
    with pytest.raises(ValueError):
        session.append(packet(2), 90)
    _, start, chunk, second, end = events(session)
    assert start["source_fps"] == 25 and start["width"] == 1920
    assert chunk["measured_fps"] == 20.1 and chunk["hidden"]
    assert second["rotation"] == 180 and end["complete"]
    assert (session.directory / "camera.webm").stat().st_size == 2056
    assert all(f.stat().st_mode & 0o777 == 0o600 for f in session.directory.iterdir())


def test_failed_rename_never_announces_success(session, monkeypatch):
    session.append(packet(), 90)
    monkeypatch.setattr(os, "replace", Mock(side_effect=OSError()))
    with pytest.raises(OSError):
        session.close("stop")
    assert not events(session)[-1]["complete"]
    assert (session.directory / "camera.partial").exists()


def test_storage_and_pending_bounds(session, monkeypatch):
    session.limit = session.size
    with pytest.raises(OSError):
        session.append(packet(), 90)
    session.limit = rec.MAX_SESSION
    expired = SimpleNamespace(deadline=-1000)
    rec._pending.update({i: expired for i in range(512)})
    attempt = session.begin({}, "manual")
    assert attempt and len(rec._pending) == 1
    session.finish(attempt, jpeg(), None, None, None, {})
    assert events(session)[-1]["reason"] == "capture_unavailable"
    monkeypatch.setattr(rec, "_slots", threading.BoundedSemaphore(0))
    session._schedule(lambda: None)
    assert session.error == "writer_backpressure"
    assert not session.close("stop")


def test_attempt_binding_stale_prior_and_late_result(session):
    from src.ui.scan import ScanPage
    page = ScanPage.__new__(ScanPage)
    page.field_recorder = SimpleNamespace(session=session)
    session.append(packet(), 90)
    image = jpeg()
    metrics = dict(recording_session=session.id, browser_ms=1500, previous_session=session.id, previous_ms=999)

    def send(data):
        options = dict(rotation=90)
        asyncio.run(page._submit_camera(image, "manual", options, lambda _: "req", metrics=data,
                                        gated=False, prior=image))
        return options

    for stale in (dict(metrics, recording_session="old"), dict(metrics, browser_ms=900), {}):
        assert "field_attempt" not in send(stale)
    options = send(metrics)
    first = events(session)[-1]
    assert first["accepted"] and first["request_id"] == "req"
    assert not first["previous"] and "previous_ms" not in first
    assert (session.directory / first["primary"]).read_bytes() == image
    page._gate_frame = lambda *a, **k: SimpleNamespace(accepted=False, reason="queue_full", sharpness=42)
    asyncio.run(page._submit_camera(image, "initial_present", {}, lambda _: None, prior=image,
                                    metrics=dict(metrics, previous_ms=1380)))
    second = events(session)[-1]
    assert not second["accepted"] and second["queue_full"] and second["sharpness"] == 42
    assert (session.directory / second["previous"]).read_bytes() == image
    assert session.close("stop")
    assert "field_attempt" not in send(metrics)
    finish = dict(card_id=42, set_code="TEST-EN001", suggested=["Ultra Rare"],
                  signals=["gold lettering"], reason="Compare the title.")
    scan = SimpleNamespace(card_id=42, rarity="Unknown", edition="Unknown", first_edition=False,
                           hybrid=dict(finish=dict(finish, printings=["irrelevant"]), raw="private"))
    rec.record_result(dict(options, field_request="req"), scan)
    rec.record_result(options, failure="duplicate")
    result = events(session)[-1]
    assert result["attempt_id"] == first["attempt_id"] and result["card_id"] == 42
    assert result["edition"] == "Unknown" and not result["first_edition"]
    assert result["finish"] == finish and result["rarity"] == "Unknown"
    assert "private" not in str(result) and not rec._pending


@pytest.mark.parametrize("reason", ["disconnect", "connection_error", "encoder_error", "backpressure"])
def test_failed_or_interrupted_stream_left_partial(session, reason):
    session.append(packet(), 90)
    assert not session.close(reason)
    assert (session.directory / "camera.partial").exists()
    assert not events(session)[-1]["complete"]


def test_pending_on_stop_cannot_be_written_to_next_run(session):
    session.append(packet(), 90)
    options = {}
    attempt = session.begin(options, "initial_present")
    assert not session.close("stop")
    assert events(session)[-1]["reason"] == "pending_attempt"
    next_run = rec.Recording()
    next_run.open()
    try:
        session.finish(attempt, jpeg(), None, None, "req", options)
        rec.record_result(options, failure="removed")
        assert events(session)[-1]["failure"] == "removed"
        assert not list(session.directory.glob("*.jpg"))
        assert [e["event"] for e in events(next_run)] == ["opened"]
    finally:
        next_run.close("stop")


def test_no_speculative_surface_shortlist(session):
    options = {}
    attempt = session.begin(options, "manual")
    session.finish(attempt, jpeg(), None, None, "req", options)
    surface = dict(reason="Check printing.", signals=["diagonal"], suggested=["Secret Rare"])
    rec.record_result(options, SimpleNamespace(hybrid={"finish": {"card_id": 42, "surface": surface}}))
    hint = events(session)[-1]["finish"]
    assert hint["signals"] == ["diagonal"] and hint["reason"] == "Check printing."
    assert not hint["set_code"] and not hint["suggested"]
