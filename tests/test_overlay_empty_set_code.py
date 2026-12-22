"""#618: printings without a set code migrate, and one language's failure never blocks another."""

import asyncio
import json
from unittest.mock import patch

import pytest

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.core.utils import generate_variant_id
from src.services import catalog_overlay as co
from tests.test_catalog_migration import SETS, _Response

DMG = 38033121
# The real shape found on the owner's database.
STAINLESS = {"set_name": "Stainless Steel Card: Dark Magician Girl", "set_code": "", "set_rarity": "Ultra Rare",
             "set_rarity_code": "(UR)", "set_price": "0.00", "card_image_id": DMG, "cardmarket_url": None}
OTHER_STEEL = {**STAINLESS, "set_name": "Stainless Steel Card: Promo Tin"}


def _dmg(*extra):
    sets = [{"set_name": "Magician's Force", "set_code": "MFC-000", "set_rarity": "Secret Rare", "set_price": "1"}]
    return {"id": DMG, "name": "Dark Magician Girl", "type": "Normal Monster", "frameType": "normal",
            "desc": "Upstream text.", "card_images": [{"id": DMG, "image_url": "u", "image_url_small": "s"}],
            "card_sets": sets + [dict(s) for s in extra]}


def _ids(card):
    for s in card["card_sets"]:
        s.setdefault("card_image_id", card["id"])
        s.setdefault("variant_id", generate_variant_id(card["id"], s["set_code"], s["set_rarity"], card["id"]))
    return card


@pytest.fixture
def make(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    db = tmp_path / "db"
    db.mkdir()
    monkeypatch.setattr(ygo_api, "DB_DIR", str(db))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(db / "sets.json"))

    def build(local, languages=("en",)):
        for language in languages:
            name = "card_db.json" if language == "en" else f"card_db_{language}.json"
            (db / name).write_text(json.dumps(local))
        service = ygo_api.YugiohService()
        service._sets_cache = dict(SETS)
        return service

    yield build
    audit.set_directory(None)


def _migrate(service, upstream, language="en"):
    with patch.object(ygo_api.requests, "get", return_value=_Response(upstream)):
        return asyncio.run(service.migrate_language(language))


def _refresh(service, upstream):
    with patch.object(ygo_api.requests, "get", return_value=_Response(upstream)):
        asyncio.run(service.fetch_card_database("en"))
    service._cards_cache.clear()
    return {c.id: c for c in asyncio.run(service.load_card_database("en"))}


def _steel(card):
    return sorted((s.set_name, s.variant_id) for s in card.card_sets if not s.set_code)


def test_local_printing_without_a_code_migrates_and_survives_refreshes(make):
    """The owner's case: added locally with a random id, unknown upstream."""
    local = _ids(_dmg({**STAINLESS, "variant_id": "b5c813d2-679b-4b20-a813-731ac3f94d2c"},
                      {**OTHER_STEEL, "variant_id": "other-steel"}))
    service = make([local])
    upstream = [_dmg()]
    status = _migrate(service, upstream)
    assert status["status"] == "done"
    ops = service.get_overlay()["languages"]["en"]["cards"][str(DMG)]["variants"]
    assert {vid: op["op"] for vid, op in ops.items()} == {"b5c813d2-679b-4b20-a813-731ac3f94d2c": "add",
                                                            "other-steel": "add"}
    assert service.migration_report("en")["counts"]["variant_adds"] == 2
    # Two code-less printings with the same rarity and artwork stay two printings.
    after = _refresh(service, upstream)
    assert _steel(after[DMG]) == [("Stainless Steel Card: Dark Magician Girl", "b5c813d2-679b-4b20-a813-731ac3f94d2c"),
                                  ("Stainless Steel Card: Promo Tin", "other-steel")]
    assert _steel(_refresh(service, upstream)[DMG]) == _steel(after[DMG])


def test_upstream_printing_without_a_code_matches_by_id_then_set_name(make):
    upstream = [_ids(_dmg(STAINLESS))]
    steel_vid = upstream[0]["card_sets"][1]["variant_id"]
    # Same printing locally under a different id (an older id scheme): matched by set name.
    local = _ids(_dmg({**STAINLESS, "variant_id": "legacy-id"}))
    service = make([local])
    _migrate(service, upstream)
    report = service.migration_report("en")
    assert report["counts"]["possible_deletions"] == 0 and report["counts"]["variant_adds"] == 0
    assert service.get_overlay()["languages"]["en"]["cards"] == {}
    assert steel_vid


def test_missing_code_less_printing_is_a_possible_deletion_that_can_be_applied(make):
    upstream = [_ids(_dmg(STAINLESS))]
    service = make([_ids(_dmg())])
    _migrate(service, upstream)
    rows = service.migration_report("en")["items"]["possible_deletions"]
    assert [(r["kind"], r["set_name"], r["set_code"]) for r in rows] == [("variant", STAINLESS["set_name"], "")]
    asyncio.run(service.resolve_possible_deletions([rows[0]["id"]], "apply", "en"))
    after = _refresh(service, upstream)
    assert _steel(after[DMG]) == [] and [s.set_code for s in after[DMG].card_sets] == ["MFC-000"]


def test_validation_accepts_a_named_code_less_printing_and_keeps_coded_checks():
    good = {"op": "add", "data": {**STAINLESS, "variant_id": "x"}}
    co._validate_variant_op("1", "x", good)
    for bad in ({**STAINLESS, "set_name": ""}, {**STAINLESS, "set_rarity": ""}, {**STAINLESS, "set_code": None}):
        with pytest.raises(co.OverlayError):
            co._validate_variant_op("1", "x", {"op": "add", "data": bad})
    with pytest.raises(co.OverlayError):
        co._validate_variant_op("1", "x", {"op": "delete", "match": {"set_code": "", "set_rarity": "Ultra Rare"}})
    co._validate_variant_op("1", "x", {"op": "delete", "match": {"set_code": "", "set_rarity": "Ultra Rare",
                                                                 "set_name": STAINLESS["set_name"]}})
    # Coded printings keep one identity per code, rarity and artwork, whatever the set name.
    a = co.ApiCardSet(set_name="A", set_code="LOB-001", set_rarity="Common", image_id=1)
    b = co.ApiCardSet(set_name="B", set_code="lob-001", set_rarity="common", image_id=1)
    assert co._variant_key(a) == co._variant_key(b)
    steel = co.ApiCardSet(**{k: v for k, v in STAINLESS.items() if k != "card_image_id"}, image_id=DMG)
    assert co._variant_key(steel) != co._variant_key(co.ApiCardSet(**{**steel.model_dump(), "set_name": "Other"}))


def test_one_failing_language_does_not_block_the_others_and_a_rerun_completes(make, monkeypatch):
    local = _ids(_dmg({**STAINLESS, "variant_id": "b5c813d2-679b-4b20-a813-731ac3f94d2c"}))
    service = make([local], languages=("en", "de", "fr"))
    real = service._migrate_language_sync

    def broken_for_en(language, *args):
        if language == "en":
            raise co.OverlayError("Card 1 variant x: simulated")
        return real(language, *args)

    async def startup():
        with patch.object(ygo_api.requests, "get", return_value=_Response([_dmg()])):
            await service.start_overlay_migration()
            await asyncio.gather(*set(service._migration_tasks.values()))

    monkeypatch.setattr(service, "_migrate_language_sync", broken_for_en)
    asyncio.run(startup())
    en = service.migration_status("en")
    assert en["status"] == "failed" and "simulated" in en["last_error"]
    assert service.migration_status("de")["status"] == "done" and service.migration_status("fr")["status"] == "done"

    monkeypatch.setattr(service, "_migrate_language_sync", real)
    asyncio.run(startup())  # next start: only en is left, and it completes
    assert service.migration_status("en")["status"] == "done"


# --------------------------------------------------------------------------- #620 round 1


def test_values_missing_locally_are_not_field_edits(make):
    """R1-01: null/empty locally while upstream has a value is absence, never pinned."""
    up = {**_dmg(), "def": 1700, "atk": 2000, "typeline": ["Spellcaster", "Normal"], "archetype": "Dark Magician"}
    local = _ids({**_dmg(), "def": None, "atk": 2000, "typeline": [], "archetype": None, "desc": "My text."})
    service = make([local])
    _migrate(service, [up])
    assert service.get_overlay()["languages"]["en"]["cards"][str(DMG)]["fields"] == {"desc": "My text."}
    assert set(service.migration_report("en")["items"]["field_edits"][0]["fields"]) == {"desc"}
    card = _refresh(service, [up])[DMG]
    assert (card.def_, card.typeline, card.archetype, card.desc) == (1700, ["Spellcaster", "Normal"],
                                                                     "Dark Magician", "My text.")


def test_null_art_id_matches_default_art_and_art_versions_are_kept_exactly(make):
    """R1-02: a local copy without an art id is the upstream printing; another art id is an
    art version, kept with its id and art (most real local edits are art versions)."""
    up = _ids(_dmg())
    local = _dmg()
    local["card_sets"] = [
        {**local["card_sets"][0], "variant_id": "random-same", "card_image_id": None},
        {**local["card_sets"][0], "variant_id": "art-version", "card_image_id": 38033122},
    ]
    service = make([local])
    _migrate(service, [up])
    report = service.migration_report("en")
    assert report["counts"]["possible_deletions"] == 0
    ops = service.get_overlay()["languages"]["en"]["cards"][str(DMG)]["variants"]
    assert list(ops) == ["art-version"] and ops["art-version"]["op"] == "add"
    assert ops["art-version"]["data"]["card_image_id"] == 38033122
    card = _refresh(service, [up])[DMG]
    assert sorted((s.variant_id, s.image_id) for s in card.card_sets) == [("art-version", 38033122),
                                                                         ("random-same", DMG)]


def test_status_is_honest_about_failures(make, monkeypatch):
    """R1-03: 'failed' is not hidden by the defer setting, and a failing manual run is recorded."""
    service = make([_ids(_dmg())])

    def boom(*args):
        raise RuntimeError("disk full")

    monkeypatch.setattr(service, "_migrate_language_sync", boom)
    with pytest.raises(RuntimeError):
        _migrate(service, [_dmg()])  # as POST /api/v1/db/overlay/migration runs it
    status = service.migration_status("en")
    assert status["status"] == "failed" and "disk full" in status["last_error"]
    monkeypatch.setenv("OPENYUGI_OVERLAY_MIGRATION", "defer")
    assert service.migration_status("en")["status"] == "failed"


# --------------------------------------------------------------------------- #620 round 2


def test_whitespace_entities_and_old_link_marker_names_are_not_edits(make):
    """R2-01: values equal after normalising follow upstream."""
    up = {**_dmg(), "name": "The Fallen & The Virtuous", "desc": "Draw 1 card. Then discard 1.",
          "linkmarkers": ["Top", "Bottom-Left", "Left"]}
    local = _ids({**_dmg(), "name": "The Fallen &amp; The Virtuous", "desc": "Draw 1 card.\r\n  Then discard 1. ",
                  "linkmarkers": ["Middle-Left", "Top-Center", "Bottom-Left"], "race": "Spellcaster"})
    service = make([local])
    _migrate(service, [{**up, "race": "Fiend"}])
    fields = service.get_overlay()["languages"]["en"]["cards"][str(DMG)]["fields"]
    assert fields == {"race": "Spellcaster"}  # a real difference is still kept
    card = _refresh(service, [{**up, "race": "Fiend"}])[DMG]
    assert (card.name, card.desc, card.linkmarkers) == (up["name"], up["desc"], up["linkmarkers"])


def test_values_emptied_locally_are_listed_in_the_report(make):
    """R2-02: an emptied value is not kept, but the report says so."""
    up = {**_dmg(), "race": "Normal", "archetype": None}
    service = make([_ids({**_dmg(), "race": "", "archetype": None})])
    _migrate(service, [up])
    report = service.migration_report("en")
    assert report["items"]["missing_locally"] == [
        {"card_id": DMG, "name": "Dark Magician Girl", "fields": {"race": {"local": "", "upstream": "Normal"}}}]
    assert report["counts"]["missing_locally"] == 1 and report["needs_review"] == 0
    assert str(DMG) not in service.get_overlay()["languages"]["en"]["cards"]


def test_every_way_to_add_a_printing_without_a_code_gives_the_id_of_the_catalog():  # C1-17
    from src.core.models import ApiCard, Collection, CollectionCard, CollectionVariant
    from src.services.collection_editor import CollectionEditor
    from src.services.importers.resolver import _variant_id_for

    def printing(facts, rarity="Ultra Rare"):
        return {**facts, "set_rarity": rarity, "variant_id": generate_variant_id(DMG, "", rarity, DMG, facts["set_name"])}

    def add(card, collection, rarity="Ultra Rare"):
        CollectionEditor.apply_change(collection, card, "", rarity, "EN", 1, "Near Mint", False, image_id=DMG, mode="ADD")
        return [v.variant_id for v in collection.cards[0].variants]

    raw = _dmg(printing(STAINLESS), printing(OTHER_STEEL, "Secret Rare"))
    card = ApiCard(**raw)
    known = {p.set_rarity: p.variant_id for p in card.card_sets if not p.set_code}
    for rarity, variant_id in known.items():
        assert add(card, Collection(name="C"), rarity) == [variant_id]
        assert next(_variant_id_for(card, p) for p in card.card_sets if not p.set_code and p.set_rarity == rarity) == variant_id
    # What is owned keeps its id, and a second copy joins it.
    old = generate_variant_id(DMG, "", "Ultra Rare", DMG)
    owned = Collection(name="C", cards=[CollectionCard(card_id=DMG, name="x", variants=[
        CollectionVariant(variant_id=old, set_code="", rarity="Ultra Rare", image_id=DMG)])])
    assert add(card, owned) == [old]
    # Two printings fit: nothing is guessed. A printing with a code never depends on the name of its set.
    assert add(ApiCard(**_dmg(printing(STAINLESS), printing(OTHER_STEEL))), Collection(name="C")) == [old]
    assert generate_variant_id(DMG, "MFC-000", "Secret Rare", DMG, "A") == generate_variant_id(DMG, "MFC-000", "Secret Rare", DMG)
