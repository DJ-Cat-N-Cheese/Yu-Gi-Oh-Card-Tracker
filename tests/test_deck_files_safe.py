"""Ways to lose a deck, its notes or other files, and what keeps them."""

import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.services.deck_library import DeckLibraryService
from tests.api_coverage_helpers import client, env, history  # noqa: F401

API = "/api/v1"


def make(client, name, folder="main", main=(1,), notes=None):  # noqa: F811
    assert client.post(f"{API}/decks", json={"name": name, "folder": folder, "main": list(main)}).status_code == 201
    if notes:
        assert client.patch(f"{API}/decks/{name}/metadata", params={"folder": folder},
                            json={"notes": notes, "favorite": True}).status_code == 200


def decks_on_disk(env):  # noqa: F811
    root = env.tmp / "decks"
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.suffix == ".ydk")


def notes_after_restart(env):  # noqa: F811
    return {entry.key: entry.notes for entry in DeckLibraryService(env.pm).list_deck_entries()}


# --------------------------------------------------------------------------- a folder with other files


@pytest.mark.parametrize("mode", ["move_to_main", "delete_contents"])
def test_deleting_a_folder_touches_only_decks(client, env, mode):  # noqa: F811
    make(client, "Magic", "Casual", notes="mine")
    make(client, "Deep", "Casual/Empty after")
    folder = env.tmp / "decks" / "Casual"
    (folder / "scans").mkdir()
    (folder / "scans" / "photo.jpg").write_bytes(b"picture")
    (folder / "rules.txt").write_text("house rules")
    answer = client.request("DELETE", f"{API}/deck-folders", params={"path": "Casual", "mode": mode}).json()
    assert answer["left"] == ["rules.txt", "scans/photo.jpg"]
    assert (folder / "scans" / "photo.jpg").read_bytes() == b"picture"
    assert (folder / "rules.txt").read_text() == "house rules"
    assert not (folder / "Empty after").exists()
    assert decks_on_disk(env) == (["Deep.ydk", "Magic.ydk"] if mode == "move_to_main" else [])
    assert DeckLibraryService(env.pm).files_left("Casual") == ["rules.txt", "scans/photo.jpg"]
    if mode == "move_to_main":
        assert notes_after_restart(env)["main/Magic.ydk"] == "mine"


@pytest.mark.parametrize("mode", ["move_to_main", "delete_contents"])
def test_a_folder_with_only_decks_goes(client, env, mode):  # noqa: F811
    make(client, "Magic", "Casual")
    (env.tmp / "decks" / "Casual" / ".DS_Store").write_bytes(b"")
    client.request("DELETE", f"{API}/deck-folders", params={"path": "Casual", "mode": mode})
    assert not (env.tmp / "decks" / "Casual").exists()


# --------------------------------------------------------------------------- names on the disk


def folders(client):  # noqa: F811
    return [node["path"] for node in client.get(f"{API}/decks/tree").json()]


def test_a_folder_is_exactly_the_one_that_is_named(client, env):  # noqa: F811
    for name in ("A&B", "AB"):
        (env.tmp / "decks" / name).mkdir()
        (env.tmp / "decks" / name / "D.ydk").write_text("#main\n1\n")
    answer = client.request("DELETE", f"{API}/deck-folders", params={"path": "A&B", "mode": "delete_contents"})
    assert answer.json()["deleted"] == "A&B"
    assert decks_on_disk(env) == ["AB/D.ydk"]


def test_a_folder_with_other_characters_works_everywhere(client, env):  # noqa: F811
    (env.tmp / "decks" / "Fun & Co.").mkdir()
    make(client, "D", "Fun & Co.", notes="mine")
    assert client.get(f"{API}/decks/D", params={"folder": "Fun & Co."}).json()["folder"] == "Fun & Co."
    assert client.patch(f"{API}/deck-folders", json={"path": "Fun & Co.", "color": "red"}).status_code == 200
    assert client.post(f"{API}/deck-folders/rename", json={"path": "Fun & Co.", "new_path": "Fun"}).status_code == 200
    assert notes_after_restart(env) == {"Fun/D.ydk": "mine"}


@pytest.mark.parametrize("name", ["A&B", "v1.2", "x/A&B", "Fire \U0001F525"])
def test_a_new_folder_name_is_refused_not_changed(client, env, name):  # noqa: F811
    make(client, "D", "Old")
    assert client.post(f"{API}/deck-folders", json={"path": name}).status_code == 400
    assert client.post(f"{API}/deck-folders/rename", json={"path": "Old", "new_path": name}).status_code == 400
    assert client.post(f"{API}/decks/D/move", params={"folder": "Old"}, json={"destination_folder": name}).status_code == 400
    assert folders(client) == ["main", "Old"]


@pytest.mark.parametrize("asked", ["blue", "BLUE.YDK", " Blue "])
def test_a_deck_is_found_in_any_case_and_keeps_its_details(client, env, asked):  # noqa: F811
    make(client, "Blue", "Tour", notes="mine")
    params = {"folder": "tour"}
    assert client.get(f"{API}/decks/{asked}", params=params).json()["filename"] == "Blue.ydk"
    assert client.patch(f"{API}/decks/{asked}/metadata", params=params, json={"tags": ["t"]}).json()["key"] == "Tour/Blue.ydk"
    assert client.put(f"{API}/decks/{asked}", params=params, json={"main": [2]}).json()["filename"] == "Blue.ydk"
    assert client.post(f"{API}/decks/{asked}/move", params=params, json={"destination_folder": "main"}).status_code == 200
    assert notes_after_restart(env) == {"main/Blue.ydk": "mine"}
    assert client.delete(f"{API}/decks/{asked}").status_code == 200
    assert decks_on_disk(env) == []


def test_case_of_a_deck_and_a_folder_can_be_changed(client, env):  # noqa: F811
    make(client, "blue", "tour", notes="mine")
    assert client.post(f"{API}/decks/blue/rename", params={"folder": "tour"}, json={"new_name": "Blue"}).status_code == 200
    assert client.post(f"{API}/deck-folders/rename", json={"path": "tour", "new_path": "Tour"}).status_code == 200
    assert notes_after_restart(env) == {"Tour/Blue.ydk": "mine"}


def test_accents_stored_either_way_are_the_same_name(client, env):  # noqa: F811
    composed = "Pok\u00e9mon"
    split = unicodedata.normalize("NFD", composed)
    (env.tmp / "decks" / f"{split}.ydk").write_text("#main\n1\n1\n")
    assert client.post(f"{API}/decks", json={"name": composed, "main": [2]}).status_code == 409
    make(client, composed, "Old", main=(3,))
    moved = client.request("DELETE", f"{API}/deck-folders", params={"path": "Old"}).json()["moved"]
    assert moved[0]["to"] == f"main/{composed} (2).ydk"
    assert client.get(f"{API}/decks/{composed}").json()["main"] == [1, 1]


# --------------------------------------------------------------------------- a new deck never replaces one


@pytest.mark.parametrize("path, body", [
    ("/decks", lambda name, card: {"name": name, "main": [card]}),
    ("/decks/import", lambda name, card: {"name": name, "ydk": f"#main\n{card}\n"}),
])
@pytest.mark.parametrize("second", ["Same", "same"])
def test_two_devices_cannot_create_the_same_deck(client, env, path, body, second):  # noqa: F811
    for number in range(10):
        together = threading.Barrier(2)

        def create(name, card):
            together.wait()
            return client.post(API + path, json=body(name, card)).status_code

        with ThreadPoolExecutor(2) as pool:
            answers = sorted(pool.map(create, (f"Same {number}", f"{second} {number}"), (1, 2)))
        assert answers == [201, 409]


def test_import_replaces_only_when_asked(client, env):  # noqa: F811
    make(client, "D")
    body = {"name": "d", "ydk": "#main\n2\n"}
    assert client.post(f"{API}/decks/import", json=body).status_code == 409
    assert client.post(f"{API}/decks/import", json={**body, "overwrite": True}).status_code == 201
    assert client.get(f"{API}/decks/D").json()["main"] == [2]
    assert decks_on_disk(env) == ["D.ydk"]
