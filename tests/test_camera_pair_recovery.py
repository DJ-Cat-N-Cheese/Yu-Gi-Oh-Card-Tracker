"""Last-resort primary evidence must stay outside the print consensus."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

from src.services.scanner import camera_read, catalog_print, hybrid, manager


def cards():
    printing = NS(set_code="ABC-EN001", set_rarity="Rare", image_id=123, variant_id="v")
    return {"en": [NS(id=123, name="Moonlight Knight", card_sets=[printing], atk=3000,
                      def_=2500, desc="Place a silver counter on the opponent's face-up monster.")]}


@pytest.mark.parametrize("case", ["title", "icon", "effect", "unaligned", "stats_only", "ambiguous"])
def test_secondary_crops_require_exact_heading_or_art(monkeypatch, tmp_path, case):
    catalog = hybrid.Catalog(cards())
    headings = {
        "title": ["moonlightknight", "moonlightknight"],
        "icon": ["moonlightknighta", "moonl1ghtknight"],
        "ambiguous": ["moonlightknight", "nightfallknight"],
    }
    catalog.names["nightfallknight"] = {234}
    monkeypatch.setattr(camera_read, "_rows", lambda raw, *_args, **_kw: [({raw}, ())])
    text = "ATK/3000 DEF/2500"
    if case != "stats_only":
        text += " silver counter on the opponent's face-up monster"
    reads = [([], [], key) for key in headings.get(case, ["", ""])]
    scanner = NS(_run_ocr_on_crop=MagicMock(side_effect=reads + [([text], [.99], None)]))
    image = np.zeros((720, 480, 3), np.uint8)
    (tmp_path / "123.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: image)
    monkeypatch.setattr(catalog_print, "_aligned", lambda *_: None if case == "unaligned" else (image, 33))
    result = camera_read.recover_pair_identity(scanner, image, catalog, tmp_path)
    if case in ("title", "icon", "effect"):
        assert result[0] == 123
    else:
        assert result is None


def test_recovery_cannot_supply_print_or_bulk_add(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scanner = manager.ScannerManager()
    scanner.paused = False
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=MagicMock()))
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", cards())
    monkeypatch.setattr(hybrid, "vision", NS(read=lambda _: [[], []], used_fast=False))
    monkeypatch.setattr(hybrid, "same_placement", lambda *_: True)
    monkeypatch.setattr(camera_read, "independent", lambda *_: True)
    monkeypatch.setattr(camera_read, "read", lambda *_: ([[""], []], {}))
    monkeypatch.setattr(camera_read, "recover_heading", lambda *_: None)
    recovery = MagicMock(return_value=(123, "Effect text and local artwork"))
    monkeypatch.setattr(camera_read, "recover_pair_identity", recovery)
    image = np.zeros((720, 480, 3), np.uint8)
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True,
                gate_reason="new_card")
    match = scanner._process_scan(image, opts, extra_frames=[image + 1])["match_result"]
    assert recovery.call_args.args[1] is image
    assert match["suggestion"]["card_id"] == 123 and not match["suggestion"]["set_code"]
    assert not match["auto_accept"] and not match["candidates"]
    assert not (match["hybrid"].get("finish") or {}).get("catalog_prefill")


@pytest.mark.parametrize("visible", [set(), {234}, {123, 234}])
def test_exposed_background_heading_needs_unique_foreground_art(monkeypatch, tmp_path, visible):
    source = cards()
    printing = NS(set_code="ABC-EN002", set_rarity="Rare", image_id=234, variant_id="w")
    source["en"].append(NS(id=234, name="Nightfall Knight", card_sets=[printing], desc=""))
    catalog = hybrid.Catalog(source)
    catalog.register_title(234, "Ritter der Nacht", "de")
    rows = [({"moonlightknight"}, ()), ({"ritterdernacht"}, ())]
    monkeypatch.setattr(camera_read, "_rows", lambda *_a, **_kw: rows)
    scanner = NS(_run_ocr_on_crop=lambda *_: ([], [], None))
    for image_id in (123, 234):
        (tmp_path / f"{image_id}.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda path: int(Path(path).stem))
    monkeypatch.setattr(catalog_print, "_aligned", lambda _, ref: (None, 42) if ref in visible else None)
    image = np.zeros((720, 480, 3), np.uint8)
    result = camera_read.recover_pair_identity(scanner, image, catalog, tmp_path)
    if visible == {234}:
        assert result == (234, "Heading and foreground artwork", {"DE"})
    else:
        assert result is None


@pytest.mark.parametrize("stack", ["current", "prior"])
def test_competing_headings_block_native_print_and_auto(tmp_path, monkeypatch, stack):
    monkeypatch.chdir(tmp_path)
    scanner = manager.ScannerManager()
    scanner.paused = False
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=MagicMock()))
    source = cards()
    source["en"].append(NS(id=234, name="Nightfall Knight", card_sets=[], desc=""))
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", source)
    native = [["Nightfall Knight"], ["ABC-EN001"]]
    monkeypatch.setattr(hybrid, "vision", NS(read=lambda _: native, used_fast=False))
    monkeypatch.setattr(hybrid, "same_placement", lambda *_: True)
    monkeypatch.setattr(camera_read, "independent", lambda *_: True)
    clear = ([["moonlightknight"], ["ABC-EN001"]], {"ABC-EN001": .99})
    mixed = ([["", "nightfallknight", "moonlightknight"], []], {})
    reads = [mixed, clear] if stack == "current" else [clear, mixed]
    monkeypatch.setattr(camera_read, "read", MagicMock(side_effect=reads))
    monkeypatch.setattr(camera_read, "aligned_headings", lambda *_: {123})
    image = np.zeros((720, 480, 3), np.uint8)
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True,
                gate_reason="new_card")
    match = scanner._process_scan(image, opts, extra_frames=[image + 1])["match_result"]
    assert match["suggestion"]["card_id"] == 123 and not match["suggestion"].get("set_code")
    assert match["hybrid"]["conflict"] and not match["auto_accept"]


def test_primary_catalog_code_with_prior_letter_o_stays_manual(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    scanner = manager.ScannerManager()
    scanner.paused = False
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=MagicMock()))
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", cards())
    reads = [[[], ["ABC-EN001"]], [[], ["ABC-ENO01"]]]
    monkeypatch.setattr(hybrid, "vision", NS(read=MagicMock(side_effect=reads), used_fast=False))
    monkeypatch.setattr(hybrid, "same_placement", lambda *_: True)
    monkeypatch.setattr(camera_read, "independent", lambda *_: True)
    monkeypatch.setattr(camera_read, "read", lambda *_: ([["moonlightknlght"], []], {}))
    monkeypatch.setattr(scanner, "_classic_scan", MagicMock(side_effect=AssertionError))
    image = np.zeros((720, 480, 3), np.uint8)
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True,
                gate_reason="new_card")
    match = scanner._process_scan(image, opts, extra_frames=[image + 1])["match_result"]
    assert match["suggestion"]["card_id"] == 123 and match["suggestion"]["set_code"] == "ABC-EN001"
    assert not match["auto_accept"]
    scanner._classic_scan.assert_not_called()


@pytest.mark.parametrize("case", [
    "stack", "missing_art", "wrong_serial", "weak_serial", "missing_prior_code", "other_print",
    "foreign", "foreign_compact", "rival_heading", "rival_prior", "rival_effect", "prior_only",
])
def test_exposed_footer_requires_independent_projected_evidence(tmp_path, monkeypatch, case):
    catalog = hybrid.Catalog(cards())
    catalog.cards[234] = "Other Knight"
    code, alias = "ABC-EN001", "ABC-ENO01"
    evidence = hybrid.Evidence(catalog, [["Moonlight Knight", "00000234"], [code]])
    evidence.add_frame([[], [alias]])
    if case == "rival_heading":
        evidence.headings.add(234)
    if case == "rival_prior":
        evidence._prior_codes.add("ABC-EN002")
    if case == "rival_effect":
        evidence.signals["stats + effect"].add(234)
    if case == "prior_only":
        evidence.codes.clear()
    frame = np.zeros((720, 480, 3), np.uint8)
    scanner = NS(doctr_model=NS(reco_predictor=None))
    (tmp_path / "123.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: frame)
    pair = (frame, 36)
    monkeypatch.setattr(catalog_print, "_aligned", MagicMock(
        side_effect=[pair, None if case == "missing_art" else pair]))
    primary = ([], [], [("00000123", .99)], [(code, .92), (alias, .82)])
    serial = "00000234" if case == "wrong_serial" else "00000123"
    labels = [] if case == "missing_prior_code" else [(code, .71)]
    rivals = {"foreign": "ABC-DE001", "foreign_compact": "ABCSP001", "other_print": "ABCEN002"}
    if case in rivals:
        labels.append((rivals[case], .94))
    previous = ([], [], [(serial, .78 if case == "weak_serial" else .95)], labels)
    monkeypatch.setattr(catalog_print, "_read", MagicMock(side_effect=[primary, previous]))
    result = camera_read.foreground_print(scanner, frame, frame + 1, evidence, tmp_path)
    assert result == ((123, code) if case == "stack" else None)
