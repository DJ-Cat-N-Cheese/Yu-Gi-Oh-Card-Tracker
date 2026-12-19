"""Duplicate passcodes in the card database (#641): report, merge, undo and guards."""

import asyncio

import pytest

from src.core.models import ApiCard
from src.services import catalog_duplicates as cd
from src.services.catalog_duplicates import DuplicatePasscodeError
from tests.test_catalog_overlay import _h, api, audit_dir, svc  # noqa: F401  (fixtures)


def run(coro):
    return asyncio.run(coro)


def _dump(svc):
    return [c.model_dump(mode="json", by_alias=True, exclude_unset=True) for c in run(svc.load_card_database("en"))]


def _with_duplicate(svc):
    """Card 2 a second time: the old TCG copy with its own printing and artwork."""
    cards = run(svc.load_card_database("en"))
    original = next(c for c in cards if c.id == 2)
    copy = ApiCard(**{**original.model_dump(mode="json", by_alias=True), "name": "Dark Magician (OCG)",
                      "def": None, "card_images": [{"id": 99, "image_url": "https://example.test/o.jpg",
                                                    "image_url_small": "https://example.test/os.jpg"}],
                      "card_sets": [{"variant_id": "ocg-1", "set_name": "Old", "set_code": "OLD-EN001",
                                     "set_rarity": "Rare", "card_image_id": 99}]})
    run(svc.save_card_database(cards + [copy], "en"))
    svc._cards_cache.clear()
    assert svc.duplicate_passcodes.get("en") is None
    run(svc.load_card_database("en"))
    assert svc.duplicate_passcodes["en"] == [2]
    return original


def _printings(svc, card_id):
    return sorted(s.variant_id for c in run(svc.load_card_database("en")) if c.id == card_id for s in c.card_sets)


def test_report_lists_both_copies_with_their_printings(svc):
    _with_duplicate(svc)
    report = run(svc.duplicate_report("en"))
    assert report["duplicates"] == 1
    row = report["items"][0]
    assert [c["name"] for c in row["copies"]] == ["Dark Magician", "Dark Magician (OCG)"]
    assert row["copies"][1]["printings"][0]["variant_id"] == "ocg-1"
    assert row["printings_kept"] == row["printings_total"] == 3
    assert set(row["differences"]) == {"name"}


def test_editors_refuse_a_duplicated_passcode(svc):
    _with_duplicate(svc)
    with pytest.raises(DuplicatePasscodeError):
        run(svc.update_card_fields(2, {"desc": "x"}, "en"))
    with pytest.raises(DuplicatePasscodeError):
        run(svc.add_card_variant(2, "S", "S-EN001", "Common", language="en"))
    run(svc.update_card_fields(1, {"desc": "x"}, "en"))  # other cards still work


def test_reviewed_update_never_touches_a_duplicate(svc):
    _with_duplicate(svc)
    before = _printings(svc, 2)
    result = run(svc.apply_reviewed_update({2: {"name": "Upstream"}}, [], [], language="en",
                                           expected={2: {"name": "Dark Magician"}}))
    assert result["skipped"] == [{"card_id": 2, "reason": "duplicate passcode: merge the duplicates first"}]
    assert result["undo"] is None and _printings(svc, 2) == before
    names = sorted(c.name for c in run(svc.load_card_database("en")) if c.id == 2)
    assert names == ["Dark Magician", "Dark Magician (OCG)"]


def test_merge_keeps_every_printing_and_local_edits_and_undo_restores(svc, monkeypatch):
    run(svc.update_card_fields(2, {"desc": "My text"}, "en"))  # a local edit
    _with_duplicate(svc)
    before = _dump(svc)
    monkeypatch.setattr(cd, "load_yugipedia_cards", lambda path=None: {2: {
        "names": {"en": "Dark Magician (OCG)"}, "def": None}})
    result = run(svc.merge_duplicate_passcodes("en"))
    assert result["merged"] == 1 and svc.duplicate_passcodes["en"] == []
    merged = [c for c in run(svc.load_card_database("en")) if c.id == 2]
    assert len(merged) == 1
    card = merged[0]
    assert {s.variant_id for s in card.card_sets} >= {"ocg-1"} and len(card.card_sets) == 3
    assert {i.id for i in card.card_images} == {2, 99}
    assert card.name == "Dark Magician (OCG)"  # the copy Yugipedia confirms
    # The local edit still applies after a reload.
    svc._cards_cache.clear()
    assert next(c for c in run(svc.load_card_database("en")) if c.id == 2).desc == "My text"
    run(svc.update_card_fields(2, {"atk": 2500}, "en"))  # editable again
    # Undo: a card changed since the merge is left alone ...
    assert run(svc.undo_duplicate_merge(language="en"))["kept"] == [2]


def test_undo_puts_the_copies_back(svc):
    _with_duplicate(svc)
    before = _dump(svc)
    run(svc.merge_duplicate_passcodes("en"))
    assert _dump(svc) != before
    result = run(svc.undo_duplicate_merge(language="en"))
    assert result["restored"] == 1 and _dump(svc) == before
    assert svc.duplicate_passcodes["en"] == [2]
    with pytest.raises(LookupError):
        run(svc.undo_duplicate_merge(language="en"))


def test_a_printing_a_collection_uses_is_never_dropped():
    def card(variant_id):
        return ApiCard(id=5, name="X", type="Spell Card", frameType="spell", desc="",
                       card_sets=[{"variant_id": variant_id, "set_name": "S", "set_code": "S-EN001",
                                   "set_rarity": "Common", "card_image_id": 5}])

    merged, _ = cd.merge_copies([card("a"), card("b")])
    assert [s.variant_id for s in merged.card_sets] == ["a"]
    merged, _ = cd.merge_copies([card("a"), card("b")], referenced={"b"})
    assert [s.variant_id for s in merged.card_sets] == ["a", "b"]


def test_duplicate_api(api):
    _with_duplicate(api.svc)
    admin, read = _h(api.keys["admin"]), _h(api.keys["read"])
    assert api.client.get("/api/v1/db/duplicates", headers=read).json()["duplicates"] == 1
    assert api.client.post("/api/v1/db/duplicates/merge", headers=read, json={}).status_code == 403
    assert api.client.post("/api/v1/db/duplicates/merge", headers=admin, json={}).json()["dry_run"] is True
    done = api.client.post("/api/v1/db/duplicates/merge", headers=admin, json={"dry_run": False}).json()
    assert done["merged"] == 1
    assert api.client.post("/api/v1/db/duplicates/undo", headers=admin, json={}).json()["restored"] == 1


def test_update_report_skips_duplicated_passcodes():
    from src.services import catalog_update as cu
    from tests.test_catalog_update import _card, _yp

    current = [_card(1, "A"), _card(1, "A (OCG)"), _card(2, "B")]
    fresh = cu.prepare_cards([_card(1, "Z"), _card(2, "Y")])
    report = cu.build_report({"en": current}, {"en": fresh}, {1: _yp(1, "Z"), 2: _yp(2, "Y")}, None,
                             today="2026-12-19")
    assert {i["card_id"] for i in report["items"]} == {2}
    assert report["duplicate_passcodes"] == {"en": [1]}


def _raw_duplicate(svc, extra_sets=None):
    """Card 2 twice in the file itself, with upstream (base) values; local edits stay in the overlay."""
    svc._cards_cache.clear()
    raw = svc._read_db_file("en")
    original = next(c for c in raw if c["id"] == 2)
    original.update({"name": "Dark Magician", "frameType": "normal", "desc": "Upstream\r\ntext"})
    copy = {**original, "name": "Dark Magician (OCG)", "card_sets": [
        {"variant_id": "ocg-1", "set_name": "Old", "set_code": "OLD-EN001", "set_rarity": "Rare",
         "card_image_id": 2}] + (extra_sets or [])}
    raw.append(copy)
    svc._save_json_file(svc._get_db_file("en"), raw)
    svc._cards_cache.clear()
    run(svc.load_card_database("en"))
    return original


def test_undo_restores_the_base_values_under_local_edits(svc):
    run(svc.update_card_fields(2, {"name": "Local DM", "frameType": "effect", "desc": "Local"}, "en"))
    _raw_duplicate(svc)
    raw_before, view_before = svc._read_db_file("en"), _dump(svc)
    assert next(c for c in run(svc.load_card_database("en")) if c.id == 2).name == "Local DM"
    run(svc.merge_duplicate_passcodes("en"))
    merged_raw = [c for c in svc._read_db_file("en") if c["id"] == 2]
    assert len(merged_raw) == 1 and merged_raw[0]["desc"] == "Upstream\r\ntext"  # base, not the local edit
    assert merged_raw[0]["frameType"] == "normal"
    card = next(c for c in run(svc.load_card_database("en")) if c.id == 2)
    assert (card.name, card.frameType, card.desc) == ("Local DM", "effect", "Local")  # local edits on top
    assert run(svc.undo_duplicate_merge(language="en"))["restored"] == 1
    assert svc._read_db_file("en") == raw_before and _dump(svc) == view_before


def test_report_shows_the_name_a_local_edit_keeps(svc):
    run(svc.update_card_fields(2, {"name": "Local DM"}, "en"))
    _raw_duplicate(svc)
    row = run(svc.duplicate_report("en"))["items"][0]
    assert row["merged"]["name"] == "Dark Magician" and row["merged"]["shown_name"] == "Local DM"
    assert row["differences"]["name"]["local_edit_shown"] == "Local DM"


def test_overlay_edits_of_a_dropped_printing_move_to_the_kept_one(svc):
    base = _raw_duplicate(svc)
    kept = base["card_sets"][0]
    twin = {**kept, "variant_id": "twin-1"}
    svc._cards_cache.clear()
    raw = svc._read_db_file("en")
    raw[-1]["card_sets"].append(twin)
    svc._save_json_file(svc._get_db_file("en"), raw)
    svc._cards_cache.clear()
    run(svc.load_card_database("en"))
    op = {"op": "edit", "match": {"set_code": kept["set_code"], "set_rarity": kept["set_rarity"]},
          "data": {"cardmarket_url": "https://example.test/c"}}
    svc.overlay.update("en", lambda doc: doc["cards"].setdefault("2", {}).setdefault("variants", {})
                       .__setitem__("twin-1", op))
    overlay_before = svc.overlay.language("en")["cards"]["2"]
    result = run(svc.merge_duplicate_passcodes("en"))
    assert result["overlay_printing_edits"]["2"] == [
        {"variant_id": "twin-1", "kept_variant_id": kept["variant_id"], "op": "edit", "action": "moved"}]
    variants = svc.overlay.language("en")["cards"]["2"]["variants"]
    assert "twin-1" not in variants and variants[kept["variant_id"]] == op
    assert run(svc.undo_duplicate_merge(language="en"))["restored"] == 1
    assert svc.overlay.language("en")["cards"]["2"] == overlay_before


def test_delete_of_a_duplicate_is_a_conflict(api):
    _with_duplicate(api.svc)
    response = api.client.delete("/api/v1/db/cards/2", headers=_h(api.keys["admin"]))
    assert response.status_code == 409 and "merge" in response.json()["detail"]
