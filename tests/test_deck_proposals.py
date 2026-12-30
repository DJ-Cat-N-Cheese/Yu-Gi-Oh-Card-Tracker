"""Whole new decks an assistant proposes, and the copies that are free for them."""

import json
import os

import pytest

from src.api.auth import Principal, get_principal
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.services.backup_service import _belongs_together, iter_data_files
from src.services.deck_proposals import FILENAME, MAX_DECIDED, MAX_OPEN
from tests.api_coverage_helpers import client, env, history  # noqa: F401

PROPOSALS = "/api/v1/deck-proposals"


def propose(client, main=(1, 1, 2), status=201, **more):
    answer = client.post(PROPOSALS, json={"name": "Wave", "asked": "A deck I can build", "reason": "All of it is owned", "main": list(main), **more})
    assert answer.status_code == status, answer.text
    return answer.json()["proposals"][0] if status == 201 else answer.json()


def decide(client, one, what, status=200, **body):
    answer = client.post(f"{PROPOSALS}/{one['id']}/{what}", json=body)
    assert answer.status_code == status, answer.text
    return answer.json()


def names(client):
    return sorted(f"{deck['folder']}/{deck['display_name']}" for deck in client.get("/api/v1/decks").json())


def test_it_is_no_deck_before_a_person_takes_it(client):
    one = propose(client)
    assert (one["state"], one["deck"], one["main"], one["asked"]) == ("open", None, [1, 1, 2], "A deck I can build")
    assert names(client) == []
    client.post("/api/v1/deck-folders", json={"path": "Shop"})
    done = decide(client, one, "apply", name="Tide", folder="Shop")
    assert names(client) == ["Shop/Tide"] and done["deck"]["main"] == [1, 1, 2]
    assert done["proposals"][0]["state"] == "applied" and done["proposals"][0]["deck"] == {"folder": "Shop", "filename": "Tide.ydk"}
    decide(client, one, "apply", status=409)
    assert decide(client, one, "undo")["proposals"][0]["state"] == "open"
    assert names(client) == []
    decide(client, one, "undo", status=409)
    decide(client, {"id": "../x"}, "undo", status=404)
    decide(client, {"id": "0" * 32}, "undo", status=404)


def test_it_never_replaces_a_deck(client):
    client.post("/api/v1/decks", json={"name": "Wave", "main": [2]})
    one = propose(client)
    decide(client, one, "apply", status=409, name="wave")
    decide(client, one, "apply", status=400, name="../wave")
    assert client.get(PROPOSALS).json()["proposals"][0]["state"] == "open"
    decide(client, one, "apply")
    assert len(names(client)) == 2 and client.get("/api/v1/decks/Wave").json()["main"] == [2]


@pytest.mark.parametrize("change", [
    lambda c: c.put("/api/v1/decks/Wave", json={"main": [1], "extra": [], "side": []}),
    lambda c: c.patch("/api/v1/decks/Wave/metadata", json={"notes": "mine"}),
    lambda c: c.delete("/api/v1/decks/Wave"),
])
def test_a_deck_that_was_worked_on_is_not_taken_back(client, change):
    one = propose(client)
    decide(client, one, "apply")
    assert client.get(PROPOSALS).json()["proposals"][0]["problem"] is None
    assert change(client).status_code == 200
    before = names(client)
    assert client.get(PROPOSALS).json()["proposals"][0]["problem"]
    assert decide(client, one, "undo", status=409)["detail"]
    assert names(client) == before


def test_a_deck_with_another_name_is_found_and_an_undo_from_the_history_counts(client):
    one = propose(client)
    decide(client, one, "apply")
    client.post("/api/v1/deck-folders", json={"path": "Shop"})
    client.post("/api/v1/decks/Wave/rename", json={"new_name": "Other"})
    client.post("/api/v1/decks/Other/move", json={"destination_folder": "Shop"})
    assert client.get(PROPOSALS).json()["proposals"][0]["deck"] == {"folder": "Shop", "filename": "Other.ydk"}
    assert decide(client, one, "undo")["proposals"][0]["state"] == "open"
    assert names(client) == []
    decide(client, one, "apply")
    event = client.get("/api/v1/history/events").json()["events"][0]["id"]
    way = client.get(f"/api/v1/history/events/{event}").json()["undo"]
    assert way["possible"] and client.post("/api/v1/undo", json={"operation_id": way["operation_id"]}).status_code == 200
    [row] = client.get(PROPOSALS).json()["proposals"]
    assert (row["state"], row["deck"], names(client)) == ("open", None, [])
    decide(client, one, "undo", status=409)


def test_dismissing_can_be_undone_and_each_decision_is_one_event(client):
    one = propose(client)
    assert decide(client, one, "dismiss")["proposals"][0]["state"] == "dismissed"
    assert decide(client, one, "undo")["proposals"][0]["state"] == "open"
    decide(client, one, "apply")
    events = client.get("/api/v1/history/events").json()["events"]
    assert events[0]["entries"] == 2 and "Wave" in events[0]["summary"]
    decide(client, one, "undo")
    events = client.get("/api/v1/history/events").json()["events"]
    assert events[0]["kind"] == "undo" and events[1]["undone"]


@pytest.mark.parametrize("wrong, says", [
    ({"main": []}, "no cards"), ({"main": [77]}, "does not know 77"), ({"main": [1, 1, 1, 1001]}, "4 Blue-Eyes White Dragon"),
    ({"main": [1], "extra": [2]}, "does not belong in the Extra Deck"),
])
def test_cards_no_deck_may_have_are_named(client, wrong, says):
    assert says in str(propose(client, status=400, **wrong))
    assert client.get(PROPOSALS).json()["proposals"] == []


def test_limits_and_plain_text(client, env):
    propose(client, status=422, reason="x" * 401)
    propose(client, status=422, name="x" * 121)
    one = propose(client, name="<b>\u202eWave</b>/..\n", reason="a\u200bb")
    assert (one["name"], one["reason"]) == ("<b>Wave</b>/..", "ab")
    assert decide(client, one, "apply")["deck"]["name"] and len(names(client)) == 1
    assert propose(client, [1])["id"] == propose(client, [1])["id"]  # the same again
    path = os.path.join(env.pm.decks_dir, FILENAME)
    rows = json.load(open(path))["proposals"]
    row = next(row for row in rows if row.get("state") is None)
    many = [{**row, "id": f"{at:032x}"} for at in range(MAX_OPEN)]
    old = [{**row, "id": f"{at + 100:032x}", "state": "dismissed", "decided_at": float(at)} for at in range(MAX_DECIDED + 5)]
    json.dump({"version": 1, "proposals": many + old}, open(path, "w"))
    assert "10 is the most" in propose(client, [2], status=409)["detail"]
    decide(client, many[0], "dismiss")
    states = [one["state"] for one in client.get(PROPOSALS).json()["proposals"]]
    assert (states.count("open"), states.count("dismissed")) == (MAX_OPEN - 1, MAX_DECIDED)


def test_a_damaged_file_is_kept_and_costs_only_what_is_damaged(client, env):
    one = propose(client)
    path = os.path.join(env.pm.decks_dir, FILENAME)
    data = json.load(open(path))
    json.dump({**data, "proposals": [*data["proposals"], {"id": 3}]}, open(path, "w"))
    assert [row["id"] for row in client.get(PROPOSALS).json()["proposals"]] == [one["id"]]
    open(path, "w").write("{")
    assert client.get(PROPOSALS).json()["proposals"] == []
    assert len([name for name in os.listdir(env.pm.decks_dir) if "damaged" in name]) == 2


def test_a_full_disk_changes_nothing(client, env, monkeypatch):
    one = propose(client)
    with monkeypatch.context() as patch:
        patch.setattr(type(env.pm), "_atomic_write_text", lambda *_a, **_k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(OSError):
            decide(client, one, "apply")
    assert names(client) == [] and client.get(PROPOSALS).json()["proposals"][0]["state"] == "open"


def test_rights_backup_and_history(client, env):
    client.app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="reader", scope="read")
    propose(client, status=403)
    assert client.get(PROPOSALS).status_code == 200
    client.app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="writer", scope="write")
    propose(client)
    saved = [rel for rel, _path in iter_data_files(str(env.tmp), include_images=False)]
    assert f"decks/{FILENAME}" in saved and _belongs_together(f"decks/{FILENAME}")
    assert [entry["summary"] for entry in history("deck_proposal")] == ["Proposed a new deck Wave"]


def test_free_copies(client, env):
    def owned(card_id, name, quantity):
        return CollectionCard(card_id=card_id, name=name, variants=[CollectionVariant(
            variant_id=f"v{card_id}", set_code="LOB-001", rarity="Common", image_id=card_id, entries=[CollectionEntry(quantity=quantity)])])

    env.pm.save_collection(Collection(name="Main", cards=[owned(1, "Blue-Eyes White Dragon", 3), owned(2, "Dark Magician", 1)]), "main.json")
    client.post("/api/v1/decks", json={"name": "A", "main": [1001, 2]})  # 1001: another artwork of card 1
    client.post("/api/v1/decks", json={"name": "B", "main": [1], "side": [2]})

    def copies(**more):
        answer = client.get("/api/v1/deck-copies", params={"collection": "main.json", **more})
        assert answer.status_code == 200, answer.text
        return {row["card_id"]: (row["owned"], row["in_decks"], row["free"]) for row in answer.json()["cards"]}

    assert copies() == {1: (3, 2, 1), 2: (1, 2, 0)}
    assert copies(deck="B") == {1: (3, 1, 2), 2: (1, 1, 0)}
    assert copies(only_free=True) == {1: (3, 2, 1)} and copies(q="magic") == {2: (1, 2, 0)}
    assert copies(card_id=[1001, 3]) == {1: (3, 2, 1), 3: (0, 0, 0)}
    assert copies(limit=1) == {1: (3, 2, 1)} and copies(limit=1, offset=1) == {2: (1, 2, 0)}
    assert client.get("/api/v1/deck-copies", params={"collection": "main.json", "deck": "Gone"}).status_code == 404
    assert client.get("/api/v1/deck-copies", params={"collection": "none.json"}).status_code == 404


def test_a_deck_that_was_made_of_it_comes_back_when_the_undo_is_undone(client):
    one = propose(client)
    decide(client, one, "apply")
    event = client.get("/api/v1/history/events").json()["events"][0]["id"]
    way = client.get(f"/api/v1/history/events/{event}").json()["undo"]["operation_id"]
    undone = client.post("/api/v1/undo", json={"operation_id": way}).json()["operation_id"]
    assert client.get(PROPOSALS).json()["proposals"][0]["state"] == "open" and names(client) == []
    assert client.post("/api/v1/undo", json={"operation_id": undone}).status_code == 200
    [row] = client.get(PROPOSALS).json()["proposals"]
    assert (row["state"], row["deck"]) == ("applied", {"folder": "main", "filename": "Wave.ydk"}) and names(client) == ["main/Wave"]
    assert decide(client, one, "undo")["proposals"][0]["state"] == "open" and names(client) == []
