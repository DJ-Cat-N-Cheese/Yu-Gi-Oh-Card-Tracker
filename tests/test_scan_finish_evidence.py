"""Finish advice is scoped to an exact printing and cannot authorize collection changes."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from src.services.review_queue import ReviewQueueService, should_route_to_review
from src.services.scanner import finish_evidence as finish, hybrid, manager
from src.services.scanner.models import OCRResult, require_individual_confirmation
from src.ui.components.uncertainty_review import UncertaintyReviewPanel, resolve_keyboard_action


def _card(*labels):
    variants = [NS(set_code="SET-EN001", set_rarity=label, variant_id=f"v{i}", image_id=123)
                for i, label in enumerate(labels)]
    variants.append(NS(set_code="SET-DE001", set_rarity="Rare", variant_id="de", image_id=123))
    return NS(name="Example Scanner", id=123, card_sets=variants, card_images=[], desc="")


def _scan(monkeypatch, tmp_path, card):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", {"en": [card]})
    monkeypatch.setattr(hybrid.vision, "read", lambda _: [[card.name, "00000123"], ["SET-EN001"]])
    monkeypatch.setattr(hybrid, "enhance", lambda frame: frame)
    scanner = manager.ScannerManager()
    scanner.paused = False
    scanner._classic_scan = MagicMock(side_effect=AssertionError("unexpected classic pass"))
    report = scanner._process_scan(object(), dict(hybrid_scan=True, hands_free=True))
    return scanner._build_scan_result_from_match(None, report["match_result"]).model_dump()


def test_finish_survives_review_reload_without_promoting_a_guess(monkeypatch, tmp_path):
    card = _card("Collector's Rare", "Ultimate Rare", "Secret Rare", "Super Rare", "Ultra Rare",
                 "PLatinum Secret Rare", "Quarter Century Secret Rare")
    monkeypatch.setattr(finish, "assess_finish", lambda *_a, **_kw: dict(
        suggested=["Ultra Rare"], signals=["Warm lettering"], reason="Check texture."))
    result = _scan(monkeypatch, tmp_path, card)
    assert should_route_to_review(result)[0] and not result["auto_accept"]
    assert result["rarity"] == "Unknown" and not result["variant_id"]
    assert len(result["rarity_candidates"]) == 7 and "Rare" not in result["rarity_candidates"]
    path = str(tmp_path / "reviews.json")
    item = ReviewQueueService(path).enqueue_scan_result(result)
    queue = ReviewQueueService(path)
    item = queue.get_item(item.id)
    assert not item.candidates and not resolve_keyboard_action("Enter", focused_item=item)
    assert not queue.batch_accept_above_threshold(0)
    with pytest.raises(ValueError):
        queue.batch_resolve([item.id], override={"rarity": "Ultra Rare"})
    panel = UncertaintyReviewPanel(queue)
    with patch("src.ui.components.uncertainty_review.card_printings", return_value=[]), \
         patch.object(UncertaintyReviewPanel, "render_body"):
        panel._sync_override_from_item(item)
        assert not panel.override_variant_id and not panel.override_image_id
        assert panel.override_rarity == "" and panel.override_first_ed is None
        assert panel.override_printings[0]["rarity"] == "Ultra Rare"
        assert len(panel.override_printings) == 7
        with patch("src.ui.components.uncertainty_review.ui") as ui:
            panel._render_focused_inspector(item)
            assert any("Warm lettering" in str(c) for c in ui.label.call_args_list)
        panel._select_printing(0)
        assert panel.override_variant_id == "v4" and panel.override_image_id == 123
        panel._edit_print_field("override_set_code", "SET-DE001")
        assert not panel.override_rarity and panel.override_variant_id is None

    override = dict(card_id=123, name=card.name, set_code="SET-EN001", rarity="Ultra Rare",
                    language="EN", image_id=123, variant_id="v4", edition="Unlimited", first_edition=False)
    for wrong in (dict(image_id=2), dict(variant_id="v1"), dict(rarity="Rare"),
                  dict(set_code="SET-DE001", language="DE")):
        with pytest.raises(ValueError):
            queue.resolve_item(item.id, manual_override={**override, **wrong})
    resolution = queue.resolve_item(item.id, manual_override=override)
    assert resolution.variant_id == "v4" and resolution.image_id == 123
    require_individual_confirmation(result, "recovered_scan")
    assert result["set_code"] is None and "finish" not in result["hybrid"]


def test_unknown_catalog_label_allows_explicit_correction_only(monkeypatch, tmp_path):
    result = _scan(monkeypatch, tmp_path, _card("New"))
    queue = ReviewQueueService(None)
    item = queue.enqueue_scan_result(result)
    assert not item.rarity_candidates and not result["auto_accept"]
    override = dict(card_id=123, set_code="SET-EN001", rarity="New",
                    language="EN", edition="Unlimited", first_edition=False)
    with pytest.raises(ValueError):
        queue.resolve_item(item.id, manual_override=override)
    override["rarity"] = "Rare"
    assert queue.resolve_item(item.id, manual_override=override).rarity == "Rare"


def test_duplicate_art_does_not_invent_printings(monkeypatch, tmp_path):
    card = _card("Ultra Rare", "Ultra Rare", "Secret Rare")
    card.card_sets[1].image_id = 124
    result = _scan(monkeypatch, tmp_path, card)
    evidence = result["hybrid"]["finish"]
    assert not evidence["suggested"]
    assert {(p["variant_id"], p["image_id"]) for p in evidence["printings"]} == {
        ("v0", 123), ("v1", 124), ("v2", 123)}
    assert not result["candidates"]


@pytest.mark.parametrize("conflict,virtual", [(False, False), (True, False), (False, True)])
def test_classic_exact_options_and_disagreement(monkeypatch, conflict, virtual):
    card = _card("Super Rare", "Collector's Rare")
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", {"en": [card]})
    code = "SET-IT001" if virtual else "SET-EN001"
    top = dict(card_id=123, name=card.name, set_code=code, rarity="Super Rare")
    report = dict(match_result=dict(auto_accept=True, candidates=[top], unverified_print=virtual,
                                    conflicting_evidence=conflict, review_reason="ambiguous_rarity"),
                  best_ocr=OCRResult(engine="test", raw_text="", set_id=code))
    manager.ScannerManager._review_classic_finish(report, None)
    match = report["match_result"]
    assert not match["auto_accept"]
    assert bool(match["hybrid"].get("finish")) is (not conflict and not virtual)
    assert bool(match["suggestion"]["set_code"]) is (not conflict and not virtual)


@pytest.mark.parametrize("mode,expected", [
    ("art", ["Secret Rare"]), ("family", ["Secret Rare", "PLatinum Secret Rare"]),
    ("texture", ["Ultimate Rare"]), ("smooth", ["Ultra Rare"]),
    ("black", []), ("glare", []), ("dark", []),
])
@pytest.mark.parametrize("brightness", [1., .9, .35])
def test_finish_cues_and_abstention(monkeypatch, tmp_path, mode, expected, brightness):
    cv = pytest.importorskip("cv2")
    card = np.full((978, 670, 3), 90 if mode == "family" else 170, np.uint8)
    art = card[193:673, 98:578]
    art[:] = 80
    if mode in ("art", "family"):
        for x in range(0, 960, 38):
            for j in range(0, 480, 4):
                cv.circle(art, (x-j, j), 1, (255, 255, 255), -1)
    else:
        if mode == "black":
            card[41:103, 58:473] = (60, 80, 150)
        ink = (0, 0, 0) if mode == "black" else (0, 50, 120)
        cv.putText(card, "SCANNER", (60, 90), 0, 1.9, ink, 6)
        cv.circle(art, (90, 90), 32, (255, 255, 255), -1)
        if mode == "texture":
            for i in range(200, 340, 6):
                art[100:240, i:i+3] = 180
        if mode == "glare":
            art[:200] = 255
        if mode == "dark":
            art[:] = 5
    (tmp_path / "1.jpg").touch()
    monkeypatch.setattr(finish, "_align", lambda *_: cv.convertScaleAbs(card, alpha=brightness))
    labels = ["Secret Rare", "PLatinum Secret Rare", "Ultimate Rare", "Ultra Rare", "Collector's Rare"]
    for options in (labels, list(reversed(labels))):
        evidence = finish.assess_finish(object(), options, image_id=1, images_dir=tmp_path)
        assert evidence["suggested"] == expected
    assert not finish.assess_finish(object(), ["Common", "Short Print"], image_id=1)["suggested"]


def test_scan_api_keeps_ranked_candidates_but_cannot_auto_accept(monkeypatch, tmp_path):
    from src.services import scan_api

    monkeypatch.chdir(tmp_path)
    card = _card("Ultimate Rare", "Ultra Rare")
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", {"en": [card]})
    scanner = manager.ScannerManager()
    monkeypatch.setattr(type(scanner), "scanner", object())
    scanner.art_index_status = None
    ranked = [dict(card_id=card.id, name=card.name, rarity=p.set_rarity, set_code=p.set_code,
                   variant_id=p.variant_id, image_id=p.image_id) for p in card.card_sets[:2]]
    scanner._classic_scan = MagicMock(return_value=dict(
        match_result=dict(auto_accept=True, candidates=ranked, rarity_auto_accept=True),
        best_ocr=OCRResult(engine="test", raw_text="", set_id="SET-EN001")))
    monkeypatch.setattr(scan_api, "SCANNER_AVAILABLE", True)
    monkeypatch.setattr(scan_api, "_manager", lambda: scanner)
    monkeypatch.setattr(scan_api, "_remember", MagicMock())
    monkeypatch.setattr(scan_api, "check_dimensions", MagicMock())
    monkeypatch.setattr(scan_api, "_decode", lambda _: object())
    response = scan_api.identify(b"test")
    assert scanner._classic_scan.call_count == 1
    assert response["best"]["variant_id"] == "v0"
    assert [c["variant_id"] for c in response["candidates"]] == ["v0", "v1"]
    assert response["ambiguous"] and not response["auto_accept"]


def test_unreadable_code_waits_for_explicit_choice_after_reload(monkeypatch, tmp_path):
    card = _card("Ultimate Rare", "Ultra Rare")
    monkeypatch.setattr(finish, "assess_finish", lambda *_a, **_kw: dict(
        suggested=["Ultra Rare"], signals=["Warm lettering"], reason="Check texture."))
    hit = hybrid.Evidence(hybrid.Catalog({"en": [card]}), [[card.name], []])
    report = {}
    hit.fuse(report, frame=object())
    result = manager.ScannerManager()._build_scan_result_from_match(None, report["match_result"]).model_dump()
    assert result["set_code"] is None and not result["rarity_candidates"]
    path = str(tmp_path / "reviews.json")
    original = ReviewQueueService(path).enqueue_scan_result(result)
    queue = ReviewQueueService(path)
    item = queue.get_item(original.id)
    stored = item.raw_metadata["hybrid"]["finish"]
    assert stored["set_code"] is None and not stored["suggested"]
    assert finish.for_code(stored, card.id, "") is None
    assert finish.for_code(stored, card.id+1, "SET-EN001") is None
    panel = UncertaintyReviewPanel(queue)
    with patch("src.ui.components.uncertainty_review.card_printings", return_value=[]), \
         patch.object(UncertaintyReviewPanel, "render_body"):
        panel._sync_override_from_item(item)
        assert not panel.override_set_code and not panel.override_rarity
        panel._choose_code("SET-EN001", stored)
        assert panel.override_printings[0]["rarity"] == "Ultra Rare"
        assert not panel.override_rarity and panel.override_first_ed is None
        assert finish.for_code(stored, card.id, "SET-EN001")["suggested"] == ["Ultra Rare"]
        panel._select_printing(0)
        panel._choose_code("SET-DE001", stored)
        assert panel.override_variant_id is None and panel.override_image_id is None
        assert panel.override_rarity == "" and not finish.for_code(stored, card.id, "SET-DE001")


def test_no_manual_cues_for_conflicting_code_or_multiple_artworks():
    card = _card("Ultimate Rare", "Ultra Rare")
    for code in ("SET-IT001", ""):
        if not code:
            card.card_sets[-1].image_id = 456
        hit = hybrid.Evidence(hybrid.Catalog({"en": [card]}), [[card.name], [code]])
        report = {}
        hit.fuse(report)
        assert "finish" not in report["match_result"]["hybrid"]


def test_unreadable_title_with_verified_art_offers_manual_code_only():
    card = _card("Ultimate Rare", "Ultra Rare")
    hit = hybrid.Evidence(hybrid.Catalog({"en": [card]}), [[], []])
    report = dict(match_result=dict(identity_confident=True, candidates=[dict(card_id=card.id)]))
    hit.fuse(report)
    match = report["match_result"]
    assert match["suggestion"]["set_code"] is None
    assert match["hybrid"]["finish"]["set_code"] is None
    assert not match["candidates"] and not match["auto_accept"]


def test_local_sift_registration_rejects_blank_and_matches_reference(tmp_path):
    cv = pytest.importorskip("cv2")
    if not hasattr(cv, "SIFT_create"):
        pytest.skip("SIFT unavailable on this OpenCV build")
    rng = np.random.default_rng(26)
    reference = np.full((391, 268, 3), 110, np.uint8)
    for point in rng.integers([40, 78], [228, 268], (140, 2)):
        cv.circle(reference, tuple(point), int(rng.integers(2, 12)), rng.integers(0, 256, 3).tolist(), -1)
    path = tmp_path / "synthetic.jpg"
    assert cv.imwrite(str(path), reference)
    capture = cv.rotate(cv.resize(reference, (536, 782)), cv.ROTATE_180)
    assert finish._align(np.zeros_like(capture), path, cv, np) is None
    registered = finish._align(capture, path, cv, np)
    assert registered is not None
    assert np.abs(cv.resize(registered, (268, 391)).astype(float) - reference).mean() < 7


def _glint_faces():
    faces = [np.full((978, 670, 3), 110, np.uint8) for _ in range(2)]
    for i, face in enumerate(faces):
        for x in (24, 614):
            face[210+i*4:660:10, x+3:x+30:8] = 220
    return faces


def test_two_rail_motion_requires_changing_fine_highlights():
    cv = pytest.importorskip("cv2")
    a, b = _glint_faces()
    assert finish._moving_border_glints([a, b], cv, np)
    assert not finish._moving_border_glints([a, a], cv, np)
    assert not finish._moving_border_glints([a, a + 20], cv, np)
    b[:, :60] = a[:, :60]
    assert not finish._moving_border_glints([a, b], cv, np)


@pytest.mark.parametrize("case", ["both", "none", "unaligned", "multiple_art", "auto", "conflict", "foreign"])
def test_temporal_foil_advice_never_resolves_a_printing(tmp_path, monkeypatch, case):
    pytest.importorskip("cv2")
    labels = ["Ultra Rare", "PLatinum Secret Rare", "Quarter Century Secret Rare"]
    rows = [dict(set_code="SET-EN001", image_id=123, rarity=r) for r in labels]
    evidence = dict(printings=rows, card_id=123, set_code="SET-EN001", signals=[], suggested=[])
    match = dict(hybrid=dict(finish=evidence), suggestion=dict(card_id=123, set_code="SET-EN001"),
                 auto_accept=case == "auto")
    if case == "multiple_art":
        rows[0]["image_id"] = 456
    if case == "conflict":
        evidence["suggested"] = ["Ultra Rare"]
    if case == "foreign":
        match["hybrid"]["localized"] = dict(language="DE")
    a, b = _glint_faces()
    (tmp_path / "123.jpg").touch()
    monkeypatch.setattr(finish, "_align", lambda sample, *_: None if case == "unaligned" else sample)
    finish.compare_finish(match, a, None if case == "none" else b, tmp_path)
    assert evidence["suggested"] == (labels[1:] if case == "both" else [])
    assert match["suggestion"] == dict(card_id=123, set_code="SET-EN001")
    assert match["auto_accept"] == (case == "auto")


def test_registered_static_borders_are_not_changing_reflections():
    cv = pytest.importorskip("cv2")
    face, _ = _glint_faces()
    assert not finish._moving_border_glints([face, np.roll(face, 1, axis=1)], cv, np)
    face[:] = 90
    for x in (36, 630):
        face[205:643, x] = 220
    for offset in (1, 4):
        assert not finish._moving_border_glints([face, np.roll(face, offset, axis=1)], cv, np)


def test_diagonal_surface_requires_both_borders_artwork_and_both_exposures():
    cv = pytest.importorskip("cv2")
    y, x = np.indices((978, 670))
    bright = ((x + y) % 12 == 0)
    a = np.repeat(np.where(bright, 240, 110).astype(np.uint8)[:, :, None], 3, axis=2)
    b = cv.convertScaleAbs(a, alpha=.9)
    assert finish._diagonal_surface((a, b), cv, np)
    for start, end in [(24, 56), (614, 646), (98, 578)]:
        smooth = b.copy()
        smooth[:, start:end] = 100
        assert not finish._diagonal_surface((a, smooth), cv, np)
    assert not finish._diagonal_surface((a, cv.flip(b, 1)), cv, np)
