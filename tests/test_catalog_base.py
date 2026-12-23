"""The base card database holds no local edits (#643); sets have real ids (#589, #619)."""

import asyncio
import io
import json
import os
import random
from unittest.mock import patch

import pytest

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.core.utils import generate_variant_id
from src.services import catalog_base, catalog_overlay, catalog_sets
from src.services.catalog_base import CatalogGuardError


def _card(card_id, name, sets, desc="Original text."):
    return {
        "id": card_id, "name": name, "type": "Normal Monster", "frameType": "normal", "desc": desc,
        "card_images": [{"id": card_id, "image_url": "https://example.test/a.jpg",
                         "image_url_small": "https://example.test/s.jpg"}],
        "card_sets": [{"set_name": set_name, "set_code": code, "set_rarity": rarity, "set_price": "1"}
                      for set_name, code, rarity in sets],
    }


UPSTREAM = [
    _card(1, "First Dragon", [("Alpha", "ALP-EN001", "Ultra Rare"), ("Beta", "BET-001", "Ultra Rare")]),
    _card(2, "Second Mage", [("Alpha", "ALP-EN005", "Ultra Rare"), ("Gamma", "GAM-001", "Common")]),
    _card(3, "Third Imp", [("Delta", "DEL-EN071", "Common")]),
]
SETS = [
    {"set_name": "Alpha", "set_code": "ALP", "num_of_cards": 126, "tcg_date": "2002-03-08"},
    {"set_name": "Alpha (Anniversary Edition)", "set_code": "ALP", "num_of_cards": 125, "tcg_date": "2023-04-21"},
    {"set_name": "Beta", "set_code": "BET", "num_of_cards": 50, "tcg_date": "2002-03-29"},
]


class _Response:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return json.loads(json.dumps(self._body))


@pytest.fixture
def svc(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "db" / "sets.json"))
    service = ygo_api.YugiohService()

    def get(url, **_):
        return _Response(SETS if url == ygo_api.SETS_API_URL else {"data": service.upstream})

    service.upstream = UPSTREAM
    monkeypatch.setattr(ygo_api.requests, "get", get)
    run(service.fetch_card_database("en"))
    yield service
    audit.set_directory(None)


def run(coro):
    return asyncio.run(coro)


def _base(service):
    with open(service._get_db_file("en"), encoding="utf-8") as handle:
        return json.load(handle)


def _view(service):
    return {c["id"]: c for c in ygo_api._serialize_cards(run(service.load_card_database("en")))}


def _normal(view):
    """Comparable: every field with its default, printings in a fixed order."""
    cards = {cid: catalog_base._full(ygo_api.ApiCard(**c)) for cid, c in view.items()}
    for card in cards.values():
        card["card_sets"].sort(key=lambda s: s["variant_id"])
    return cards


def _reloaded(service):
    service._cards_cache.clear()
    return _view(service)


def test_a_save_after_a_local_edit_leaves_the_base_unchanged(svc):
    before = _base(svc)
    vid = before[0]["card_sets"][0]["variant_id"]
    run(svc.update_card_fields(1, {"desc": "Mine", "atk": 3000}))
    run(svc.update_card_variant(1, vid, "ALP-EN001", "Secret Rare", 1))
    run(svc.add_card_variant(2, "Promo", "PRO-001", "Common", image_id=2))
    run(svc.delete_card_variant(2, before[1]["card_sets"][1]["variant_id"]))
    run(svc.create_custom_card({"id": 900000001, "name": "House Card", "type": "Spell Card"}))
    run(svc.delete_card(3))
    run(svc.bulk_update_set_prefix("BET", "BET2"))
    run(svc.save_card_database(run(svc.load_card_database())))  # a full save of the view
    assert _base(svc) == before
    shown = _view(svc)
    assert _normal(_reloaded(svc)) == _normal(shown)
    assert shown[1]["desc"] == "Mine" and 3 not in shown and 900000001 in shown
    assert {s["set_code"] for s in shown[1]["card_sets"]} == {"ALP-EN001", "BET2-001"}


def test_the_history_still_records_what_an_edit_did_to_the_card(svc):
    run(svc.update_card_fields(1, {"desc": "Mine"}))
    entry = next(e for e in audit.iter_entries() if e["entity_type"] == "card")
    assert entry["entity_id"] == "1" and entry["before"] == {"desc": "Original text."} and entry["after"] == {"desc": "Mine"}


def test_undo_after_a_save_restores_the_source_value(svc):
    from src.services.catalog_update import apply_items

    item = {"id": "field:en:1:desc", "category": "field", "language": "en", "card_id": 1, "name": "x",
            "field": "desc", "current": "Original text.", "proposed": "New text."}
    done = run(apply_items([item], {}, svc))
    run(svc.save_card_database(run(svc.load_card_database())))
    run(svc.undo_reviewed_update(done["undo"][0]))
    assert _view(svc)[1]["desc"] == _reloaded(svc)[1]["desc"] == _base(svc)[0]["desc"] == "Original text."


def test_forgetting_an_edit_shows_the_source_value_at_once(svc):
    run(svc.update_card_fields(1, {"desc": "Mine"}))
    assert run(svc.forget_card_edits(1))
    assert _view(svc)[1]["desc"] == "Original text."


def test_a_value_outside_the_overlay_reaches_the_base(svc):
    vid = _base(svc)[0]["card_sets"][0]["variant_id"]
    run(svc.update_card_fields(1, {"desc": "Mine"}))
    run(svc.set_variant_cardmarket_url(1, vid, "https://example.test/product"))
    assert _base(svc)[0]["card_sets"][0]["cardmarket_url"] == "https://example.test/product"
    assert _base(svc)[0]["desc"] == "Original text."
    local = run(svc.add_card_variant(1, "Promo", "PRO-001", "Common", image_id=1))
    run(svc.set_variant_cardmarket_url(1, local.variant_id, "https://example.test/local"))
    assert next(s for s in _reloaded(svc)[1]["card_sets"]
                if s["variant_id"] == local.variant_id)["cardmarket_url"] == "https://example.test/local"


def test_several_links_are_written_at_once(svc, monkeypatch):
    first = _base(svc)[0]["card_sets"][0]["variant_id"]
    local = run(svc.add_card_variant(1, "Promo", "PRO-001", "Common", image_id=1)).variant_id
    writes, save = [], svc.save_card_database

    async def counted(*args, **options):
        writes.append(1)
        return await save(*args, **options)

    monkeypatch.setattr(svc, "save_card_database", counted)
    links = [(1, first, "https://example.test/a"), ("1", local, "https://example.test/b"), (1, "nobody", "https://example.test/c")]
    assert run(svc.set_variant_cardmarket_urls(links)) == 2 and len(writes) == 1
    kept = {s["variant_id"]: s.get("cardmarket_url") for s in _reloaded(svc)[1]["card_sets"]}
    assert (kept[first], kept[local]) == ("https://example.test/a", "https://example.test/b")
    assert run(svc.set_variant_cardmarket_urls(links)) == 0 and len(writes) == 1


def _bake(svc):
    """What versions before this fix did: write the view into the base file."""
    svc._save_json_file(svc._get_db_file("en"), ygo_api._serialize_cards(run(svc.load_card_database("en"))))
    svc._cards_cache.clear()


def test_baked_edits_are_reported_and_leave_with_the_next_refresh(svc):
    clean = _base(svc)
    vid = clean[0]["card_sets"][0]["variant_id"]
    run(svc.update_card_fields(1, {"desc": "Mine"}))
    run(svc.update_card_variant(1, vid, "ALP-EN001", "Secret Rare", 1))
    run(svc.add_card_variant(2, "Promo", "PRO-001", "Common", image_id=2))
    run(svc.create_custom_card({"id": 900000001, "name": "House Card", "type": "Spell Card"}))
    run(svc.bulk_update_set_prefix("BET", "BET2"))
    assert run(svc.baked_edits())["total"] == 0
    shown = _normal(_view(svc))
    _bake(svc)
    kinds = {i["kind"] for i in run(svc.baked_edits())["items"]}
    assert kinds == {"field", "variant_edit", "variant_add", "card"}
    assert _normal(_view(svc)) == shown  # the overlay hides the damage

    run(svc.fetch_card_database())
    assert run(svc.baked_edits())["total"] == 0
    assert _normal({c["id"]: c for c in _base(svc)}) == _normal({c["id"]: c for c in clean})
    assert _normal(_view(svc)) == _normal(_reloaded(svc)) == shown


def test_a_refresh_that_would_lose_something_writes_nothing(svc, monkeypatch):
    before = _base(svc)
    vid = before[0]["card_sets"][0]["variant_id"]
    real = svc._merge_database_data

    def broken(local, api):
        merged = real(local, api)
        merged[0].card_sets = [s for s in merged[0].card_sets if s.variant_id != vid]
        return merged

    monkeypatch.setattr(svc, "_merge_database_data", broken)
    with pytest.raises(CatalogGuardError, match="ALP-EN001"):
        run(svc.fetch_card_database())
    assert _base(svc) == before and vid in {s["variant_id"] for s in _view(svc)[1]["card_sets"]}
    assert any(e["action"] == "refresh_failed" for e in audit.iter_entries())


def test_guard_covers_cards_printings_and_local_edits():
    before = ygo_api.parse_cards_data([{**c, "card_sets": [{**s, "variant_id": f"{c['id']}-{i}"} for i, s in
                                                           enumerate(c["card_sets"])]} for c in UPSTREAM])
    lang = catalog_overlay.empty_language()
    catalog_base.check_view(before, before, lang)
    changed = [c.model_copy(deep=True) for c in before]
    changed[0].card_sets[0].set_rarity = "Common"
    changed.pop()
    lang["cards"] = {"1": {"fields": {"desc": "Mine"}}, "2": {"deleted": True}}
    with pytest.raises(CatalogGuardError) as exc:
        catalog_base.check_view(before, changed, lang)
    text = "; ".join(exc.value.problems)
    for part in ("card 3", "would become", "local edit of desc", "deleted locally"):
        assert part in text


def test_a_printing_added_after_a_rename_or_set_deletion_keeps_its_code(svc):
    run(svc.bulk_update_set_prefix("BET", "BTA"))
    run(svc.bulk_delete_set("GAM"))
    run(svc.add_card_variant(1, "Beta", "BET-002", "Common", image_id=1))
    run(svc.add_card_variant(2, "Gamma", "GAM-002", "Common", image_id=2))
    shown = _reloaded(svc)
    assert {s["set_code"] for s in shown[1]["card_sets"]} == {"ALP-EN001", "BTA-001", "BET-002"}
    assert {s["set_code"] for s in shown[2]["card_sets"]} == {"ALP-EN005", "GAM-002"}


@pytest.mark.parametrize("seed", range(24))
def test_random_edits_never_reach_the_base_and_survive_refreshes(svc, seed):
    """Any mix of edits, saves, reloads and refreshes: the base stays what upstream says and the view stays
    what the owner sees."""
    rng = random.Random(seed)
    clean = {c["id"]: c for c in _base(svc)}
    held = {}  # printings a collection could refer to
    for step in range(25):
        view = _view(svc)
        for card in view.values():
            for s in card["card_sets"]:
                held[(card["id"], s["variant_id"])] = True
        cid = rng.choice(sorted(view))
        sets = view[cid]["card_sets"]
        action = rng.choice(["field", "edit", "add", "delete", "save", "reload", "refresh", "rename"])
        if action == "field":
            run(svc.update_card_fields(cid, {rng.choice(["desc", "name", "race"]): f"v{step}"}))
        elif action == "edit" and sets:
            s = rng.choice(sets)
            try:
                run(svc.update_card_variant(cid, s["variant_id"], s["set_code"], rng.choice(["Rare", "Common"]), cid))
            except ygo_api.VariantConflict:
                pass
        elif action == "add":
            run(svc.add_card_variant(cid, "Promo", f"PRO-{rng.randint(1, 4):03d}", "Common", image_id=cid))
        elif action == "delete" and len(sets) > 1:
            gone = rng.choice(sets)["variant_id"]
            run(svc.delete_card_variant(cid, gone))
            held.pop((cid, gone), None)
        elif action == "save":
            run(svc.save_card_database(run(svc.load_card_database())))
        elif action == "reload":
            svc._cards_cache.clear()
        elif action == "refresh":
            run(svc.fetch_card_database())
        elif action == "rename":
            prefixes = sorted({s["set_code"].split("-")[0] for c in view.values() for s in c["card_sets"]})
            run(svc.bulk_update_set_prefix(rng.choice(prefixes), f"R{step}"))
        assert {c["id"]: c for c in _base(svc)} == clean, action
        now = _normal(_view(svc))
        assert now == _normal(_reloaded(svc)), action
        shown = {(c["id"], s["variant_id"]) for c in now.values() for s in c["card_sets"]}
        assert set(held) <= shown, action


# --------------------------------------------------------------------------- sets


def test_sets_with_a_shared_prefix_are_all_listed_and_told_apart(svc):
    svc.upstream = UPSTREAM + [_card(4, "Reprint", [("Alpha (Anniversary Edition)", "ALP-EN001", "Ultra Rare")])]
    run(svc.fetch_card_database())
    run(svc.fetch_all_sets(force_refresh=True))
    sets = {s["name"]: s for s in run(svc.get_all_sets_info())}
    assert len(sets) == 3 and sets["Alpha"]["primary"] and not sets["Alpha (Anniversary Edition)"]["primary"]
    cards = lambda ref: {c.id for c in run(svc.get_set_cards(ref))}  # noqa: E731
    assert cards("ALP") == {1, 2, 4}  # a prefix alone still means every set that uses it
    assert cards(sets["Alpha"]["id"]) == {1, 2} and cards(sets["Alpha (Anniversary Edition)"]["id"]) == {4}
    assert run(svc.get_set_info("ALP"))["name"] == "Alpha"
    assert run(svc.get_set_info(sets["Alpha (Anniversary Edition)"]["id"]))["date"] == "2023-04-21"
    assert run(svc.get_set_counts_by_id())[sets["Alpha"]["id"]] == 2


def test_a_prefix_rename_moves_the_set_and_survives_a_set_list_refresh(svc):
    run(svc.fetch_all_sets())
    ids = {s["name"]: s["id"] for s in run(svc.get_all_sets_info())}
    seen = {e["id"] for e in audit.iter_entries()}
    run(svc.bulk_update_set_prefix("BET", "BTA"))
    with open(ygo_api.SETS_FILE, encoding="utf-8") as handle:
        stored = json.load(handle)
    assert "BET" not in stored and stored["BTA"]["name"] == "Beta" and stored["BTA"]["date"] == "2002-03-29"
    assert {e["entity_id"] for e in audit.iter_entries()
            if e["entity_type"] == "catalog_set" and e["id"] not in seen} == {"BET", "BTA"}
    run(svc.fetch_all_sets(force_refresh=True))
    assert run(svc.get_set_info("BTA"))["name"] == "Beta" and run(svc.get_set_info("BET")) is None
    assert {s["name"]: s["id"] for s in run(svc.get_all_sets_info())} == ids
    fresh = ygo_api.YugiohService()  # after a restart
    assert run(fresh.get_set_name_by_code("BTA-001")) == "Beta"


def test_set_ids_survive_upstream_renames_and_missing_sets():
    first = catalog_sets.merge({}, [{"name": "Alpha", "code": "A", "date": "2020-01-01"},
                                    {"name": "Alpha 2", "code": "A", "date": "2021-01-01"}])
    ids = {e["name"]: sid for sid, e in first.items()}
    second = catalog_sets.merge(first, [{"name": "Alpha Prime", "code": "A", "date": "2020-01-01"}])
    assert second[ids["Alpha"]]["name"] == "Alpha Prime" and second[ids["Alpha"]]["names"] == ["Alpha"]
    assert ids["Alpha 2"] in second  # not listed any more, still here
    ambiguous = catalog_sets.merge(first, [{"name": "Other", "code": "A", "date": "2020-01-01"},
                                           {"name": "Alpha", "code": "A", "date": "2020-01-01"}])
    assert len(ambiguous) == 3


def test_an_existing_prefix_index_becomes_the_first_registry(svc):
    os.path.exists(ygo_api.set_registry_path()) and os.remove(ygo_api.set_registry_path())
    svc._save_json_file(ygo_api.SETS_FILE, {"ALP": {"name": "Alpha", "code": "ALP", "image": None,
                                                    "date": "2002-03-08", "count": 126}})
    fresh = ygo_api.YugiohService()
    assert [s["name"] for s in run(fresh.get_all_sets_info())] == ["Alpha"]
    run(fresh.fetch_all_sets(force_refresh=True))
    assert len(run(fresh.get_all_sets_info())) == 3


def test_codeless_printings_of_two_sets_get_two_ids(svc):
    assert generate_variant_id(1, "ALP-EN001", "Rare", 1) == generate_variant_id(1, "ALP-EN001", "Rare", 1, "Alpha")
    svc.upstream = UPSTREAM + [_card(5, "Steel", [("Promo One", "", "Ultra Rare"), ("Promo Two", "", "Ultra Rare")])]
    run(svc.fetch_card_database())
    first = {s["variant_id"] for s in _view(svc)[5]["card_sets"]}
    assert len(first) == 2
    run(svc.fetch_card_database())  # and keeps both, with the same ids, on every refresh
    assert {s["variant_id"] for s in _view(svc)[5]["card_sets"]} == first


def test_a_question_about_an_unknown_printing_loads_no_catalog(svc):
    """A loaded catalog stays in memory, so asking for nonsense must not load one."""
    known = _base(svc)[0]["card_sets"][0]["variant_id"]
    svc._cards_cache.clear()
    assert svc.may_hold_printing("en", known) and not svc.may_hold_printing("en", "x") and not svc.may_hold_printing("de", known)
    added = run(svc.add_card_variant(1, "Promo", "PRO-001", "Common", image_id=1))
    svc._cards_cache.clear()
    assert svc.may_hold_printing("en", added.variant_id)  # a local edit, only in the overlay
    with open(svc._get_db_file("en"), "w", encoding="utf-8") as handle:
        json.dump([{**UPSTREAM[0]}], handle)
    assert svc.may_hold_printing("en", known)  # an old file without ids: they are given when it is loaded
    assert svc._cards_cache == {}


def test_a_refresh_writes_only_what_changed_to_the_history(svc):
    changed = [dict(c) for c in UPSTREAM]
    changed[1] = {**changed[1], "desc": "New text."}
    svc.upstream = changed
    for loaded in (True, False):
        if not loaded:
            svc._cards_cache.clear()
            svc.upstream = UPSTREAM
        run(svc.fetch_card_database("en"))
        entry = next(e for e in audit.iter_entries() if e["entity_type"] == "card")
        assert entry["entity_id"] == "2"
        assert entry["after"] == {"desc": "New text." if loaded else "Original text."}


@pytest.mark.parametrize("text", ['[]', ' [ ] ', '[1, {"a": "],["} ,3]', '{"data": [{"id": 1}], "meta": {"x": [1]}}',
                                  '{"meta": 1, "data": [{"id": "\\u2605"}, 2]}', 'null', '[12, 345, true,"\\u2605"]'])
@pytest.mark.parametrize("part", [1, 2, 3, 7, 1000])
def test_a_list_read_piece_by_piece_is_the_same(text, part, monkeypatch):
    monkeypatch.setattr(catalog_base, "PART", part)
    value = json.loads(text)
    assert list(catalog_base.json_items(io.BytesIO(text.encode()))) == ((value["data"] if isinstance(value, dict) else value) or [])


@pytest.mark.parametrize("text", ['', '[1, 2', '[1 2]', '[1,]', '[1]]', '{"data": [1]', '{"data": [1], "x"}', '[1, {"a": ]'])
@pytest.mark.parametrize("part", [1, 3, 1000])
def test_a_damaged_list_is_never_taken_as_whole(text, part, monkeypatch):
    monkeypatch.setattr(catalog_base, "PART", part)
    with pytest.raises(ValueError):
        list(catalog_base.json_items(io.BytesIO(text.encode())))


def test_the_history_gets_whole_records_only_of_cards_that_changed_beyond_their_price():
    def cards(*raws):
        return ygo_api.parse_cards_data([{"type": "Effect Monster", "frameType": "effect", "desc": "", **raw} for raw in raws])

    def one(rarity, price):
        return [{"set_name": "S", "set_code": "S-EN001", "set_rarity": rarity, "variant_id": "v", "set_price": price}]

    before = cards({"id": 1, "name": "Same"}, {"id": 2, "name": "Priced", "card_sets": one("Common", "1")},
                   {"id": 3, "name": "Rarer", "card_sets": one("Common", "1")}, {"id": 4, "name": "Twice"},
                   {"id": 4, "name": "Twice, other"}, {"id": 5, "name": "Gone"})
    after = cards({"id": 1, "name": "Same"}, {"id": 2, "name": "Priced", "card_sets": one("Common", "2")},
                  {"id": 3, "name": "Rarer", "card_sets": one("Rare", "1")}, {"id": 4, "name": "Twice"}, {"id": 6, "name": "New"})
    old, new = catalog_base.changed_cards(before, after)
    assert [c["id"] for c in old] == [2, 3, 4, 4, 5] and [c["id"] for c in new] == [2, 3, 4, 6]
    assert old[0] == {"id": 2, "name": "Priced", "card_prices": 0} and new[0]["card_prices"] == 1
    assert old[1]["card_sets"][0]["set_rarity"] == "Common" and new[1]["card_sets"][0]["set_rarity"] == "Rare"


def test_a_name_with_html_signs_in_the_set_list_is_read_as_text():
    before = {"A~alphas-deck": {"id": "A~alphas-deck", "code": "A", "name": "Alpha&apos;s Deck", "date": "2020-01-01", "names": []}}
    after = catalog_sets.merge(before, [{"name": "Alpha&apos;s Deck", "code": "A", "date": "2020-01-01"}])
    assert {sid: entry["name"] for sid, entry in after.items()} == {"A~alphas-deck": "Alpha's Deck"}


def test_a_new_list_with_another_main_set_leaves_every_set_its_picture(svc, tmp_path, monkeypatch):
    from src.services.image_manager import image_manager

    data = os.path.dirname(os.path.dirname(os.path.abspath(ygo_api.SETS_FILE)))
    monkeypatch.setattr(image_manager, "sets_dir", os.path.join(data, "sets"))
    os.makedirs(image_manager.sets_dir)

    def rows(one, two):
        return [{"set_name": name, "set_code": "ZZZ", "num_of_cards": count, "tcg_date": "2020-01-01"} for name, count in (("One", one), ("Two", two))]

    run(svc.store_set_list(rows(5, 4)))
    one, two = (next(entry["id"] for entry in svc._all_sets if entry["name"] == name) for name in ("One", "Two"))
    with open(image_manager.get_set_image_path("ZZZ"), "wb") as handle:  # an earlier version loaded it
        handle.write(b"One")
    later = type(svc)()  # the app starts again, and the next list says that the other set is larger
    later.overlay = svc.overlay
    run(later.store_set_list(rows(5, 6)))
    assert next(entry["id"] for entry in later._all_sets if entry["code"] == "ZZZ" and entry["primary"]) == two
    assert open(image_manager.get_set_image_path(one), "rb").read() == b"One"
    assert not os.path.exists(image_manager.get_set_image_path(two)) and not os.path.exists(image_manager.get_set_image_path("ZZZ"))
