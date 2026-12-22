"""The last choices of the pages before the web app are taken over once, and never replace one made in the web app."""

import json

import pytest

from src.core import persistence as persistence_module
from src.services import older_choices, preferences
from tests.test_web_server_process import process  # noqa: F401
from tests.web_helpers import server  # noqa: F401

# As the pages of 969e30f7 wrote them, with invented names.
OLD = {
    "last_collection": "Zebra.json", "bulk_selected_collection": "Zebra.json", "collection_only_owned": True, "collection_view_scope": "collectors",
    "collection_view_mode": "list", "collection_sort_by": "Newest", "collection_sort_descending": True, "bulk_default_lang": "DE", "bulk_default_cond": "Good",
    "bulk_default_first": True, "bulk_default_storage": "Oak Box", "bulk_library_sort_by": "Set Code", "bulk_library_sort_desc": False,
    "bulk_collection_sort_by": "Quantity", "bulk_collection_sort_desc": True, "bulk_update_apply_storage": True, "storage_detail_sort_by": "Position",
    "storage_detail_sort_desc": False, "storage_sort_by": "Count", "storage_sort_desc": True, "deck_builder_last_deck": "Azure Lanterns",
    "deck_builder_last_deck_group": "Fun", "deck_builder_last_banlist": "TCG_2026-10-19", "deck_builder_only_owned": False, "deck_builder_sort_by": "ATK",
    "deck_builder_sort_desc": True, "db_editor_sort_by": "Name", "db_editor_sort_descending": True, "db_editor_view_mode": "grid",
    "scan_update_apply_storage": True, "scan_update_apply_cond": False, "scan_default_first": True,
}
NEW = {
    "collection": "Zebra.json", "cards": {"owned": True, "view": "printings", "look": "list", "sort": "-changed"},
    "new_copies": {"language": "DE", "condition": "Good", "first_edition": True, "storage": "Oak Box"}, "decks": {"banlist": "TCG_2026-10-19"},
    "choices": {"add.sort": "set_code", "add_collection.sort": "-copies", "storage.sort": "position", "storages.sort": "-copies", "deck_search.sort": "attack",
                "deck_search.owned": False, "decks.last": "Fun/Azure Lanterns.ydk", "catalog.order_printings": "-name", "catalog.look": "tiles", "scan.update": ["storage"]},
}


@pytest.fixture
def start(server, tmp_path, monkeypatch):  # noqa: F811
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(data))
    client = server.browser()
    monkeypatch.setattr(older_choices.persistence, "list_collections", lambda: ["Demo.json", "Zebra.json"])

    def run(old, new=None, language="en"):
        monkeypatch.setattr(older_choices.config_manager, "get_language", lambda: language)
        if old is not None:
            (data / "ui_state.json").write_text(old if isinstance(old, str) else json.dumps(old))
        if new is not None:
            (data / "preferences.json").write_text(json.dumps(new))
        older_choices.take_over()
        body = client.get("/api/v1/preferences").json()
        return {name: {key: one for key, one in value.items() if one is not None} if isinstance(value, dict) else value
                for name, value in body.items() if value not in (None, {}) and value != dict.fromkeys(value if isinstance(value, dict) else ())}

    return run


def test_every_choice_with_a_counterpart_is_taken_over(start):
    assert start(OLD) == NEW


def test_only_once_and_what_was_changed_since_stays(start):
    start(OLD)
    preferences.update_preferences({"new_copies": {"first_edition": False, "storage": None}, "collection": "Demo.json"})
    after = start({**OLD, "bulk_default_cond": "Played"})
    assert after["collection"] == "Demo.json"
    assert after["new_copies"] == {"language": "DE", "condition": "Good", "first_edition": False}


def test_choices_made_in_the_web_app_before_win_also_a_forgotten_one(start):
    found = start(OLD, {"collection": "Demo.json", "cards": {"view": "cards"}, "new_copies": {"storage": None}, "guest": False})
    assert found["collection"] == "Demo.json" and found["guest"] is False
    assert found["cards"] == {**NEW["cards"], "view": "cards"}
    assert found["new_copies"] == {"language": "DE", "condition": "Good", "first_edition": True}


def test_the_language_of_the_cards_was_the_language_of_new_copies(start):
    assert start({"last_collection": "Zebra.json"}, language="de")["new_copies"] == {"language": "DE"}


def test_a_new_installation_gets_nothing_and_no_file(start, tmp_path):
    assert start(None, language="de") == {}
    assert not (tmp_path / "data" / "preferences.json").exists()


@pytest.mark.parametrize("old", ["not json", "[]", {"last_collection": 5, "collection_sort_by": [], "bulk_default_first": "yes", "deck_builder_last_banlist": None},
                                 {"last_collection": "Gone.json", "collection_sort_by": "Beauty"}])
def test_what_nobody_understands_is_left_out(start, old):
    assert start(old) == {}


def test_a_choice_that_was_never_valid_does_not_take_the_others_with_it(start):
    assert start({"bulk_default_storage": "x" * 300, "bulk_default_cond": "Good"})["new_copies"] == {"condition": "Good"}


@pytest.mark.parametrize("by, down, taken", [("ATK", True, "attack"), ("ATK", False, "-attack"), ("Name", True, "-name"), ("Set Code", False, "set_code"),
                                             ("Price", True, "price"), ("Quantity", False, "-copies")])
def test_in_the_deck_search_minus_means_the_other_way_round_than_usual(start, by, down, taken):
    assert start({"deck_builder_sort_by": by, "deck_builder_sort_desc": down})["choices"] == {"deck_search.sort": taken}


@pytest.mark.parametrize("old, taken", [
    ({"bulk_library_sort_desc": True}, {"add.sort": "-name"}), ({"bulk_library_sort_by": "ATK"}, {"add.sort": "attack"}),
    ({"bulk_collection_sort_desc": False}, {"add_collection.sort": "newest"}), ({"bulk_collection_sort_by": "ATK"}, {"add_collection.sort": "-attack"}),
])
def test_half_an_order_is_completed_with_what_the_old_page_began_with(start, old, taken):
    assert start(old)["choices"] == taken


@pytest.mark.parametrize("damaged", ['{"collection": "Demo', "[]", ""])
def test_older_choices_do_not_come_back_when_the_new_ones_are_damaged(start, tmp_path, damaged):
    start(OLD)
    file = tmp_path / "data" / "preferences.json"
    file.write_text(damaged)
    assert start(OLD) == {}
    assert file.read_text() == damaged
    preferences.update_preferences({"collection": "Demo.json"})  # the next choice makes the file whole again
    assert start(OLD) == {"collection": "Demo.json", "former_collections": []}
    file.write_text(damaged)
    preferences.collection_deleted("Gone.json")  # it was the only one, so it was open; this writes the file too
    assert json.loads(file.read_text())["replaced_collection"] == "Gone.json"
    assert "new_copies" not in start(OLD)


@pytest.fixture
def old_data(tmp_path):
    (tmp_path / "data" / "collections").mkdir(parents=True)
    for name in ("Demo", "Zebra"):
        (tmp_path / "data" / "collections" / f"{name}.json").write_text(json.dumps({"name": name, "cards": []}))
    (tmp_path / "data" / "ui_state.json").write_text(json.dumps(OLD))


def test_the_first_start_does_it_before_anybody_can_ask(old_data, process):  # noqa: F811
    connection = process.connect()
    connection.request("GET", "/api/v1/preferences", headers=process.user)
    found = json.loads(connection.getresponse().read())
    assert found["collection"] == "Zebra.json" and found["new_copies"] == NEW["new_copies"]
