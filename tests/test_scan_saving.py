"""Saving scanned cards: into the collection and off the list as one step, whatever fails in between."""

import asyncio

import pytest

from src.core.audit_snapshots import collection_snapshot
from src.core.models import Collection, StorageDefinition
from src.core.persistence import PersistenceManager
from src.services import scanning
from src.services.review_desk import Answer
from src.services.scan_saving import ScanSaver, saving_error, stack_key
from src.services.scan_session import PARTS, SessionError, write_private
from tests.scan_helpers import Scanner, in_threads, seen, shows, value
from tests.scan_saving_helpers import operations_for


class Scans:
    """The service that keeps card scans."""

    def __init__(self):
        self.kept, self.hidden, self.broken = {}, {}, False

    def add(self, picture, card_id, printing, link, captured_at, scan_id):
        if self.broken:
            raise OSError("disk")
        self.kept.setdefault(scan_id, (card_id, printing, link))

    def hide(self, scan_ids):
        for scan_id in scan_ids:
            if scan_id in self.kept:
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
    done = desk.saver.save("main.json", seen={i.id: i.revision for i in desk.session.ready()})
    key = stack_key(desk.session.item("a"))
    assert stacks(desk) == {key: 2} and done.result["cards"] == 2
    assert [i.state for i in desk.items()] == ["saved", "saved", "needs_review"]
    assert {i.operation_id for i in desk.items("saved")} == {done.operation_id}
    desk.work()
    assert [link for _, _, link in desk.scans.kept.values()] == [{"file": "main.json", "key": key}] * 2


def test_two_people_saving_at_once_count_every_card_once(desk):
    desk.scan(shows(seen("a")))
    results = in_threads(*[lambda: desk.saver.save("main.json")] * 2)
    assert sum(stacks(desk).values()) == 1
    assert sorted(isinstance(result, SessionError) for result in results) == [False, True]


def test_a_changed_list_or_a_missing_storage_saves_nothing(desk):
    desk.scan(shows(seen("a")))
    shown = {"a": desk.session.item("a").revision}
    desk.session.edit(["a"], {"condition": "Good"})
    with pytest.raises(SessionError, match="changed meanwhile"):
        desk.saver.save("main.json", seen=shown)
    desk.session.edit(["a"], {"storage": "Gone"})
    with pytest.raises(SessionError, match="Gone"):
        desk.saver.save("main.json")
    assert not stacks(desk) and desk.items()[0].state == "ready"


def test_a_save_takes_exactly_the_cards_that_were_shown(desk):
    for name in "ab":
        desk.scan(shows(seen(name)))
    shown = {i.id: i.revision for i in desk.session.ready()}
    desk.scan(shows(seen("c")))
    desk.session.remove(["b"])  # the number is still right, the cards are not
    with pytest.raises(SessionError) as error:
        desk.saver.save("main.json", seen=shown)
    assert (error.value.code, error.value.current) == ("session_changed", {"item_ids": ["b"]}) and not stacks(desk)
    desk.saver.save("main.json", seen={"a": shown["a"]})
    assert sum(stacks(desk).values()) == 1 and [i.id for i in desk.items("ready")] == ["c"]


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
    desk.work()
    assert desk.items()[0].state == "saved" and len(desk.scans.kept) == 1 and sum(stacks(desk).values()) == 1


def test_undoing_a_save_brings_the_cards_back(desk):
    desk.scan(shows(seen("a")))
    done = desk.saver.save("main.json")
    desk.work()
    desk.operations.undo(done.operation_id)
    desk.work()
    assert not stacks(desk) and not desk.scans.kept and len(desk.scans.hidden) == 1  # hidden, never in the bin
    assert desk.items()[0].state == "ready"
    desk.session.edit(["a"], {"condition": "Good"})
    desk.saver.save("main.json")
    desk.work()
    assert sum(stacks(desk).values()) == 1 and len(desk.scans.kept) == 1


def put_in(desk, count):
    """Many ready cards with a picture each, without scanning every one."""
    with desk.session.change(by_person=False) as draft:
        for number in range(count):
            draft.add(f"x{number}", state="ready", card_id=1, name="Test Dragon", set_code="AAA-EN001", rarity="Ultra Rare", image_id=1,
                      language="EN", first_edition=False, certain=PARTS)
    for number in range(count):
        write_private(desk.session.picture_path(f"x{number}", card=True), b"\xff\xd8\xff%d" % number)


def test_saving_many_cards_keeps_every_picture_also_over_a_restart(desk):
    put_in(desk, 420)
    desk.saver.save("main.json")
    assert desk.session.counts()["pictures_due"] == 420 and not desk.scans.kept
    for _ in range(3):
        desk.session.step()
    desk.scan(shows(seen("later")))  # the list may shrink now, but not by a card whose picture is still due
    desk.start()
    ScanSaver(desk.session, desk.operations, desk.scans)
    desk.work()
    assert len(desk.scans.kept) == 420 and desk.session.counts()["pictures_due"] == 0
    assert not [item for item in desk.items() if item.picture_problem]


def test_clearing_right_after_a_save_loses_no_picture(desk):
    put_in(desk, 3)
    desk.saver.save("main.json")
    desk.session.clear()
    assert desk.session.counts()["saved"] == 0
    desk.work()
    assert not desk.items() and len(desk.scans.kept) == 3


def test_nobody_waits_while_pictures_are_stored(desk):
    put_in(desk, 1)
    waited = []
    add = desk.scans.add

    def slow(*args, **kwargs):
        waited.append(in_threads(desk.session.counts)[0]["saved"])  # another request looks at the list meanwhile
        return add(*args, **kwargs)

    desk.scans.add = slow
    desk.saver.save("main.json")
    desk.work()
    assert waited == [1]


def test_a_save_undone_while_its_pictures_are_stored_leaves_no_scan(desk):
    put_in(desk, 1)
    add = desk.scans.add
    done = desk.saver.save("main.json")

    def undone_meanwhile(*args, **kwargs):
        desk.operations.undo(done.operation_id)
        return add(*args, **kwargs)

    desk.scans.add = undone_meanwhile
    desk.work()
    assert not desk.scans.kept and desk.items()[0].state == "ready" and not desk.session.state.hide_scans


def test_scans_that_could_not_be_hidden_are_hidden_later(desk, monkeypatch):
    put_in(desk, 1)
    done = desk.saver.save("main.json")
    desk.work()
    hide = desk.scans.hide
    desk.scans.hide = lambda _ids: (_ for _ in ()).throw(OSError("disk"))
    desk.operations.undo(done.operation_id)
    desk.work()
    assert len(desk.scans.kept) == 1 and desk.session.state.hide_scans
    desk.scans.hide = hide
    monkeypatch.setattr(desk.saver, "_hide_after", 0.0)
    desk.work()
    assert not desk.scans.kept and not desk.session.state.hide_scans


def test_a_picture_that_cannot_be_kept_does_not_undo_the_save(desk):
    desk.scan(shows(seen("a")))
    desk.scans.broken = True
    desk.saver.save("main.json")
    desk.work()
    (item,) = desk.items("saved")
    assert desk.session.counts()["pictures_missing"] == 1
    assert item.picture_problem and sum(stacks(desk).values()) == 1


@pytest.mark.parametrize("saved_in_between", [False, True])
def test_answering_an_opened_card_again_keeps_its_earlier_copies(desk, saved_in_between):
    desk.scan(shows(seen("a", reason="rarity", rarity=value(None))))
    desk.desk.resolve(["a"], Answer(rarity="Common", image_id=1, quantity=3))
    desk.session.remove(["a"])
    first = desk.saver.save("main.json") if saved_in_between else None
    desk.desk.reopen("a")
    assert len(desk.desk.resolve(["a"], Answer(rarity="Common", image_id=1, quantity=2))) == 2
    desk.saver.save("main.json")
    assert sum(stacks(desk).values()) == 4 and len({i.id for i in desk.items("saved")}) == 4
    if first:
        desk.operations.undo(first.operation_id)
        assert (len(desk.items("saved")), len(desk.items("ready"))) == (2, 2)  # each of the two saves has its own cards


def test_a_printing_the_catalog_does_not_have_is_added_once_its_card_is_saved(desk, monkeypatch):
    monkeypatch.setattr(scanning.app_settings, "get_language", lambda: "de")
    added, broken = [], [True]

    class Catalog:
        async def get_set_name_by_code(self, code):
            return "Alpha"

        async def add_card_variant(self, *printing, **more):
            if broken:
                raise OSError("disk")
            if more["language"] == "de":
                raise ValueError("Card not found")
            added.append((*printing, more["image_id"], more["variant_id"], more["origin"]))

    def follow():
        asyncio.run(scanning.add_new_printings(desk.session, Catalog()))

    for name in "abc":
        desk.scan(shows(seen(name, reason="rarity", rarity=value(None))))
    answer = dict(rarity="Rare", image_id=1, set_code="AAA-EN001")
    desk.desk.resolve(["a", "b"], Answer(**answer, not_in_catalog=True))
    desk.desk.resolve(["c"], Answer(rarity="Common", image_id=1))  # the catalog has this one
    assert [i.new_printing for i in desk.items()] == [True, True, False]
    follow()
    done = desk.saver.save("main.json")
    follow()
    desk.start()  # it is still known after a restart
    assert not added and len(desk.session.state.new_printings) == 1
    broken.clear()
    follow()
    follow()
    ids = {v.variant_id for card in desk.store.load_collection("main.json").cards for v in card.variants if v.rarity == "Rare"}
    assert added == [(1, "Alpha", "AAA-EN001", "Rare", 1, *ids, "scan")] and done
    assert not desk.session.state.new_printings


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
