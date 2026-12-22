"""Private, item-bound review evidence without OpenCV or a live camera."""

import asyncio
import base64
from io import BytesIO
import os
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from src.services.backup_service import iter_data_files
from src.services.review_queue import ReviewItem, ReviewQueueService
from src.services.review_frames import MAX_FRAME_BYTES
from src.ui.components.uncertainty_review import UncertaintyReviewPanel, _thumbnail_data_uri


def jpeg(value=63):
    out = BytesIO()
    Image.new("RGB", (36, 64), (value, 128, 200)).save(out, "JPEG")
    return out.getvalue()


def test_review_survives_eviction_reload_and_latest_jump(tmp_path, monkeypatch, review_ui):
    file = tmp_path / "review_queue.json"
    queue = ReviewQueueService(file)
    items = [queue.enqueue_scan_result(dict(name=f"Card {i}"), source_detail="hands_free",
                                       thumbnail_bytes=jpeg(i * 3)) for i in range(66)]
    frame = tmp_path / "review_queue.json.frames" / f"{items[0].id}.jpg"
    assert queue.in_memory_thumbnail_count() == 64
    assert items[0].thumbnail_bytes is None
    assert queue.read_scan_frame(items[0].id) == jpeg(0)
    assert frame.read_bytes() == jpeg(0)
    if os.name == "posix":
        assert frame.stat().st_mode & 0o777 == 0o600
        assert frame.parent.stat().st_mode & 0o777 == 0o700
    queue.enqueue_scan_result(dict(name="No evidence"))
    queue.enqueue_scan_result(dict(name="Uploaded"), source_detail="upload", thumbnail_bytes=jpeg())
    queue.enqueue(source="import", thumbnail_bytes=jpeg())
    assert len(list(frame.parent.iterdir())) == 67
    def in_backup():
        return sorted(rel for rel, _ in iter_data_files(str(tmp_path), include_images=True))

    def photos(*cards):
        return sorted([file.name, *(f"{file.name}.frames/{card.id}.jpg" for card in cards)])

    uploaded = next(item for item in queue.list_items() if item.source_detail == "upload")
    assert in_backup() == photos(*items, uploaded)
    # A photo shows the surroundings too: once the card is decided, it stays on this computer.
    queue.discard_item(items[1].id)
    queue.skip_item(items[2].id)
    assert in_backup() == photos(items[0], *items[3:], uploaded)
    assert (frame.parent / f"{items[1].id}.jpg").exists()
    kept = file.read_bytes()
    file.write_text("damaged")
    assert in_backup() == [file.name]
    file.write_bytes(kept)
    queue.undo_last()
    queue.undo_last()
    assert in_backup() == photos(*items, uploaded)
    queue = ReviewQueueService(file)
    assert queue.in_memory_thumbnail_count() == 0
    assert queue.read_scan_frame(items[0].id) == jpeg(0)
    assert queue.read_scan_frame(items[-1].id) == jpeg(195)
    panel = UncertaintyReviewPanel(queue)
    panel.search_text = "No matching results"
    panel.group_mode = True

    async def inline(fn, *args):
        return fn(*args)

    monkeypatch.setattr("src.ui.components.uncertainty_review.run.io_bound", inline)
    with patch.object(queue._frames, "read", wraps=queue._frames.read) as disk:
        asyncio.run(panel._jump_to_latest_frame())
        assert disk.call_count == 2  # Skip upload/import, try missing then first available.
    assert panel.get_focused_item().id == items[-1].id
    assert panel.current_page == 2 and not panel.search_text and not panel.group_mode
    assert panel.get_visible_items()[0].id == items[0].id
    asyncio.run(panel._load_thumbnail_async(items[0].id))
    assert _thumbnail_data_uri(items[0], panel._thumb_uri_cache) == (
        "data:image/jpeg;base64," + base64.b64encode(jpeg(0)).decode("ascii"))


def test_private_recovery_only_from_owned_regular_frame(tmp_path):
    file = tmp_path / "review_queue.json"
    queue = ReviewQueueService(file)
    external = tmp_path / "unrelated.jpg"
    external.write_bytes(jpeg())
    external.chmod(0o600)
    item = queue.enqueue(thumbnail_path=str(external), raw_metadata={"scan_image_path": str(external)})
    for path in (str(external), "https://invalid.example/photo", "data:image/png;base64,abc"):
        item.thumbnail_path = path
        assert _thumbnail_data_uri(item) is None
        assert queue.read_scan_frame(item.id) is None
    queue.enqueue(ReviewItem(id="../unrelated"))
    assert not queue.read_scan_frame("../unrelated")
    assert not queue.read_scan_frame("cafebabefeed")
    directory = Path(str(file) + ".frames")
    directory.mkdir(mode=0o700)
    target = directory / (item.id + ".jpg")
    target.symlink_to(external)
    assert not queue.read_scan_frame(item.id)
    with pytest.raises(PermissionError):
        queue.delete_scan_frame(item.id)
    target.unlink()
    os.link(external, target)
    assert not queue.read_scan_frame(item.id)
    target.unlink()
    target.write_bytes(b"\xff\xd8invalid\xff\xd9")
    target.chmod(0o600)
    assert not queue.read_scan_frame(item.id)
    target.write_bytes(jpeg() + b"x" * MAX_FRAME_BYTES)
    assert not queue.read_scan_frame(item.id)
    target.write_bytes(jpeg())
    assert ReviewQueueService(file).read_scan_frame(item.id) == jpeg()
    assert queue.delete_scan_frame(item.id)
    assert not target.exists() and external.read_bytes() == jpeg()
    assert queue.get_item(item.id).status == "pending"


def test_reject_directory_redirect_and_keep_review_after_storage_failure(tmp_path):
    path = tmp_path / "review_queue.json"
    outside = tmp_path / "elsewhere"
    outside.mkdir(mode=0o700)
    Path(str(path) + ".frames").symlink_to(outside, target_is_directory=True)
    queue = ReviewQueueService(path)
    item = queue.enqueue_scan_result({"name": "Still queued"}, thumbnail_bytes=jpeg())
    assert item.frame_save_failed and not list(outside.iterdir())
    assert queue.read_scan_frame(item.id) == jpeg()
    restored = ReviewQueueService(path)
    assert restored.pending_count() == 1
    assert not restored.read_scan_frame(item.id)


def test_purge_and_manual_deletion_keep_pending_frames_and_undo(tmp_path):
    queue = ReviewQueueService(tmp_path / "review_queue.json", max_thumbnail_bytes=1024)
    one, two, three = [queue.enqueue_scan_result({"name": "Duplicate"}, thumbnail_bytes=jpeg(i))
                       for i in (0, 100, 200)]
    queue.discard_item(one.id)
    queue.undo_last()
    assert queue.read_scan_frame(one.id) == jpeg(0)
    queue.skip_item(two.id)
    assert queue.delete_completed_frames() == 1
    assert queue.read_scan_frame(two.id) is None
    assert queue.read_scan_frame(one.id) == jpeg(0)
    queue.discard_item(three.id)
    assert queue.purge_completed() == 2
    assert not (queue._frames.directory / (three.id + ".jpg")).exists()
    assert queue.read_scan_frame(one.id) == jpeg(0)
    assert queue.delete_scan_frame(one.id)
    assert queue.pending_count() == 1 and not queue.read_scan_frame(one.id)


def test_large_jpeg_and_mismatched_sidecar(tmp_path):
    out = BytesIO()
    Image.effect_noise((720, 1280), 75).save(out, "JPEG", quality=88)
    data = out.getvalue()
    assert 256 * 1024 < len(data) <= MAX_FRAME_BYTES
    path = tmp_path / "review_queue.json"
    queue = ReviewQueueService(path)
    item = queue.enqueue_scan_result({"name": "Large"}, thumbnail_bytes=data)
    assert item.thumbnail_bytes is None
    assert queue.read_scan_frame(item.id) == data
    assert ReviewQueueService(path).read_scan_frame(item.id) == data
    (queue._frames.directory / (item.id + ".jpg")).write_bytes(jpeg())
    assert not ReviewQueueService(path).read_scan_frame(item.id)


def test_frame_is_single_keyboard_accessible_inspection_control(tmp_path, review_ui):

    queue = ReviewQueueService(tmp_path / "review_queue.json")
    item = queue.enqueue_scan_result({"name": "Original"}, thumbnail_bytes=jpeg())
    source = "data:image/jpeg;base64," + base64.b64encode(jpeg()).decode("ascii")
    panel = UncertaintyReviewPanel(queue)
    panel._thumb_uri_cache[item.id] = source
    with review_ui.column() as root:
        panel._render_focused_inspector(item)
    try:
        children = list(root.descendants())
        button, = [e for e in children if "oy-review-frame" in e.classes]
        assert button.tag == button.props["type"] == "button"
        assert button.props["aria-haspopup"] == "dialog"
        assert button.props["aria-label"] == "View full camera frame"
        image, = list(button)
        assert image.tag == "img" and image.props["src"] == source
        with patch.object(panel, "_inspect_frame") as inspect:
            click, = [event for event in button._event_listeners.values() if event.type == "click"]
            asyncio.run(click.handler())
            inspect.assert_awaited_once_with(source, "Camera frame")
        labels = [element.props.get("label") for element in children]
        assert "Inspect frame" not in labels
        assert "Discard [Del]" in labels
        assert sum(e.props.get("icon") == "delete" for e in children) == 1
        assert all(e.props.get("icon") != "delete_outline" for e in children)
    finally:
        root.delete()
