"""A set code corrected by hand is shown on what names that printing, and nothing is rewritten (#687)."""

import json

import pytest

import src.services.ygo_api as ygo_api
from src.core.models import Collection
from src.core.utils import generate_variant_id
from src.services import printing_names
from src.services.app_data import collection_columns
from src.services.collection_editor import CollectionEditor
from tests.api_coverage_helpers import client, env, make_card  # noqa: F401
from tests.test_api_collections_coverage import _seed

URL = "/api/v1/collections/main.json"
RARITY = "Ultra Rare"
EN = generate_variant_id(1, "ALP-EN001", RARITY, 1001)
DE = generate_variant_id(1, "ALP-DE001", RARITY, 1001)


def correct(folder, **data):
    """As the card catalog notes a correction by hand."""
    match = {"set_code": "ALP-EN001", "set_rarity": RARITY, "card_image_id": 1001, "set_name": "Alpha"}
    cards = {"1": {"variants": {EN: {"op": "edit", "match": match, "data": data}}}} if data else {}
    folder.mkdir(exist_ok=True)
    for kept in folder.glob("overlay.*"):  # as a new overlay: nothing is missing in it
        kept.unlink()
    (folder / "overlay.json").write_text(json.dumps({"schema_version": 1, "languages": {"en": {"cards": cards}}}))


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    folder = tmp_path / "db"
    monkeypatch.setattr(ygo_api, "DB_DIR", str(folder))
    correct(folder)
    return folder


@pytest.mark.parametrize("vid, code, expected", [
    (EN, "ALP-EN001", "ALP-EN011"),
    (EN, "ALP-EN011", "ALP-EN011"),
    (EN, "ALP-DE001", "ALP-DE001"),  # another language: as stored
    (DE, "ALP-DE001", "ALP-DE001"),  # a printing of its own
    (DE, "ALP-EN001", "ALP-EN001"),  # another id, never guessed from the code
])
def test_only_the_printing_with_exactly_this_id_shows_the_new_code(catalog, vid, code, expected):
    correct(catalog, set_code="ALP-EN011")
    assert printing_names.shown(1, vid, code, RARITY, 1001) == (expected, RARITY)


def test_a_corrected_rarity_and_a_renamed_set(catalog):
    correct(catalog, set_rarity="Secret Rare")
    assert printing_names.shown(1, EN, "ALP-EN001", RARITY, 1001) == ("ALP-EN001", "Secret Rare")
    correct(catalog)
    (catalog / "overlay.json").write_text(json.dumps({"schema_version": 1, "languages": {"en": {
        "set_rules": [{"op": "rename", "old": "ALP", "new": "ALX", "at": "2026-01-01T00:00:00Z"}]}}}))
    assert printing_names.shown(1, EN, "ALP-EN001", RARITY, 1001) == ("ALX-EN001", RARITY)
    assert printing_names.shown(1, DE, "ALP-DE001", RARITY, 1001) == ("ALP-DE001", RARITY)


def _stacks(env):
    return [(v.variant_id, v.set_code, sum(e.quantity for e in v.entries)) for c in env.pm.load_collection("main.json").cards for v in c.variants]


def test_every_change_sent_with_the_shown_code_reaches_the_one_stack(client, env, catalog, monkeypatch):
    card = make_card(1, "Test Dragon", set_code="ALP-EN011")
    card.card_sets[0] = card.card_sets[0].model_copy(update={"variant_id": EN, "image_id": 1001})

    async def cards(language="en"):
        return [card]

    from src.api import common

    monkeypatch.setattr(common.ygo_service, "load_card_database", cards)
    monkeypatch.setattr(common.ygo_service, "_cards_cache", {})
    _seed(env)
    owned = {"card_id": 1, "set_code": "ALP-EN001", "rarity": RARITY, "quantity": 2, "image_id": 1001, "variant_id": EN, "not_in_catalog": True}
    assert client.post(f"{URL}/cards", json=owned).status_code == 201
    correct(catalog, set_code="ALP-EN011")

    shown = {"card_id": 1, "set_code": "ALP-EN011", "rarity": RARITY}
    for body in ({**shown, "quantity": 1, "variant_id": EN, "image_id": 1001}, {**shown, "quantity": 1}):
        assert client.post(f"{URL}/cards", json=body).status_code == 201
    assert _stacks(env) == [(EN, "ALP-EN001", 4)]
    move = client.post(f"{URL}/entries/move", json={"entry": shown, "to_storage": "Box B", "quantity": 1})
    assert move.status_code == 200, move.text
    edit = client.patch(f"{URL}/entries", json={"entry": shown, "changes": {"condition": "Played"}, "copies": 1})
    assert edit.status_code == 200, edit.text
    assert _stacks(env) == [(EN, "ALP-EN001", 4)]
    batch = client.post(f"{URL}/batch", json={"operations": [
        {"op": "set", **shown, "quantity": 5, "storage_location": "Box B", "expected_quantity": 1},
        {"op": "remove", "entry": {**shown, "condition": "Played"}, "quantity": 1}]})
    assert batch.status_code == 200, batch.text
    assert _stacks(env) == [(EN, "ALP-EN001", 7)]
    assert client.delete(f"{URL}/cards/1?set_code=ALP-EN011").status_code == 200
    assert _stacks(env) == []


def test_answers_show_the_new_code_and_no_file_is_touched(client, env, catalog):
    client.app.middleware_stack = None
    client.app.add_middleware(printing_names.ShownNames)
    _seed(env)
    body = {"card_id": 1, "set_code": "ALP-EN001", "rarity": RARITY, "quantity": 2, "image_id": 1001, "variant_id": EN, "not_in_catalog": True}
    assert client.post(f"{URL}/cards", json=body).status_code == 201
    files = {p: p.read_bytes() for p in env.tmp.rglob("*.json") if p.parent != catalog}
    for code in ("ALP-EN011", None):  # corrected, then taken back
        correct(catalog, **({"set_code": code} if code else {}))
        expected = code or "ALP-EN001"
        assert client.get(URL).json()["cards"][0]["variants"][0]["set_code"] == expected
        columns = collection_columns("main.json", env.pm.load_collection("main.json"), "r")
        assert columns["entries"]["set_code"] == [expected]
        assert columns.get("former_codes") == ({EN: "ALP-EN001"} if code else None)
        assert {p: p.read_bytes() for p in files} == files


def test_a_scan_or_an_import_of_the_corrected_printing_joins_the_stack(catalog):
    """Both add through the collection editor, with the id and code of the catalog, or with the code alone."""
    api_card = make_card(1, "Test Dragon", set_code="ALP-EN011")
    api_card.card_sets[0] = api_card.card_sets[0].model_copy(update={"variant_id": EN, "image_id": 1001})
    collection = Collection(name="Main")

    def add(code, variant_id=None):
        CollectionEditor.apply_change(collection, api_card, code, RARITY, "EN", 1, "Near Mint", False,
                                      image_id=1001, variant_id=variant_id, mode="ADD")

    add("ALP-EN001", EN)
    correct(catalog, set_code="ALP-EN011")
    add("ALP-EN011", EN)
    add("ALP-EN011")
    assert [(v.variant_id, v.set_code, v.entries[0].quantity) for v in collection.cards[0].variants] == [(EN, "ALP-EN001", 3)]


def test_a_purchase_shows_the_new_code_in_its_words_too(catalog):
    correct(catalog, set_code="ALP-EN011")
    info = {"card_id": 1, "variant_id": EN, "set_code": "ALP-EN001", "rarity": RARITY, "image_id": 1001}
    line = {"label": "Test Dragon ALP-EN001", "item": {"label": "Test Dragon ALP-EN001", "info": info}}
    other = {"label": "Test Dragon ALP-EN001", "item": None}
    answer = {"lines": [line, other]}
    assert printing_names._rewrite(answer, None, printing_names.index())
    assert line["label"] == line["item"]["label"] == "Test Dragon ALP-EN011" and info["set_code"] == "ALP-EN011"
    assert other["label"] == "Test Dragon ALP-EN001"
