"""Last-resort primary evidence must stay outside the print consensus."""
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
