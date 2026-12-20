"""Full-placement review evidence stays separate from catalog and warp images."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from src.services.review_queue import ReviewQueueService
from src.services.scanner.manager import ScannerManager
from src.services.scanner.models import OCRResult, ScanDebugReport
from src.services.scanner.previews import CapturePreviews

cv2 = pytest.importorskip("cv2")


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_review_gets_each_rotated_full_camera_frame(rotation, tmp_path, monkeypatch):
    from src.ui.scan import ScanPage

    monkeypatch.chdir(tmp_path)
    page = ScanPage.__new__(ScanPage)
    page.capture_previews = CapturePreviews()
    page.hands_free_enabled = True
    page.review_queue = ReviewQueueService(storage_path="data/review_queue.json")
    page.on_review_queue_changed = MagicMock()
    manager = ScannerManager()
    manager.debug_state = ScanDebugReport()
    manager.paused = False
    options = dict(rotation=rotation, preview_page=page.capture_previews.page_id, save_raw_scan=False)
    expected = []
    for value in (75, 170):
        image = np.full((300, 540, 3), value, np.uint8)
        image[:24, :24] = 15
        image[-24:, -24:] = 240
        expected.append(np.rot90(image, -rotation // 90))
        primary = cv2.imencode(".jpg", image)[1].tobytes()
        prior = cv2.imencode(".jpg", np.zeros_like(image))[1].tobytes()
        if value == 75:
            manager.submit_frame_bytes(primary, options)
        else:
            manager.submit_frame_burst([prior, primary], options)

    def process(frame, options, **kwargs):
        manager.running = len(manager.scan_queue) > 1
        return dict(best_ocr=OCRResult(engine="test", raw_text=""),
                    warped_image_data=np.zeros((800, 600, 3), np.uint8),
                    match_result={"auto_accept": False} if manager.running else None,
                    incomplete_index=True)

    manager._process_scan = process
    manager.running = True
    manager._worker()
    manager.find_best_match = AsyncMock(return_value={"auto_accept": True})
    asyncio.run(manager.process_pending_lookups())

    async def inline(fn):
        return fn()

    with patch("src.ui.scan.run.io_bound", inline), patch("src.ui.scan.ui.notify"):
        for i in range(2):
            result = manager.get_latest_result()
            if i:
                assert result["review_reason"] == "partial_index"
            result.update(image_path="catalog.jpg", scan_image_path="warp.jpg")
            assert asyncio.run(page.handle_scan_result(result)) == "queued_review"
    items = sorted(page.review_queue.list_items(), key=lambda item: item.created_at)
    assert len(items) == 2
    for item, original in zip(items, expected):
        assert item.thumbnail_path is None
        assert 0 < len(item.thumbnail_bytes) <= 256 * 1024
        decoded = cv2.imdecode(np.frombuffer(item.thumbnail_bytes, np.uint8), cv2.IMREAD_COLOR)
        assert decoded.shape == original.shape
        assert cv2.absdiff(decoded, original).mean() < 0.1  # allow JPEG ringing at marker edges
        np.testing.assert_allclose(decoded[10::24, 10::24], original[10::24, 10::24], atol=12)
    assert "thumbnail_bytes" not in (tmp_path / "data/review_queue.json").read_text()
    reloaded = ReviewQueueService(storage_path="data/review_queue.json")
    assert reloaded.pending_count() == 2
    assert reloaded.in_memory_thumbnail_count() == 0
    for item in items:
        assert reloaded.read_scan_frame(item.id) == item.thumbnail_bytes


def test_preview_handoff_is_bounded_and_page_private(monkeypatch):
    monkeypatch.setattr(CapturePreviews, "_max_entries", 16)
    owner, other = CapturePreviews(), CapturePreviews()
    large = np.zeros((1080, 1920, 3), np.uint8)
    keys = [CapturePreviews.deliver(owner.page_id, large[:120, :100]) for _ in range(16)]
    keys.append(CapturePreviews.deliver(owner.page_id, large))
    assert owner.take(keys[0]) is None
    assert other.take(keys[-1]) is None
    assert other.take(keys[-1], recovered=True) is None
    payload = owner.take(keys[-1])
    assert owner.take(keys[-1]) is None
    assert cv2.imdecode(np.frombuffer(payload, np.uint8), 1).shape[:2] == (1080, 1920)
    owner.close()
    assert other.take(keys[-2]) is None
    assert other.take(keys[-2], recovered=True)
    assert other.take(keys[-2], recovered=True) is None


def test_partial_index_requires_independent_confirmation():
    manager = ScannerManager.__new__(ScannerManager)
    manager._state.art_index = [1] * 387
    manager._state.art_file_count = 14485
    assert manager.art_index_status()["partial"]
    match = dict(auto_accept=True, identity_confident=True)
    manager._apply_capture_review(match, None, incomplete_index=True)
    assert match["auto_accept"]
    manager._apply_capture_review(match, "possible_copy", incomplete_index=True)
    assert not match["auto_accept"] and match["review_reason"] == "possible_copy"
