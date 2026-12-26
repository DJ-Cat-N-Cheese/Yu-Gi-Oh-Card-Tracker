"""Which collection is open when the open one is gone, and that no change goes into another one."""

import pytest

from src.api import common
from src.core import persistence as persistence_module
from src.core.models import ApiCard
from src.core.persistence import PersistenceManager
from src.services import operations as combined
from src.services import preferences, scanning
from src.services.ygo_api import ygo_service
from tests.scan_helpers import Scanner
from tests.web_helpers import WEB, server  # noqa: F401


@pytest.fixture
def web(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path / "data"))
    files = PersistenceManager(data_dir=str(tmp_path / "data" / "collections"))
    files.rename_listeners.append(preferences.collection_renamed)
    files.delete_listeners.append(preferences.collection_deleted)
    files.merge_listeners.append(preferences.merge_undone)
    files.back_listeners.append(preferences.collection_back)
    scan = Scanner(tmp_path / "scan").session
    monkeypatch.setattr(scanning, "scan_session", scan)
    files.storage_listeners += [preferences.storages_renamed, scanning._storages_renamed]
    scan.open_collection = lambda: preferences.where_cards_go().collection
    files.rename_listeners.append(scanning._collection_renamed)
    files.merge_listeners.append(scanning._merged)
    monkeypatch.setattr(common, "persistence", files)
    client = server.browser()

    def ask(method, path, body=None, status=200):
        answer = client.request(method, "/api/v1" + path, json=body, headers=WEB)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    for name in ("beta", "Alpha", "Gamma"):
        ask("POST", "/collections", {"name": name}, 201)
    return ask


def choose(web, name):
    web("PATCH", "/preferences", {"collection": f"{name}.json"})


def opened(web):
    now = web("GET", "/preferences")
    return now["collection"], now["replaced_collection"]


def merge(web, first, second):
    return web("POST", "/collections/merge", {"first": f"{first}.json", "second": f"{second}.json", "name": "All", "same_storage": "rename", "same_copies": "average"}, 201)


def target(web):
    now = web("GET", "/scan/session")["target"]
    return now["collection"], now["gone"]


def test_collections_come_by_name_whatever_the_disk_says(web):
    assert web("GET", "/collections")["collections"] == ["Alpha.json", "beta.json", "Gamma.json"]


def test_the_one_that_was_open_before_opens_again(web):
    for name in ("Gamma", "beta", "Alpha", "beta"):
        choose(web, name)
    web("DELETE", "/collections/beta.json")
    assert opened(web) == ("Alpha.json", "beta.json")
    web("DELETE", "/collections/Alpha.json")
    assert opened(web) == ("Gamma.json", "Alpha.json")
    choose(web, "Gamma")
    assert opened(web) == ("Gamma.json", None)  # now somebody chose it
    web("DELETE", "/collections/Gamma.json")
    assert opened(web) == (None, "Gamma.json")


def test_without_one_before_the_first_by_name_opens(web):
    choose(web, "Alpha")  # the first was open anyway
    web("DELETE", "/collections/Alpha.json")
    assert opened(web) == ("beta.json", "Alpha.json")


def test_the_first_one_counts_as_open_before_anybody_chose(web):
    choose(web, "Gamma")
    assert web("GET", "/preferences")["former_collections"] == ["Alpha.json"]
    web("PATCH", "/preferences", {"collection": None})
    web("DELETE", "/collections/Gamma.json")
    assert web("GET", "/preferences")["replaced_collection"] is None  # it was not the open one
    web("DELETE", "/collections/Alpha.json")
    assert opened(web) == ("beta.json", "Alpha.json")


def test_deleting_another_one_changes_nothing(web):
    choose(web, "beta")
    web("DELETE", "/collections/Alpha.json")
    assert opened(web) == ("beta.json", None)


def test_a_new_name_is_followed_also_by_the_one_before(web):
    choose(web, "beta")
    choose(web, "Gamma")
    web("POST", "/collections/beta.json/rename", {"new_name": "Delta"})
    web("DELETE", "/collections/Gamma.json")
    assert opened(web) == ("Delta.json", "Gamma.json")


def test_undo_of_a_merge_goes_back_to_the_one_before_it(web):
    choose(web, "beta")
    made = merge(web, "Gamma", "Alpha")
    choose(web, "All")
    web("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert opened(web) == ("beta.json", None), "that is what was asked for, so new cards ask nothing"


def test_new_cards_go_to_the_open_collection_until_one_is_chosen_for_them(web):
    assert target(web) == (None, None), "nobody has ever chosen anything, and there are several"
    choose(web, "beta")
    assert target(web) == ("beta.json", None)
    web("PATCH", "/scan/session", {"collection": "Gamma.json"})
    choose(web, "Alpha")
    assert target(web) == ("Gamma.json", None)


def test_the_only_collection_is_taken_and_stays_the_open_one(web):
    for name in ("Alpha", "Gamma"):
        web("DELETE", f"/collections/{name}.json")
    web("PATCH", "/preferences", {"collection": None})
    preferences._store({})  # as on the first day
    assert target(web) == ("beta.json", None)
    web("POST", "/collections", {"name": "Alpha"}, 201)
    assert (target(web), opened(web)) == (("beta.json", None), ("beta.json", None))


def test_new_cards_stay_where_the_first_one_went(web):
    scan = scanning.scan_session
    choose(web, "beta")

    def card(name):
        with scan.change() as draft:
            draft.add(name, state="ready")
    card("a")
    choose(web, "Gamma")  # a look at another one, here or on another device
    card("b")
    assert target(web) == ("beta.json", None)
    web("POST", "/collections/beta.json/rename", {"new_name": "Delta"})
    assert target(web) == ("Delta.json", None)
    web("DELETE", "/scan/session")
    assert target(web) == ("Gamma.json", None), "nothing waits any more, so the next first card decides"
    scan.opens_product = lambda: "box 1"
    card("c")
    with scan.change() as draft:
        draft.change(scan.item("c"), state="saved")
    choose(web, "Delta")
    card("d")
    assert target(web) == ("Gamma.json", None), "the product goes on where its first card went"
    web("DELETE", "/scan/session")
    scan.opens_product = lambda: "box 2"
    assert target(web) == ("Delta.json", None), "another product begins with what is open now"
    web("PATCH", "/scan/session", {"collection": "Alpha.json"})  # chosen for the cards
    web("DELETE", "/scan/session")
    assert target(web) == ("Alpha.json", None)


def test_new_cards_ask_when_their_collection_is_gone(web):
    choose(web, "beta")
    web("DELETE", "/collections/beta.json")
    assert target(web) == (None, "beta.json")
    refused = web("POST", "/scan/session/commit", {"items": [{"id": "a", "revision": 1}]}, 422)
    assert (refused["code"], refused["detail"]) == ("collection_needed", "The collection 'beta' was deleted or renamed. Choose where the cards go.")
    choose(web, "Gamma")
    assert target(web) == ("Gamma.json", None)
    web("PATCH", "/scan/session", {"collection": "Gamma.json"})
    web("DELETE", "/collections/Gamma.json")
    assert target(web) == (None, "Gamma.json")
    web("PATCH", "/scan/session", {"collection": "Alpha.json"})
    assert target(web) == ("Alpha.json", None)


def test_without_any_collection_there_is_nowhere_to_go(web):
    for name in ("Alpha", "beta", "Gamma"):
        web("DELETE", f"/collections/{name}.json")
    assert target(web) == (None, None)


def test_the_choice_for_new_cards_follows_a_rename_a_merge_and_its_undo(web):
    web("PATCH", "/scan/session", {"collection": "beta.json"})
    web("POST", "/collections/beta.json/rename", {"new_name": "Delta"})
    assert target(web) == ("Delta.json", None)
    made = merge(web, "Delta", "Alpha")
    assert target(web) == ("All.json", None)
    web("POST", "/collections/Delta.json/rename", {"new_name": "Echo"})
    web("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert target(web) == ("Echo.json", None)


def test_a_merge_takes_nothing_from_a_choice_that_is_not_in_it(web):
    web("PATCH", "/scan/session", {"collection": "beta.json"})
    made = merge(web, "Gamma", "Alpha")
    assert target(web) == ("beta.json", None)
    web("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert target(web) == ("beta.json", None)


def test_undo_of_a_merge_leads_back_from_what_followed_it_but_not_from_a_choice(web):
    web("PATCH", "/scan/session", {"collection": "Gamma.json"})
    web("POST", f"/collections/merges/{merge(web, 'Gamma', 'Alpha')['merge_id']}/undo")
    assert target(web) == ("Gamma.json", None)
    made = merge(web, "Gamma", "Alpha")
    web("PATCH", "/scan/session", {"collection": "All.json"})  # said by a person
    web("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert target(web) == (None, "All.json")


def test_what_the_server_keeps_cannot_be_sent(web):
    choose(web, "beta")
    web("PATCH", "/preferences", {"former_collections": ["Gamma.json"], "replaced_collection": "Gamma.json"})
    now = web("GET", "/preferences")
    assert (now["former_collections"], now["replaced_collection"]) == (["Alpha.json"], None)


@pytest.mark.parametrize("method, path, body", [
    ("PATCH", "/entries", {"entry": {"card_id": 1, "set_code": "A-1", "rarity": "Common"}, "changes": {"quantity": 0}}),
    ("PATCH", "/entries", {"entry": {"card_id": 1, "set_code": "A-1", "rarity": "Common"}, "changes": {}, "printing": {"set_code": "A-2", "rarity": "Common"}}),
    ("POST", "/batch", {"operations": [{"op": "remove", "quantity": 1, "entry": {"card_id": 1, "set_code": "A-1", "rarity": "Common"}}]}),
    ("POST", "/batch", {"operations": [{"op": "add", "card_id": 1, "set_code": "A-1", "rarity": "Common", "quantity": 1}]}),
    ("POST", "/cards", {"card_id": 1, "set_code": "A-1", "rarity": "Common", "quantity": 1}),
    ("PATCH", "/cards/1", {"card_id": 1, "set_code": "A-1", "rarity": "Common", "quantity": 1}),
    ("DELETE", "/cards/1", None),
    ("POST", "/storage", {"name": "Box", "type": "Box"}),
])
def test_a_change_for_a_collection_that_is_gone_is_refused(web, monkeypatch, method, path, body):
    async def loaded(*_):
        raise AssertionError("the cards were loaded, or fetched, before the answer")

    monkeypatch.setattr(ygo_service, "load_card_database", loaded)
    choose(web, "beta")
    web("DELETE", "/collections/beta.json")
    before = {name: web("GET", f"/collections/{name}.json") for name in ("Alpha", "Gamma")}
    detail = web(method, f"/collections/beta.json{path}", body, 404)["detail"]
    assert "The collection 'beta' was deleted or renamed." in str(detail)
    assert before == {name: web("GET", f"/collections/{name}.json") for name in ("Alpha", "Gamma")}


# --------------------------------------------------------------------------- the storage chosen for new cards
@pytest.fixture
def boxes(web, monkeypatch):
    """The open collection with two storages. "Old" is chosen everywhere, and a scanned card waits to go there."""
    monkeypatch.setattr(combined.operations, "store", common.persistence)
    choose(web, "beta")
    for name in ("Old", "Other"):
        web("POST", "/collections/beta.json/storage", {"name": name, "type": "Box"}, 201)
    web("POST", "/collections/Alpha.json/storage", {"name": "Old", "type": "Box"}, 201)
    web("PATCH", "/preferences", {"decks": {"storage": "Old", "banlist": "TCG"}, "new_copies": {"storage": "Old"}, "recent_storages": ["Other", "Old"]})
    web("PATCH", "/scan/session", {"defaults": {"storage": "Old"}})
    scan = scanning.scan_session
    with scan.change() as draft:
        for name, state in (("ready", "ready"), ("asked", "needs_review"), ("elsewhere", "ready")):
            draft.add(name, state=state, storage="Other" if name == "elsewhere" else "Old")
    return web


def places(web):
    now, scan = web("GET", "/preferences"), scanning.scan_session
    return {"decks": now["decks"].get("storage"), "new": now["new_copies"]["storage"], "recent": now["recent_storages"], "scans": scan.state.settings.defaults.storage,
            "cards": [scan.item(name).storage for name in ("ready", "asked", "elsewhere")]}


OLD = {"decks": "Old", "new": "Old", "recent": ["Other", "Old"], "scans": "Old", "cards": ["Old", "Old", "Other"]}
NEW = {"decks": "New", "new": "New", "recent": ["Other", "New"], "scans": "New", "cards": ["New", "New", "Other"]}


def test_everything_that_goes_to_a_storage_follows_its_new_name_and_undo(boxes):
    assert places(boxes) == OLD
    done = boxes("PATCH", "/collections/beta.json/storage/Old?response=summary", {"name": "New"})
    assert places(boxes) == NEW and boxes("GET", "/preferences")["decks"]["banlist"] == "TCG"
    boxes("POST", "/undo", {"operation_id": done["undo_id"]})
    assert places(boxes) == OLD


def test_the_storage_of_another_collection_is_another_one(boxes):
    boxes("PATCH", "/collections/Alpha.json/storage/Old", {"name": "New"})
    assert places(boxes) == OLD


def test_cards_for_a_deleted_storage_keep_its_name_so_that_the_page_asks(boxes):
    boxes("DELETE", "/collections/beta.json/storage/Old")
    assert places(boxes) == {**OLD, "decks": None, "recent": ["Other"]}


def test_waiting_cards_go_where_those_of_a_deleted_storage_went(boxes):
    boxes("DELETE", "/collections/beta.json/storage/Old?remap_to=Other")
    now = places(boxes)
    assert now["scans"] == "Other" and now["cards"] == ["Other"] * 3


@pytest.mark.parametrize("remap, away", [
    ("remap_to=Other&", {"decks": "Other", "new": "Other", "recent": ["Other"], "scans": "Other", "cards": ["Other"] * 3}),
    ("", {**OLD, "decks": None, "recent": ["Other"]}),
])
def test_undo_of_a_deletion_brings_back_what_went_to_that_storage(boxes, remap, away):
    done = boxes("DELETE", f"/collections/beta.json/storage/Old?{remap}response=summary")
    assert places(boxes) == away
    boxes("POST", "/undo", {"operation_id": done["undo_id"]})
    assert places(boxes) == {**OLD, "recent": ["Other"]}


def test_undo_of_a_deletion_leaves_what_was_chosen_since(boxes):
    done = boxes("DELETE", "/collections/beta.json/storage/Old?remap_to=Other&response=summary")
    boxes("POST", "/collections/beta.json/storage", {"name": "Third", "type": "Box"}, 201)
    boxes("PATCH", "/preferences", {"decks": {"storage": "Third"}})
    scanning.scan_session.edit(["ready"], {"storage": "Third"})
    boxes("POST", "/undo", {"operation_id": done["undo_id"]})
    now = places(boxes)
    assert (now["decks"], now["new"], now["scans"], now["cards"]) == ("Third", "Old", "Old", ["Third", "Old", "Other"])


def delete_old(boxes):
    return boxes("DELETE", "/collections/beta.json/storage/Old?remap_to=Other&response=summary")["undo_id"]


BACK = {**OLD, "recent": ["Other"]}


def test_undo_of_a_deletion_finds_the_other_storage_and_the_collection_under_their_new_names(boxes):
    deleted = delete_old(boxes)
    boxes("PATCH", "/collections/beta.json/storage/Other", {"name": "Third"})
    boxes("PATCH", "/collections/beta.json", {"name": "Delta"})
    assert places(boxes)["cards"] == ["Third"] * 3
    boxes("POST", "/undo", {"operation_id": deleted})
    assert places(boxes) == {**BACK, "recent": ["Third"], "cards": ["Old", "Old", "Third"]}


@pytest.mark.parametrize("moved_before", [False, True])
def test_undo_of_a_deletion_brings_the_cards_of_the_collection_back_too(boxes, monkeypatch, moved_before):
    async def cards():
        return [ApiCard(id=1024, name="Azure Wizard 24", type="Effect Monster", frameType="effect", desc="")]

    monkeypatch.setattr(common, "card_database", cards)
    card = {"card_id": 1024, "set_code": "DS18-EN024", "rarity": "Common", "language": "EN", "condition": "Near Mint", "first_edition": False, "not_in_catalog": True}

    def batch(*steps):
        return boxes("POST", "/collections/beta.json/batch?response=summary", {"operations": list(steps)})["undo_id"]

    def lie():
        cards = boxes("GET", "/collections/beta.json")["cards"]
        return sorted((entry["storage_location"], entry["quantity"]) for card in cards for variant in card["variants"] for entry in variant["entries"])

    batch({"op": "add", **card, "quantity": 2, "storage_location": "Other"}, {"op": "add", **card, "quantity": 1, "storage_location": "Old"})
    move = moved_before and batch({"op": "move", "entry": {**card, "storage_location": "Other"}, "quantity": 1, "to_storage": "Old"})
    before = lie()
    deleted = delete_old(boxes)
    renamed = boxes("PATCH", "/collections/beta.json/storage/Other?response=summary", {"name": "Third"})["undo_id"]
    refused = boxes("POST", "/undo", {"operation_id": deleted}, 409)  # these cards were changed since: one step after the other
    assert "Edit storage Other" in str(refused) and lie() == [("Third", 3)] and places(boxes)["cards"] == ["Third"] * 3
    boxes("POST", "/undo", {"operation_id": renamed})
    boxes("POST", "/undo", {"operation_id": deleted})
    assert lie() == before and places(boxes) == BACK
    if move:
        boxes("POST", "/undo", {"operation_id": move})
        assert lie() == [("Old", 1), ("Other", 2)]


def test_undo_of_two_deletions_one_after_the_other(boxes):
    first = delete_old(boxes)
    boxes("POST", "/collections/beta.json/storage", {"name": "Last", "type": "Box"}, 201)
    second = boxes("DELETE", "/collections/beta.json/storage/Other?remap_to=Last&response=summary")["undo_id"]
    assert places(boxes)["cards"] == ["Last"] * 3
    boxes("POST", "/undo", {"operation_id": second})
    boxes("POST", "/undo", {"operation_id": first})
    assert places(boxes) == {**BACK, "recent": ["Last"]}


@pytest.mark.parametrize("order", ["deletion first", "move first"])
def test_undo_of_a_deletion_and_of_a_move_before_it_leaves_the_card_where_it_was_first(boxes, order):
    scan = scanning.scan_session
    scan.edit(["elsewhere"], {"storage": "Old"})
    deleted = delete_old(boxes)
    if order == "move first":
        scan.undo()
    boxes("POST", "/undo", {"operation_id": deleted})
    if order == "deletion first":
        assert places(boxes)["cards"] == ["Old"] * 3
        scan.undo()
    assert places(boxes) == BACK


def test_a_move_out_of_the_storage_undone_after_its_deletion_comes_back_with_it(boxes):
    scan = scanning.scan_session
    boxes("POST", "/collections/beta.json/storage", {"name": "Third", "type": "Box"}, 201)
    scan.edit(["ready"], {"storage": "Third"})
    deleted = delete_old(boxes)
    scan.undo()
    assert scan.item("ready").storage == "Other"
    boxes("POST", "/undo", {"operation_id": deleted})
    assert places(boxes) == BACK


def test_choices_follow_a_deletion_that_met_a_full_disk(boxes, monkeypatch):
    scan, full = scanning.scan_session, [True]
    rename = scan.rename_storages

    def once_full(*args, **options):
        if full:
            full.clear()
            raise OSError(28, "No space left on device")
        return rename(*args, **options)

    monkeypatch.setattr(scan, "rename_storages", once_full)
    monkeypatch.setattr(combined.operations, "_retry_later", lambda: None)
    deleted = delete_old(boxes)
    assert not full
    combined.operations.recover()
    assert places(boxes)["decks"] == "Other" and places(boxes)["cards"] == ["Other"] * 3
    boxes("POST", "/undo", {"operation_id": deleted})
    assert places(boxes) == BACK


def test_a_deletion_that_an_earlier_version_did_can_be_undone(boxes):
    delete_old(boxes)
    scanning._storage_follows({"file": "beta.json", "from": "Other", "to": "Old", "only": {"scans": ["", "asked", "ready"], "choices": ["decks", "new_copies"]}, "undoes": "co-old"})
    assert places(boxes) == BACK


def test_undo_of_an_edit_brings_a_card_back_into_the_renamed_storage(boxes):
    scan = scanning.scan_session
    scan.edit(["ready"], {"storage": "Other"})
    boxes("PATCH", "/collections/beta.json/storage/Old", {"name": "New"})
    scan.undo()
    assert scan.item("ready").storage == "New"


def test_new_cards_go_to_the_deleted_collection_again_once_it_is_back(web):
    choose(web, "Gamma")
    choose(web, "beta")
    deleted = web("DELETE", "/collections/beta.json")["deleted_id"]
    assert target(web) == (None, "beta.json")
    web("POST", f"/collections/deleted/{deleted}/restore")  # any device or another program
    assert target(web) == ("beta.json", None) and opened(web) == ("beta.json", None)
    deleted = web("DELETE", "/collections/beta.json")["deleted_id"]
    choose(web, "Gamma")
    web("POST", f"/collections/deleted/{deleted}/restore")
    assert target(web) == ("Gamma.json", None), "somebody chose this one since"


def test_a_new_collection_of_the_same_name_is_not_the_deleted_one(web):
    choose(web, "beta")
    web("DELETE", "/collections/beta.json")
    web("POST", "/collections", {"name": "beta"}, 201)
    assert target(web) == (None, "beta.json")


def test_a_deleted_sample_collection_leaves_no_question_if_one_other_is_left(web):
    web("POST", "/collections", {"name": "Sample Collection"}, 201)
    choose(web, "Sample Collection")
    web("DELETE", "/collections/Alpha.json")
    deleted = web("DELETE", "/collections/Sample Collection.json")["deleted_id"]
    assert target(web) == (None, "Sample Collection.json"), "two are left and nobody chose one of them"
    web("POST", f"/collections/deleted/{deleted}/restore")
    web("DELETE", "/collections/beta.json")
    web("DELETE", "/collections/Sample Collection.json")
    assert target(web) == ("Gamma.json", None)


def test_the_storage_for_new_cards_follows_a_merge_and_its_undo(web):
    for name in ("Alpha", "beta"):
        web("POST", f"/collections/{name}.json/storage", {"name": "Box", "type": "Box"}, 201)
    web("PATCH", "/scan/session", {"collection": "beta.json", "defaults": {"storage": "Box"}})
    with scanning.scan_session.change() as draft:
        draft.add("a", state="ready", card_id=1, name="Test Dragon", storage="Box")
        draft.add("b", state="saved", card_id=1, name="Test Dragon", storage="Box", collection="beta.json")
    made = merge(web, "Alpha", "beta")

    def storages():
        now = scanning.scan_session
        return now.state.settings.defaults.storage, now.item("a").storage, now.item("b").storage
    [other] = [one["name"] for one in web("GET", "/collections/All.json/storage") if one["name"] != "Box"]
    assert target(web) == ("All.json", None) and storages() == (other, other, "Box")
    web("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert target(web) == ("beta.json", None) and storages() == ("Box", "Box", "Box")


def test_storage_undo_keeps_a_waiting_card_deliberately_moved_away_and_back(boxes):
    deleted = delete_old(boxes)
    boxes("POST", "/collections/beta.json/storage", {"name": "Third", "type": "Box"}, 201)
    scan = scanning.scan_session
    scan.edit(["ready"], {"storage": "Third"})
    scan.edit(["ready"], {"storage": "Other"})
    scan.edit(["asked"], {"condition": "Good"})
    scan._state = None  # reopen the saved session
    boxes("POST", "/undo", {"operation_id": deleted})
    assert places(boxes)["cards"] == ["Other", "Old", "Other"]
    scan.undo()  # the condition, not the storage
    assert places(boxes)["cards"] == ["Other", "Old", "Other"]


def test_storage_undo_returns_waiting_cards_when_the_merge_is_undone(boxes):
    deleted = delete_old(boxes)
    made = merge(boxes, "beta", "Gamma")
    boxes("POST", "/undo", {"operation_id": deleted})
    # The storage is back in beta, not in All. No scan should point to a missing storage.
    assert target(boxes) == ("All.json", None)
    assert places(boxes)["cards"] == ["Other"] * 3
    scanning.scan_session._state = None  # reopen the saved session
    boxes("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert target(boxes) == ("beta.json", None)
    assert places(boxes)["cards"] == ["Old", "Old", "Other"]


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_source_storage_can_be_renamed_around_undo_while_merged(boxes, when):
    deleted = delete_old(boxes)
    boxes("POST", "/collections/Alpha.json/storage", {"name": "Other", "type": "Box"}, 201)
    made = merge(boxes, "Alpha", "beta")
    if when == "before":
        boxes("PATCH", "/collections/beta.json/storage/Other", {"name": "Third"})
    boxes("POST", "/undo", {"operation_id": deleted})
    if when == "after":
        boxes("PATCH", "/collections/beta.json/storage/Other", {"name": "Third"})
    assert places(boxes)["cards"] == ["Other (beta)"] * 3
    scanning.scan_session._state = None
    boxes("POST", f"/collections/merges/{made['merge_id']}/undo")
    now = places(boxes)
    assert (now["scans"], now["cards"]) == ("Old", ["Old", "Old", "Third"])
