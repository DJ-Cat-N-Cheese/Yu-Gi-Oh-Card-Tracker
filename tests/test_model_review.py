"""Camera fallback is local, last, and never an automatic inventory decision."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.services.scanner import camera_read, hybrid


def sample(monkeypatch, response):
    row = SimpleNamespace(set_code="SET-EN011", set_rarity="Rare", image_id=1, variant_id="test")
    card = SimpleNamespace(name="Example Hunter", id=1, desc="", card_sets=[row])
    second = SimpleNamespace(name="Example Dragon", id=2, desc="", card_sets=[])
    evidence = hybrid.Evidence(hybrid.Catalog({"en": [card, second]}), [[], []])
    reader = MagicMock(return_value=response)
    monkeypatch.setattr(hybrid, "_model_view", lambda frame: frame)
    monkeypatch.setattr(hybrid, "qwen_read", reader)
    monkeypatch.setattr(camera_read, "aligned_headings", lambda *_: {1})
    return evidence, reader


def test_unknown_without_contour_uses_primary_model_title_and_art_once(monkeypatch):
    evidence, reader = sample(monkeypatch, ("Example Hunter", "SET-EN011", None))
    report = {"no_card_detected": True, "capture_review": "possible_copy"}
    hybrid.model_review(report, evidence, "primary", "previous", None, "")
    hybrid.model_review(report, evidence, "primary", "previous", None, "")
    evidence.ask_model("primary")
    reader.assert_called_once_with("primary", [])
    match = report["match_result"]
    assert match["suggestion"]["card_id"] == 1
    assert match["suggestion"]["set_code"] is None
    assert match["review_reason"] == "possible_copy"
    assert not match["auto_accept"] and not match["candidates"] and match["hybrid"]["model"]


@pytest.mark.parametrize("reason", ["wrong", "no_reader", "no_art", "ambiguous", "title", "prior",
                                     "different_region", "healthy", "code", "auto", "finish"])
def test_failed_or_unnecessary_model_never_disturbs_evidence(monkeypatch, reason):
    reply = ("Example Hunter", "?", None)
    if reason == "wrong":
        reply = ("Example Dragon", "?", None)
    if reason == "no_reader":
        reply = None
    evidence, reader = sample(monkeypatch, reply)
    report = {"match_result": {"hybrid": {"signals": ["title"]}, "suggestion": {}, "auto_accept": False}}
    match = report["match_result"]
    if reason == "no_art":
        monkeypatch.setattr(camera_read, "aligned_headings", lambda *_: set())
    if reason == "ambiguous":
        monkeypatch.setattr(camera_read, "aligned_headings", lambda *_: {1, 2})
    if reason in ("title", "prior", "healthy", "different_region"):
        match["suggestion"]["card_id"] = 2
        if reason in ("title", "prior"):
            match["hybrid"]["conflict"] = True
            monkeypatch.setattr(camera_read, "aligned_headings", lambda frame, *_: {1} if frame == 1 else {2})
        if reason == "different_region":
            evidence.codes.add("SET-DE011")
    if reason == "code":
        match["suggestion"]["set_code"] = "SET-EN011"
    if reason == "auto":
        match["auto_accept"] = True
    if reason == "finish":
        match["hybrid"]["finish"] = {"catalog_prefill": True}
    original = deepcopy(report)
    for _ in range(2):
        hybrid.model_review(report, evidence, 1, None if reason == "title" else 2, None, "")
    assert report == original and evidence.model is None
    assert reader.call_count == int(reason in ("wrong", "no_reader", "no_art", "ambiguous", "title", "prior"))


def test_conflicting_title_requires_art_in_both_frames(monkeypatch):
    evidence, _ = sample(monkeypatch, ("Example Hunter", "?", None))
    report = {"match_result": {"hybrid": {"conflict": True}, "suggestion": {"card_id": 2}}}
    hybrid.model_review(report, evidence, 1, 2, None, "")
    match = report["match_result"]
    assert match["hybrid"]["conflict"] and match["suggestion"]["card_id"] == 1
    assert not match["auto_accept"]


@pytest.mark.parametrize("case", ["match", "weak", "prior", "unresolved", "de", "different", "unknown", "incomplete"])
def test_model_can_only_confirm_a_primary_print_for_manual_review(monkeypatch, case):
    reply = ("Example Hunter", "SET-EN011" if case != "different" else "SET-EN012", None)
    evidence, reader = sample(monkeypatch, reply)
    code = "SET-EN011"
    evidence.add_camera_pair(([[""], [code]], {code: .01 if case == "weak" else .85}), None)
    report = {}
    evidence.fuse(report)
    if case == "prior":
        evidence._prior_codes.add("SET-EN012")
    if case == "unresolved":
        report["match_result"]["hybrid"]["print_unresolved"] = True
    if case == "de":
        report["language_analysis"] = {"language": "DE", "confidence": .99}
    if case == "unknown":
        evidence.codes.clear()
    if case == "incomplete":
        report["incomplete_index"] = True
    hybrid.model_review(report, evidence, 1, None, None, "")
    match = report["match_result"]
    assert reader.call_count == int(case in ("match", "different"))
    assert not match["auto_accept"] and not match["candidates"]
    assert match["suggestion"]["set_code"] == (code if case == "match" else None)


@pytest.mark.parametrize("enabled", [False, True])
def test_unrecognized_camera_uses_one_request_only_when_enabled(monkeypatch, tmp_path, enabled):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from src.services.scanner import manager, line_review
    from src.services.review_queue import ReviewQueueService

    monkeypatch.chdir(tmp_path)
    evidence, reader = sample(monkeypatch, ("Example Hunter", "SET-EN011", None))
    scanner = manager.ScannerManager()
    scanner.paused = False
    monkeypatch.setattr(scanner._state, "scanner", SimpleNamespace(get_doctr=MagicMock()))
    monkeypatch.setattr(scanner, "_has_loaded_db_cache", lambda: True)
    monkeypatch.setattr(scanner, "_read_camera_pair", lambda *_: True)
    monkeypatch.setattr(scanner, "_classic_scan", lambda *_a, **_kw: {"no_card_detected": True})
    monkeypatch.setattr(hybrid.localized, "scanner_catalog", lambda *_: evidence.catalog)
    monkeypatch.setattr(hybrid, "vision", SimpleNamespace(read=lambda _: [[], []], used_fast=False))
    monkeypatch.setattr(line_review, "review", lambda *_: None)
    frame = np.zeros((720, 480, 3), np.uint8)
    opts = dict(hands_free=True, hybrid_scan=True, hybrid_qwen=enabled, camera_title_review=True,
                tracks=["doctr"], gate_reason="new_card")
    report = scanner._recognize(frame, opts)
    assert reader.call_count == int(enabled)
    if enabled:
        match = report["match_result"]
        assert match["suggestion"]["card_id"] == 1
        assert not match["suggestion"]["set_code"] and not match["auto_accept"]
        result = scanner._build_scan_result_from_match(manager.OCRResult(engine="none", raw_text=""), match)
        queue = ReviewQueueService(None)
        queue.enqueue_scan_result(result.model_dump())
        assert queue.batch_accept_above_threshold(0.) == []
