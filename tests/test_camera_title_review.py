"""Camera titles identify cards for review and never grant printing evidence."""
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import numpy as np
import pytest

from src.services.review_queue import ReviewQueueService, should_route_to_review
from src.services.scanner import manager as module
from src.services.scanner.models import OCRResult, ScanDebugReport
from src.services.scanner.title_review import read_title


MASTER = NS(name="Master of Chaos", id=85059922)
WOLVES = NS(name="Mischief of the Wolves", id=95589901)
SEPHYLON = NS(name="Sephylon, the Ultimate Timelord", id=1)
CATALOG = {"en": [MASTER, WOLVES, SEPHYLON]}


def easy(*lines):
    return [], [], [([(50, y), (450, y), (450, y + 32), (50, y + 32)], text, .91)
                    for text, y in lines]


def doctr(*tokens):
    words = [NS(value=text, confidence=.99, geometry=((.05 + i * .16, .15), (.19 + i * .16, .25)))
             for i, text in enumerate(tokens)]
    words[-2].geometry = ((.598, .15), (.759, .25))
    words[-1].geometry = ((.769, .15), (.815, .25))
    words[-1].confidence = .2
    return [], [], NS(pages=[NS(blocks=[NS(lines=[NS(words=words)])])])


@pytest.mark.parametrize("names", [
    [("Add Master of Chaos to your hand", 80)],
    [("Master of Chaos", 420)],
    [("Master of Chaos", 50), ("Mischief of the Wolves", 130)],
    [("Special Summon", 50), ("Master of Chaos", 130)],
    [("MISCHEF OF THE WoLVES", 50)],
])
def test_reject_effect_text_ambiguous_and_inexact_titles(names):
    scanner = MagicMock()
    scanner._run_ocr_on_crop.return_value = easy(*names)
    assert read_title(scanner, np.zeros((1000, 600, 3)), "easyocr", CATALOG) is None


def test_catalog_normalization_collision():
    scanner = MagicMock()
    scanner._run_ocr_on_crop.return_value = easy(("Master of Chaos", 50))
    catalog = {"en": [MASTER, NS(name="Master-of-Chaos", id=22)]}
    assert read_title(scanner, np.zeros((1000, 600, 3)), "easyocr", catalog) is None


@pytest.mark.parametrize("card,token", [(WOLVES, "(9"), (SEPHYLON, "GE")])
def test_doctr_title_with_attribute_symbol(card, token):
    scanner = MagicMock()
    scanner._run_ocr_on_crop.return_value = doctr(*card.name.upper().split(), token)
    result = read_title(scanner, np.zeros((1000, 600, 3)), "doctr", CATALOG)
    assert result == {"card_id": card.id, "name": card.name}


@pytest.mark.parametrize("contour", [False, True])
def test_worker_title_only_review_for_missing_outline_or_wrong_winner(contour, monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(module.ygo_service, "_cards_cache", CATALOG)
    m = module.ScannerManager()
    m.debug_state = ScanDebugReport()
    m.paused = False
    m.running = True
    camera = np.full((1000, 600, 3), 170, np.uint8)
    warp = np.zeros((875, 600, 3), np.uint8)
    scanner = m.scanner = MagicMock()
    scanner.detect_and_orient_card.return_value = (warp if contour else None, {"no_card_detected": not contour})
    scanner.ocr_scan_rois.return_value = OCRResult(engine="easyocr", raw_text="wrong", set_id="DABL-EN046")
    scanner.detect_rarity_visual.return_value = "Rare"
    scanner.detect_first_edition.return_value = True
    m.find_best_match_sync = MagicMock(return_value={
        "auto_accept": True, "candidates": [{"card_id": 45, "name": "XYZ", "set_code": "DABL-EN046"}],
    })
    m.art_verifier = lambda: None
    m._identity_candidates = lambda *_: []
    card = WOLVES if contour else MASTER

    def read(crop, engine):
        assert engine == "easyocr" and crop.mean() == 170
        if contour and len(crop) == 370:
            return easy(("MISCHEF OF THE WoLVES", 80))
        assert len(crop) == (1000 if contour else 370)
        return easy((card.name, 80))

    scanner._run_ocr_on_crop.side_effect = read
    m.submit_frame_bytes(cv2.imencode(".jpg", camera)[1].tobytes(),
                         {"camera_title_review": True, "tracks": ["easyocr"],
                          "enable_tier2": False, "save_raw_scan": False})

    def emit(event, *args):
        if event == "scan_finished":
            m.running = False

    m._emit = emit
    m._worker()
    result = m.get_latest_result()
    assert result and should_route_to_review(result)[0] and not result["auto_accept"]
    assert result["set_code"] is None and result["rarity"] == result["language"] == "Unknown"
    queue = ReviewQueueService(storage_path=None)
    item = queue.enqueue_scan_result(result, default_first_ed=True)
    assert item.card_id == card.id and item.name == card.name
    assert not item.candidates and not item.set_code and item.edition == item.language == "Unknown"
    with pytest.raises(ValueError):
        queue.resolve_item(item.id, manual_override={"card_id": card.id})


def test_attribute_cannot_hide_a_second_catalog_identity_or_a_confident_word():
    scanner = MagicMock()
    result = doctr("Mischief", "of", "the", "Wolves", "DE")
    scanner._run_ocr_on_crop.return_value = result
    frame = np.zeros((1000, 600, 3))
    catalog = {"en": [WOLVES, NS(name="Mischief of the Wolves DE", id=2)]}
    assert read_title(scanner, frame, "doctr", catalog) is None
    result[-1].pages[0].blocks[0].lines[0].words[-1].confidence = .99
    assert read_title(scanner, frame, "doctr", CATALOG) is None


def test_short_title_under_glare_requires_complete_prominent_words():
    scanner = MagicMock()
    result = doctr("FISH", "SONAR")
    fish, sonar = result[-1].pages[0].blocks[0].lines[0].words
    fish.geometry, fish.confidence = ((.1699, .33946), (.30859, .45986)), .65
    sonar.geometry, sonar.confidence = ((.30664, .37067), (.49707, .51189)), .81
    scanner._run_ocr_on_crop.return_value = result
    frame = np.zeros((1280, 720, 3), dtype=np.uint8)
    catalog = {"en": [NS(id=3, name="Fish Sonar")]}
    assert read_title(scanner, frame, "doctr", catalog) == {"card_id": 3, "name": "Fish Sonar"}
    fish.confidence = .42
    assert read_title(scanner, frame, "doctr", catalog) is None
    fish.confidence = .65
    fish.geometry = ((.1699, .37), (.30859, .42))
    assert read_title(scanner, frame, "doctr", catalog) is None


@pytest.mark.parametrize("line", ["Fishsonar", "Fi Shsonar", '"Fish Sonar"', "Add Fish Sonar"])
def test_short_title_rejects_resegmentation_and_mentions(line):
    scanner = MagicMock()
    scanner._run_ocr_on_crop.return_value = easy((line, 80))
    catalog = {"en": [NS(id=3, name="Fish Sonar")]}
    assert read_title(scanner, np.zeros((1000, 600, 3)), "easyocr", catalog) is None


def test_short_multiword_title_is_not_unique_if_second_line_matches():
    scanner = MagicMock()
    catalog = {"en": [NS(id=4, name="Dark Hole"), MASTER]}
    frame = np.zeros((1000, 600, 3))
    scanner._run_ocr_on_crop.return_value = easy(("DARK HOLE", 80))
    assert read_title(scanner, frame, "easyocr", catalog)["card_id"] == 4
    scanner._run_ocr_on_crop.return_value = easy(("Master of Chaos", 40), ("Dark Hole", 100))
    assert read_title(scanner, frame, "easyocr", catalog) is None
