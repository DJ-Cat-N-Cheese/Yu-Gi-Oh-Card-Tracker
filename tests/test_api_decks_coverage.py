"""Deck and deck-folder routes added for #571."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.api_coverage_helpers import client, env, history  # noqa: F401

from src.core.models import Collection
from src.services import deck_import_service
from src.core.models import Deck


def _create(client, name="Dragons", folder="main", main=(1, 1, 2), extra=(), side=()):
    r = client.post("/api/v1/decks", json={"name": name, "folder": folder, "main": list(main),
                                           "extra": list(extra), "side": list(side)})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_get_save_and_list_nested(client, env):
    body = _create(client, folder="Tournament/2026")
    assert body["folder"] == "Tournament/2026" and body["filename"] == "Dragons.ydk"
    assert body["main"] == [1, 1, 2]
    assert client.post("/api/v1/decks", json={"name": "Dragons", "folder": "Tournament/2026"}).status_code == 409

    r = client.get("/api/v1/decks/Dragons", params={"folder": "Tournament/2026"})
    assert r.status_code == 200 and r.json()["main"] == [1, 1, 2]
    r = client.put("/api/v1/decks/Dragons.ydk", params={"folder": "Tournament/2026"},
                   json={"main": [2], "extra": [], "side": [1001, 9999]})
    assert r.status_code == 200 and r.json()["unknown_card_ids"] == [9999]

    listing = client.get("/api/v1/decks", params={"folder": "Tournament"}).json()
    assert [d["key"] for d in listing] == ["Tournament/2026/Dragons.ydk"]
    tree = client.get("/api/v1/decks/tree").json()
    assert [n["path"] for n in tree] == ["main", "Tournament"]
    assert tree[1]["children"][0]["path"] == "Tournament/2026" and tree[1]["total_count"] == 1
    assert {e["action"] for e in history("deck", "Tournament/2026/Dragons.ydk")} >= {"create", "update"}


@pytest.mark.parametrize("name,folder", [
    ("../evil", "main"), ("x", "../.."), ("x", "a/../../b"), ("x", "%2e%2e/x"), ("..%2fevil", "main"),
    ("x", "a\\b"), ("x", "/abs"), ("x", "a/b/c/d/e/f"), ("evil:stream", "main"),
])
def test_deck_paths_reject_traversal(client, env, name, folder):
    r = client.post("/api/v1/decks", json={"name": name, "folder": folder})
    assert r.status_code == 400, (name, folder, r.text)
    r = client.get(f"/api/v1/decks/{name}", params={"folder": folder})
    assert r.status_code in (400, 404)
    assert r.status_code != 200


def test_traversal_in_folder_routes(client, env):
    for path in ("../x", "..", "a/../../x", "%2e%2e%2fx"):
        assert client.post("/api/v1/deck-folders", json={"path": path}).status_code == 400
        assert client.post("/api/v1/deck-folders/rename", json={"path": "a", "new_path": path}).status_code in (400, 404)
        assert client.delete("/api/v1/deck-folders", params={"path": path}).status_code == 400
        assert client.post("/api/v1/decks/x/move", json={"destination_folder": path}).status_code == 400


def test_metadata_rename_move_duplicate_delete(client, env):
    _create(client)
    r = client.patch("/api/v1/decks/Dragons/metadata", json={
        "favorite": True, "tags": ["Meta", "meta", "Fun"], "notes": "Go first", "format_label": "TCG",
        "cover_card_id": 2})
    assert r.status_code == 200, r.text
    meta = r.json()
    assert meta["favorite"] and meta["notes"] == "Go first" and meta["format_label"] == "TCG"
    assert meta["cover_card_id"] == 2 and len(meta["tags"]) == 2
    assert client.patch("/api/v1/decks/Dragons/metadata", json={"favorite": True}).json()["favorite"] is True
    assert client.patch("/api/v1/decks/Nope/metadata", json={"favorite": True}).status_code == 404

    r = client.post("/api/v1/decks/Dragons/rename", json={"new_name": "Blue Eyes"})
    assert r.status_code == 200 and r.json()["filename"] == "Blue Eyes.ydk"
    assert r.json()["metadata"]["favorite"] is True  # metadata follows the rename
    assert client.post("/api/v1/deck-folders", json={"path": "Casual"}).status_code == 201
    assert client.post("/api/v1/deck-folders", json={"path": "Casual"}).status_code == 409
    r = client.post("/api/v1/decks/Blue Eyes/move", json={"destination_folder": "Casual"})
    assert r.status_code == 200 and r.json()["folder"] == "Casual"
    r = client.post("/api/v1/decks/Blue Eyes/duplicate", params={"folder": "Casual"}, json={})
    assert r.status_code == 201 and r.json()["filename"] == "Blue Eyes (Copy).ydk"
    assert client.delete("/api/v1/decks/Blue Eyes", params={"folder": "Casual"}).status_code == 200
    assert client.get("/api/v1/decks/Blue Eyes", params={"folder": "Casual"}).status_code == 404
    assert client.delete("/api/v1/decks/Blue Eyes", params={"folder": "Casual"}).status_code == 404
    deleted = next(e for e in history("deck", "Casual/Blue Eyes.ydk") if e["action"] == "delete")
    assert deleted["before"]["main"] == [1, 1, 2]


def test_folder_style_rename_delete(client, env):
    assert client.post("/api/v1/deck-folders", json={"path": "A/B", "color": "red"}).status_code == 201
    _create(client, folder="A/B")
    r = client.patch("/api/v1/deck-folders", json={"path": "A/B", "icon": "star"})
    assert r.status_code == 200 and r.json()["icon"] == "star" and r.json()["color"] == "red"
    assert client.patch("/api/v1/deck-folders", json={"path": "Nope", "icon": "x"}).status_code == 404
    r = client.post("/api/v1/deck-folders/rename", json={"path": "A", "new_path": "C"})
    assert r.status_code == 200 and r.json()["path"] == "C"
    assert client.get("/api/v1/decks/Dragons", params={"folder": "C/B"}).status_code == 200
    r = client.delete("/api/v1/deck-folders", params={"path": "C"})
    assert r.status_code == 200 and r.json()["moved"] == [{"from": "C/B/Dragons.ydk", "to": "main/Dragons.ydk"}]
    assert client.get("/api/v1/decks/Dragons").status_code == 200
    assert client.delete("/api/v1/deck-folders", params={"path": "main"}).status_code == 400


def test_import_ydk_and_url(client, env, monkeypatch):
    ydk = "#created by someone\n#main\n1\n1\n2\n#extra\n!side\n1001\n"
    r = client.post("/api/v1/decks/import", json={"ydk": ydk, "name": "Imported", "folder": "Imports"})
    assert r.status_code == 201 and r.json()["main"] == [1, 1, 2] and r.json()["side"] == [1001]
    assert client.post("/api/v1/decks/import", json={"ydk": ydk, "name": "Imported", "folder": "Imports"}).status_code == 409
    assert client.post("/api/v1/decks/import", json={"ydk": ydk, "name": "Imported", "folder": "Imports",
                                                     "overwrite": True}).status_code == 201
    assert client.post("/api/v1/decks/import", json={"ydk": "#main\n"}).status_code == 400
    assert client.post("/api/v1/decks/import", json={}).status_code == 400
    assert history("deck", "Imports/Imported.ydk")[0]["action"] == "import"

    async def fake_fetch(url):
        assert url == "https://ygoprodeck.com/deck/blue-eyes-123"
        return Deck(name="Blue-Eyes: Chaos/Max", main=[1, 2], extra=[], side=[])

    monkeypatch.setattr("src.api.routes_decks.fetch_ygoprodeck_deck", fake_fetch)
    r = client.post("/api/v1/decks/import", json={"url": "https://ygoprodeck.com/deck/blue-eyes-123"})
    assert r.status_code == 201, r.text
    assert r.json()["filename"] == "Blue-Eyes ChaosMax.ydk"
    for bad in ("https://evil.test/ygoprodeck.com/deck/x", "http://ygoprodeck.com.evil.test/deck/x",
                "file:///etc/passwd", "https://user@ygoprodeck.com/deck/x", "https://ygoprodeck.com/card/x",
                "https://ygoprodeck.com:8443/deck/x"):
        assert client.post("/api/v1/decks/import", json={"url": bad}).status_code == 400, bad


def test_validate_ygoprodeck_url():
    assert deck_import_service.validate_ygoprodeck_url("https://www.ygoprodeck.com/deck/x-1") == "https://www.ygoprodeck.com/deck/x-1"
    with pytest.raises(ValueError):
        deck_import_service.validate_ygoprodeck_url("https://ygoprodeck.com.evil/deck/x")


def test_ownership_and_exports(client, env):
    col = Collection(name="Main")
    env.pm.save_collection(col, "main.json")
    client.post("/api/v1/collections/main.json/cards",
                json={"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 1})
    # 1001 is an alternate art of card 1.
    _create(client, main=(1, 1001, 2, 3), side=(2,))
    r = client.get("/api/v1/decks/Dragons/ownership", params={"collection": "main.json"})
    assert r.status_code == 200
    body = r.json()
    lines = {line["card_id"]: line for line in body["cards"]}
    assert lines[1]["needed"] == 2 and lines[1]["owned"] == 1 and lines[1]["missing"] == 1
    assert lines[2]["needed"] == 2 and lines[2]["sections"] == {"main": 1, "side": 1}
    assert body["total_needed"] == 5 and body["total_missing"] == 4 and body["complete"] is False
    assert client.get("/api/v1/decks/Dragons/ownership", params={"collection": "../x.json"}).status_code == 400
    assert client.get("/api/v1/decks/Dragons/ownership", params={"collection": "nope.json"}).status_code == 404

    ydk = client.get("/api/v1/decks/Dragons/export", params={"format": "ydk"})
    assert ydk.text.splitlines()[:3] == ["#created by OpenYugi", "#main", "1"]
    assert "attachment" in ydk.headers["content-disposition"]
    missing_ydk = client.get("/api/v1/decks/Dragons/export",
                             params={"format": "ydk", "scope": "missing", "collection": "main.json"}).text
    assert missing_ydk.split("#extra")[0].split() == ["#created", "by", "OpenYugi", "#main", "1001", "2", "3"]
    wants = client.get("/api/v1/decks/Dragons/export",
                       params={"format": "cardmarket", "scope": "missing", "collection": "main.json"}).text
    assert wants.splitlines() == ["1 =HYPERLINK(evil)", "1 Blue-Eyes White Dragon", "2 Dark Magician"]
    csv_text = client.get("/api/v1/decks/Dragons/export", params={"format": "csv"}).text
    assert csv_text.splitlines()[0] == "Card Name,Quantity"
    assert "\"'=HYPERLINK(evil)\",1" in csv_text  # formula injection neutralized
    as_json = client.get("/api/v1/decks/Dragons/export", params={"format": "json"}).json()
    assert {"id": 1, "name": "Blue-Eyes White Dragon", "quantity": 2} in as_json
    assert client.get("/api/v1/decks/Dragons/export", params={"scope": "missing"}).status_code == 400

    listing = client.get("/api/v1/decks", params={"collection": "main.json"}).json()
    assert listing[0]["owned_count"] == 1


def _refused(answer, **current):
    assert answer.status_code == 409, answer.text
    assert answer.json()["code"] == "revision_changed" and answer.json()["current"] == current


def test_details_change_only_while_they_are_as_they_were_seen(client, env):
    _create(client)
    path = "/api/v1/decks/Dragons/metadata"
    seen = {"notes": "", "tags": [], "cover_card_id": None}
    assert client.patch(path, json={"notes": "First", "expected": seen}).status_code == 200
    _refused(client.patch(path, json={"notes": "Second", "tags": ["Late"], "expected": {"notes": ""}}), notes="First")
    assert client.patch(path, json={"tags": ["Fun"], "expected": {"tags": []}}).status_code == 200  # another one was changed
    entry = client.patch(path, json={"favorite": True}).json()
    assert (entry["notes"], entry["tags"]) == ("First", ["Fun"])
    assert client.patch(path, json={"expected": {"notes": "First"}}).status_code == 400


def test_a_folder_changes_only_while_it_is_as_it_was_seen(client, env):
    path, look = "/api/v1/deck-folders", {"path": "A", "color": "#111111", "description": ""}
    assert client.post(path, json=look).status_code == 201
    assert client.patch(path, json={"path": "A", "description": "Mine", "expected": {"description": ""}}).status_code == 200
    _refused(client.patch(path, json={"path": "A", "description": "Late", "expected": {"description": ""}}), description="Mine")
    late = {"path": "A", "new_path": "B", "color": "#222222", "expected": {"color": "#333333"}}
    _refused(client.post(f"{path}/rename", json=late), color="#111111")
    assert "A" in [node["path"] for node in client.get(path).json()]
    renamed = client.post(f"{path}/rename", json={**late, "expected": {"color": "#111111"}}).json()
    assert (renamed["path"], renamed["color"], renamed["description"]) == ("B", "#222222", "Mine")


@pytest.mark.parametrize("body", [{"mian": [2]}, {}, {"bogus": 1}, {"main": [2]}, {"main": [2], "extra": [], "sidee": [1]}])
def test_a_body_that_is_not_understood_leaves_the_deck_alone(client, env, body):
    _create(client, main=(1, 1, 2), side=(1001,))
    before = client.get("/api/v1/decks/Dragons").json()
    r = client.put("/api/v1/decks/Dragons", json=body)
    assert r.status_code == 422, r.text
    assert client.get("/api/v1/decks/Dragons").json() == before


def test_what_get_answers_for_a_deck_can_be_sent_back(client, env):
    _create(client, main=(1, 1, 2), side=(1001,))
    before = client.get("/api/v1/decks/Dragons").json()
    r = client.put("/api/v1/decks/Dragons", json=before)
    assert r.status_code == 200, r.text
    after = client.get("/api/v1/decks/Dragons").json()
    del before["metadata"]["updated_at"], after["metadata"]["updated_at"]  # the file was saved again
    assert after == before
    changed = client.put("/api/v1/decks/Dragons", json={**before, "main": [2], "name": "Other"})
    assert changed.status_code == 200 and changed.json()["main"] == [2] and changed.json()["name"] == "Dragons"
    assert client.put("/api/v1/decks/Dragons", json={**before, "mian": [2]}).status_code == 422


def test_the_missing_list_of_a_replaced_deck_is_named_and_a_new_deck_needs_one(client, env):
    _create(client)
    assert "extra, side" in client.put("/api/v1/decks/Dragons", json={"main": [2]}).text
    assert client.put("/api/v1/decks/New", json={}).status_code == 422
    assert client.get("/api/v1/decks/New").status_code == 404
    made = client.put("/api/v1/decks/New", json={"main": [2]})
    assert made.status_code == 200 and made.json()["extra"] == []


def test_a_new_deck_with_a_misspelled_list_is_refused(client, env):
    assert client.post("/api/v1/decks", json={"name": "Typo", "mian": [2]}).status_code == 422
    assert client.get("/api/v1/decks/Typo").status_code == 404


def test_only_one_of_two_that_create_the_same_folder_gets_it(client, env, monkeypatch):
    from src.api import common

    library = common.deck_library()
    both, create = threading.Barrier(2, timeout=10), library.create_folder

    def together(*args, **kwargs):  # both have seen that there is no such folder yet
        both.wait()
        return create(*args, **kwargs)

    monkeypatch.setattr(library, "create_folder", together)
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda path: client.post("/api/v1/deck-folders", json={"path": path}).status_code, ["Twice", "twice"]))
    assert sorted(codes) == [201, 409]
    assert client.get("/api/v1/decks/tree").json()[1]["path"].casefold() == "twice"


def test_an_import_of_an_empty_file_says_that_it_is_empty(client, env):
    for empty in ("", " \n\n"):
        answer = client.post("/api/v1/decks/import", json={"ydk": empty})
        assert answer.status_code == 400 and "The file is empty." in answer.text, answer.text
    answer = client.post("/api/v1/decks/import", json={"ydk": "Buy sleeves\n"})
    assert "The file has no card numbers in it." in answer.text, answer.text


def test_a_refused_deck_name_is_one_plain_sentence(client, env):
    for name in ("Harbour", "Lantern"):
        assert client.post("/api/v1/decks", json={"name": name, "main": [1]}).status_code == 201
    answer = client.post("/api/v1/decks/Lantern/rename", json={"new_name": "Harbour"})
    assert (answer.status_code, answer.json()["detail"], answer.json()["code"]) == (409, "A deck named Harbour is there already.", "name_taken")
    client.post("/api/v1/deck-folders", json={"path": "Box"})
    assert client.post("/api/v1/decks", json={"name": "Harbour", "folder": "Box", "main": [1]}).status_code == 201
    answer = client.post("/api/v1/decks/Harbour/move", json={"destination_folder": "main"}, params={"folder": "Box"})
    assert answer.json()["detail"] == "A deck named Harbour is already outside the folders.", answer.text
    for path, body in (("/api/v1/decks", {"name": "a/b"}), ("/api/v1/decks/Lantern/rename", {"new_name": "a/b"})):
        answer = client.post(path, json=body)
        assert (answer.status_code, answer.json()["detail"]) == (400, "A deck name cannot have / or \\ or .. in it."), answer.text


def test_a_link_that_cannot_be_fetched_says_so_in_plain_words(client, env, monkeypatch):
    async def fails(url):
        raise OSError("Cannot connect to host ygoprodeck.com:443 ssl:default [None]")

    monkeypatch.setattr("src.api.routes_decks.fetch_ygoprodeck_deck", fails)
    answer = client.post("/api/v1/decks/import", json={"url": "https://ygoprodeck.com/deck/x-1"})
    assert (answer.status_code, answer.json()["detail"]) == (502, "YGOPRODeck did not answer. Try again in a moment.")
