"""One lasting undo for decks and their folders, whatever changed them. All decks are invented."""

import json
import os
import time

import pytest

from src.services import deck_undo
from src.services.deck_library import DeckLibraryService
from tests.api_coverage_helpers import client, env  # noqa: F401

API = "/api/v1"
MAIN = [1] * 3 + [2] * 3


@pytest.fixture
def web(client):  # noqa: F811

    def send(method, address, body=None, status=200, headers=None, **params):
        answer = client.request(method, API + address, json=body, params=params or None, headers=headers)
        assert status is None or answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    send("POST", "/deck-folders", {"path": "Cup", "color": "#aa3344", "description": "2026"}, 201)
    send("POST", "/decks", {"name": "Tide", "folder": "Cup", "main": MAIN, "extra": [], "side": [2]}, 201)
    send("PATCH", "/decks/Tide.ydk/metadata", {"notes": "Go first", "tags": ["water"]}, folder="Cup")
    return send


def state(env):  # noqa: F811
    """Everything there is of decks: files byte by byte, folders, notes, stars, styles."""
    decks = env.pm.decks_dir
    files = {}
    for root, folders, names in os.walk(decks):
        folders[:] = [name for name in folders if not name.startswith(".")]
        files[os.path.relpath(root, decks)] = None
        for name in names:
            if name.endswith(".ydk"):
                with open(os.path.join(root, name), "rb") as f:
                    files[os.path.relpath(os.path.join(root, name), decks)] = f.read()
    library = DeckLibraryService(env.pm)
    keys = [f"{os.path.dirname(name) or 'main'}/{os.path.basename(name)}" for name in files if files[name] is not None]
    return files, {key: library.details(key) for key in keys}, {path: library.folder_style(path) for path in library.folders()}


CHANGES = {
    "cards": ("PUT", "/decks/Tide.ydk", {"main": MAIN + [3], "extra": [], "side": []}, {"folder": "Cup"}),
    "import that replaces": ("POST", "/decks/import", {"name": "Tide", "folder": "Cup", "ydk": "#main\n3\n#extra\n!side\n", "overwrite": True}, {}),
    "import": ("POST", "/decks/import", {"name": "New", "ydk": "#main\n3\n#extra\n!side\n"}, {}),
    "create in a new folder": ("POST", "/decks", {"name": "New", "folder": "Away/Far", "main": [1], "extra": [], "side": []}, {}),
    "notes": ("PATCH", "/decks/Tide.ydk/metadata", {"notes": "Go second", "favorite": True}, {"folder": "Cup"}),
    "rename": ("POST", "/decks/Tide.ydk/rename", {"new_name": "Flood"}, {"folder": "Cup"}),
    "only capitals": ("POST", "/decks/Tide.ydk/rename", {"new_name": "TIDE"}, {"folder": "Cup"}),
    "move": ("POST", "/decks/Tide.ydk/move", {"destination_folder": "main"}, {"folder": "Cup"}),
    "move into a new folder": ("POST", "/decks/Tide.ydk/move", {"destination_folder": "Away/Far"}, {"folder": "Cup"}),
    "copy": ("POST", "/decks/Tide.ydk/duplicate", {}, {"folder": "Cup"}),
    "delete": ("DELETE", "/decks/Tide.ydk", None, {"folder": "Cup"}),
    "delete several": ("POST", "/decks/bulk-delete", {"decks": [{"folder": "Cup", "filename": "Tide.ydk"}]}, {}),
    "move several": ("POST", "/decks/bulk-move", {"decks": [{"folder": "Cup", "filename": "Tide.ydk"}], "destination_folder": "main"}, {}),
    "new folder": ("POST", "/deck-folders", {"path": "Cup/Finals", "color": "#112233"}, {}),
    "style": ("PATCH", "/deck-folders", {"path": "Cup", "color": "#00ff00"}, {}),
    "rename the folder": ("POST", "/deck-folders/rename", {"path": "Cup", "new_path": "League/Cup"}, {}),
    "rename the folder with its look": ("POST", "/deck-folders/rename", {"path": "Cup", "new_path": "League", "color": "#00ff00", "description": ""}, {}),
    "delete the folder, keep decks": ("DELETE", "/deck-folders", None, {"path": "Cup", "mode": "move_to_main"}),
    "delete the folder and its decks": ("DELETE", "/deck-folders", None, {"path": "Cup", "mode": "delete_contents"}),
}


@pytest.mark.parametrize("change", CHANGES)
def test_undo_brings_back_exactly_what_was_there(web, env, change):  # noqa: F811
    before = state(env)
    method, path, body, params = CHANGES[change]
    answer = web(method, path, body, None, **params)
    assert state(env) != before and answer.get("undo_id"), answer
    event = web("GET", "/history/events", kind="decks")["events"][0]
    detail = web("GET", f"/history/events/{event['id']}")
    assert detail["undo"]["reason"] == ""
    assert detail["undo"] == {**detail["undo"], "possible": True, "operation_id": answer["undo_id"]}

    deck_undo_memory_gone(env)  # as after a restart
    web("POST", "/undo", {"operation_id": answer["undo_id"]})
    assert state(env) == before
    detail = web("GET", f"/history/events/{event['id']}")
    assert detail["undone"] and "already" in detail["undo"]["reason"]
    assert web("POST", "/undo", {"operation_id": answer["undo_id"]}, 409)["detail"]["code"] == "already_undone"
    assert state(env) == before


def deck_undo_memory_gone(env):  # noqa: F811
    from src.api import common
    common.deck_library().undo._records.clear()


def cards(web, name="Tide", folder="Cup"):
    page = web("GET", f"/decks/{name}.ydk", folder=folder)
    return page["main"], page["side"]


def test_an_earlier_change_of_cards_is_undone_under_the_later_one(web):
    first = web("PUT", "/decks/Tide.ydk", {"main": [1, 1, 2, 2, 2], "extra": [], "side": [2]}, folder="Cup")["undo_id"]
    web("PUT", "/decks/Tide.ydk", {"main": [1, 1, 2, 2, 2, 3], "extra": [], "side": [2]}, folder="Cup")
    web("POST", "/decks/Tide.ydk/rename", {"new_name": "Flood"}, folder="Cup")
    web("POST", "/deck-folders/rename", {"path": "Cup", "new_path": "League"})
    web("POST", "/undo", {"operation_id": first})
    assert cards(web, "Flood", "League") == ([1, 1, 1, 2, 2, 2, 3], [2])


def test_what_does_not_fit_any_more_is_refused_with_the_reason_and_changes_nothing(web, env):  # noqa: F811
    added = web("PUT", "/decks/Tide.ydk", {"main": MAIN + [3], "extra": [], "side": [2]}, folder="Cup")["undo_id"]
    web("PUT", "/decks/Tide.ydk", {"main": MAIN, "extra": [], "side": [2]}, folder="Cup")
    noted = web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "a"}, folder="Cup")["undo_id"]
    web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "b"}, folder="Cup")
    renamed = web("POST", "/decks/Tide.ydk/rename", {"new_name": "Flood"}, folder="Cup")["undo_id"]
    made = web("POST", "/decks", {"name": "Tide", "folder": "Cup", "main": [1], "extra": [], "side": []}, 201)["undo_id"]
    web("PUT", "/decks/Tide.ydk", {"main": [2], "extra": [], "side": []}, folder="Cup")
    before = state(env)
    for one, reason in {added: "The cards of Flood were changed since", noted: "Flood: notes changed since",
                        renamed: "A deck called Tide is there by now", made: "Tide was changed since"}.items():
        assert web("POST", "/undo", {"operation_id": one}, 409)["detail"]["message"] == reason
    assert state(env) == before


def test_no_undo_of_an_added_folder_takes_later_decks_along(web):
    made = web("POST", "/deck-folders", {"path": "Box"}, 201)["undo_id"]
    web("POST", "/decks", {"name": "Late", "folder": "Box", "main": [1], "extra": [], "side": []}, 201)
    assert "something in the folder Box" in web("POST", "/undo", {"operation_id": made}, 409)["detail"]["message"]


def test_all_parts_or_none_when_it_fails_halfway(web, env, monkeypatch):  # noqa: F811
    from src.api import common
    gone = web("DELETE", "/deck-folders", None, path="Cup", mode="delete_contents")["undo_id"]
    before = state(env)

    def full(*_, **__):
        raise OSError("No space left")

    with monkeypatch.context() as patch:
        patch.setattr(common.deck_library(), "restore_decks", full)
        assert "No space left" in web("POST", "/undo", {"operation_id": gone}, 507)["detail"]["message"]
    assert state(env) == before, "the folder that was back already is gone again"
    web("POST", "/undo", {"operation_id": gone})
    assert cards(web) == (MAIN, [2])


def test_the_last_change_of_an_earlier_visit(web, env):  # noqa: F811
    assert web("GET", "/decks/Tide.ydk", folder="Cup")["last_change"] is None
    for more in ([3], [3, 3]):
        page = web("PUT", "/decks/Tide.ydk", {"main": MAIN + more, "extra": [], "side": [2]}, folder="Cup")
    deck_undo_memory_gone(env)
    web("POST", "/decks/Tide.ydk/rename", {"new_name": "Flood"}, folder="Cup")
    for left in (MAIN + [3], MAIN):
        last = web("GET", "/decks/Flood.ydk", folder="Cup")["last_change"]
        assert last["reason"] is None
        web("POST", "/undo", {"operation_id": last["undo_id"]})
        assert cards(web, "Flood")[0] == left
    assert page["last_change"]["undo_id"] == page["undo_id"]
    assert web("GET", "/decks/Flood.ydk", folder="Cup")["last_change"] is None
    web("DELETE", "/decks/Flood.ydk", folder="Cup")
    web("POST", "/decks", {"name": "Flood", "folder": "Cup", "main": [1], "extra": [], "side": []}, 201)
    assert [one["summary"] for one in web("GET", "/undo", scope="deck:Cup/Flood")["operations"]] == ["Created the deck Flood"]


def test_nothing_changed_needs_no_undo(web):
    page = web("GET", "/decks/Tide.ydk", folder="Cup")
    assert web("PUT", "/decks/Tide.ydk", {key: page[key] for key in ("main", "extra", "side")}, folder="Cup")["undo_id"] is None
    assert web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "Go first"}, folder="Cup")["undo_id"] is None


def test_a_damaged_or_foreign_record_costs_nothing(web, env):  # noqa: F811
    folder = os.path.join(env.pm.decks_dir, ".undo")
    for name, text in (("deck-x-1.json", "{"), ("deck-y-1.json", json.dumps({"id": "other"})), ("notes.txt", "mine")):
        with open(os.path.join(folder, name), "w") as f:
            f.write(text)
    undo_id = web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "x"}, folder="Cup")["undo_id"]
    web("POST", "/undo", {"operation_id": undo_id})
    assert web("POST", "/undo", {"operation_id": "deck-y-1"}, 404)


def test_records_that_cannot_be_written_do_not_stop_the_change(web, env, monkeypatch):  # noqa: F811
    def full():
        raise OSError("full")

    real = env.pm._atomic_write_text
    monkeypatch.setattr(env.pm, "_atomic_write_text", lambda path, *a, **k: full() if ".undo" in path else real(path, *a, **k))
    page = web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "x"}, folder="Cup")
    assert page["undo_id"] is None and page["notes"] == "x"


def test_only_the_newest_are_kept_and_many_stay_fast(web, env, monkeypatch):  # noqa: F811
    folder = os.path.join(env.pm.decks_dir, ".undo")
    for number in range(3000):
        with open(os.path.join(folder, f"deck-old{number}-1.json"), "w") as f:
            json.dump({"id": f"deck-old{number}-1", "at": number + 1, "event": f"old{number}", "summary": "", "undoes": None,
                       "parts": [{"k": "cards", "deck": f"main/{number}.ydk", "before": "1\n", "after": "2\n"}]}, f)
    web("GET", "/decks/Tide.ydk", folder="Cup")
    start = time.perf_counter()
    web("GET", "/decks/Tide.ydk", folder="Cup")
    assert time.perf_counter() - start < 0.5
    monkeypatch.setattr(deck_undo, "MAX_KEPT", 100)
    undo_id = web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "x"}, folder="Cup")["undo_id"]
    assert len(os.listdir(folder)) == 100
    web("POST", "/undo", {"operation_id": undo_id})


def look(env):  # noqa: F811
    """``state``, where a folder that never had a look and one with the usual look are the same."""
    files, details, styles = state(env)
    return files, details, {path: style or {"color": "", "icon": "folder", "description": ""} for path, style in styles.items()}


@pytest.mark.parametrize("change", CHANGES)
def test_an_undo_can_be_undone_and_that_again(web, env, change):  # noqa: F811
    before = look(env)
    method, path, body, params = CHANGES[change]
    first = web(method, path, body, None, **params)["undo_id"]
    changed = look(env)
    undo = web("POST", "/undo", {"operation_id": first})["operation_id"]
    assert look(env) == before
    first_event, undo_event = (next(one for one in web("GET", "/history/events", kind="decks")["events"] if one["id"] in name) for name in (first, undo))
    detail = web("GET", f"/history/events/{undo_event['id']}")["undo"]
    assert (detail["possible"], detail["operation_id"], detail["reason"]) == (True, undo, "") and first_event["undone"]

    again = web("POST", "/undo", {"operation_id": undo})["operation_id"]
    assert look(env) == changed
    rows = {one["id"]: one for one in web("GET", "/history/events", kind="decks")["events"]}
    assert (rows[first_event["id"]]["undone"], rows[undo_event["id"]]["undone"]) == (False, True)
    assert next(iter(rows.values()))["summary"].startswith("Done again: ")
    web("POST", "/undo", {"operation_id": undo}, 409)

    web("POST", "/undo", {"operation_id": again})
    assert look(env) == before
    rows = {one["id"]: one for one in web("GET", "/history/events", kind="decks")["events"]}
    assert rows[first_event["id"]]["undone"] and len(rows) >= 4


def test_the_last_change_says_who_made_it_when_and_what_was_there(web, env):  # noqa: F811
    started = time.time()
    web("PUT", "/decks/Tide.ydk", {"main": MAIN + [3], "extra": [], "side": [2]}, folder="Cup")
    last = web("GET", "/decks/Tide.ydk", folder="Cup")["last_change"]
    assert last["before"] == {"main": MAIN, "extra": [], "side": [2]} and started - 1 <= last["at"] <= time.time() + 1
    assert last["by"] and last["source"] and last["by_key"] is (last["source"] == "api" and last["by_key"])


@pytest.mark.parametrize("old, new, now, back", [
    ([2, 3, 3], [2, 3], [2, 2, 3], [2, 2, 3, 3]),       # to its other copies
    ([1, 2, 3], [1, 3], [1, 1, 3], [1, 1, 2, 3]),       # behind the one it lay behind
    ([2, 3], [3], [3, 4], [2, 3, 4]),                   # at the front
    ([1, 2, 3], [1], [1, 4], [1, 2, 3, 4]),             # several, in their order
    ([1, 2], [1], [4], [4, 2]),                         # its neighbour is gone
])
def test_a_card_comes_back_to_its_place(old, new, now, back):
    text = lambda main: "\n".join(["#main", *map(str, main), "#extra", "!side", ""])
    assert deck_undo.cards_back(text(now), text(old), text(new))["main"] == back
