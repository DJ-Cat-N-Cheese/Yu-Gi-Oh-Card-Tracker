"""Collection routes added for #571: details, rename, export, entry edits, moves, batches."""

import pytest

from src.api import common
from tests.api_coverage_helpers import client, env, history, make_card  # noqa: F401

from src.core.models import Collection, StorageDefinition


def _seed(env, name="main.json", storages=("Binder A", "Box B")):
    col = Collection(name="Main", storage_definitions=[StorageDefinition(name=s) for s in storages])
    env.pm.save_collection(col, name)


def _add(client, qty=3, storage=None, filename="main.json"):
    body = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": qty, "storage_location": storage}
    assert client.post(f"/api/v1/collections/{filename}/cards", json=body).status_code == 201


REF = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare"}


def _entries(env, filename="main.json"):
    col = env.pm.load_collection(filename)
    return [(e.storage_location, e.condition, e.quantity, e.purchase_price)
            for c in col.cards for v in c.variants for e in v.entries]


def test_update_details_and_rename_keep_history_linked(client, env):
    _seed(env)
    _add(client)
    r = client.patch("/api/v1/collections/main.json", json={"description": "My binder"})
    assert r.status_code == 200 and r.json()["description"] == "My binder"
    assert client.patch("/api/v1/collections/main.json", json={}).status_code == 400

    r = client.post("/api/v1/collections/main.json/rename", json={"new_name": "Binder"})
    assert r.status_code == 200 and r.json()["name"] == "Binder"
    assert env.pm.list_collections() == ["Binder.json"]
    # The undo log moved with the file.
    assert client.get("/api/v1/collections/Binder.json/changelog").json()
    # Both ids show the rename, sharing one correlation id.
    new_ids = history("collection", "Binder.json")
    old_ids = history("collection", "main.json")
    rename_new = next(e for e in new_ids if e["action"] == "rename")
    rename_old = next(e for e in old_ids if e["action"] == "rename")
    assert rename_new["correlation_id"] == rename_old["correlation_id"]
    assert rename_new["before"]["filename"] == "main.json" and rename_new["after"]["filename"] == "Binder.json"


def test_rename_conflicts_and_traversal(client, env):
    _seed(env)
    _seed(env, "other.json")
    assert client.post("/api/v1/collections/main.json/rename", json={"new_name": "other"}).status_code == 409
    assert client.post("/api/v1/collections/missing.json/rename", json={"new_name": "x"}).status_code == 404
    for bad in ("../evil", "a/b", "..%2fevil", "%2e%2e%2fx"):
        r = client.post("/api/v1/collections/main.json/rename", json={"new_name": bad})
        assert r.status_code == 400, bad
    assert sorted(env.pm.list_collections()) == ["main.json", "other.json"]


def test_traversal_in_collection_path_is_rejected(client, env):
    for path in ("..%2Fconfig.json", "%2e%2e%2fconfig.json", "..%5Cconfig.json", "%252e%252e%252fconfig.json"):
        for method, suffix in (("GET", "/export"), ("PATCH", "/entries"), ("POST", "/batch"), ("GET", "/storage")):
            r = client.request(method, f"/api/v1/collections/{path}{suffix}", json={})
            assert r.status_code in (400, 404, 422), (path, suffix, r.status_code)
            assert r.status_code != 200


def test_export_is_complete_json(client, env):
    _seed(env)
    _add(client)
    r = client.get("/api/v1/collections/main.json/export")
    body = r.json()
    assert body["schema_version"] == 1 and body["filename"] == "main.json"
    assert body["collection"]["cards"][0]["variants"][0]["entries"][0]["quantity"] == 3
    assert [s["name"] for s in body["collection"]["storage_definitions"]] == ["Binder A", "Box B"]
    r = client.get("/api/v1/collections/main.json/export?download=true")
    assert "attachment" in r.headers["content-disposition"]


def test_edit_entry_fields_and_merge(client, env):
    _seed(env)
    _add(client, qty=2)
    _add(client, qty=1, storage="Binder A")
    r = client.patch("/api/v1/collections/main.json/entries", json={
        "entry": REF, "changes": {"purchase_price": 4.5, "purchase_date": "2026-12-01"}})
    assert r.status_code == 200
    assert (None, "Near Mint", 2, 4.5) in _entries(env)

    # Moving the unassigned stack into Binder A merges it with the stack there.
    r = client.patch("/api/v1/collections/main.json/entries", json={
        "entry": REF, "changes": {"storage_location": "Binder A", "condition": "Near Mint"}})
    assert r.status_code == 200
    assert _entries(env) == [("Binder A", "Near Mint", 3, 4.5)]

    r = client.patch("/api/v1/collections/main.json/entries", json={
        "entry": {**REF, "storage_location": "Binder A"}, "changes": {"condition": "Played", "first_edition": True}})
    assert r.status_code == 200
    assert _entries(env) == [("Binder A", "Played", 3, 4.5)]

    # Errors leave the file untouched.
    before = _entries(env)
    for changes, code in (({"storage_location": "Nowhere"}, 422), ({"condition": "Shiny"}, 422),
                          ({"quantity": None}, 400), ({}, 400)):
        r = client.patch("/api/v1/collections/main.json/entries", json={
            "entry": {**REF, "storage_location": "Binder A", "condition": "Played", "first_edition": True},
            "changes": changes})
        assert r.status_code == code, (changes, r.text)
    assert _entries(env) == before

    r = client.patch("/api/v1/collections/main.json/entries", json={
        "entry": {**REF, "storage_location": "Binder A", "condition": "Played", "first_edition": True},
        "changes": {"quantity": 0}})
    assert r.status_code == 200 and r.json()["cards"] == []
    assert client.patch("/api/v1/collections/main.json/entries",
                        json={"entry": REF, "changes": {"quantity": 1}}).status_code == 404


def test_move_entry_between_storages_is_audited_as_move(client, env):
    _seed(env)
    _add(client, qty=3, storage="Binder A")
    r = client.post("/api/v1/collections/main.json/entries/move", json={
        "entry": {**REF, "storage_location": "Binder A"}, "to_storage": "Box B", "quantity": 2})
    assert r.status_code == 200
    assert sorted(_entries(env), key=str) == sorted([("Binder A", "Near Mint", 1, None), ("Box B", "Near Mint", 2, None)], key=str)
    assert history("collection", "main.json")[0]["action"] == "move"
    too_many = client.post("/api/v1/collections/main.json/entries/move", json={
        "entry": {**REF, "storage_location": "Binder A"}, "to_storage": "Box B", "quantity": 5})
    assert too_many.status_code == 400
    unknown = client.post("/api/v1/collections/main.json/entries/move", json={
        "entry": {**REF, "storage_location": "Binder A"}, "to_storage": "Nowhere"})
    assert unknown.status_code == 422
    to_unassigned = client.post("/api/v1/collections/main.json/entries/move", json={
        "entry": {**REF, "storage_location": "Binder A"}, "to_storage": None})
    assert to_unassigned.status_code == 200


def test_batch_is_all_or_nothing_and_one_correlated_change(client, env):
    _seed(env)
    ops = [
        {"op": "add", "card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 2, "purchase_price": 3.0},
        {"op": "add", "card_id": 2, "set_code": "SDY-006", "rarity": "Ultra Rare", "quantity": 1, "storage_location": "Box B"},
        {"op": "move", "entry": REF, "to_storage": "Binder A", "quantity": 1},
        {"op": "edit", "entry": {**REF, "storage_location": "Binder A"}, "changes": {"language": "DE"}},
        {"op": "remove", "entry": {"card_id": 2, "set_code": "SDY-006", "rarity": "Ultra Rare", "storage_location": "Box B"}},
    ]
    r = client.post("/api/v1/collections/main.json/batch", json={"operations": ops, "description": "Agent sort"})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 5
    col = env.pm.load_collection("main.json")
    assert [c.card_id for c in col.cards] == [1]
    entries = {(e.storage_location, e.language): e.quantity for e in col.cards[0].variants[0].entries}
    assert entries == {(None, "EN"): 1, ("Binder A", "DE"): 1}
    changes = [e for e in history("collection", "main.json") if e["action"] in ("update", "move")]
    assert len({e["correlation_id"] for e in changes}) == 1
    log = client.get("/api/v1/collections/main.json/changelog").json()
    assert log[-1]["type"] == "batch" and log[-1]["description"] == "Agent sort"

    before = env.pm.load_collection("main.json").model_dump()
    bad = [ops[0], {"op": "remove", "entry": {"card_id": 99, "set_code": "X", "rarity": "Y"}}]
    r = client.post("/api/v1/collections/main.json/batch", json={"operations": bad})
    assert r.status_code == 404 and "operations" not in r.json()["detail"] and r.json()["detail"].startswith("Card 99 (X): ")
    assert env.pm.load_collection("main.json").model_dump() == before
    r = client.post("/api/v1/collections/main.json/batch", json={"operations": [
        {"op": "add", "card_id": 404, "set_code": "X", "rarity": "Y", "quantity": 1}]})
    assert r.status_code == 404
    assert client.post("/api/v1/collections/main.json/batch", json={"operations": []}).status_code == 422


def test_a_batch_for_the_collection_of_an_earlier_change_never_lands_in_another_one(env, client):
    _seed(env)
    path, add = "/api/v1/collections/{}.json/batch?response=summary", {"op": "add", "card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 1}
    change = client.post(path.format("main"), json={"operations": [add]}).json()["undo_id"]
    common.changelog_manager.undo_change("main.json", int(change.split("#")[1]))
    assert client.post(path.format("main"), json={"operations": [add], "of_change": change}).status_code == 200  # also if it was undone
    assert client.post("/api/v1/collections/main.json/rename", json={"new_name": "Kept"}).status_code == 200
    assert client.post("/api/v1/collections", json={"name": "main"}).status_code == 201
    refused = client.post(path.format("main"), json={"operations": [add], "of_change": change})
    assert refused.status_code == 409 and env.pm.load_collection("main.json").cards == []
    assert client.post(path.format("Kept"), json={"operations": [add], "of_change": change}).status_code == 200


def test_adds_need_an_existing_storage_location(client, env):
    """R1-05 / D2: copies only go into a storage location that exists; 422 names it."""
    _seed(env)
    body = {**REF, "quantity": 1, "storage_location": "Shoebox"}
    r = client.post("/api/v1/collections/main.json/cards", json=body)
    assert r.status_code == 422 and "'Shoebox'" in r.json()["detail"]
    r = client.patch("/api/v1/collections/main.json/cards/1", json=body)
    assert r.status_code == 422 and "'Shoebox'" in r.json()["detail"]
    for op in ("add", "set"):
        r = client.post("/api/v1/collections/main.json/batch", json={"operations": [{"op": op, **body}]})
        assert r.status_code == 422 and " (LOB-001, Shoebox): " in r.json()["detail"] and "'Shoebox'" in r.json()["detail"]
    assert _entries(env) == []
    _add(client, qty=1, storage="Box B")
    _add(client, qty=1, storage=None)  # unassigned is fine


def test_language_and_purchase_date_are_validated(client, env):
    """R1-05 / D2: language is a code the UI knows; purchase_date is an ISO date."""
    _seed(env)
    bad_lang = client.post("/api/v1/collections/main.json/cards", json={**REF, "quantity": 1, "language": "<b>x</b>"})
    assert bad_lang.status_code == 422 and "language must be one of" in bad_lang.text
    ok = client.post("/api/v1/collections/main.json/cards", json={**REF, "quantity": 1, "language": "de"})
    assert ok.status_code == 201
    assert env.pm.load_collection("main.json").cards[0].variants[0].entries[0].language == "DE"
    ref = {**REF, "language": "DE"}
    bad_date = client.patch("/api/v1/collections/main.json/entries", json={"entry": ref, "changes": {"purchase_date": "soon"}})
    assert bad_date.status_code == 422 and "ISO date" in bad_date.text
    bad_batch = client.post("/api/v1/collections/main.json/batch", json={"operations": [
        {"op": "add", **REF, "quantity": 1, "purchase_date": "31/12/2026"}]})
    assert bad_batch.status_code == 422
    good = client.patch("/api/v1/collections/main.json/entries", json={"entry": ref, "changes": {"purchase_date": "2026-12-01"}})
    assert good.status_code == 200, good.text


def test_rename_moves_every_page_selection_to_the_new_file(client, env):
    """Found in the R1-02 browser check: the storage page fell back to another collection."""
    from src.api.routes_collections import UI_STATE_COLLECTION_KEYS

    _seed(env)
    env.pm.save_ui_state({key: "main.json" for key in UI_STATE_COLLECTION_KEYS})
    assert client.post("/api/v1/collections/main.json/rename", json={"new_name": "binder.json"}).status_code == 200
    state = env.pm.load_ui_state()
    assert {state[key] for key in UI_STATE_COLLECTION_KEYS} == {"binder.json"}
    assert "storage_selected_file" in UI_STATE_COLLECTION_KEYS


def test_a_downloaded_export_names_its_revision(client, env):
    _seed(env)
    url = "/api/v1/collections/main.json"
    download = client.get(f"{url}/export?download=true")
    assert "attachment" in download.headers["content-disposition"]
    assert download.headers["etag"] == client.get(f"{url}/export").headers["etag"] == client.get(url).headers["etag"]


def test_a_change_based_on_an_outdated_revision_is_refused(client, env):
    """``ETag`` / ``If-Match``: a client can never overwrite what it has not seen."""
    _seed(env)
    url = "/api/v1/collections/main.json"
    seen = client.get(url).headers["etag"]
    card = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 1}
    added = client.post(f"{url}/cards", json=card, headers={"If-Match": seen})
    assert added.status_code == 201 and added.headers["etag"] == client.get(url).headers["etag"] != seen

    before = env.pm.load_collection("main.json").model_dump()
    old = {"If-Match": seen}
    refused = [
        client.post(f"{url}/cards", json=card, headers=old),
        client.patch(f"{url}/cards/1", json={**card, "quantity": 9}, headers=old),
        client.delete(f"{url}/cards/1", headers=old),
        client.patch(f"{url}/entries", json={"entry": REF, "changes": {"language": "DE"}}, headers=old),
        client.post(f"{url}/entries/move", json={"entry": REF, "to_storage": "Box B"}, headers=old),
        client.post(f"{url}/batch", json={"operations": [{"op": "add", **card}]}, headers=old),
        client.patch(url, json={"name": "Other"}, headers=old),
        client.post(f"{url}/rename", json={"new_name": "Other"}, headers=old),
        client.post(f"{url}/storage", json={"name": "New"}, headers=old),
        client.delete(f"{url}/storage/Box%20B", headers=old),
        client.delete(url, headers=old),
    ]
    assert [r.status_code for r in refused] == [412] * len(refused), [r.text for r in refused]
    assert {r.headers["etag"] for r in refused} == {added.headers["etag"]}
    assert env.pm.load_collection("main.json").model_dump() == before

    # A change by a page counts as well; without the header everything works as before.
    page = env.pm.load_collection("main.json")
    page.description = "edited in the browser"
    env.pm.save_collection(page, "main.json")
    assert client.post(f"{url}/cards", json=card, headers={"If-Match": added.headers["etag"]}).status_code == 412
    for headers in ({"If-Match": client.get(url).headers["etag"]}, {}, {"If-Match": "*"}):
        assert client.post(f"{url}/cards", json=card, headers=headers).status_code == 201


# ----------------------------------------------------------------------------- codes typed without letters (K2-02)


@pytest.fixture
def lettered(client, env, monkeypatch):
    """The catalog has DS11-EN012, and OLD-012 only without letters."""
    card = make_card(1, "Test Dragon", set_code="DS11-EN012")
    card.card_sets.append(card.card_sets[0].model_copy(update={"set_code": "OLD-012"}))

    async def cards(language="en"):
        return [card]

    monkeypatch.setattr(common.ygo_service, "load_card_database", cards)
    monkeypatch.setattr(common.ygo_service, "_cards_cache", {})
    _seed(env)
    return client


def _codes(env):
    return [(v.set_code, e.language, e.quantity) for c in env.pm.load_collection("main.json").cards for v in c.variants for e in v.entries]


NEW = {"card_id": 1, "rarity": "Ultra Rare", "quantity": 1}
CARDS_URL = "/api/v1/collections/main.json/cards"


@pytest.mark.parametrize("typed, language, more, stored", [
    ("DS11-012", "DE", {}, "DS11-DE012"), ("DS11-012", "EN", {}, "DS11-EN012"), ("ds11-012", "DE", {}, "DS11-DE012"),
    ("DS11-012", "DE", {"exact_code": True}, "DS11-012"), ("OLD-012", "DE", {}, "OLD-012"), ("ZZ99-012", "DE", {"not_in_catalog": True}, "ZZ99-012"),
    ("DS11-FR012", "DE", {}, "DS11-FR012")])
@pytest.mark.parametrize("way", ["add", "set", "batch"])
def test_a_code_without_letters_means_the_printing_the_catalog_has_with_them(lettered, env, way, typed, language, more, stored):
    body = {**NEW, "set_code": typed, "language": language, **more}
    if way == "batch":
        answer = lettered.post("/api/v1/collections/main.json/batch", json={"operations": [{"op": "add", **body}]})
    else:
        answer = lettered.post(CARDS_URL, json=body) if way == "add" else lettered.patch(f"{CARDS_URL}/1", json=body)
    assert answer.status_code in (200, 201), answer.text
    assert _codes(env) == [(stored, language, 1)]
    other = stored == "DS11-FR012"  # a French code on a German copy is stored, and said (#737)
    assert [stored in text for text in answer.json()["warnings"]] == ([True] if stored != typed or other else [])


def _send(client, way, body):
    if way.startswith("batch"):
        return client.post("/api/v1/collections/main.json/batch", json={"operations": [{"op": way.split()[1], **body}]})
    return client.post(CARDS_URL, json=body) if way == "add" else client.patch(f"{CARDS_URL}/1", json=body)


@pytest.mark.parametrize("way", ["add", "set", "batch add", "batch set"])
def test_a_printing_nobody_knows_is_refused_unless_it_is_meant(lettered, env, way):
    """#609"""
    for code, rarity in (("NOPE-EN999", "Ultra Rare"), ("DS11-EN012", "Starlight Rare"), ("DS11-EN021", "Ultra Rare")):
        body = {**NEW, "set_code": code, "rarity": rarity}
        refused = _send(lettered, way, body)
        assert refused.status_code == 422 and refused.json()["code"] == "unknown_printing", refused.text
        assert refused.json()["field"] == ("operations.0" if "batch" in way else "set_code")
        assert f"no {code} ({rarity})" in refused.json()["detail"] and "DS11-EN012 (Ultra Rare)" in refused.json()["detail"]
        assert {"set_code": "OLD-012", "rarity": "Ultra Rare"} in refused.json()["current"]["printings"]
        assert _codes(env) == []
    for known in ({"set_code": "DS11-EN012"}, {"set_code": "ds11-fr012", "rarity": "ultra rare", "language": "FR"}, {"set_code": "OLD-012", "rarity": "UR"}):
        answer = _send(lettered, way, {**NEW, **known})
        assert answer.status_code in (200, 201) and answer.json()["warnings"] == [], answer.text
    meant = _send(lettered, way, {**NEW, "set_code": "NOPE-EN999", "not_in_catalog": True})
    assert meant.status_code in (200, 201) and ("NOPE-EN999", "EN", 1) in _codes(env)


def test_copies_of_an_unknown_printing_can_still_be_changed(lettered, env):
    url, odd = "/api/v1/collections/main.json", {**NEW, "set_code": "NOPE-EN999", "language": "EN"}
    assert _send(lettered, "add", {**odd, "quantity": 5, "not_in_catalog": True}).status_code == 201
    entry = {"card_id": 1, "set_code": "NOPE-EN999", "rarity": "Ultra Rare"}
    for answer in (_send(lettered, "add", odd), _send(lettered, "set", {**odd, "quantity": 7}),  # more of the same
                   lettered.patch(f"{url}/entries", json={"entry": entry, "changes": {"condition": "Played"}, "copies": 1}),
                   lettered.post(f"{url}/entries/move", json={"entry": entry, "to_storage": "Box B", "quantity": 1}),
                   lettered.patch(f"{url}/entries", json={"entry": entry, "changes": {"language": "DE"}, "copies": 1, "printing": {"set_code": "NOPE-DE999", "rarity": "Ultra Rare"}}),
                   lettered.post(f"{url}/batch", json={"operations": [{"op": "remove", "entry": entry, "quantity": 1}]}),
                   _send(lettered, "set", {**odd, "quantity": 0})):
        assert answer.status_code in (200, 201), answer.text
    assert sorted(_codes(env)) == [("NOPE-DE999", "DE", 1), ("NOPE-EN999", "EN", 1), ("NOPE-EN999", "EN", 1)]


def test_a_batch_with_one_unknown_printing_saves_nothing_and_names_it(lettered, env):
    known, nope = ({"op": "add", **NEW, "set_code": code} for code in ("DS11-EN012", "NOPE-EN999"))
    answer = lettered.post("/api/v1/collections/main.json/batch", json={"operations": [known, {**nope, "not_in_catalog": True}, nope]})
    assert answer.status_code == 422 and answer.json()["field"] == "operations.2" and _codes(env) == []


@pytest.mark.parametrize("quantity", [0, 5])
def test_setting_the_number_of_a_code_without_letters_leaves_the_printing_with_letters_alone(lettered, env, quantity):
    assert lettered.post(CARDS_URL, json={**NEW, "set_code": "DS11-012", "language": "DE"}).status_code == 201
    body = {**NEW, "set_code": "DS11-012", "language": "DE", "quantity": quantity}
    alone = lettered.patch(f"{CARDS_URL}/1", json=body)
    batch = lettered.post("/api/v1/collections/main.json/batch", json={"operations": [{"op": "set", **body}]})
    for answer in (alone, batch):
        assert answer.status_code == 409 and "Send DS11-DE012" in answer.json()["detail"]
    assert _codes(env) == [("DS11-DE012", "DE", 1)]
    assert lettered.patch(f"{CARDS_URL}/1", json={**body, "set_code": "DS11-DE012"}).status_code == 200
    assert _codes(env) == ([("DS11-DE012", "DE", quantity)] if quantity else [])


@pytest.mark.parametrize("summary", ["", "?response=summary"])
def test_every_answer_to_a_change_says_that_a_code_was_changed(lettered, env, summary):
    said = lambda answer: any("DS11-012 was stored as DS11-DE012" in one for one in answer.json()["warnings"])  # noqa: E731
    assert said(lettered.post(CARDS_URL + summary, json={**NEW, "set_code": "DS11-012", "language": "DE"}))
    assert lettered.post(CARDS_URL, json={**NEW, "set_code": "OLD-012", "language": "DE"}).status_code == 201
    edit = {"entry": {"card_id": 1, "set_code": "OLD-012", "rarity": "Ultra Rare", "language": "DE"}, "changes": {},
            "printing": {"set_code": "DS11-012", "rarity": "Ultra Rare"}}
    assert said(lettered.patch(f"/api/v1/collections/main.json/entries{summary}", json=edit))
    assert _codes(env) == [("DS11-DE012", "DE", 2)]


def test_a_correction_works_without_the_card_database(lettered, env, monkeypatch):
    assert lettered.post(CARDS_URL, json={**NEW, "set_code": "OLD-012"}).status_code == 201

    async def offline(language="en"):
        raise ConnectionError("offline")

    monkeypatch.setattr(common.ygo_service, "load_card_database", offline)
    edit = {"entry": {"card_id": 1, "set_code": "OLD-012", "rarity": "Ultra Rare"}, "changes": {}, "printing": {"set_code": "DS11-EN012", "rarity": "Ultra Rare"}}
    answer = lettered.patch("/api/v1/collections/main.json/entries", json=edit)
    assert answer.status_code == 200 and "could not be read" in answer.json()["warnings"][0]
    assert _codes(env) == [("DS11-EN012", "EN", 1)]


@pytest.mark.parametrize("batch", [False, True])
def test_correcting_copies_to_an_unknown_printing_is_refused_unless_it_is_meant(lettered, env, batch):
    assert lettered.post(CARDS_URL, json={**NEW, "set_code": "OLD-012"}).json()["warnings"] == []

    def correct(**more):
        edit = {"entry": {"card_id": 1, "set_code": "OLD-012", "rarity": "Ultra Rare"}, "changes": {}, "printing": {"set_code": "NOPE-EN999", "rarity": "Rare", **more}}
        url = "/api/v1/collections/main.json"
        return lettered.post(f"{url}/batch", json={"operations": [{"op": "edit", **edit}]}) if batch else lettered.patch(f"{url}/entries", json=edit)

    refused = correct()
    assert refused.status_code == 422 and refused.json()["code"] == "unknown_printing" and _codes(env) == [("OLD-012", "EN", 1)]
    assert correct(not_in_catalog=True).status_code == 200 and _codes(env) == [("NOPE-EN999", "EN", 1)]


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("exact, stored", [(False, "DS11-DE012"), (True, "DS11-012")])
def test_correcting_a_copy_to_a_code_without_letters(lettered, env, batch, exact, stored):
    assert lettered.post(CARDS_URL, json={**NEW, "set_code": "OLD-012"}).status_code == 201
    edit = {"entry": {"card_id": 1, "set_code": "OLD-012", "rarity": "Ultra Rare"}, "changes": {"language": "DE"},
            "printing": {"set_code": "DS11-012", "rarity": "Ultra Rare", "exact_code": exact}}
    url = "/api/v1/collections/main.json"
    answer = lettered.post(f"{url}/batch", json={"operations": [{"op": "edit", **edit}]}) if batch else lettered.patch(f"{url}/entries", json=edit)
    assert answer.status_code == 200, answer.text
    assert _codes(env) == [(stored, "DE", 1)]


def test_a_copy_that_is_stored_without_letters_is_still_found(lettered, env):
    body = {**NEW, "set_code": "DS11-012", "language": "DE"}
    assert lettered.post(CARDS_URL, json={**body, "exact_code": True}).status_code == 201
    assert lettered.post(CARDS_URL, json=body).status_code == 201
    assert lettered.patch(f"{CARDS_URL}/1", json={**body, "quantity": 5}).status_code == 200
    assert _codes(env) == [("DS11-012", "DE", 5)]


@pytest.mark.parametrize("way", ["add", "set", "batch add", "batch set"])
def test_a_code_of_another_language_than_the_copy_is_said(lettered, env, way):
    """#737: stored as sent, with a hint."""
    answer = _send(lettered, way, {**NEW, "set_code": "DS11-EN012", "language": "DE"})
    assert answer.status_code in (200, 201), answer.text
    assert answer.json()["warnings"] == ["DS11-EN012 is the code of another language (EN, not DE)."]
    assert _codes(env) == [("DS11-EN012", "DE", 1)]
