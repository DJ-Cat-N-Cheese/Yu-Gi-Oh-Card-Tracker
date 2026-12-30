"""A set code corrected by hand is shown on what names that printing, and nothing is rewritten (#687)."""

import asyncio
import json

import pytest

import src.services.ygo_api as ygo_api
from src.api import common
from src.core.models import ApiCardSet, Collection
from src.core.utils import generate_variant_id
from src.services import catalog_overlay, printing_names
from src.services.app_data import collection_columns
from src.services.collection_editor import CollectionEditor
from tests.api_coverage_helpers import client, env, make_card  # noqa: F401
from src.web import live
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


def answering(messages):
    async def app(scope, receive, send):
        for message in messages:
            if isinstance(message, BaseException):
                raise message
            await send(message)
    return app


def through(path, messages):
    """What leaves the layer, message by message."""
    sent = []

    async def send(message):
        sent.append(message)

    asyncio.run(printing_names.ShownNames(answering(messages))({"type": "http", "path": path}, None, send))
    return sent


def answer(extra=b""):
    body = json.dumps({"card_id": 1, "variants": [{"variant_id": EN, "set_code": "ALP-EN001", "rarity": RARITY, "image_id": 1001}]}).encode() + extra
    start = {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json"), (b"etag", b'"abc"'),
                                                                     (b"content-length", str(len(body)).encode())]}
    return [start, {"type": "http.response.body", "body": body}]


def test_without_a_correction_every_message_passes_as_it_is(catalog):
    messages = [answer()[0], {"type": "http.response.body", "body": b'{"variant', "more_body": True},
                {"type": "http.response.body", "body": b'_id": 1}'}]
    sent = through("/api/v1/collections/main.json", messages)
    assert len(sent) == 3 and all(one is other for one, other in zip(sent, messages))


@pytest.mark.parametrize("path, changed", [
    ("/api/v1/collections/x/history.json", True), ("/api/v1/collections/a/export.json", True), ("/api/v1/collections/db", True),
    ("/api/v1/collections/main.json/storage/a/export", True), ("/api/v1/collections/updates.json/cards", True), ("/api/v1/scan/session", True),
    ("/api/v1/db/cards/1", False), ("/api/v1/app/catalog/3/printings", False), ("/api/v1/collections/main.json/export", False),
    ("/api/v1/collections/main.json/compact", False), ("/api/v1/history", False), ("/api/v1/updates", False), ("/api/v1/backup/export", False)])
def test_the_route_decides_and_not_a_name_in_the_address(catalog, path, changed):
    correct(catalog, set_code="ALP-EN011")
    assert (b"ALP-EN011" in through(path, answer())[-1]["body"]) is changed


def test_a_changed_answer_has_a_tag_of_its_own_that_still_names_the_revision(catalog):
    correct(catalog, set_code="ALP-EN011")
    start = through("/api/v1/collections/main.json", answer())[0]
    etag = dict(start["headers"])[b"etag"].decode()
    assert etag == f'"abc~{printing_names.version()}"' and common._Revision(etag, None).expected == ["abc"]


def test_an_answer_that_breaks_off_keeps_its_error_and_sends_nothing_half(catalog):
    correct(catalog, set_code="ALP-EN011")
    start, body = answer()
    for error in (RuntimeError("gone"), asyncio.CancelledError()):
        with pytest.raises(type(error)):
            through("/api/v1/collections/main.json", [start, {**body, "more_body": True}, error])
    by_path = {"type": "http.response.pathsend", "path": "somewhere"}
    assert through("/api/v1/collections/main.json", [start, by_path]) == [start, by_path]


def test_the_live_channel_tells_the_same_code_as_the_page(catalog):
    correct(catalog, set_code="ALP-EN011")
    channel = live.Channel()
    stack = {"card_id": 1, "variant_id": EN, "set_code": "ALP-EN001", "rarity": RARITY, "image_id": 1001}
    channel.publish("collection:main.json", "changed", {"changed": [stack]})
    events, _ = channel.read(0, ["collection"])
    assert json.loads(events[0].text)["data"]["changed"][0]["set_code"] == "ALP-EN011" and stack["set_code"] == "ALP-EN001"


def test_a_download_is_as_stored_whatever_its_route(catalog):
    """A recovery file, say."""
    correct(catalog, set_code="ALP-EN011")
    start, body = answer()
    start["headers"].append((b"content-disposition", b'attachment; filename="kept.json"'))
    sent = through("/api/v1/recovery/kept/file", [start, body])
    assert sent[0] is start and sent[1] is body


def test_an_added_printing_counts_only_once_its_code_was_corrected(catalog):
    added = ApiCardSet(variant_id="own", set_name="Alpha", set_code="ALP-EN050", set_rarity=RARITY, card_image_id=1001)
    document = {}
    catalog_overlay.record_variant_add(document, 1, added)
    write = lambda: (catalog / "overlay.json").write_text(json.dumps({"schema_version": 1, "languages": {"en": document}}))
    for kept in catalog.glob("overlay.*"):
        kept.unlink()
    write()
    assert not printing_names.index()
    catalog_overlay.record_variant_edit(document, 1, added, added.model_copy(update={"set_price": "1.00"}))
    write()
    assert not printing_names.index()
    catalog_overlay.record_variant_edit(document, 1, added, added.model_copy(update={"set_code": "ALP-EN051"}))
    write()
    assert printing_names.shown(1, "own", "ALP-EN050", RARITY)[0] == "ALP-EN051"


def test_a_waiting_scan_without_an_id_of_its_own_shows_the_new_code(catalog):
    """A scan line is often saved under the id that its details make."""
    correct(catalog, set_code="ALP-EN011")
    line = {"card_id": 1, "variant_id": None, "set_code": "ALP-EN001", "rarity": RARITY, "image_id": 1001}
    assert printing_names._rewrite({"items": [line]}, None, printing_names.index())
    assert line["set_code"] == "ALP-EN011" and line["variant_id"] is None


def test_a_correction_is_news_for_everything_that_shows_a_code():
    channel = live.Channel()
    channel._history_entry({"entity_type": "catalog_overlay"})
    channel._tell_areas()
    events, _ = channel.read(0, ["changes"])
    assert {"app", "collections", "purchases", "scan", "review", "sealed"} <= set(json.loads(events[0].text)["data"]["areas"])
