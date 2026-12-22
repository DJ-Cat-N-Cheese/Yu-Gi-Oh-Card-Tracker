"""The scanner lab on the new recognition. Drawn pictures and invented answers only."""
import json

import numpy as np
import pytest
from types import SimpleNamespace

cv2 = pytest.importorskip("cv2")

from src.services import scan_api
from src.services.scan_core import PictureFailed
from src.services.scanner import lab


READ = {"reader": "fast", "ms": 20.0, "lines": [{"text": "Lantern Keeper Ondra", "confidence": 0.5}], "error": None}


def answer(card_id=1, certain=False, confidence=1.0):
    best = {"card_id": card_id, "name": "Lantern Keeper Ondra", "set_code": "TSTA-EN001", "confidence": confidence, "why": ["name"]}
    return {"best": best if card_id else None, "candidates": [best, {**best, "set_code": "TSTB-EN002"}] if card_id else [],
            "card_detected": card_id is not None, "auto_accept": certain, "review_reason": None if certain else "set_code",
            "open_questions": [] if certain else ["set_code"], "read_code": None}


def picture():
    rng = np.random.default_rng(7)
    art = cv2.resize(rng.integers(0, 255, (49, 34, 3), np.uint8), (268 * 3, 391 * 3), interpolation=cv2.INTER_CUBIC)
    for _ in range(150):
        x, y = rng.integers(0, 780), rng.integers(0, 1150)
        cv2.rectangle(art, (int(x), int(y)), (int(x) + 24, int(y) + 16), rng.integers(0, 255, 3).tolist(), 2)
    return art


@pytest.fixture
def photo(tmp_path, monkeypatch):
    """A photo of the card with id 1, whose catalogue picture is there."""
    cv2.imwrite(str(tmp_path / "1.jpg"), picture())
    monkeypatch.setattr(lab, "IMAGES_DIR", str(tmp_path))
    monkeypatch.setattr(scan_api, "_core", lambda: SimpleNamespace(read_with_each=lambda pixels: [READ]))
    monkeypatch.setattr(lab, "_card", lambda card_id: card_id and SimpleNamespace(id=1, card_images=[SimpleNamespace(id=1)]))
    canvas = np.full((1500, 1100, 3), 90, np.uint8)
    canvas[150:150 + 1173, 140:140 + 804] = picture()
    return cv2.imencode(".jpg", canvas)[1].tobytes()


def test_the_steps_show_where_the_card_lies_and_what_was_read(photo, monkeypatch):
    monkeypatch.setattr(scan_api, "identify", lambda data, rotation=0: answer())
    result = lab.analyze(photo)
    json.dumps(result)
    assert result["steps"]["quad_found"] and all(
        result["steps"][name].startswith("data:image/jpeg;base64,") for name in ("quad", "warped", "art", "set_roi", "edition_roi"))
    assert [row["card_id"] for row in result["methods"][0]["top"]] == [1], "one card, however many printings"
    assert (result["decision"]["set_code"], result["decision"]["auto_accept"], result["decision"]["review_reason"]) == (
        "TSTA-EN001", False, "set_code")


def test_the_lab_shows_what_each_text_reader_saw_and_does_without_it(photo, monkeypatch):
    monkeypatch.setattr(scan_api, "identify", lambda data, rotation=0: answer())
    assert lab.analyze(photo)["steps"]["readers"] == [READ]

    def busy(pixels):
        raise PictureFailed("engine_timeout", "Recognition took too long and was restarted.", again=True)
    monkeypatch.setattr(scan_api, "_core", lambda: SimpleNamespace(read_with_each=busy))
    result = lab.analyze(photo)
    assert result["steps"]["readers"] == [] and result["decision"]["card_id"] == 1


def test_a_photo_without_a_card_still_shows_the_photo(photo, monkeypatch):
    monkeypatch.setattr(scan_api, "identify", lambda data, rotation=0: answer(None))
    result = lab.analyze(photo)
    assert (result["card_detected"], result["steps"]["quad_found"], result["methods"][0]["top"]) == (False, False, [])
    assert result["steps"]["quad"] and result["decision"]["card_id"] is None


def test_labels_get_numbered_names(tmp_path):
    first, second = (lab.save_label(data, 32353566, raw_dir=str(tmp_path)) for data in (b"one", b"two"))
    assert (first.endswith("32353566.jpg"), second.endswith("32353566(1).jpg")) == (True, True)
    assert [card for _, card in lab.labelled_frames(str(tmp_path))] == [32353566, 32353566]


def test_the_benchmark_counts_and_can_be_stopped(photo, tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    for card in (1, 1, 2, 3):
        lab.save_label(photo, card, raw_dir=str(raw))
    monkeypatch.setattr(lab, "EXPORT_DIR", str(tmp_path / "out"))
    answers = iter([answer(certain=True), answer(confidence=0.5), answer(), None])

    def identify(data, rotation=0):
        found = next(answers)
        if found is None:
            raise scan_api.ScannerBusy("the reader did not answer")
        return found
    monkeypatch.setattr(scan_api, "identify", identify)
    seen = []
    result = lab.run_benchmark(0, lambda done, all_: seen.append((done, all_)), raw_dir=str(raw))
    assert seen == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert (result["frames"], result["top1"], result["confident"], result["confident_precision"]) == (4, 0.5, 2, 0.5)
    assert len(result["failures"]) == 3 and "did not answer" in result["failures"][-1]["error"]

    class Stopped(Exception):
        pass

    def stop(done, all_):
        raise Stopped
    monkeypatch.setattr(scan_api, "identify", lambda data, rotation=0: answer())
    with pytest.raises(Stopped):
        lab.run_benchmark(0, stop, raw_dir=str(raw))
