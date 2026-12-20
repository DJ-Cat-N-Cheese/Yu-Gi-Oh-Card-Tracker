import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from src.services.review_queue import ReviewQueueService
from src.services.scanner.capture_gate import CaptureGate


def test_same_exposure_credit():
    gate = CaptureGate()
    assert gate.decide_signature(100, 0, now=0).accepted
    assert gate.arm_unknown(1, "row")
    send = Mock(return_value=False)
    assert gate.decide_signature(100, 0, now=5, enqueue=send).reason == "queue_full"
    send.return_value = True
    assert gate.decide_signature(100, 0, now=6, enqueue=send).reason == "unknown_retry"
    send.assert_called_with("unknown_retry")
    assert gate.accepted == 1
    assert not gate.arm_unknown(1, "row")
    assert gate.decide_signature(100, 0, now=7, enqueue=send).reason == "duplicate"
    assert gate.decide_signature(100, 0, now=8, absent_ms=10000, enqueue=send).reason == "same_card_again"
    assert not gate.arm_unknown(1, "row")
    assert gate.arm_unknown(2, "other")
    gate.reset()
    assert gate.retry_target is None


def test_retry_routes_only_to_original_review(tmp_path):
    pytest.importorskip("nicegui")
    from src.ui.scan import ScanPage

    async def direct(fn):
        return fn()

    page = ScanPage.__new__(ScanPage)
    path = str(tmp_path / "reviews.json")
    page.review_queue = rq = ReviewQueueService(storage_path=path)
    page.capture_gate = CaptureGate()
    page.capture_gate.decide_signature(100, 1, now=1)
    page._hf_last_attempt = 7
    page.on_card_confirmed = AsyncMock()
    page.on_review_queue_changed = Mock()
    first = dict(from_placement=True, placement_index=1, name="Unknown Card")
    with patch("src.ui.scan.run.io_bound", direct), patch("src.ui.scan.ui.notify"), \
            patch("src.ui.scan.ui.run_javascript") as send:
        assert asyncio.run(page.handle_scan_result(first)) == "queued_review"
        item_id = page.capture_gate.retry_target
        assert item_id
        send.assert_called_with("retryHandsFreeCapture(7, 'Reading again')")
        item = rq.get_item(item_id)
        item.quantity = 3
        item.field_confidences["edition"] = .9
        better = dict(first, name="Example", card_id=12, auto_accept=True,
                      retry_review_id=item_id, set_code="EX-EN001", edition="1st Edition", first_edition=True)
        page.review_panel = Mock(focused_item_id=item_id, manual_expanded=True)
        assert asyncio.run(page.handle_scan_result(better)) == "ignored_retry"
        page.review_panel = None
        for stale in (dict(placement_index=2), dict(from_placement=False), dict(card_id=None)):
            assert asyncio.run(page.handle_scan_result({**better, **stale})) == "ignored_retry"
        assert asyncio.run(page.handle_scan_result(better)) == "updated_review"
        assert asyncio.run(page.handle_scan_result(better)) == "ignored_retry"
        page.on_card_confirmed.assert_not_called()
        assert rq.pending_count() == 1
        restored = ReviewQueueService(storage_path=path)
        restored.load()
        saved = restored.get_item(item_id)
        assert saved.name == "Example" and saved.quantity == 3 and saved.created_at == item.created_at
        assert saved.edition == "Unlimited" and saved.field_confidences["edition"] == .9
        assert saved.raw_metadata["hybrid"] and not saved.candidates


def test_discarded_miss_never_reopened():
    rq = ReviewQueueService(storage_path=None)
    item = rq.enqueue_scan_result({}, source_detail="hands_free")
    rq.discard_item(item.id)
    assert not rq.improve_unknown(item.id, dict(name="Better", card_id=42))
    assert rq.pending_count() == 0


def test_browser_proposal_reuses_placement():
    pytest.importorskip("nicegui")
    from src.ui.scan import ScanPage
    page = ScanPage.__new__(ScanPage)
    page.capture_gate = CaptureGate()
    page.capture_gate.decide_signature(100, 1, now=1)
    assert page.capture_gate.arm_unknown(1, "review")
    page.hands_free_paused = False
    page._build_scan_options = Mock(return_value={"hands_free": True})
    page._gate_frame = lambda *a, **kwargs: page.capture_gate.decide_signature(100, 1, now=5, **kwargs)
    with patch("src.ui.scan.scanner_service.scanner_manager") as manager, \
            patch("src.ui.scan.ui.run_javascript"), patch("src.ui.scan.ui.notify") as notify:
        asyncio.run(page.handle_hands_free_frame(dict(attempt=2, image_b64="YWJj", metrics={"boosted": True})))
        notify.assert_not_called()
        options = manager.submit_frame_bytes.call_args.args[1]
        assert options["retry_review_id"] == "review"
        assert options["placement_index"] == page.capture_gate.accepted == 1
        assert options["hybrid_thorough"]
