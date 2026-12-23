"""Saving scanned cards: into the collection and off the list as one step, whatever fails in between."""

import asyncio
import os
import time

import pytest

from src.core.audit_snapshots import collection_snapshot
from src.core.models import ApiCard, Collection, StorageDefinition
from src.core.persistence import PersistenceManager
from src.services import scanning
from src.services.card_scans import CardScans
from src.services.collection_editor import CollectionEditor
from src.services.ledger.service import ConflictError
from src.services.review_desk import Answer
from src.services.scan_saving import ScanSaver, saving_error, stack_key
from src.services.scan_session import OF_ONE_SAVE, PARTS, SessionError, write_private
from tests.scan_helpers import Scanner, in_threads, jpeg, seen, shows, value
from tests.scan_saving_helpers import operations_for


class Scans:
    """The little of ``card_scans`` that saving uses. The tests at the end run with the real one."""

    def __init__(self):
        self.kept, self.hidden, self.broken, self.tries = {}, {}, False, 0

    def get(self, scan_id):
        hidden = scan_id in self.hidden
        return {"hidden": hidden, "deleted_at": None, "link": (self.hidden if hidden else self.kept)[scan_id][2]}

    def add(self, picture, card_id, printing, link, captured_at, scan_id):
        self.tries += 1
        if self.broken:
            raise OSError("disk")
        self.kept.setdefault(scan_id, (card_id, printing, link))
        return self.get(scan_id)

    def link(self, scan_id, file, key=None, other_printing=False):
        place = self.hidden if scan_id in self.hidden else self.kept
        place[scan_id] = (*place[scan_id][:2], {"file": file, "key": key} if file else None)

    def assign(self, scan_id, card_id, printing):
        place = self.hidden if scan_id in self.hidden else self.kept
        place[scan_id] = (card_id, printing, None)

    def bring_back(self, scan_id, only_hidden=False):
        self.kept[scan_id] = self.hidden.pop(scan_id)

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
    desk.scan(shows(seen("a")), began="laid")
    desk.scan(shows(seen("b")), began="laid")
    desk.scan(shows(seen("c", reason="rarity")), began="laid")
    done = desk.saver.save("main.json", seen={i.id: i.revision for i in desk.session.ready()})
    key = stack_key(desk.session.item("a"))
    assert stacks(desk) == {key: 2} and done.result["cards"] == 2
    assert [i.state for i in desk.items()] == ["saved", "saved", "needs_review"]
    assert {i.operation_id for i in desk.items("saved")} == {done.operation_id}
    desk.work()
    assert [link for _, _, link in desk.scans.kept.values()] == [{"file": "main.json", "key": key}] * 2


def test_two_people_saving_at_once_count_every_card_once(desk):
    desk.scan(shows(seen("a")), began="laid")
    results = in_threads(*[lambda: desk.saver.save("main.json")] * 2)
    assert sum(stacks(desk).values()) == 1
    assert sorted(isinstance(result, SessionError) for result in results) == [False, True]


def test_the_slower_of_two_pages_hears_that_the_cards_are_saved(desk):
    desk.scan(shows(seen("a")), began="laid")
    shown = {"a": desk.session.item("a").revision}
    desk.saver.save("main.json", seen=shown)
    with pytest.raises(SessionError) as error:
        desk.saver.save("main.json", seen=shown)
    assert error.value.code == "already_saved" and sum(stacks(desk).values()) == 1


def test_undoing_a_save_brings_back_what_was_said_about_its_cards(desk):
    desk.session.update_settings({"same_for_all": {"first_edition": True}})
    desk.scan(shows(seen("a", first_edition=value(True))), began="laid")
    done = desk.saver.save("main.json")
    assert desk.session.state.settings.same_for_all.first_edition is None and desk.session.undo_list()[0]["operation_id"] == done.operation_id
    desk.operations.undo(done.operation_id)
    assert desk.session.state.settings.same_for_all.first_edition is True
    assert [step["operation_id"] for step in desk.session.undo_list()] == [None]


def test_a_changed_list_or_a_missing_storage_saves_nothing(desk):
    desk.scan(shows(seen("a")), began="laid")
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
        desk.scan(shows(seen(name)), began="laid")
    shown = {i.id: i.revision for i in desk.session.ready()}
    desk.scan(shows(seen("c")), began="laid")
    desk.session.remove(["b"])  # the number is still right, the cards are not
    with pytest.raises(SessionError) as error:
        desk.saver.save("main.json", seen=shown)
    assert (error.value.code, error.value.current) == ("session_changed", {"item_ids": ["b"]}) and not stacks(desk)
    desk.saver.save("main.json", seen={"a": shown["a"]})
    assert sum(stacks(desk).values()) == 1 and [i.id for i in desk.items("ready")] == ["c"]


def test_a_failure_after_the_collection_was_saved_is_finished_later(desk, monkeypatch):
    desk.scan(shows(seen("a")), began="laid")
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
    desk.scan(shows(seen("a")), began="laid")
    monkeypatch.setattr(desk.session, "mark_saved", lambda *_: (_ for _ in ()).throw(OSError("disk")))
    desk.saver.save("main.json")
    desk.start()
    ScanSaver(desk.session, desk.operations, desk.scans).operations()
    desk.operations.recover()
    desk.work()
    assert desk.items()[0].state == "saved" and len(desk.scans.kept) == 1 and sum(stacks(desk).values()) == 1


def test_undoing_a_save_brings_the_cards_back(desk):
    desk.scan(shows(seen("a")), began="laid")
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
                      language="EN", first_edition=False, certain=PARTS, laid_clearly=True)
    for number in range(count):
        write_private(desk.session.picture_path(f"x{number}", card=True), b"\xff\xd8\xff%d" % number)


def test_saving_many_cards_keeps_every_picture_also_over_a_restart(desk):
    put_in(desk, 420)
    desk.saver.save("main.json")
    assert desk.session.counts()["pictures_due"] == 420 and not desk.scans.kept
    for _ in range(3):
        desk.session.step()
    desk.scan(shows(seen("later")), began="laid")  # the list may shrink now, but not by a card whose picture is still due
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


def pictured(desk, *names):
    for name in names:
        desk.scan(shows(seen(name)), began="laid")
        write_private(desk.session.picture_path(name, card=True), jpeg(len(name)))


def later(desk):
    """The pause before the next try is over."""
    desk.saver._again = {name: (tries, 0.0) for name, (tries, _) in desk.saver._again.items()}
    desk.work()


@pytest.mark.parametrize("restart", [False, True])
def test_a_picture_that_could_not_be_stored_is_tried_again(desk, restart):
    pictured(desk, "a")
    desk.scans.broken = True
    desk.saver.save("main.json")
    desk.work()
    desk.work()
    (item,) = desk.items("saved")
    assert desk.scans.tries == 1  # not again before the pause is over
    assert item.picture_problem and sum(stacks(desk).values()) == 1
    assert (desk.session.counts()["pictures_missing"], desk.session.counts()["pictures_due"]) == (1, 1)
    pauses = []
    for _ in range(3):
        before = time.monotonic()
        later(desk)
        pauses.append(round(desk.saver._again["a"][1] - before))
    assert pauses == [10, 20, 40]
    desk.scans.broken = False
    if restart:
        desk.start()
        desk.saver = ScanSaver(desk.session, desk.operations, desk.scans)
        desk.work()
    else:
        later(desk)
    counts = desk.session.counts()
    assert len(desk.scans.kept) == 1 and (counts["pictures_missing"], counts["pictures_due"]) == (0, 0)
    assert not desk.items("saved")[0].picture_problem and not desk.saver._again


def test_a_picture_that_is_no_picture_or_gone_is_reported_and_not_tried_again(desk):
    pictured(desk, "a", "b")
    write_private(desk.session.picture_path("a", card=True), b"no picture")
    os.remove(desk.session.picture_path("b", card=True))
    desk.scans.broken = True
    desk.saver.save("main.json")
    desk.work()
    assert [item.picture_problem for item in desk.items()] == ["The picture of this card cannot be read.", "The picture of this card is not there any more."]
    counts = desk.session.counts()
    assert (counts["pictures_missing"], counts["pictures_due"]) == (2, 0) and not desk.saver._again


def test_a_copy_of_a_card_saved_a_moment_ago_has_no_picture_due(desk):
    pictured(desk, "a")
    desk.saver.save("main.json")
    desk.session.clear()  # its picture is not stored yet
    copy = desk.session.add_copy("a")
    assert not [name for name in OF_ONE_SAVE if getattr(copy, name)]
    assert (desk.session.counts()["ready"], desk.session.counts()["pictures_due"]) == (1, 1)
    assert not [desk.session.step() for _ in range(5)][-1]  # the worker comes to rest
    assert len(desk.scans.kept) == 1 and [item.id for item in desk.items()] == [copy.id]


def test_a_scan_shows_one_card_and_a_copy_has_none(desk):
    pictured(desk, "a")
    desk.session.add_copy("a")
    desk.saver.save("main.json")
    desk.work()
    assert len(desk.scans.kept) == 1 and sum(stacks(desk).values()) == 2 and desk.session.counts()["pictures_missing"] == 0


@pytest.mark.parametrize("saved_in_between", [False, True])
def test_answering_an_opened_card_again_keeps_its_earlier_copies(desk, saved_in_between):
    desk.scan(shows(seen("a", reason="rarity", rarity=value(None))), began="laid")
    desk.desk.resolve(["a"], Answer(rarity="Common", image_id=1, quantity=3))
    desk.session.remove(["a"])
    first = desk.saver.save("main.json") if saved_in_between else None
    desk.desk.reopen("a")
    assert len(desk.desk.resolve(["a"], Answer(rarity="Common", image_id=1, quantity=2))) == 2
    second = desk.saver.save("main.json")
    assert sum(stacks(desk).values()) == 4 and len({i.id for i in desk.items("saved")}) == 4
    if first:
        with pytest.raises(ConflictError, match="undo .* first"):  # the later save of the same stack comes first
            desk.operations.undo(first.operation_id)
        assert len(desk.items("saved")) == 4
        desk.operations.undo(second.operation_id)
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
        desk.scan(shows(seen(name, reason="rarity", rarity=value(None))), began="laid")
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
    desk.scan(shows(seen("a")), began="laid")
    desk.saver.save("main.json")
    assert list(stacks(desk)) == [stack_key(desk.items()[0])] and "|Box|P1-S1" in stack_key(desk.items()[0])


def test_without_the_service_nothing_is_saved(desk, monkeypatch):
    monkeypatch.setattr("src.services.scan_saving._module", lambda _name: None)
    saver = ScanSaver(desk.session)
    desk.scan(shows(seen("a")), began="laid")
    with pytest.raises(SessionError) as error:
        saver.save("main.json")
    assert (error.value.code, error.value.status, saver.available()) == ("saving_not_ready", 503, False)


def test_errors_of_the_service_keep_their_meaning():
    pending = type("OperationPending", (RuntimeError,), {})("wait")
    assert saving_error(pending).code == "operation_pending"
    assert saving_error(type("ConflictError", (RuntimeError,), {})("no")).status == 409


# --------------------------------------------------------------------------- with the real store of the scans


@pytest.fixture
def real(desk):
    desk.scans = CardScans(desk.store)
    desk.saver = ScanSaver(desk.session, desk.operations, desk.scans)
    return desk


def visible(desk):
    return [scan for scan in desk.scans.all() if not scan["hidden"]]


def test_saving_again_after_an_undo_shows_the_same_scan_also_without_its_file(real):
    pictured(real, "a", "b")
    first = real.saver.save("main.json")
    real.work()
    ids = {scan["scan_id"] for scan in visible(real)}
    real.operations.undo(first.operation_id)
    real.work()
    assert len(ids) == 2 and not visible(real)
    os.remove(real.session.picture_path("a", card=True))
    real.session.edit(["a"], {"rarity": "Common", "variant_id": None, "storage": "Box"})
    second = real.saver.save("main.json")
    real.work()
    assert {scan["scan_id"] for scan in visible(real)} == ids and real.session.counts()["pictures_missing"] == 0
    scan = next(scan for scan in visible(real) if scan["printing"]["rarity"] == "Common")
    assert scan["link"]["key"] == stack_key(real.session.item("a"))
    real.operations.undo(second.operation_id)
    real.work()
    assert not visible(real)
    real.saver.save("main.json")
    real.work()
    assert {scan["scan_id"] for scan in visible(real)} == ids


def test_saving_many_cards_again_reads_the_collection_once_per_step(real, monkeypatch):
    names = [f"c{number}" for number in range(8)]
    pictured(real, *names)
    first = real.saver.save("main.json")
    real.work()
    real.operations.undo(first.operation_id)
    real.work()
    real.saver.save("main.json")
    steps, reads, load, store = [], [], real.store.load_collection, real.saver.store_pictures
    monkeypatch.setattr(real.saver, "_place", lambda item, stacks, place=real.saver._place: (steps.append(stacks), _counted(real, reads, load, place, item, stacks))[1])
    while store():
        pass
    assert len(visible(real)) == 8 and len(steps) == 8 and len(reads) == len({id(step) for step in steps}) < 8


def _counted(desk, reads, load, place, item, stacks):
    """Counts only what looking for the stack reads, not the store of the scans."""
    desk.store.load_collection = lambda name: (reads.append(name), load(name))[1]
    try:
        return place(item, stacks)
    finally:
        desk.store.load_collection = load


def test_a_scan_that_still_has_to_be_hidden_is_not_shown_and_then_hidden(real, monkeypatch):
    pictured(real, "a")
    first = real.saver.save("main.json")
    real.work()
    monkeypatch.setattr(real.scans, "hide", lambda _ids: (_ for _ in ()).throw(OSError("disk")))
    real.operations.undo(first.operation_id)
    real.work()
    real.saver.save("main.json")
    real.work()
    assert real.session.counts()["pictures_due"] == 1
    monkeypatch.undo()
    real.saver._hide_after = 0.0
    real.work()
    assert len(visible(real)) == 1 and real.session.counts()["pictures_due"] == 0


def moved(desk, quantity=1, storage="Box"):
    collection = desk.store.load_collection("main.json")
    (card,) = collection.cards
    (variant,) = card.variants
    entry = variant.entries[0]
    assert CollectionEditor.move_card(collection, ApiCard(id=1, name="Test Dragon", type="", frameType="", desc=""), variant.set_code, variant.rarity,
                                      entry.language, entry.condition, entry.first_edition, None, storage, quantity, variant.image_id, variant.variant_id)
    desk.store.save_collection(collection, "main.json")


def test_the_link_follows_a_card_moved_before_its_picture_was_stored(real):
    pictured(real, "a")
    real.saver.save("main.json")
    moved(real)
    real.work()
    ((scan,), (item,)) = visible(real), real.items()
    assert scan["link"]["key"].endswith("|Box|") and not item.picture_note


def test_it_is_said_if_the_place_of_a_moved_card_is_not_certain(real):
    pictured(real, "a")
    real.session.add_copy("a")
    real.saver.save("main.json")
    moved(real, 1, "Box")
    moved(real, 1, "Other")
    real.work()
    (scan,) = visible(real)
    assert scan["link"] is None and scan["printing"]["set_code"] == "AAA-EN001"
    assert real.session.item("a").picture_note and real.session.counts()["pictures_unlinked"] == 1


def test_a_scan_in_the_bin_stays_there(real):
    pictured(real, "a")
    first = real.saver.save("main.json")
    real.work()
    real.scans.delete(visible(real)[0]["scan_id"])
    real.operations.undo(first.operation_id)
    real.saver.save("main.json")
    real.work()
    assert not visible(real) and real.session.counts()["pictures_missing"] == 0
