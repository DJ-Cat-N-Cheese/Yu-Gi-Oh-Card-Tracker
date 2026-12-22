"""Saving scanned cards: into the collection and off the list as one step, whatever fails in between."""

import pytest

from src.core.audit_snapshots import collection_snapshot
from src.core.models import Collection, StorageDefinition
from src.core.persistence import PersistenceManager
from src.services.scan_saving import ScanSaver, saving_error, stack_key
from src.services.scan_session import SessionError
from tests.scan_helpers import Scanner, in_threads, seen, shows
from tests.scan_saving_helpers import operations_for


class Scans:
    """The service that keeps card scans."""

    def __init__(self):
        self.kept, self.hidden, self.broken = {}, {}, False

    def add(self, picture, card_id, printing, link, captured_at, scan_id):
        if self.broken:
            raise OSError("disk")
        self.kept.setdefault(scan_id, (card_id, printing, link))

    def hide(self, scan_id):
        self.hidden[scan_id] = self.kept.pop(scan_id)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    scanner = Scanner(tmp_path)
    scanner.store = PersistenceManager(data_dir=str(tmp_path / "collections"))
    scanner.store.save_collection(Collection(name="Main", cards=[], storage_definitions=[StorageDefinition(name="Box", type="Box")]), "main.json")
    scanner.operations, scanner.scans = operations_for(tmp_path, scanner.store, monkeypatch), Scans()
    scanner.saver = ScanSaver(scanner.session, scanner.operations, scanner.scans, str(tmp_path / "raw"))
    return scanner


def stacks(desk):
    return {key: row["quantity"] for key, row in collection_snapshot(desk.store.load_collection("main.json"))["entries"].items()}


def test_ready_cards_are_saved_and_questions_stay(desk):
    desk.scan(shows(seen("a")))
    desk.scan(shows(seen("b")))
    desk.scan(shows(seen("c", reason="rarity")))
    done = desk.saver.save("main.json", expected=2)
    key = stack_key(desk.session.item("a"))
    assert stacks(desk) == {key: 2} and done.result["cards"] == 2
    assert [i.state for i in desk.items()] == ["saved", "saved", "needs_review"]
    assert {i.operation_id for i in desk.items("saved")} == {done.operation_id}
    assert [link for _, _, link in desk.scans.kept.values()] == [{"file": "main.json", "key": key}] * 2


def test_two_people_saving_at_once_count_every_card_once(desk):
    desk.scan(shows(seen("a")))
    results = in_threads(*[lambda: desk.saver.save("main.json")] * 2)
    assert sum(stacks(desk).values()) == 1
    assert sorted(isinstance(result, SessionError) for result in results) == [False, True]


def test_a_changed_list_or_a_missing_storage_saves_nothing(desk):
    desk.scan(shows(seen("a")))
    with pytest.raises(SessionError, match="not 5"):
        desk.saver.save("main.json", expected=5)
    desk.session.edit(["a"], {"storage": "Gone"})
    with pytest.raises(SessionError, match="Gone"):
        desk.saver.save("main.json")
    assert not stacks(desk) and desk.items()[0].state == "ready"


def test_a_failure_after_the_collection_was_saved_is_finished_later(desk, monkeypatch):
    desk.scan(shows(seen("a")))
    monkeypatch.setattr(desk.session, "mark_saved", lambda *_: (_ for _ in ()).throw(OSError("disk")))
    desk.saver.save("main.json")
    assert desk.items()[0].state == "ready" and sum(stacks(desk).values()) == 1
    with pytest.raises(SessionError, match="being saved"):
        desk.session.remove(["a"])
    monkeypatch.undo()
    with pytest.raises(SessionError, match="no card to save"):
        desk.saver.save("main.json")
    assert desk.items()[0].state == "saved" and sum(stacks(desk).values()) == 1


def test_a_restart_in_between_finishes_the_save(desk, monkeypatch):
    desk.scan(shows(seen("a")))
    monkeypatch.setattr(desk.session, "mark_saved", lambda *_: (_ for _ in ()).throw(OSError("disk")))
    desk.saver.save("main.json")
    desk.start()
    ScanSaver(desk.session, desk.operations, desk.scans).operations()
    desk.operations.recover()
    assert desk.items()[0].state == "saved" and len(desk.scans.kept) == 1 and sum(stacks(desk).values()) == 1


def test_undoing_a_save_brings_the_cards_back(desk):
    desk.scan(shows(seen("a")))
    done = desk.saver.save("main.json")
    desk.operations.undo(done.operation_id)
    assert not stacks(desk) and not desk.scans.kept and len(desk.scans.hidden) == 1  # hidden, never in the bin
    assert desk.items()[0].state == "ready"
    desk.session.edit(["a"], {"condition": "Good"})
    desk.saver.save("main.json")
    assert sum(stacks(desk).values()) == 1 and len(desk.scans.kept) == 1


def test_a_picture_that_cannot_be_kept_does_not_undo_the_save(desk):
    desk.scan(shows(seen("a")))
    desk.scans.broken = True
    desk.saver.save("main.json")
    (item,) = desk.items("saved")
    assert item.picture_problem and sum(stacks(desk).values()) == 1


def test_a_position_and_a_storage_go_along(desk):
    desk.session.update_settings({"auto_slot": {"enabled": True}, "defaults": {"storage": "Box"}})
    desk.scan(shows(seen("a")))
    desk.saver.save("main.json")
    assert list(stacks(desk)) == [stack_key(desk.items()[0])] and "|Box|P1-S1" in stack_key(desk.items()[0])


def test_without_the_service_nothing_is_saved(desk, monkeypatch):
    monkeypatch.setattr("src.services.scan_saving._module", lambda _name: None)
    saver = ScanSaver(desk.session)
    desk.scan(shows(seen("a")))
    with pytest.raises(SessionError) as error:
        saver.save("main.json")
    assert (error.value.code, error.value.status, saver.available()) == ("saving_not_ready", 503, False)


def test_errors_of_the_service_keep_their_meaning():
    pending = type("OperationPending", (RuntimeError,), {})("wait")
    assert saving_error(pending).code == "operation_pending"
    assert saving_error(type("ConflictError", (RuntimeError,), {})("no")).status == 409
