"""A collection loaded from one file can never silently replace another file, and
two writers of one file neither lose nor double cards."""

import threading

import pytest

from src.core.persistence import WrongCollectionFileError
from src.core.save_merge import SaveConflictError
from src.core.stack_cost import entry_cost
from tests.collection_env import copies, known_cost, make, owned, env, stacks  # noqa: F401
from tests.test_stack_cost import add


@pytest.fixture
def files(env):  # noqa: F811
    env.pm.save_collection(make("A", owned(1, {"quantity": 1}), storages=["X", "Y"]), "a.json")
    env.pm.save_collection(make("B", owned(1, {"quantity": 9})), "b.json")
    return env


@pytest.mark.parametrize("force", [False, True])
def test_a_loaded_collection_is_not_written_over_another_file(files, force):
    before = (files.tmp / "collections" / "b.json").read_bytes()
    with pytest.raises(WrongCollectionFileError):
        files.pm.save_collection(files.pm.load_collection("a.json"), "b.json", force=force)
    assert (files.tmp / "collections" / "b.json").read_bytes() == before


def test_the_guard_also_holds_for_copies_and_after_a_first_save(files):
    col = files.pm.load_collection("a.json")
    for candidate in (col.working_copy(), col.model_copy(), col.model_copy(deep=True)):
        with pytest.raises(WrongCollectionFileError):
            files.pm.save_collection(candidate, "b.json")
    new = make("New")
    files.pm.save_collection(new, "new.json")
    with pytest.raises(WrongCollectionFileError):
        files.pm.save_collection(new, "b.json")


def test_save_as_is_possible_when_asked_for_and_then_belongs_to_the_new_file(files):
    col = files.pm.load_collection("a.json")
    files.pm.save_collection(col, "copy.json", save_as=True)
    stacks(col)[0].quantity = 4
    files.pm.save_collection(col, "copy.json")
    assert [copies(files.on_disk(f)) for f in ("a.json", "copy.json")] == [1, 4]


def test_create_refuses_a_name_that_is_taken_in_any_case(files):
    for name in ("a.json", "A.json"):
        with pytest.raises(FileExistsError):
            files.pm.create_collection(make("Other"), name)
    assert copies(files.on_disk("a.json")) == 1


def test_simultaneous_creations_of_one_name_make_one_file(files):
    created = []

    def create(n):
        try:
            files.pm.create_collection(make(f"N{n}"), "same.json")
            created.append(n)
        except FileExistsError:
            pass

    threads = [threading.Thread(target=create, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(created) == 1 and files.on_disk("same.json").name == f"N{created[0]}"


# ------------------------------------------------------------------ two writers


def two_tabs(files, storages, **entry):
    files.pm.save_collection(make("C", owned(1, entry), storages=storages), "c.json")
    return files.pm.load_collection("c.json"), files.pm.load_collection("c.json")


def test_the_same_move_in_two_tabs_does_not_double_the_cards(files):
    for col in two_tabs(files, ["X", "Y"], quantity=3, storage_location="X", purchase_price=2.0):
        stacks(col)[0].storage_location = "Y"
        files.pm.save_collection(col, "c.json")
    (entry,) = stacks(files.on_disk("c.json"))
    assert (entry.quantity, entry.storage_location, entry_cost(entry).total) == (3, "Y", 6.0)


def test_moving_the_same_copies_to_two_places_is_a_conflict(files):
    one, two = two_tabs(files, ["X", "Y", "Z"], quantity=3, storage_location="X")
    stacks(one)[0].storage_location, stacks(two)[0].storage_location = "Y", "Z"
    files.pm.save_collection(one, "c.json")
    with pytest.raises(SaveConflictError):
        files.pm.save_collection(two, "c.json")
    assert copies(files.on_disk("c.json")) == 3
    files.pm.save_collection(two, "c.json", force=True)
    assert copies(files.on_disk("c.json")) == 3


def test_purchases_in_two_tabs_add_up(files):
    one, two = files.pm.load_collection("a.json"), files.pm.load_collection("a.json")
    add(one, 1, purchase_price=5.0)
    add(two, 2, purchase_price=2.0)
    files.pm.save_collection(one, "a.json")
    files.pm.save_collection(two, "a.json")
    assert (copies(files.on_disk("a.json")), known_cost(files.on_disk("a.json"))) == (4, 9.0)


# ------------------------------------------------------------------ import page
