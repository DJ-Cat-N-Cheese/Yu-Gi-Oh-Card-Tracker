"""Ways to lose a deck, its notes or other files, and what keeps them."""

import json
import os
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.core.models import Deck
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
def test_a_deck_that_stays_in_a_deleted_folder_is_named_with_its_reason(client, env, monkeypatch, mode):  # noqa: F811
    from src.core import persistence

    for name in "AB":
        make(client, name, "Tour")

    class Locked:
        def __getattr__(self, name):
            return getattr(os, name)

        def remove(self, path):
            return self.refuse(os.remove, path)

        def replace(self, path, target):
            return self.refuse(os.replace, path, target)

        def refuse(self, change, path, *rest):
            if str(path).endswith("B.ydk"):
                raise PermissionError(13, "Permission denied")
            return change(path, *rest)

    monkeypatch.setattr(persistence, "os", Locked())
    answer = client.request("DELETE", f"{API}/deck-folders", params={"path": "Tour", "mode": mode}).json()
    assert answer["errors"] == [{"folder": "Tour", "filename": "B.ydk", "error": "Permission denied"}]
    assert "Tour/B.ydk could not be" in history("deck_folder")[0]["summary"]
    assert "Tour/B.ydk" in decks_on_disk(env)


def test_a_comment_never_becomes_a_card(client, env):  # noqa: F811
    text = "#Deck\u0085 2024\n#main\r\n1\r2\n# a\u20285\n!side\n3"
    deck = client.post(f"{API}/decks/import", json={"name": "A", "ydk": text}).json()
    assert (deck["main"], deck["side"]) == ([1, 2], [3])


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


def test_names_that_differ_only_in_case_stay_apart_where_the_disk_keeps_both(client, env):  # noqa: F811
    root = env.tmp / "decks"
    (root / "Tour").mkdir()
    try:
        (root / "tour").mkdir()
    except FileExistsError:
        pytest.skip("this disk does not keep both")
    for folder in ("Tour", "tour"):
        for name in ("Blue", "blue"):
            (root / folder / f"{name}.ydk").write_text("#main\n1\n")
    assert client.delete(f"{API}/decks/blue", params={"folder": "tour"}).status_code == 200
    assert client.get(f"{API}/decks/BLUE", params={"folder": "Tour"}).status_code == 404  # either could be meant
    assert client.post(f"{API}/decks/blue/rename", params={"folder": "Tour"}, json={"new_name": "Blue"}).status_code == 409
    assert client.post(f"{API}/decks", json={"name": "BLUE", "folder": "Tour", "main": [2]}).status_code == 409
    assert client.request("DELETE", f"{API}/deck-folders", params={"path": "tour"}).json()["deleted"] == "tour"
    assert decks_on_disk(env) == ["Blue.ydk", "Tour/Blue.ydk", "Tour/blue.ydk"]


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


# --------------------------------------------------------------------------- details move with their deck


class Stop(BaseException):
    """The process ends here."""


def full_disk_for_details(env, monkeypatch, after=0):  # noqa: F811
    """The disk is full once the details were saved ``after`` more times."""
    write, saves = env.pm._atomic_write_text, []

    def full(path, *args, **kwargs):
        if path.endswith(".deck_library.json"):
            saves.append(path)
            if len(saves) > after:
                raise OSError(28, "No space left on device")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(env.pm, "_atomic_write_text", full)


CHANGES = {
    "bulk move": lambda library: library.bulk_move_decks([("Old", n) for n in "ABC"], "New"),
    "move": lambda library: library.move_deck("A", "Old", "New"),
    "rename": lambda library: library.rename_deck("A", "Z", "Old"),
    "rename folder": lambda library: library.rename_folder("Old", "New"),
    "delete folder": lambda library: library.delete_folder("Old"),
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("saves_before_full", [0, 1])
def test_a_full_disk_never_costs_details(client, env, monkeypatch, change, saves_before_full):  # noqa: F811
    for name in "ABC":
        make(client, name, "Old", notes=f"notes {name}")
    before = decks_on_disk(env)
    library = DeckLibraryService(env.pm)
    full_disk_for_details(env, monkeypatch, saves_before_full)
    if saves_before_full:
        CHANGES[change](library)
        assert decks_on_disk(env) != before
    else:
        with pytest.raises(OSError):
            CHANGES[change](library)
        assert decks_on_disk(env) == before
    assert sorted(notes_after_restart(env).values()) == ["notes A", "notes B", "notes C"]
    assert sorted(entry.notes for entry in library.list_deck_entries()) == ["notes A", "notes B", "notes C"]


def test_a_stop_in_a_bulk_move_costs_no_details(client, env, monkeypatch):  # noqa: F811
    for name in "ABC":
        make(client, name, notes=f"notes {name}")
    write, move, moved = env.pm._atomic_write_text, env.pm.move_deck, []

    def stop(*args):
        if len(moved) == 2:
            monkeypatch.setattr(env.pm, "_atomic_write_text", lambda *a, **k: (_ for _ in ()).throw(Stop()))
            raise Stop()
        moved.append(args)
        return move(*args)

    monkeypatch.setattr(env.pm, "move_deck", stop)
    with pytest.raises(Stop):
        DeckLibraryService(env.pm).bulk_move_decks([("main", n) for n in "ABC"], "New")
    monkeypatch.setattr(env.pm, "_atomic_write_text", write)
    assert notes_after_restart(env) == {"New/A.ydk": "notes A", "New/B.ydk": "notes B", "main/C.ydk": "notes C"}


def test_a_folder_that_is_half_deleted_costs_no_details(client, env, monkeypatch):  # noqa: F811
    for name in "ABC":
        make(client, name, "Old", notes=f"notes {name}")
    resolve, asked = env.pm._resolve_safe_deck_path, []

    def stop(*parts):
        if str(parts[-1]).endswith(".ydk"):
            asked.append(parts)
            if len(asked) == 3:
                raise RuntimeError("anything but a file error")
        return resolve(*parts)

    monkeypatch.setattr(env.pm, "_resolve_safe_deck_path", stop)
    with pytest.raises(RuntimeError):
        DeckLibraryService(env.pm).delete_folder("Old")
    monkeypatch.setattr(env.pm, "_resolve_safe_deck_path", resolve)
    assert notes_after_restart(env) == {"main/A.ydk": "notes A", "main/B.ydk": "notes B", "Old/C.ydk": "notes C"}


def test_a_refused_move_leaves_the_details_of_both_decks(client, env):  # noqa: F811
    make(client, "A", notes="mine")
    make(client, "A", "New", notes="theirs")
    make(client, "A", "Third", notes="third")
    body = {"destination_folder": "New"}
    assert client.post(f"{API}/decks/A/move", json=body).status_code == 409
    result = DeckLibraryService(env.pm).bulk_move_decks([("main", "A"), ("Third", "A")], "Free")
    assert (len(result["moved"]), len(result["errors"])) == (1, 1)
    assert notes_after_restart(env) == {"Free/A.ydk": "mine", "New/A.ydk": "theirs", "Third/A.ydk": "third"}


def test_details_wait_for_a_file_that_is_missing_for_a_while(client, env, monkeypatch):  # noqa: F811
    from src.services import deck_library

    make(client, "A", notes="mine")
    path = env.tmp / "decks" / "A.ydk"
    content = path.read_bytes()
    path.unlink()
    assert notes_after_restart(env) == {}
    path.write_bytes(content)
    assert notes_after_restart(env) == {"main/A.ydk": "mine"}

    path.unlink()
    assert notes_after_restart(env) == {}
    monkeypatch.setattr(deck_library, "KEEP_MISSING_DETAILS_SECONDS", -1)
    assert notes_after_restart(env) == {}
    path.write_bytes(content)
    assert notes_after_restart(env) == {"main/A.ydk": ""}


@pytest.mark.parametrize("what", ["deck", "folder"])
def test_changing_the_case_of_a_name_keeps_the_changes_of_both(client, env, what):  # noqa: F811
    make(client, "Blue", "Tour")
    open_elsewhere = env.pm.load_deck("Blue.ydk", "Tour")
    if what == "deck":
        client.post(f"{API}/decks/Blue/rename", params={"folder": "Tour"}, json={"new_name": "BLUE"})
    else:
        client.post(f"{API}/deck-folders/rename", json={"path": "Tour", "new_path": "TOUR"})
    now = env.pm.load_deck("blue.ydk", "tour")
    now.main.append(5)
    env.pm.save_deck(now, "blue.ydk", "tour")
    open_elsewhere.main.append(7)
    env.pm.save_deck(open_elsewhere, "Blue.ydk", "Tour")
    assert env.pm.load_deck("blue.ydk", "tour").main == [1, 5, 7]
    assert len(decks_on_disk(env)) == 1


NEW_DECKS = {
    "create": ("POST", "decks", {"name": "A", "main": [2]}),
    "import": ("POST", "decks/import", {"name": "A", "ydk": "#main\n2\n"}),
    "import and replace": ("POST", "decks/import", {"name": "A", "ydk": "#main\n2\n", "overwrite": True}),
    "save": ("PUT", "decks/A", {"main": [2]}),
    "copy": ("POST", "decks/B/duplicate", {"new_name": "A"}),
}


@pytest.mark.parametrize("how", NEW_DECKS)
@pytest.mark.parametrize("seen_missing", [True, False])
def test_a_new_deck_never_gets_the_notes_of_another_one(client, env, how, seen_missing):  # noqa: F811
    make(client, "A", notes="of the first deck")
    client.post(f"{API}/decks", json={"name": "B", "main": [2]})
    (env.tmp / "decks" / "A.ydk").unlink()  # not by the app, so the notes wait for it
    if seen_missing:
        client.get(f"{API}/decks")
    method, path, body = NEW_DECKS[how]
    assert client.request(method, f"{API}/{path}", json=body).status_code in (200, 201)
    assert notes_after_restart(env) == {"main/A.ydk": "", "main/B.ydk": ""}


def test_notes_keep_waiting_if_the_new_deck_cannot_be_saved(client, env, monkeypatch):  # noqa: F811
    make(client, "A", notes="mine")
    path = env.tmp / "decks" / "A.ydk"
    content = path.read_bytes()
    path.unlink()
    monkeypatch.setattr(env.pm, "save_deck", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")))
    with pytest.raises(OSError):
        DeckLibraryService(env.pm).add_deck(Deck(main=[2]), "A")
    path.write_bytes(content)
    assert notes_after_restart(env) == {"main/A.ydk": "mine"}


# --------------------------------------------------------------------------- the details file


def sidecar(env):  # noqa: F811
    return env.tmp / "decks" / ".deck_library.json"


@pytest.mark.parametrize("damage", [lambda text: text[:-5], lambda text: "[]"])
def test_a_damaged_details_file_is_put_aside(client, env, damage):  # noqa: F811
    make(client, "A", notes="mine")
    damaged = damage(sidecar(env).read_text())
    sidecar(env).write_text(damaged)
    library = DeckLibraryService(env.pm)
    assert [entry.key for entry in library.list_deck_entries()] == ["main/A.ydk"]
    kept = list((env.tmp / "decks").glob(".deck_library.damaged-*.json"))
    assert [path.read_text() for path in kept] == [damaged]
    assert kept[0].name in library.details_problem()
    assert kept[0].name in history("deck_folder")[0]["summary"]


@pytest.mark.parametrize("bad", [None, 1, {"cover_card_id": "x"}, {"tags": [5]}])
def test_one_damaged_entry_costs_only_that_entry(client, env, bad):  # noqa: F811
    from src.api import common

    make(client, "A", notes="mine")
    make(client, "B", notes="gone")
    data = json.loads(sidecar(env).read_text())
    data["decks"]["main/B.ydk"] = bad
    damaged = json.dumps({**data, "folders": []})
    sidecar(env).write_text(damaged)
    library = common.deck_library()
    library._meta_cache = None
    assert {deck["key"]: deck["notes"] for deck in client.get(f"{API}/decks").json()} \
        == {"main/A.ydk": "mine", "main/B.ydk": ""}
    assert notes_after_restart(env) == {"main/A.ydk": "mine", "main/B.ydk": ""}
    kept = list((env.tmp / "decks").glob(".deck_library.damaged-*.json"))
    assert [path.read_text() for path in kept] == [damaged]  # one copy, however often it is read


def test_a_partly_damaged_file_on_a_full_disk_is_kept_once(client, env, monkeypatch):  # noqa: F811
    make(client, "A", notes="mine")
    damaged = json.dumps({**json.loads(sidecar(env).read_text()), "folders": {"Old": None}})
    sidecar(env).write_text(damaged)
    full_disk_for_details(env, monkeypatch, 0)
    library = DeckLibraryService(env.pm)
    for _ in range(3):
        assert [entry.notes for entry in library.list_deck_entries()] == ["mine"]
    assert sidecar(env).read_text() == damaged
    assert len(list((env.tmp / "decks").glob(".deck_library.damaged-*.json"))) == 1


def test_missing_details_are_explained_on_the_page_and_in_the_answer(client, env):  # noqa: F811
    from src.api import common
    from src.ui.components.deck_library_view import DeckLibraryController

    make(client, "A", notes="mine")
    page = DeckLibraryController(common.deck_library())
    page.refresh()
    assert page.details_problem is None
    assert client.get(f"{API}/decks/tree").json()[0]["problem"] is None
    sidecar(env).write_text("cut off {")
    page.refresh()
    for told in (page.details_problem, client.get(f"{API}/decks/tree").json()[0]["problem"],
                 client.get(f"{API}/deck-folders").json()[0]["problem"]):
        assert "damaged" in told and next((env.tmp / "decks").glob(".deck_library.damaged-*")).name in told


def test_a_details_file_that_cannot_be_read_is_never_replaced(client, env):  # noqa: F811
    from src.api import common

    make(client, "A", notes="mine")
    saved = sidecar(env).read_bytes()
    sidecar(env).chmod(0)
    try:
        common.deck_library()._meta_cache = None
        assert [deck["key"] for deck in client.get(f"{API}/decks").json()] == ["main/A.ydk"]
        assert client.get(f"{API}/decks/tree").status_code == 200
        assert "cannot be read" in DeckLibraryService(env.pm).details_problem()
        for answer in (client.patch(f"{API}/decks/A/metadata", json={"notes": "new"}),
                       client.post(f"{API}/decks/A/rename", json={"new_name": "B"}),
                       client.post(f"{API}/decks/A/move", json={"destination_folder": "New"}),
                       client.delete(f"{API}/decks/A"),
                       client.post(f"{API}/decks/A/duplicate", json={}),
                       client.post(f"{API}/deck-folders", json={"path": "New"}),
                       client.patch(f"{API}/deck-folders", json={"path": "main", "color": "red"})):
            assert answer.status_code == 503 and "cannot be read" in answer.json()["detail"]
        assert decks_on_disk(env) == ["A.ydk"]
        assert not (env.tmp / "decks" / "New").exists()
    finally:
        sidecar(env).chmod(0o600)
    assert sidecar(env).read_bytes() == saved
    assert notes_after_restart(env) == {"main/A.ydk": "mine"}
    assert DeckLibraryService(env.pm).details_problem() is None


# --------------------------------------------------------------------------- names that another computer refuses


@pytest.mark.parametrize("name", ["CON", "a\nb", "What?", "Tide.", "com1"])
def test_a_deck_gets_no_name_that_windows_refuses(client, env, name):  # noqa: F811
    make(client, "Good")
    assert client.post(f"{API}/decks", json={"name": name, "main": [1]}).status_code == 400
    assert client.post(f"{API}/decks/Good/rename", json={"new_name": name}).status_code == 400
    assert client.post(f"{API}/decks/Good/duplicate", json={"new_name": name}).status_code == 400
    assert decks_on_disk(env) == ["Good.ydk"]


def test_a_deck_that_has_such_a_name_keeps_working(client, env):  # noqa: F811
    make(client, "Good", notes="mine")
    (env.tmp / "decks" / "What?.ydk").write_text("#main\n1\n")
    deck = client.get(f"{API}/decks/What%3F").json()
    assert client.put(f"{API}/decks/What%3F", json={"main": [1, 2], "extra": [], "side": [], "revision": deck["revision"]}).status_code == 200
    assert client.post(f"{API}/decks/What%3F/duplicate", json={}).status_code in (200, 201)
    assert client.post(f"{API}/decks/What%3F/rename", json={"new_name": "What"}).status_code == 200
    assert decks_on_disk(env) == ["Good.ydk", "What.ydk", "What? (Copy).ydk"]
