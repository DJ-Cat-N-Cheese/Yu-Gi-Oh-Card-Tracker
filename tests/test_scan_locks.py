"""Saving scanned cards and renaming, merging or deleting their collection at the same moment: nobody waits for ever, and
every card is in one collection once. A lock-up fails after WAIT seconds instead of hanging."""

import os
import random
import threading
import time
from contextlib import contextmanager

import pytest

from src.core import persistence
from src.core.models import Collection
from src.services import preferences, scan_filing
from src.services.collection_merges import CollectionMerges
from src.services.ledger.service import ConflictError
from src.services.operations import Parts
from tests.ledger_helpers import world  # noqa: F401
from tests.lock_order import WrongOrder, wrong
from tests.scan_helpers import seen, shows
from tests.test_scan_filing import box, tde  # noqa: F401
from tests.test_scan_saving import desk  # noqa: F401

WAIT = 15


@pytest.fixture
def app(monkeypatch):
    """Lock and listeners as ``scanning.py`` has them."""
    def connect(scanner):
        store = scanner.store
        monkeypatch.setattr(persistence, "locks_before_moving", [lambda: scanner.session.lock])
        store.rename_listeners.append(lambda *names: scan_filing.follow_rename(scanner.session, *names))
        store.merge_listeners.append(lambda *merge: scan_filing.follow_merge(scanner.session, *merge))
        return scanner
    return connect


def merge(store, name="all.json"):
    with persistence.moving_files(*(os.path.join(store.data_dir, one) for one in ("main.json", "other.json", name))):
        store.save_collection(Collection(name="all", cards=store.load_collection("main.json").cards), name)
        return CollectionMerges(store).add(name, {"main.json": {}, "other.json": {}})


def together(*works):
    """Runs them at the same time. Returns what each raised."""
    raised = [None] * len(works)

    def run(at):
        try:
            works[at]()
        except BaseException as error:
            raised[at] = error
    threads = [threading.Thread(target=run, args=(at,), daemon=True) for at in range(len(works))]
    for thread in threads:
        thread.start()
    until = time.monotonic() + WAIT
    for thread in threads:
        thread.join(max(0, until - time.monotonic()))
    assert not any(thread.is_alive() for thread in threads), "they wait for each other for ever"
    for error in raised:
        if isinstance(error, WrongOrder):
            raise error
    return raised


def test_a_wrong_order_is_noticed_also_in_what_follows_an_operation(box):  # noqa: F811
    def follow(_data):
        with box.session.lock:
            pass

    def prepare(collection):
        collection.description = "changed"
        return Parts({}, "test", None, follow=[{"store": "without its lock", "data": {}}], undo_follow=[])

    box.operations.add_store("without its lock", follow)
    with pytest.raises(WrongOrder):
        box.operations.run("test", prepare, collection="main.json")
    assert wrong.pop()


def copies(store):
    return {name: sum(entry.quantity for card in store.load_collection(name).cards for variant in card.variants for entry in variant.entries)
            for name in store.list_collections()}


def slow_saver(store, monkeypatch):
    """Whoever takes ``collection_lock``, as an operation does, waits before it: the other one comes between its locks."""
    real, reached = store.collection_lock, threading.Event()

    @contextmanager
    def slow(name):
        reached.set()
        time.sleep(0.4)
        with real(name):
            yield
    monkeypatch.setattr(store, "collection_lock", slow)
    return reached


def begin(app, desk, what):
    """A scanned card that is ready for the collection which is returned, and what then happens to that one."""
    store, chosen, merged = app(desk).store, "main.json", None
    store.save_collection(Collection(name="other"), "other.json")
    desk.session.update_settings({"collection": chosen})
    if what == "undo of a merge":
        merged, chosen = merge(store), "all.json"
        assert desk.session.state.settings.collection == chosen
    desk.scan(shows(seen("a")))
    change = {"rename": lambda: store.rename_collection("main.json", "new.json", "new"), "merge": lambda: merge(store),
              "delete": lambda: store.delete_collection("main.json"), "undo of a merge": lambda: CollectionMerges(store).undo(merged)}[what]
    return store, chosen, change


def filled(store):
    return {name: number for name, number in copies(store).items() if number}


@pytest.mark.parametrize("what, there", [("rename", {"new.json": 1}), ("merge", {"main.json": 1, "all.json": 1}), ("delete", {}), ("undo of a merge", {"all.json": 1})])
def test_what_comes_during_a_save_waits_for_it(app, desk, monkeypatch, what, there):  # noqa: F811
    store, chosen, change = begin(app, desk, what)
    reached = slow_saver(store, monkeypatch)

    def later():
        assert reached.wait(WAIT)
        change()
    saving, changing = together(lambda: desk.saver.save(chosen), later)
    if what == "delete" and saving:  # it takes only the collection, and may come first
        assert isinstance(saving, ConflictError) and [item.state for item in desk.items()] == ["ready"]
    else:
        assert saving is None and [item.state for item in desk.items()] == ["saved"]
    # The merged one was changed by then, so its Undo is refused, as always.
    assert isinstance(changing, ConflictError) if what == "undo of a merge" else changing is None
    assert filled(store) == there


@pytest.mark.parametrize("what, there", [("rename", {"new.json": 1}), ("merge", {"all.json": 1}), ("undo of a merge", {"main.json": 1})])
def test_a_save_that_waited_goes_where_the_collection_went(app, desk, what, there):  # noqa: F811
    store, chosen, change = begin(app, desk, what)
    taken = threading.Event()

    def first():
        with desk.session.lock:
            taken.set()
            time.sleep(0.4)
            change()

    def save():
        assert taken.wait(WAIT)
        desk.saver.save(chosen)
    assert together(first, save) == [None, None]
    assert filled(store) == there and list(there) == [desk.session.state.settings.collection]
    assert [item.state for item in desk.items()] == ["saved"]


@pytest.mark.parametrize("what", ["rename", "merge"])
def test_a_card_of_an_opened_product_goes_along(app, box, monkeypatch, what):  # noqa: F811
    store = app(box).store
    store.save_collection(Collection(name="other"), "other.json")

    def where():
        return preferences.where_cards_go(box.session.state.settings.collection, store.list_collections())
    monkeypatch.setattr(box.filer, "where", where)
    box.running_box()
    reached = slow_saver(store, monkeypatch)

    def change():
        assert reached.wait(WAIT)
        if what == "rename":
            store.rename_collection("main.json", "new.json", "new")
        else:
            merge(store)
    assert together(lambda: box.desk.scan(tde("a", 1)), change) == [None, None]
    box.desk.work()
    assert {name: number for name, number in copies(store).items() if number} == ({"new.json": 1} if what == "rename" else {"main.json": 1, "all.json": 1})
    assert [item.state for item in box.session.state.items.values()] == ["saved"]


def test_at_random_moments_every_card_is_saved_once(app, desk):  # noqa: F811
    store, name, dice, until = app(desk).store, "main.json", random.Random(7), time.monotonic() + 60
    desk.session.update_settings({"collection": name})
    for number in range(80):
        if time.monotonic() > until:
            break
        desk.scan(shows(seen(f"k{number}")), began="laid")
        new, wait = f"m{number}.json", dice.uniform(0, 0.02)

        def rename():
            time.sleep(wait)
            store.rename_collection(name, new, new[:-5])
        saving, renaming = together(lambda: desk.saver.save(name), rename)
        assert renaming is None
        if saving is not None:  # the press came after the rename: refused, and the card is still there
            assert isinstance(saving, ConflictError)
            assert [item.state for item in desk.session.state.items.values()][-1] == "ready"
            desk.saver.save(new)
        name = new
        assert copies(store) == {new: number + 1}
        assert desk.session.state.settings.collection == new


@pytest.mark.parametrize("meanwhile", ["the next card", "a rename"])
@pytest.mark.parametrize("act", ["correct", "take_out"])
def test_a_filed_card_is_changed_while(app, box, monkeypatch, act, meanwhile):  # noqa: F811
    app(box)
    box.running_box()
    box.session.open_collection = lambda: preferences.where_cards_go(None, box.store.list_collections()).collection
    box.session.opens_product = box.openings.scanning_into
    box.desk.scan(tde("a", 1))
    revision, real, saving = box.session.item("a").revision, box.store.save_collection, threading.Event()

    def slow(*args, **kwargs):
        saving.set()
        time.sleep(0.4)
        return real(*args, **kwargs)

    def other():
        assert saving.wait(WAIT)
        if meanwhile == "a rename":
            box.store.rename_collection("main.json", "new.json", "new")
        else:
            box.desk.scan(tde("b", 2))

    monkeypatch.setattr(box.store, "save_collection", slow)
    change = (lambda: box.filer.correct("a", revision, {"first_edition": True})) if act == "correct" else (lambda: box.filer.take_out("a", revision))
    assert together(change, other) == [None, None]
    assert (box.session.item("a").first_edition is True) if act == "correct" else (box.session.item("a").state == "removed")
    assert sum(copies(box.store).values()) == (act == "correct") + (meanwhile == "the next card")
