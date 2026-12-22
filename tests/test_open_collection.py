"""Which collection is open when the open one is gone, and that no change goes into another one."""

import pytest

from src.api import common
from src.core import persistence as persistence_module
from src.core.persistence import PersistenceManager
from src.services import preferences
from tests.web_helpers import WEB, server  # noqa: F401


@pytest.fixture
def web(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path / "data"))
    files = PersistenceManager(data_dir=str(tmp_path / "data" / "collections"))
    files.rename_listeners.append(preferences.collection_renamed)
    files.delete_listeners.append(preferences.collection_deleted)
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
    made = web("POST", "/collections/merge", {"first": "Gamma.json", "second": "Alpha.json", "name": "All", "same_storage": "rename", "same_copies": "average"}, 201)
    choose(web, "All")
    web("POST", f"/collections/merges/{made['merge_id']}/undo")
    assert opened(web) == ("beta.json", "All.json")


def test_what_the_server_keeps_cannot_be_sent(web):
    choose(web, "beta")
    web("PATCH", "/preferences", {"former_collections": ["Gamma.json"], "replaced_collection": "Gamma.json"})
    now = web("GET", "/preferences")
    assert (now["former_collections"], now["replaced_collection"]) == (["Alpha.json"], None)


@pytest.mark.parametrize("method, path, body", [
    ("PATCH", "/entries", {"entry": {"card_id": 1, "set_code": "A-1", "rarity": "Common"}, "changes": {"quantity": 0}}),
    ("PATCH", "/entries", {"entry": {"card_id": 1, "set_code": "A-1", "rarity": "Common"}, "changes": {}, "printing": {"set_code": "A-2", "rarity": "Common"}}),
    ("POST", "/batch", {"operations": [{"op": "remove", "quantity": 1, "entry": {"card_id": 1, "set_code": "A-1", "rarity": "Common"}}]}),
    ("POST", "/storage", {"name": "Box", "type": "Box"}),
])
def test_a_change_for_a_collection_that_is_gone_is_refused(web, method, path, body):
    choose(web, "beta")
    web("DELETE", "/collections/beta.json")
    before = {name: web("GET", f"/collections/{name}.json") for name in ("Alpha", "Gamma")}
    detail = web(method, f"/collections/beta.json{path}", body, 404)["detail"]
    assert "The collection 'beta' was deleted or renamed." in str(detail)
    assert before == {name: web("GET", f"/collections/{name}.json") for name in ("Alpha", "Gamma")}
