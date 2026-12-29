"""A page that sends a corrected code back writes what was stored before (#687)."""

import json

from src.core.utils import generate_variant_id
from src.services import printing_names
from tests.test_printing_names import EN, RARITY, correct
from tests.test_scan_session import Scanner, seen, shows


def test_a_scan_line_saved_with_the_shown_code_keeps_the_stored_one(tmp_path, monkeypatch):
    import src.services.ygo_api as ygo_api

    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    scanner = Scanner(tmp_path)
    scanner.scan(shows(seen("a")))
    scanner.send()
    item = scanner.items("ready")[0]
    saved_as = item.variant_id or generate_variant_id(item.card_id, item.set_code, item.rarity, item.image_id)
    ops = {saved_as: {"op": "edit", "match": {"set_code": item.set_code, "set_rarity": item.rarity, "card_image_id": item.image_id, "set_name": "Set"},
                             "data": {"set_code": "NEW-EN999"}}}
    (tmp_path / "db").mkdir(exist_ok=True)
    (tmp_path / "db" / "overlay.json").write_text(json.dumps({"schema_version": 1, "languages": {"en": {"cards": {str(item.card_id): {"variants": ops}}}}}))
    changed = scanner.session.edit([item.id], {"set_code": "NEW-EN999", "rarity": item.rarity, "condition": "Played"})[0]
    assert (changed.set_code, changed.condition) == (item.set_code, "Played")


def test_the_names_that_are_written(tmp_path, monkeypatch):
    import src.services.ygo_api as ygo_api

    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    correct(tmp_path / "db", set_code="ALP-EN011", set_rarity="Secret Rare")
    assert printing_names.stored(1, EN, "ALP-EN011", "Secret Rare", 1001) == ("ALP-EN001", RARITY)
    assert printing_names.stored(1, EN, "ALP-EN001", RARITY, 1001) == ("ALP-EN001", RARITY)
    assert printing_names.stored(1, "another", "ALP-EN011", RARITY) == ("ALP-EN011", RARITY)
