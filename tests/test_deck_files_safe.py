"""Ways to lose a deck, its notes or other files, and what keeps them."""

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
