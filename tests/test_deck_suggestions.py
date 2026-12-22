"""Suggestions for a deck: stored with it, applied only by a decision, and everything can be taken back."""

import json

import pytest

from src.api import common
from src.api.auth import Principal, get_principal
from src.services.deck_suggestions import MAX_DECIDED, MAX_OPEN
from tests.api_coverage_helpers import client, env, history  # noqa: F401

DECK = "/api/v1/decks/Tide"


@pytest.fixture
def deck(client, env):
    answer = client.post("/api/v1/decks", json={"name": "Tide", "main": [1, 1, 2], "side": [2]})
    assert answer.status_code == 201
    return answer.json()


def change(card_id, copies=1, **sections):
    return {"card_id": card_id, "copies": copies, **{f"{name}_section": section for name, section in sections.items()}}


def suggest(client, *changes, reason="Better going second", status=201, base=DECK, **more):
    answer = client.post(f"{base}/suggestions", json={"asked": "Only cards I own", "suggestions": [
        {"reason": reason, "changes": one if isinstance(one, list) else [one]} for one in changes], **more})
    assert answer.status_code == status, answer.text
    return answer.json()


def cards(client, base=DECK):
    body = client.get(base).json()
    return body["main"], body["extra"], body["side"]


def revision(client):
    return client.get(DECK).json()["revision"]


def apply(client, one, status=200, **more):
    answer = client.post(f"{DECK}/suggestions/{one['id']}/apply", json={"revision": revision(client), **more})
    assert answer.status_code == status, answer.text
    return answer.json()


def undo(client, one, status=200):
    answer = client.post(f"{DECK}/suggestions/{one['id']}/undo")
    assert answer.status_code == status, answer.text
    return answer.json()


def test_a_suggestion_changes_nothing_until_it_is_applied(client, deck):
    [one] = suggest(client, [change(2, **{"from": "side", "to": "main"}), change(1, **{"from": "main"})])["suggestions"]
    assert cards(client) == ([1, 1, 2], [], [2])
    assert (one["state"], one["deck_changed"], one["problem"], one["asked"]) == ("open", False, None, "Only cards I own")
    assert [(row["name"], row["from_section"], row["to_section"]) for row in one["changes"]] == [
        ("Dark Magician", "side", "main"), ("Blue-Eyes White Dragon", "main", None)]
    assert client.get("/api/v1/decks").json()[0]["open_suggestions"] == 1

    done = apply(client, one)
    assert (done["deck"]["main"], done["deck"]["side"]) == ([1, 2, 2], []) and cards(client) == ([1, 2, 2], [], [])
    assert done["suggestions"][0]["state"] == "applied" and done["revision"] == done["deck"]["revision"]
    assert client.get("/api/v1/decks").json()[0]["open_suggestions"] == 0
    apply(client, one, status=409)
    assert cards(client) == ([1, 2, 2], [], [])

    back = undo(client, one)
    assert cards(client) == ([1, 1, 2], [], [2]) and back["deck"]["revision"] == deck["revision"]
    assert back["suggestions"][0]["state"] == "open" and not back["suggestions"][0]["deck_changed"]
    undo(client, one, status=409)
    assert client.post("/api/v1/undo", json={"operation_id": back["undo_id"]}).status_code == 200
    assert cards(client) == ([1, 2, 2], [], [])
    assert client.get(f"{DECK}/suggestions").json()["suggestions"][0]["state"] == "applied"


def test_suggestions_made_together_can_be_applied_one_after_the_other(client, deck):
    first, second = suggest(client, change(2, to="main"), change(1, **{"from": "main"}))["suggestions"]
    apply(client, first)
    assert not next(one for one in client.get(f"{DECK}/suggestions").json()["suggestions"] if one["state"] == "open")["deck_changed"]
    apply(client, second)
    assert cards(client) == ([1, 2, 2], [], [2])
    undo(client, first, status=409)  # the deck was changed since
    undo(client, second)
    undo(client, first)
    assert cards(client) == ([1, 1, 2], [], [2])
    assert not any(one["deck_changed"] for one in client.get(f"{DECK}/suggestions").json()["suggestions"])


def test_a_deck_that_changed_since_is_said_and_not_applied_blindly(client, deck):
    one, other = suggest(client, change(2, to="main"), change(2, **{"from": "side"}))["suggestions"]
    seen = revision(client)
    client.put(DECK, json={"main": [1, 2], "extra": [], "side": []})
    rows = {row["id"]: row for row in client.get(f"{DECK}/suggestions").json()["suggestions"]}
    assert rows[one["id"]]["deck_changed"] and rows[one["id"]]["problem"] is None
    assert rows[other["id"]]["problem"] == "Dark Magician is not in the Side Deck"

    answer = client.post(f"{DECK}/suggestions/{one['id']}/apply", json={"revision": seen, "although_changed": True})
    assert answer.status_code == 412 and cards(client) == ([1, 2], [], [])
    assert "changed since" in str(apply(client, one, status=409))
    apply(client, other, status=400, although_changed=True)
    assert cards(client) == ([1, 2], [], [])
    apply(client, one, although_changed=True)
    assert cards(client) == ([1, 2, 2], [], [])
    client.put(DECK, json={"main": [1], "extra": [], "side": []})
    assert "changed since" in str(undo(client, one, status=409))
    assert cards(client) == ([1], [], [])


def test_dismissing_can_be_undone(client, deck):
    [one] = suggest(client, change(2, to="main"))["suggestions"]
    assert client.post(f"{DECK}/suggestions/{one['id']}/dismiss").json()["suggestions"][0]["state"] == "dismissed"
    apply(client, one, status=409)
    assert undo(client, one)["suggestions"][0]["state"] == "open"
    assert cards(client) == ([1, 1, 2], [], [2])
    assert client.post(f"{DECK}/suggestions/{'0' * 32}/dismiss").status_code == 404


def test_one_decision_is_one_event_with_one_undo(client, deck):
    [one] = suggest(client, change(2, to="main"))["suggestions"]
    apply(client, one)
    applied, added, *_ = client.get("/api/v1/history/events").json()["events"]
    assert applied["summary"].startswith("Applied a suggestion to deck main/Tide.ydk") and applied["entries"] == 2
    assert added["summary"] == "Added 1 suggestion for deck main/Tide.ydk"
    way = client.get(f"/api/v1/history/events/{applied['id']}").json()["undo"]
    assert way["possible"] and way["operation_id"].startswith("deck-")
    assert not client.get(f"/api/v1/history/events/{added['id']}").json()["undo"]["possible"]
    client.post(f"{DECK}/rename", json={"new_name": "Wave"})
    assert client.get(f"/api/v1/history/events/{applied['id']}").json()["undo"]["possible"]
    assert client.post(f"/api/v1/decks/Wave/suggestions/{one['id']}/undo").status_code == 200
    events = client.get("/api/v1/history/events").json()["events"]
    assert events[0]["kind"] == "undo" and next(event for event in events if event["id"] == applied["id"])["undone"]
    assert not client.get(f"/api/v1/history/events/{applied['id']}").json()["undo"]["possible"]


@pytest.mark.parametrize("scope", [False, True])
def test_a_suggestion_waits_again_when_its_change_is_undone_from_the_history(client, deck, scope):
    first, second = suggest(client, change(2, to="main"), change(1, **{"from": "main"}))["suggestions"]
    apply(client, first)
    event = client.get("/api/v1/history/events").json()["events"][0]["id"]
    way = client.get(f"/api/v1/history/events/{event}").json()["undo"]["operation_id"]
    answer = client.post("/api/v1/undo", json={"scope": "deck:main/Tide"} if scope else {"operation_id": way})
    assert answer.status_code == 200, answer.text
    assert cards(client) == ([1, 1, 2], [], [2]) and client.get("/api/v1/decks").json()[0]["open_suggestions"] == 2
    assert not any(one["deck_changed"] for one in client.get(f"{DECK}/suggestions").json()["suggestions"])
    undo(client, first, status=409)
    assert client.get(f"/api/v1/history/events/{event}").json()["undo"]["reason"] == "It was undone already."


def test_an_undo_among_later_changes_says_that_the_deck_is_another_one(client, deck):
    [one] = suggest(client, change(2, to="main"))["suggestions"]
    apply(client, one)
    way = client.get(f"/api/v1/history/events/{client.get('/api/v1/history/events').json()['events'][0]['id']}").json()["undo"]["operation_id"]
    main, extra, side = cards(client)
    client.put(DECK, json={"main": [*main, 3], "extra": extra, "side": side})
    assert client.post("/api/v1/undo", json={"operation_id": way}).status_code == 200
    assert sorted(cards(client)[0]) == [1, 1, 2, 3]
    [row] = client.get(f"{DECK}/suggestions").json()["suggestions"]
    assert row["state"] == "open" and row["deck_changed"]


def test_they_follow_the_deck(client, deck, env):
    [one] = suggest(client, change(2, to="main"))["suggestions"]
    client.post("/api/v1/deck-folders", json={"path": "Shop"})
    client.post(f"{DECK}/rename", json={"new_name": "Wave"})
    client.post("/api/v1/decks/Wave/move", json={"destination_folder": "Shop"})
    client.post("/api/v1/deck-folders/rename", json={"path": "Shop", "new_path": "Store"})

    def there():
        return [row["id"] for row in client.get("/api/v1/decks/Wave/suggestions?folder=Store").json()["suggestions"]]

    assert there() == [one["id"]]
    ids = client.delete("/api/v1/decks/Wave?folder=Store").json()["undo"]
    client.post("/api/v1/decks", json={"name": "Wave", "folder": "Store", "main": [1]})
    assert there() == []  # a new deck does not get those of an earlier one
    client.delete("/api/v1/decks/Wave?folder=Store")
    assert client.post("/api/v1/decks/restore", json={"undo": ids}).json()["errors"] == []
    assert there() == [one["id"]]
    client.post("/api/v1/decks/Wave/duplicate?folder=Store", json={"new_name": "Copy"})
    assert client.get("/api/v1/decks/Copy/suggestions?folder=Store").json()["suggestions"] == []
    client.patch("/api/v1/decks/Wave/metadata?folder=Store", json={"notes": "n"})
    assert there() == [one["id"]]


@pytest.mark.parametrize("wrong", [
    [], [change(2)], [change(2, to="main", **{"from": "main"})], [change(2, copies=4, to="main")], [change(2, copies=0, to="main")],
    [change(2, copies=2, to="side")], [change(77, to="main")], [change(1, to="extra")], [change(1, **{"from": "side"})], [change(2, to="attic")],
    [change(2, to="main")] * 21, [change(2, **{"from": "side"}), change(2, to="side")],
])
def test_what_cannot_be_applied_is_refused_with_all_of_its_request(client, deck, wrong):
    answer = client.post(f"{DECK}/suggestions", json={"suggestions": [
        {"reason": "good", "changes": [change(2, to="main")]}, {"reason": "bad", "changes": wrong}]})
    assert answer.status_code in (400, 422), answer.text
    assert client.get(f"{DECK}/suggestions").json()["suggestions"] == []


def test_limits_and_plain_text(client, deck):
    suggest(client, change(2, to="main"), reason="x" * 401, status=422)
    answer = client.post(f"{DECK}/suggestions", json={"asked": "x" * 401, "suggestions": [{"reason": "r", "changes": [change(2, to="main")]}]})
    assert answer.status_code == 422
    suggest(client, *[change(2, to="main")] * 11, status=422)
    suggest(client, change(2, to="main"), revision="old", status=412)
    text = "<b>Good</b>\n[x](https://example.test) \u202egnp\u200b\x07"
    [one] = suggest(client, change(2, to="main"), reason=text)["suggestions"]
    assert one["reason"] == "<b>Good</b> [x](https://example.test) gnp"
    assert len(suggest(client, change(2, to="main"))["suggestions"]) == 1  # the same again
    client.post(f"{DECK}/suggestions/{one['id']}/dismiss")

    library = common.deck_library()
    [row] = next(entry for entry in library._load_metadata()["decks"].values() if entry.get("suggestions"))["suggestions"]
    open_ones = [{**row, "id": f"{at:032x}", "state": "open", "decided_at": None, "event": None} for at in range(MAX_OPEN)]
    decided = [{**row, "id": f"{at + 100:032x}", "decided_at": float(at)} for at in range(MAX_DECIDED + 5)]
    library.update_details("Tide.ydk", "main", {"suggestions": [*open_ones, *decided, "junk", {"id": "x"}]})
    assert "30 open suggestions" in str(suggest(client, change(1, to="main"), status=409))
    client.post(f"{DECK}/suggestions/{0:032x}/dismiss")
    states = [one["state"] for one in client.get(f"{DECK}/suggestions").json()["suggestions"]]
    assert (states.count("open"), states.count("dismissed")) == (MAX_OPEN - 1, MAX_DECIDED)


def test_a_full_disk_leaves_the_deck_as_it_was(client, deck, monkeypatch):
    [one] = suggest(client, change(2, to="main"))["suggestions"]

    def full(*_):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(type(common.deck_library()), "_save_metadata", full)
        with pytest.raises(OSError):
            client.post(f"{DECK}/suggestions/{one['id']}/apply", json={"revision": deck["revision"]})
    assert cards(client) == ([1, 1, 2], [], [2])
    apply(client, one)


def test_a_key_that_may_only_read_cannot_suggest(client, deck, env):
    client.app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="reader", scope="read")
    suggest(client, change(2, to="main"), status=403)
    assert client.get(f"{DECK}/suggestions").status_code == 200
    client.app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="writer", scope="write")
    suggest(client, change(2, to="main"))


def test_the_history_keeps_the_words_but_not_the_list_again(client, deck):
    suggest(client, change(2, to="main"))
    entries = history("deck", "main/Tide.ydk")
    assert [entry["summary"] for entry in entries if "suggestion" in entry["summary"]] == ["Added 1 suggestion for deck main/Tide.ydk"]
    assert not [entry for entry in entries if "deck details" in entry["summary"]]
    assert "Better going second" in json.dumps(entries)


def test_a_suggestion_is_applied_again_when_its_undo_is_undone(client, deck):
    first, second = suggest(client, change(2, to="main"), change(1, **{"from": "main"}))["suggestions"]
    apply(client, first)
    event = client.get("/api/v1/history/events").json()["events"][0]["id"]
    way = client.get(f"/api/v1/history/events/{event}").json()["undo"]["operation_id"]
    undone = client.post("/api/v1/undo", json={"operation_id": way}).json()["operation_id"]
    assert client.get("/api/v1/decks").json()[0]["open_suggestions"] == 2
    assert client.post("/api/v1/undo", json={"operation_id": undone}).status_code == 200
    assert cards(client) == ([1, 1, 2, 2], [], [2]) and client.get("/api/v1/decks").json()[0]["open_suggestions"] == 1
    rows = {one["id"]: one for one in client.get(f"{DECK}/suggestions").json()["suggestions"]}
    assert rows[first["id"]]["state"] == "applied" and not rows[second["id"]]["deck_changed"]
    apply(client, first, status=409)
    undo(client, first)
    assert cards(client) == ([1, 1, 2], [], [2])
