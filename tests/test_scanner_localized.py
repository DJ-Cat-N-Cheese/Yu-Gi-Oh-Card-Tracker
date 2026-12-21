"""Offline multilingual title discovery, print resolution and review safety."""
import json
from types import SimpleNamespace as NS

import pytest

from src.core.utils import normalize_card_name
from src.services.scanner import catalog_print, finish_evidence, hybrid, localized


def card(cid=123, name="Distant Moonlight Knight", codes=("BOX1-EN123",)):
    return NS(id=cid, name=name, desc="", card_sets=[
        NS(set_code=code, set_rarity="Rare", image_id=cid, variant_id=f"variant-{code}")
        for code in codes])


def test_installed_titles_stream_and_refresh_by_id(tmp_path):
    en = card()
    service = NS(_cards_cache={"en": [en]}, _cards_by_id={"en": {}},
                 database_languages=lambda: ["de", "es", "fr", "it"],
                 _get_db_file=lambda lang: tmp_path / f"{lang}.json")
    file = tmp_path / "es.json"
    title = "Caballero de la luna"
    file.write_text(json.dumps([dict(id=123, name=title, desc="x"*70000),
                                dict(id=555, name="Unknown owner")]))
    (tmp_path / "fr.json").write_text('[{"id":123,"name":"Bad row"},]')
    catalog = localized.scanner_catalog(service, None)
    assert catalog.title_ids(normalize_card_name(title)) == (123,)
    assert not catalog.title_ids("badrow")
    assert not catalog.title_ids("unknownowner")
    assert service._cards_cache == {"en": [en]}
    assert localized.scanner_catalog(service, catalog) is catalog
    file.write_text('[{"id":123,"name":"Nueva carta"}]')
    updated = localized.scanner_catalog(service, catalog)
    assert not updated.title_ids(normalize_card_name(title))
    assert updated.title_ids("nuevacarta") == (123,)
    service._cards_by_id["en"] = {}
    assert localized.scanner_catalog(service, updated) is not updated
    file.unlink()
    assert not localized.scanner_catalog(service, updated).title_ids("nuevacarta")


@pytest.mark.parametrize("region,language", [
    ("EN", "EN"), ("DE", "DE"), ("SP", "ES"), ("FR", "FR"), ("IT", "IT"), ("PT", "PT"),
    ("E", "EN"), ("G", "DE"), ("F", "FR"), ("I", "IT"), ("S", "ES"), ("P", "PT"), ("", None)])
def test_numbering_domains(region, language):
    catalog = hybrid.Catalog({"en": [card(codes=("BOX1-EN123", "BOX1-E123", "BOX1-123"))]})
    code = f"BOX1-{region}123"
    assert localized.language(code) == language
    physical, key, _ = localized.lookup(catalog, 123, code)
    assert physical == code
    assert key == "BOX1-" + ("", "E", "EN")[len(region)] + "123"


def test_title_collision_and_distinct_numbering():
    catalog = hybrid.Catalog({"en": [card(codes=("BOX1-EN123", "BOX1-DE124")),
                                     card(456, "Second name", ("BOX1-DE123",))]})
    catalog.register_title(123, "Etoile brillante", "fr")
    catalog.register_title(456, "Etoile brillante", "it")
    assert not catalog.title_ids("etoilebrillante")
    for code in ("BOX1-DE12", "BOX1-G123", "BOX1-123", "BOX1-DE123", "BOX2-DE123",
                 "BOX1-ES123", "BOX1-XX123", "BOX1-DE125"):
        assert not localized.lookup(catalog, 123, code)


def projected(monkeypatch, tmp_path, code, labels, prior=None):
    pytest.importorskip("cv2")
    import numpy as np
    title = "Caballero de la luna"
    catalog = hybrid.Catalog({"en": [card()]})
    catalog.register_title(123, title, "es")
    evidence = hybrid.Evidence(catalog, [[title], [code] if code else []])
    if prior:
        evidence.add_frame([[title], [prior]])
    report = {}
    evidence.fuse(report)
    frame = np.zeros((32, 32, 3), np.uint8)
    (tmp_path / "123.jpg").touch()
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: frame)
    monkeypatch.setattr(catalog_print, "_read", lambda *_: ([], [], [], labels))
    scanner = NS(doctr_model=NS(reco_predictor=None))
    localized.review(report, evidence, frame, scanner, tmp_path)
    catalog_print.prefill_review(report, evidence)
    match = report["match_result"]
    assert not match["auto_accept"]
    return match


@pytest.mark.parametrize("code", ["BOX1-SP12", "BOX1-SP123"])
def test_physical_language_survives_review(monkeypatch, tmp_path, code):
    from src.services.review_queue import ReviewQueueService, ReviewItem
    from src.services.scanner.manager import ScannerManager, OCRResult
    from src.ui.components.uncertainty_review import UncertaintyReviewPanel
    match = projected(monkeypatch, tmp_path, code, [("BOX1-SP123", .99), ("BOX1SP123", .97)])
    manager = ScannerManager.__new__(ScannerManager)
    result = manager._build_scan_result_from_match(OCRResult(engine="none", raw_text=""), match)
    queue = ReviewQueueService(storage_path=tmp_path / "review.json")
    item = queue.enqueue_scan_result(result.model_dump(), default_language="EN")
    item = ReviewItem.model_validate_json(item.model_dump_json())
    panel = UncertaintyReviewPanel(queue)
    panel._sync_override_from_item(item)
    assert panel.override_set_code == "BOX1-SP123"
    assert panel.override_language == "ES"
    assert panel.override_first_ed is None
    assert panel.override_rarity == "Rare"
    assert panel.override_variant_id is None
    assert not queue.batch_accept_above_threshold(0)
    args = dict(card_id=123, name=item.name, set_code="BOX1-SP123", language="ES",
                first_edition=True, edition="1st Edition", rarity="Super Rare")

    def resolve(**changes):
        return queue._build_resolution_for_item(item, manual_override=args | changes,
                                                resolution_mode="manual_override")
    with pytest.raises(ValueError):
        resolve(language="EN")
    with pytest.raises(ValueError):
        resolve(variant_id="variant-BOX1-EN123")
    assert resolve().rarity == "Super Rare"


@pytest.mark.parametrize("code,projected_code,prior", [
    (None, None, None), (None, "BOX1-FR123", None), ("BOX1-EN123", "BOX1-EN123", None),
    ("BOX1-SP123", "BOX1-SP123", "BOX1-EN123"), ("BOX1-SP123", "BOX1-FR123", None)])
def test_conflicting_title_does_not_infer_english(monkeypatch, tmp_path, code, projected_code, prior):
    match = projected(monkeypatch, tmp_path, code, [(projected_code, .99)] if projected_code else [], prior)
    assert not match["suggestion"]["set_code"]
    assert not match["hybrid"].get("finish")
    if not code and not projected_code:
        assert match["hybrid"]["localized"]["language"] == "ES"


def test_enhanced_heading_collision(monkeypatch, tmp_path):
    pytest.importorskip("cv2")
    import numpy as np
    from src.services.scanner import camera_read
    catalog = hybrid.Catalog({"en": [card(), card(456, "Second name", ())]})
    catalog.register_title(456, card().name, "de")
    key = normalize_card_name(card().name)
    scanner = NS(_run_ocr_on_crop=lambda *_: ([], [], None))
    monkeypatch.setattr(camera_read, "_rows", lambda *_, **kw: [({key}, ())])
    frame = np.zeros((720, 480, 3), np.uint8)
    assert not camera_read.recover_pair_identity(scanner, frame, catalog, tmp_path)


def test_edit_physical_code_resets_visible_confirmations():
    from unittest.mock import Mock
    from src.ui.components.uncertainty_review import UncertaintyReviewPanel
    panel = UncertaintyReviewPanel.__new__(UncertaintyReviewPanel)
    panel._confirm_printing = True
    panel.override_set_code = "BOX1-SP123"
    panel.override_first_ed = False
    panel.override_language = "ES"
    panel._review_language = Mock()
    panel._review_edition = Mock()
    panel._edit_print_field("override_set_code", "BOX1-DE123")
    panel._review_language.set_value.assert_called_once_with("Unknown")
    panel._review_edition.set_value.assert_called_once_with(None)
    assert panel.override_language == "Unknown"
    assert panel.override_first_ed is None


def test_physical_german_card_auto_accepts_with_confirmed_edition(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    from types import SimpleNamespace
    from src.services.scanner import catalog_print, finish_evidence, hybrid, localized

    cid = 12345678
    code = "SHVI-DE011"
    printing = SimpleNamespace(set_code=code, set_rarity="Ultra Rare", image_id=cid, variant_id="de-ultra")
    card = SimpleNamespace(id=cid, name="Schattenmonster", card_sets=[printing], desc="")
    catalog = hybrid.Catalog({"de": [card]})
    (tmp_path / f"{cid}.jpg").touch()
    evidence = hybrid.Evidence(catalog, [["Schattenmonster"], [code]])
    report = {}
    evidence.fuse(report)
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: np.zeros((100, 100, 3), np.uint8))
    monkeypatch.setattr(cv2, "resize", lambda img, *_: img)
    monkeypatch.setattr(
        catalog_print, "_read",
        lambda *_: ([("1.", .95)], [("1. AUFLAGE", .95)], [(str(cid), .99)], [(code, .98)]),
    )
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    localized.review(report, evidence, np.zeros((100, 100, 3), np.uint8), scanner, tmp_path)
    match = report["match_result"]
    assert match["auto_accept"] is True
    assert match["language"] == "DE"
    assert match["edition"] == "1st Edition"
    assert match["candidates"][0]["set_code"] == code
