"""Changing a collection: the short answer, what the caller saw, and the revisions of decks."""

import threading

import pytest

from src.api import common
from src.core import collection_change, live
from src.core.audit_snapshots import collection_snapshot
from src.core.changelog_manager import changelog_manager
from src.core.models import (ApiCard, ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant,
                             StorageDefinition)
from src.core.persistence import PersistenceManager
from src.core.utils import generate_variant_id
from src.services.operations import operations
from tests.web_helpers import server  # noqa: F401

CARDS = {1: "Test Dragon", 2: "Test Trap"}


def _variant(card_id, code="AAA-EN001", rarity="Common", **entry):
    return CollectionVariant(variant_id=generate_variant_id(card_id, code, rarity), set_code=code, rarity=rarity,
                             entries=[CollectionEntry(**entry)])


@pytest.fixture
def app(server, tmp_path, monkeypatch):  # noqa: F811
    server.pm = PersistenceManager(str(tmp_path / "collections"), str(tmp_path / "decks"))
    monkeypatch.setattr(common, "persistence", server.pm)

    async def cards():
        return [ApiCard(id=number, name=name, type="Effect Monster", frameType="effect", desc="",
                        card_sets=[ApiCardSet(variant_id=generate_variant_id(number, "AAA-EN001", "Common"), set_name="Test Set", set_code="AAA-EN001", set_rarity="Common")])
                for number, name in CARDS.items()]

    monkeypatch.setattr(common, "card_database", cards)
    server.pm.save_collection(Collection(
        name="Main", storage_definitions=[StorageDefinition(name="Box")],
        cards=[CollectionCard(card_id=1, name=CARDS[1], variants=[_variant(1, quantity=2)])]), "Main.json")
    server.client = server.browser()
    server.client.headers["X-OpenYuGi-Client"] = "web"
    server.news = []
    receiver = lambda *news: server.news.append(news)  # noqa: E731
    live.connect(receiver)
    yield server
    live.disconnect(receiver)


ENTRY = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common"}
KEY = f"1|{generate_variant_id(1, 'AAA-EN001', 'Common')}|Near Mint|EN|unl||"


def _send(app, method, path, body=None, status=None, **params):
    answer = app.client.request(method, f"/api/v1/collections/Main.json{path}", json=body, params=params)
    assert status is None or answer.status_code == status, answer.text
    return answer


def _change(app, method, path, body=None, **params):
    answer = _send(app, method, path, body, response="summary", **params)
    assert answer.status_code in (200, 201), answer.text
    assert answer.headers["etag"] == f'"{answer.json()["revision"]}"'
    return answer.json()


def test_the_short_answer_names_what_changed_and_joins_the_revisions(app):
    before = app.pm.collection_revision("Main.json")
    added = _change(app, "POST", "/cards", {**ENTRY, "card_id": 2, "quantity": 3})
    assert added["previous_revision"] == before and added["revision"] == app.pm.collection_revision("Main.json")
    assert added["complete"] and added["removed"] == []
    assert [(stack["name"], stack["quantity"]) for stack in added["changed"]] == [("Test Trap", 3)]

    moved = _change(app, "POST", "/entries/move", {"entry": ENTRY, "to_storage": "Box", "quantity": 2})
    assert moved["previous_revision"] == added["revision"]
    assert moved["removed"] == [KEY] and [stack["key"] for stack in moved["changed"]] == [KEY[:-1] + "Box|"]


def test_the_history_can_be_found_from_the_change(app):
    change = _change(app, "POST", "/cards", {**ENTRY, "quantity": 1})
    assert change["correlation_id"]


@pytest.mark.parametrize("method, path, body", [
    ("PATCH", "/cards/1", {**ENTRY, "quantity": 5}),
    ("DELETE", "/cards/1", None),
    ("PATCH", "", {"name": "Other"}),
    ("PATCH", "/entries", {"entry": ENTRY, "changes": {"condition": "Good"}}),
    ("POST", "/batch", {"operations": [{"op": "remove", "entry": ENTRY}]}),
    ("POST", "/storage", {"name": "Binder"}),
    ("PATCH", "/storage/Box", {"name": "Shelf"}),
    ("DELETE", "/storage/Box", None),
])
def test_every_change_has_the_short_answer_and_still_the_long_one(app, method, path, body):
    assert set(_change(app, method, path, body)) >= {"previous_revision", "revision", "changed", "removed"}
    app.pm.save_collection(Collection(
        name="Main", storage_definitions=[StorageDefinition(name="Box")],
        cards=[CollectionCard(card_id=1, name=CARDS[1], variants=[_variant(1, quantity=2)])]), "Main.json")
    long = _send(app, method, path, body)
    assert long.status_code in (200, 201) and "previous_revision" not in long.text


def test_storages_and_name_come_with_the_change_only_if_they_changed(app):
    assert _change(app, "POST", "/cards", {**ENTRY, "quantity": 1})["storages"] is None
    assert [s["name"] for s in _change(app, "POST", "/storage", {"name": "Binder"})["storages"]] == ["Box", "Binder"]
    assert _change(app, "PATCH", "", {"name": "Other"})["name"] == "Other"


def test_a_large_change_is_not_listed(app, monkeypatch):
    monkeypatch.setattr(collection_change, "MAX_STACKS", 1)
    change = _change(app, "POST", "/entries/move", {"entry": ENTRY, "to_storage": "Box", "quantity": 1})
    assert not change["complete"] and change["changed"] == change["removed"] == []


def test_the_same_change_is_told_to_open_pages(app):
    change = _change(app, "POST", "/cards", {**ENTRY, "quantity": 1})
    (topic, kind, data), = app.news
    assert (topic, kind) == ("collection:Main.json", "changed")
    assert data["revision"] == change["revision"] and data["changed"][0]["key"] == KEY


@pytest.mark.parametrize("method, path, body", [
    ("PATCH", "/cards/1", {**ENTRY, "quantity": 5, "expected_quantity": 1}),
    ("PATCH", "/cards/1", {**ENTRY, "quantity": 5, "expected_quantity": 0}),
    ("PATCH", "/entries", {"entry": {**ENTRY, "expected_quantity": 1}, "changes": {"quantity": 0}}),
    ("POST", "/entries/move", {"entry": {**ENTRY, "expected_quantity": 1}, "to_storage": "Box"}),
    ("POST", "/batch", {"operations": [{"op": "add", **ENTRY, "card_id": 2, "quantity": 1},
                                       {"op": "remove", "entry": {**ENTRY, "expected_quantity": 1}}]}),
])
def test_a_stack_that_differs_from_what_was_seen_is_not_changed(app, method, path, body):
    before = app.pm.collection_revision("Main.json")
    error = _send(app, method, path, body, status=409).json()
    assert error["code"] == "stack_changed"
    assert error["current"]["key"] == KEY and error["current"]["quantity"] == 2
    assert app.pm.collection_revision("Main.json") == before


def test_a_batch_is_compared_with_the_state_before_it(app):
    seen = {**ENTRY, "expected_quantity": 2}
    batch = lambda *steps, **more: _send(app, "POST", "/batch", {"operations": steps}, response="summary", **more)  # noqa: E731
    error = batch({"op": "add", **ENTRY, "quantity": 1},
                  {"op": "move", "entry": {**ENTRY, "expected_quantity": 9}, "to_storage": "Box"}, status=409).json()
    assert error["current"]["quantity"] == 2
    assert error["detail"].startswith("Test Dragon (AAA-EN001): There are 2 copies now, not 9")
    assert error["field"] == "operations.1"
    # Two steps on one stack, both with what the page showed.
    done = batch({"op": "add", **seen, "quantity": 1}, {"op": "move", "entry": seen, "to_storage": "Box", "quantity": 2},
                 status=200).json()
    assert sorted(stack["quantity"] for stack in done["changed"]) == [1, 2]


def test_a_stack_that_is_gone_says_so(app):
    _change(app, "PATCH", "/entries", {"entry": ENTRY, "changes": {"quantity": 0}})
    error = _send(app, "PATCH", "/cards/1", {**ENTRY, "quantity": 5, "expected_quantity": 2}, status=409).json()
    assert error["code"] == "stack_changed" and "current" not in error


def test_a_stack_that_is_only_different_now_is_not_called_gone(app):
    _change(app, "PATCH", "/entries", {"entry": ENTRY, "changes": {"condition": "Played"}})
    seen = {"entry": {**ENTRY, "expected_quantity": 2}, "to_storage": "Box"}
    error = _send(app, "POST", "/entries/move", seen, status=409).json()
    assert error["code"] == "stack_changed" and "gone" not in error["detail"] and "changed, moved or removed" in error["detail"]


def test_what_was_seen_and_is_still_so_is_changed(app):
    seen = {**ENTRY, "expected_quantity": 2}
    assert _change(app, "PATCH", "/entries", {"entry": seen, "changes": {"quantity": 1}})["changed"][0]["quantity"] == 1
    none = {**ENTRY, "card_id": 2, "expected_quantity": 0}
    assert _change(app, "PATCH", "/cards/2", {**none, "quantity": 4})["changed"][0]["quantity"] == 4


def test_two_devices_that_add_at_once_both_count(app):
    def add():
        for _ in range(5):
            _change(app, "POST", "/cards", {**ENTRY, "quantity": 1})

    threads = [threading.Thread(target=add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert app.pm.load_collection("Main.json").cards[0].total_quantity == 12
    revisions = [(data["previous_revision"], data["revision"]) for _, _, data in app.news]
    assert all(a[1] == b[0] for a, b in zip(revisions, revisions[1:]))  # a page can follow every step


# ------------------------------------------------------------------------ decks


def _deck(app, body=None, status=200, **headers):
    address = "/api/v1/decks/Test.ydk"
    answer = app.client.put(address, json={"extra": [], "side": [], **body}, headers=headers) if body else app.client.get(address)
    assert answer.status_code == status, answer.text
    return answer


def test_a_deck_changed_elsewhere_is_not_overwritten(app):
    first = _deck(app, {"main": [1]}).json()
    assert first.pop("undo_id") and first == {name: value for name, value in _deck(app).json().items() if name != "undo_id"}  # only a change has one
    seen = {"If-Match": f'"{first["revision"]}"'}
    second = _deck(app, {"main": [1, 2]}, **seen)
    assert second.headers["etag"] == f'"{second.json()["revision"]}"' and second.json()["revision"] != first["revision"]

    refused = _deck(app, {"main": [2]}, 412, **seen).json()
    assert refused["code"] == "revision_changed" and refused["current"]["main"] == [1, 2]
    assert _deck(app, {"main": [2]}, **{"If-Match": f'"{refused["current"]["revision"]}"'}).json()["main"] == [2]


def test_a_deleted_deck_does_not_come_back_by_itself(app):
    seen = _deck(app, {"main": [1]}).json()["revision"]
    app.pm.delete_deck("Test.ydk")
    assert "current" not in _deck(app, {"main": [1, 2]}, 412, **{"If-Match": f'"{seen}"'}).json()
    _deck(app, status=404)


def test_agents_may_replace_a_deck_without_a_revision(app):
    _deck(app, {"main": [1]})
    assert _deck(app, {"main": [2]}).json()["main"] == [2]


# --------------------------------------------------------------------------- undo


@pytest.fixture
def log(app, tmp_path, monkeypatch):
    monkeypatch.setattr(changelog_manager, "data_dir", str(tmp_path / "changelogs"))
    monkeypatch.setattr(operations, "store", app.pm)


def _undo(app, change, status=200):
    answer = app.client.post("/api/v1/undo", json={"operation_id": change["undo_id"]})
    assert answer.status_code == status, answer.text
    return answer.json()


def _stacks(app):
    collection = app.pm.load_collection("Main.json")
    return {(card.card_id, entry.storage_location): entry for card in collection.cards
            for variant in card.variants for entry in variant.entries}


def test_a_removed_stack_comes_back_with_everything_it_had(app, log):
    details = {"purchase_price": 3.5, "market_value": 9.0, "purchase_date": "2026-01-02", "storage_position": "P1"}
    _change(app, "PATCH", "/entries", {"entry": ENTRY, "changes": details})
    before = _stacks(app)[(1, None)].model_dump()
    removed = _change(app, "PATCH", "/entries", {"entry": {**ENTRY, "storage_position": "P1"}, "changes": {"quantity": 0}})
    assert _stacks(app) == {}
    assert _undo(app, removed)["undone_operation_id"] == removed["undo_id"]
    assert _stacks(app)[(1, None)].model_dump() == before
    assert _undo(app, removed, 409)["code"] == "already_undone"  # once is enough
    assert _stacks(app)[(1, None)].quantity == 2


def test_an_earlier_change_can_be_undone_and_later_ones_stay(app, log):
    first = _change(app, "PATCH", "/entries", {"entry": ENTRY, "changes": {"quantity": 5}})
    _change(app, "POST", "/cards", {**ENTRY, "card_id": 2, "quantity": 1})
    _change(app, "POST", "/cards", {**ENTRY, "quantity": 1})
    _undo(app, first)
    assert {key: entry.quantity for key, entry in _stacks(app).items()} == {(1, None): 3, (2, None): 1}


def test_an_undo_that_would_lose_cards_is_refused(app, log):
    added = _change(app, "POST", "/cards", {**ENTRY, "quantity": 3})
    _change(app, "PATCH", "/entries", {"entry": ENTRY, "changes": {"quantity": 1}})
    refused = _undo(app, added, 409)
    assert (refused["code"], refused["field"]) == ("conflict", "undo_id")  # the pages: trying again will not help
    assert _stacks(app)[(1, None)].quantity == 1


def test_undo_takes_only_ids_that_it_gave(app, log):
    for wrong in ("Main.json", "Main.json#x", "../Main.json#1", "None.json#1", "Main.json#12345"):
        answer = app.client.post("/api/v1/undo", json={"operation_id": wrong})
        assert answer.status_code in (400, 404, 409, 422), wrong


def test_a_stack_that_the_file_lists_twice_is_one_for_who_saw_the_sum(app, log):
    collection = app.pm.load_collection("Main.json")
    collection.cards[0].variants[0].entries = [CollectionEntry(quantity=2, purchase_price=1), CollectionEntry(quantity=3, purchase_price=2)]
    app.pm.save_collection(collection, "Main.json")
    before = app.pm.collection_revision("Main.json")
    assert app.client.get("/api/v1/collections/Main.json/compact").json()["entries"]["quantity"] == [5]
    assert app.pm.collection_revision("Main.json") == before  # looking changes nothing

    refused = _send(app, "PATCH", "/entries", {"entry": {**ENTRY, "expected_quantity": 4}, "changes": {"quantity": 6}}, 409)
    assert refused.json()["current"]["quantity"] == 5
    changed = _change(app, "PATCH", "/entries", {"entry": {**ENTRY, "expected_quantity": 5}, "changes": {"quantity": 6}})
    assert [stack["quantity"] for stack in changed["changed"]] == [6]
    (stored,) = app.pm.load_collection("Main.json").cards[0].variants[0].entries
    assert (stored.quantity, stored.priced_quantity, stored.purchase_price) == (6, 5, 1.6)
    _undo(app, changed)
    assert app.client.get("/api/v1/collections/Main.json/compact").json()["entries"]["quantity"] == [5]


def _state(app):
    """The storages and stacks; an unknown price is written as 0 or as nothing."""
    now = collection_snapshot(app.pm.load_collection("Main.json"))
    return list(now["storage"].values()), {key: {k: v for k, v in row.items() if v} for key, row in now["entries"].items()}


def _storages(app):
    return [one["name"] for one in _send(app, "GET", "/storage").json()]


MOVE = {"operations": [{"op": "move", "entry": {**ENTRY, "expected_quantity": 2}, "to_storage": "Shoebox", "quantity": 2}],
        "new_storage": {"name": "Shoebox"}}


def test_a_new_storage_and_the_copies_moved_there_are_one_undo(app, log):
    before = _state(app)
    change = _change(app, "POST", "/batch", MOVE)
    assert _storages(app) == ["Box", "Shoebox"]
    _undo(app, change)
    assert _state(app) == before
    refused = {**MOVE, "operations": [{**MOVE["operations"][0], "quantity": 5}]}
    _send(app, "POST", "/batch", refused, status=400)
    assert _storages(app) == ["Box"]  # nothing is half done


def test_a_new_storage_that_is_used_since_stays(app, log):
    change = _change(app, "POST", "/batch", MOVE)
    _change(app, "POST", "/cards", {**ENTRY, "card_id": 2, "quantity": 1, "storage_location": "Shoebox"})
    _undo(app, change)
    assert _storages(app) == ["Box", "Shoebox"]
    alone = _change(app, "POST", "/storage", {"name": "Tin"})
    _change(app, "POST", "/entries/move", {"entry": ENTRY, "to_storage": "Tin"})
    assert "There are cards in Tin" in _undo(app, alone, 409)["detail"]["message"]


@pytest.mark.parametrize("method, params, body", [
    ("PATCH", {}, {"name": "Trunk", "description": "Old", "layout_type": "box"}),
    ("PATCH", {}, {"description": "Old"}),
    ("DELETE", {}, None),
    ("DELETE", {"remap_to": "Tin"}, None),
])
def test_changing_or_removing_a_storage_can_be_undone(app, log, method, params, body):
    _change(app, "POST", "/storage", {"name": "Tin"})
    _change(app, "POST", "/entries/move", {"entry": ENTRY, "to_storage": "Box"})
    before = _state(app)
    change = _change(app, method, "/storage/Box", body, **params)
    assert _state(app) != before
    _undo(app, change)
    assert _state(app) == before


def test_renaming_a_section_takes_its_cards_along_and_undo_brings_both_back(app, log):
    _change(app, "PATCH", "/storage/Box", {"layout_type": "box", "dividers": ["A", "B"]})
    for position in ("Div: A", "b", "P1-S1"):
        copies = {**ENTRY, "language": {"b": "FR", "P1-S1": "IT"}.get(position, "DE")}
        _change(app, "POST", "/cards", {**copies, "quantity": 1})
        _change(app, "POST", "/entries/move", {"entry": copies, "to_storage": "Box", "to_position": position})
    before = _state(app)

    def places():
        return {row["language"]: row.get("storage_position") for row in _state(app)[1].values() if row.get("storage_location") == "Box"}

    renamed = _change(app, "PATCH", "/storage/Box", {"dividers": ["B"], "renamed_dividers": {"A": "B", "b": None}})
    assert places() == {"DE": "Div: B", "FR": None, "IT": "P1-S1"}
    assert renamed["storages"][0]["name"] == "Box"
    _undo(app, renamed)
    assert _state(app) == before


def test_an_edited_storage_is_not_put_back_over_a_later_edit(app, log):
    change = _change(app, "PATCH", "/storage/Box", {"description": "one"})
    _change(app, "PATCH", "/storage/Box", {"description": "two"})
    assert "changed again" in _undo(app, change, 409)["detail"]["message"]


def test_last_changes_are_those_that_were_not_undone(app, log):
    last = lambda: _send(app, "GET", "/last-changes").json()  # noqa: E731
    assert last() == {"cards": {}, "printings": {}}
    _change(app, "POST", "/cards", {**ENTRY, "quantity": 1})
    first = last()
    assert set(first["cards"]) == {"1"} and set(first["printings"]) == {KEY.split("|")[1]}
    change = _change(app, "POST", "/batch", {"operations": [{"op": "add", **ENTRY, "card_id": number, "quantity": 1} for number in (1, 2)]})
    both = last()["cards"]
    assert both["1"] == both["2"] > first["cards"]["1"]
    _undo(app, change)
    assert last() == first


def test_a_whole_collection_changes_in_one_step(app):
    numbers = range(1, 2501)
    app.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Box")], cards=[
        CollectionCard(card_id=number, name=f"Card {number}", variants=[_variant(number, quantity=2)]) for number in numbers]), "Main.json")
    _change(app, "POST", "/batch", {"operations": [
        {"op": "edit", "entry": {**ENTRY, "card_id": number, "expected_quantity": 2},
         "changes": {"condition": "Good", "storage_location": "Box"}} for number in numbers]})
    cards = app.pm.load_collection("Main.json").cards
    assert len(cards) == 2500
    assert {(e.condition, e.storage_location, e.quantity) for c in cards for v in c.variants for e in v.entries} == {("Good", "Box", 2)}
