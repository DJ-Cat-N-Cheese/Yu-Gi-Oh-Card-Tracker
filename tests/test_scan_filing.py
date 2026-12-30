"""Scanned cards go to the product that is being opened: each once, in its pack, or asked about."""

import itertools
import time
from datetime import datetime, timedelta, timezone

import pytest

from src.api import common
from src.core.models import Collection, StorageDefinition
from src.core import persistence
from src.services import scan_session, scanning
from src.services.preferences import where_cards_go
from src.services.collection_editor import CollectionEditor
from src.services.collection_merges import CollectionMerges
from src.services.importers.merger import CollectionMerger
from src.services.importers.models import MergeStorageConflictPolicy
from src.services.ledger.model import Hold
from src.services.scan_filing import OpeningFiler, card_of
from src.services.scan_into_opening import OpeningScanner, Place
from src.services.scan_saving import ScanSaver
from src.services.review_desk import Answer, ReviewDesk
from src.services.scan_session import PARTS, SessionError
from src.services.sealed.openings import Assignment
from src.services.sealed.products import FixedCard, ProductInput
from tests.ledger_helpers import card as tde_card, world  # noqa: F401
from tests.scan_helpers import Scanner, card, catalog, frame, seen, shows, value
from tests.web_helpers import WEB, server  # noqa: F401


@pytest.fixture
def box(tmp_path, world):  # noqa: F811
    """A scan session that works with an opened product: 3 packs of 4 cards from TDE."""
    world.store.save_collection(Collection(name="main", storage_definitions=[StorageDefinition(name="Box A")]), "main.json")
    world.desk = Scanner(tmp_path / "scan")

    def connect():
        world.session = world.desk.session
        world.saver = ScanSaver(world.session, operations=world.operations, card_scans=False)
        world.saver.store_pictures = world.session.store_pictures = lambda: False
        world.saver.operations()
        world.filer = OpeningFiler(world.session, OpeningScanner(world.operations, world.openings),
                                   lambda: where_cards_go(world.session.state.settings.collection, world.store.list_collections()))

    connect()
    world.connect = connect
    world.session.update_settings({"collection": "main.json"})
    return world


def tde(ref, number=1, **changes):
    return shows(seen(ref, **{"card_id": 1000 + number, "name": f"Test Card {number}", "set_code": value(f"TDE-EN{number:03d}"), "rarity": value("Common"),
                              "variant_id": f"vTDE{number}C", **changes}))


def copies(box):
    return sum(e.quantity for c in box.store.load_collection("main.json").cards for v in c.variants for e in v.entries)


def packs(box, opening):
    return {p.source_ref: p.unit for p in box.view(opening).pulls}


def states(box):
    return {item.id: (item.state, item.question if item.state == "needs_review" else None) for item in box.session.state.items.values() if item.state != "removed"}


@pytest.fixture
def answers(box):
    """Questions can be answered with the cards of TDE."""
    tde_cards = [card(1000 + number, f"Test Card {number}", (f"TDE-EN{number:03d}", "Common", 1)) for number in range(1, 7)]
    box.desk.desk = ReviewDesk(box.session, lambda: {"en": tde_cards})


@pytest.fixture
def on_scan_page():
    """What a person does here comes from the scan page, which names itself."""
    token = scan_session.acting_page.set("scan")
    yield
    scan_session.acting_page.reset(token)


def undo_last(box):
    box.operations.undo(box.session.undo_list()[0]["operation_id"])


def test_cards_go_into_the_packs_by_themselves(box):
    opening = box.running_box()
    for number in range(1, 7):
        box.desk.scan(tde(f"s{number}", number))
    assert packs(box, opening) == {"s1": 1, "s2": 1, "s3": 1, "s4": 1, "s5": 2, "s6": 2} and copies(box) == 6
    assert all(item.state == "saved" and item.filed for item in box.session.state.items.values())
    # One undo for a card that was laid down: out of the collection, the pack and the list, and it does not come back.
    undo_last(box)
    box.desk.work()
    assert copies(box) == 5 and "s6" not in packs(box, opening) and "s6" not in states(box)


@pytest.mark.parametrize("pictures", ["stored", "due", "stored meanwhile"])
def test_delete_all_leaves_the_collection_alone_and_undo_brings_the_saved_lines_back(box, pictures):
    def store():
        with box.session.change(by_person=False) as draft:
            item = draft.state.items["a"]
            draft.drop("a") if item.leaving else draft.change(item, pictures_due=False)

    def shown():
        return {i.id: i.state for i in box.session.state.items.values() if i.state != "removed" and not i.leaving}

    opening = box.running_box()
    box.desk.scan(tde("a"))
    box.desk.scan(shows(seen("other")))
    if pictures == "stored":
        store()
    count, undo_id = box.session.delete_all()
    assert count == 2 and shown() == {}
    box.desk.work()
    assert copies(box) == 1 and packs(box, opening) == {"a": 1}
    if pictures == "stored meanwhile":
        store()
    box.session.undo(undo_id)
    box.desk.work()
    assert shown() == {"a": "saved", "other": "ready"} and box.session.item("a").filed
    assert copies(box) == 1 and packs(box, opening) == {"a": 1}
    # If the saving is undone in between, the card is out of the list for good, as without the deletion.
    _, undo_id = box.session.delete_all()
    box.operations.undo(next(e.operation_id for e in box.session.state.undo if e.operation_id))
    box.session.undo(undo_id)
    assert copies(box) == 0 and shown() == {"other": "ready"}


def test_a_card_from_elsewhere_stays_in_the_list_and_is_saved_with_the_others(box):
    opening = box.running_box()
    box.desk.scan(shows(seen("other")))
    assert states(box) == {"other": ("ready", None)} and not box.filer.waiting() and copies(box) == 0
    box.saver.save("main.json", seen={"other": box.session.item("other").revision})
    assert copies(box) == 1 and packs(box, opening) == {}


def test_without_a_product_nothing_changes(box):
    box.desk.scan(tde("a"))
    assert states(box) == {"a": ("ready", None)} and not box.filer.waiting() and copies(box) == 0


def test_a_box_opened_later_does_not_take_cards_that_lay_in_the_list(box, monkeypatch):
    box.desk.scan(tde("before"))
    opening = box.running_box()
    tx = box.view(opening).transaction
    monkeypatch.setattr(type(box.filer), "_running", lambda self: {opening: tx.model_copy(update={"created_at": "2999-01-01T00:00:00Z"})})
    box.desk.work()
    assert states(box) == {"before": ("ready", None)} and packs(box, opening) == {}


def test_a_picture_that_waited_for_the_accurate_reader_does_not_go_into_a_box_opened_meanwhile(box, monkeypatch):
    scanner, now = box.desk, [1000.0]
    monkeypatch.setattr(scan_session.time, "monotonic", lambda: now[0])
    scanner.session.core._start()
    scanner.engine.details = lambda: {"status": "ready", "message": None, "reader": "test", "simple": True, "accurate": "preparing"}
    scanner.scan(lambda meta: [frame(meta.item or "somewhere", more=True)], file=True, placement="file.1")
    time.sleep(0.01)
    opening = box.running_box()
    tx = box.view(opening).transaction.model_copy(update={"created_at": scan_session._iso()})
    monkeypatch.setattr(type(box.filer), "_running", lambda self: {opening: tx})
    scanner.engine.details = lambda: {"status": "ready", "message": None, "reader": "test", "simple": False, "accurate": "ready"}
    time.sleep(0.01)
    scanner.engine.answers = [tde("a")]
    now[0] += scan_session.BETTER_AGAIN
    scanner.work()
    assert states(box) == {"a": ("ready", None)} and packs(box, opening) == {} and copies(box) == 0
    scanner.scan(tde("later", 2))  # and the next card does
    assert packs(box, opening) == {"later": 1}


def test_a_picture_that_arrives_late_does_not_go_into_a_box_opened_after_the_card_was_laid_down(box):
    opening = box.running_box()
    box.desk.scan(tde("late"), waited=60 * 60)  # kept by the phone for an hour, and the box is just opened
    assert states(box) == {"late": ("ready", None)} and packs(box, opening) == {} and copies(box) == 0


def test_the_line_of_a_card_that_was_seen_at_once_counts_from_when_it_was_laid_down_too(box):
    assert box.desk.send(waited=60 * 60, card=True, placement="1")["accepted"]  # its line is there before it is read
    [item] = box.desk.items()
    ago = datetime.now(timezone.utc) - datetime.fromisoformat(item.created_at.replace("Z", "+00:00"))
    assert 3599 < ago.total_seconds() < 3660


def test_a_picture_that_waited_a_few_seconds_during_an_opening_still_goes_in(box, monkeypatch):
    opening = box.running_box()
    tx = box.view(opening).transaction.model_copy(update={"created_at": scan_session._iso(time.time() - 600)})
    monkeypatch.setattr(type(box.filer), "_running", lambda self: {opening: tx})
    box.desk.scan(tde("late"), waited=5)
    assert packs(box, opening) == {"late": 1}


@pytest.mark.parametrize("waited,ago", [(None, 0), (-50.0, 0), (float("nan"), 0), (float("inf"), 0), (30.0, 30), (10.0 ** 9, 24 * 60 * 60)])
def test_the_line_counts_from_when_the_card_was_laid_down_at_most_a_day_back(box, waited, ago):
    box.desk.scan(tde("a"), waited=waited)
    [item] = box.desk.items()
    now = datetime.now(timezone.utc)
    assert abs((now - datetime.fromisoformat(item.created_at.replace("Z", "+00:00"))).total_seconds() - ago) < 10


def test_two_boxes_that_fit_are_asked_about_and_nothing_is_saved_before(box, on_scan_page):
    first, second = box.running_box(), box.running_box(name="Another Box")
    box.desk.scan(tde("a"))
    assert states(box) == {"a": ("needs_review", "product")} and copies(box) == 0
    assert {one.opening_id for one in box.filer.suggestion(box.session.item("a")).candidates} == {first, second}
    item = box.session.item("a")
    box.filer.say({"a": item.revision}, second, pack=2)
    with pytest.raises(SessionError):
        box.filer.say({"a": item.revision}, first)  # another device, with what it saw before
    box.desk.work()
    assert packs(box, second) == {"a": 2} and packs(box, first) == {} and copies(box) == 1
    box.session.undo()  # a person had decided: the question stands again
    box.desk.work()
    assert states(box) == {"a": ("needs_review", "product")} and copies(box) == 0


def unclear(box, *refs, first=1):
    for number, ref in enumerate(refs, first):
        box.desk.scan(tde(ref, number, reason="rarity", state="needs_review", rarity=value(None, options=("Common",))))


def answered(box, *refs):
    for ref in refs:
        box.desk.desk.resolve([ref], Answer(rarity="Common", image_id=box.session.item(ref).image_id or 1))
    box.desk.work()


def test_undo_of_an_answer_takes_the_card_out_of_the_pack_again(box, answers):
    opening = box.running_box()
    unclear(box, "a")
    answered(box, "a")
    assert packs(box, opening) == {"a": 1} and copies(box) == 1
    step = next(one for one in box.session.undo_list("review") if one["scope"] == "review")
    assert step["possible"], step["reason"]
    assert box.session.undo(step["id"])["item_ids"] == ["a"]
    box.desk.work()
    assert packs(box, opening) == {} and copies(box) == 0 and states(box) == {"a": ("needs_review", "rarity")}
    assert not any(one["possible"] and one["operation_id"] for one in box.session.undo_list()), "the save went with it"
    assert not [lot for lot in box.ledger.book().lots.values() if lot.item.kind == "card" and lot.on_hand > 0]


def test_the_last_step_after_an_answer_that_filed_a_card_is_the_answer(box, answers, on_scan_page):
    box.running_box()
    box.desk.scan(tde("x", 2))  # filed by itself
    unclear(box, "a")
    answered(box, "a")
    first = box.session.undo_list()[0]
    assert (first["operation_id"], first["summary"].split()[0]) == (None, "Answered"), "not the saving that came of it"
    box.session.undo(first["id"])
    box.desk.work()
    assert states(box) == {"x": ("saved", None), "a": ("needs_review", "rarity")} and copies(box) == 1


@pytest.mark.parametrize("page", ["scan", None])
def test_the_scan_page_takes_back_the_answered_card_also_a_page_from_before_the_update(box, answers, page):
    opening = box.running_box()
    box.desk.scan(tde("x", 2))  # filed by itself
    unclear(box, "a")
    token = scan_session.acting_page.set(page)  # a page from before the update does not name itself
    try:
        answered(box, "a")
    finally:
        scan_session.acting_page.reset(token)
    newest = next(one for one in box.session.undo_list() if one["scope"] == "scan")  # what "Undo" of the scan page takes
    if newest["operation_id"]:
        box.operations.undo(newest["operation_id"])
    else:
        box.session.undo(newest["id"])
    box.desk.work()
    assert packs(box, opening) == {"x": 1} and copies(box) == 1 and states(box)["x"] == ("saved", None) and states(box)["a"][0] == "needs_review"


def test_one_answer_for_several_filed_cards_is_undone_for_all(box, answers):
    opening = box.running_box()
    unclear(box, "a", "b", "c")
    items = [box.session.item(ref) for ref in "abc"]
    with box.session.change("Answered 3 cards", undo="review") as draft:
        for item in items:
            draft.change(item, state="ready", rarity="Common", certain=PARTS, edited=True)
    box.desk.work()
    assert copies(box) == 3
    box.session.undo(scope="review")
    box.desk.work()
    assert packs(box, opening) == {} and copies(box) == 0 and set(states(box).values()) == {("needs_review", "rarity")}


def test_a_filed_card_that_was_changed_since_is_not_offered_for_undo(box, answers):
    opening = box.running_box()
    unclear(box, "a")
    answered(box, "a")
    box.filer.say({"a": box.session.item("a").revision}, opening, pack=2)
    step = box.session.undo_list("review")[0]
    assert not step["possible"]
    with pytest.raises(SessionError):
        box.session.undo(step["id"])
    assert packs(box, opening) == {"a": 2} and copies(box) == 1
    box.ledger.undo(box.session.undo_list()[0]["operation_id"])  # the move
    assert box.session.undo_list("review")[0]["possible"]


def test_a_refused_undo_leaves_everything_as_it_is(box, answers):
    opening = box.running_box()
    unclear(box, "a", "b")
    with box.session.change("Answered 2 cards", undo="review") as draft:
        for ref in "ab":
            draft.change(box.session.item(ref), state="ready", rarity="Common", certain=PARTS, edited=True)
    box.desk.work()
    box.store.update_collection("main.json", lambda collection: collection.cards.pop())  # by another page
    with pytest.raises(SessionError) as refused:
        box.session.undo(scope="review")
    assert refused.value.code == "conflict" and packs(box, opening) == {"a": 1, "b": 1}
    assert {item.state for item in box.session.state.items.values()} == {"saved"}


def test_after_undoing_only_the_saving_the_answer_can_still_be_undone(box, answers):
    box.running_box()
    unclear(box, "a")
    answered(box, "a")
    box.operations.undo(next(one["operation_id"] for one in box.session.undo_list() if one["operation_id"]))  # the saving alone, as in History
    assert states(box) == {"a": ("needs_review", "product")}
    box.session.undo(scope="review")
    box.desk.work()
    assert states(box) == {"a": ("needs_review", "rarity")} and copies(box) == 0


def test_the_right_answer_after_an_undo_saves_the_card_without_another_question(box, answers):
    opening = box.running_box()
    unclear(box, "a", "b", "c", "d")
    answered(box, "a", "b", "c", "d")
    box.desk.scan(tde("e", 5))  # the second pack has begun
    assert packs(box, opening) == {"a": 1, "b": 1, "c": 1, "d": 1, "e": 2}
    step = next(one for one in box.session.undo_list("review") if one["possible"])
    [ref] = box.session.undo(step["id"])["item_ids"]
    box.desk.work()
    assert {hold.source_ref: hold.unit for hold in box.ledger.records("hold", Hold).values()} == {ref: 1}, "in the pack it lay in"
    box.connect()
    answered(box, ref)
    assert states(box)[ref] == ("saved", None) and packs(box, opening)[ref] == 1 and copies(box) == 5
    assert not box.ledger.records("hold", Hold)


def test_a_card_that_a_person_took_out_is_still_asked_about(box, answers):
    opening = box.running_box()
    box.desk.scan(tde("a"))
    box.filer.take_out("a", box.session.item("a").revision)
    found = box.filer.scanner.record(Assignment(card=card_of(box.session.item("a")), source_ref="a"), Place("main.json"))
    assert found.operation_id is None and packs(box, opening) == {} and not box.ledger.records("hold", Hold)


def test_equal_cards_in_one_stack_do_not_stand_in_the_way(box, answers):
    opening = box.running_box()
    for ref in ("a", "b"):
        unclear(box, ref)
    answered(box, "a")
    box.desk.scan(tde("c"), began="laid")  # the same card in the same stack, later
    assert copies(box) == 2
    box.session.undo(scope="review")
    box.desk.work()
    assert packs(box, opening) == {"c": 1} and copies(box) == 1 and states(box)["a"] == ("needs_review", "rarity")


def test_a_card_that_was_taken_back_counts_once_whatever_happens_next(box, answers):
    opening = box.running_box()
    unclear(box, "a")
    answered(box, "a")
    box.session.undo(scope="review")
    box.desk.work()
    taken_out = box.operations.list(limit=1)[0]["id"]
    box.operations.undo(taken_out)  # on the History page: the card is in the collection again, so nothing asks about it
    box.desk.work()
    assert copies(box) == 1 and packs(box, opening) == {"a": 1} and states(box) == {"a": ("saved", None)}


def test_a_card_that_was_answered_again_is_in_the_collection_once(box, answers):
    opening = box.running_box()
    unclear(box, "a")
    answered(box, "a")
    box.session.undo(scope="review")
    taken_out = box.operations.list(limit=1)[0]["id"]
    answered(box, "a")
    if states(box)["a"][1] == "product":  # it was taken out before, so the product is asked
        box.filer.say({"a": box.session.item("a").revision}, opening)
        box.desk.work()
    assert copies(box) == 1 and packs(box, opening) == {"a": 1}
    with pytest.raises(ValueError):
        box.operations.undo(taken_out)
    assert copies(box) == 1


def test_a_crash_while_an_answer_is_undone_leaves_nothing_in_between(box, answers, monkeypatch):
    opening = box.running_box()
    unclear(box, "a")
    answered(box, "a")
    with monkeypatch.context() as crash:
        crash.setattr(box.session, "taken_back", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(Exception):
            box.session.undo(scope="review")
    box.desk.start()
    box.connect()
    box.operations.recover()
    box.desk.work()
    assert packs(box, opening) == {} and copies(box) == 0 and states(box) == {"a": ("needs_review", "rarity")}


def test_from_none_is_an_answer_too(box):
    box.running_box(), box.running_box(name="Another Box")
    box.desk.scan(tde("a"))
    box.filer.say({"a": box.session.item("a").revision}, None)
    box.desk.work()
    assert states(box) == {"a": ("ready", None)} and not box.filer.waiting()
    box.saver.save("main.json", seen={"a": box.session.item("a").revision})
    assert copies(box) == 1


def test_nobody_is_asked_again_about_a_product_that_was_declined(box):
    opening = box.running_box()
    box.session.update_settings({"not_from": [opening]})
    box.desk.scan(tde("a"))
    assert states(box) == {"a": ("ready", None)} and packs(box, opening) == {}


def test_an_unclear_card_keeps_its_place(box):
    opening = box.running_box()
    box.openings.scan_into(opening)
    box.desk.scan(tde("a", 1))
    box.desk.scan(tde("unclear", 2, rarity=value(None)))
    for number in (3, 4, 5):
        box.desk.scan(tde(f"s{number}", number))
    assert packs(box, opening) == {"a": 1, "s3": 1, "s4": 1, "s5": 2}
    assert [(h.source_ref, h.unit) for h in box.view(opening).holds] == [("unclear", 1)]
    box.session.remove(["unclear"], scope="review")
    box.desk.work()
    assert not box.view(opening).holds


def test_a_ready_card_is_not_saved_as_one_from_nowhere_before_it_was_looked_at(box):
    opening = box.running_box()
    box.session.file_cards = lambda: False
    box.desk.scan(tde("a"))
    assert box.filer.waiting() == {"a"}
    with pytest.raises(SessionError) as refused:
        box.saver.save("main.json", seen={"a": box.session.item("a").revision})
    assert refused.value.code == "still_sorting" and copies(box) == 0 and packs(box, opening) == {}


def test_after_a_crash_in_the_middle_each_card_is_there_once(box):
    opening = box.running_box()
    real, box.session.mark_saved = box.session.mark_saved, lambda *_a, **_k: (_ for _ in ()).throw(OSError(28, "No space left on device"))
    box.desk.scan(tde("a"))
    assert copies(box) == 1 and box.session.item("a").state == "ready"  # certain in the collection, the list does not know it yet
    box.session.mark_saved = real
    box.desk.start()
    box.connect()
    box.operations.recover()
    box.filer._again_at = 0.0
    box.desk.work()
    assert copies(box) == 1 and packs(box, opening) == {"a": 1} and states(box) == {"a": ("saved", None)}


@pytest.mark.parametrize("typed", [False, True])
def test_a_saved_german_card_stays_german_when_only_its_printing_is_corrected(box, answers, typed):
    opening = box.running_box(language="DE")
    box.desk.scan(tde("a", 1, set_code=value("TDE-DE001"), language=value("DE"), variant_id=None))
    assert packs(box, opening) == {"a": 1}
    (listed,) = box.desk.desk.printings.of(1002)
    fields = box.desk.desk.corrected_by_code("a", "TDE-002", listed.rarity, 1002) if typed else box.desk.desk.corrected("a", listed.id, 1002)
    item, _ = box.filer.correct("a", box.session.item("a").revision, fields)
    assert (item.set_code, item.language, item.new_printing) == ("TDE-DE002", "DE", False) and packs(box, opening) == {"a": 1}
    assert [(v.set_code, e.language, e.quantity) for c in box.store.load_collection("main.json").cards for v in c.variants for e in v.entries] == [("TDE-DE002", "DE", 1)]


def test_a_saved_card_is_moved_released_corrected_and_taken_out(box):
    opening = box.running_box()
    box.desk.scan(tde("a", 1))
    box.desk.scan(tde("b", 2))

    def seen_now(*names):
        return {name: box.session.item(name).revision for name in names}

    box.filer.say(seen_now("a", "b"), opening, pack=3)
    assert packs(box, opening) == {"a": 3, "b": 3}
    undone = box.session.undo_list()[0]["operation_id"]
    box.ledger.undo(undone)
    assert packs(box, opening) == {"a": 1, "b": 1} and undone not in {step["operation_id"] for step in box.session.undo_list()}

    before = seen_now("a")
    item, operation = box.filer.correct("a", before["a"], {"first_edition": True})
    assert item.first_edition is True and copies(box) == 2
    with pytest.raises(SessionError):
        box.filer.correct("a", before["a"], {"first_edition": False})  # an old page
    box.operations.undo(operation)
    assert box.session.item("a").first_edition is False

    gone = box.filer.take_out("b", box.session.item("b").revision)
    assert copies(box) == 1 and packs(box, opening) == {"a": 1} and "b" not in states(box)
    box.operations.undo(gone)
    assert copies(box) == 2 and packs(box, opening) == {"a": 1, "b": 1} and states(box)["b"] == ("saved", None)

    box.filer.say(seen_now("a"), None)
    assert packs(box, opening) == {"b": 1} and copies(box) == 2  # released: it stays in the collection
    box.filer.say(seen_now("a"), opening)
    assert set(packs(box, opening)) == {"a", "b"} and copies(box) == 2


def test_cards_for_a_deleted_storage_wait_for_another_one_or_for_undo_and_go_into_their_pack(box):
    opening = box.running_box()
    box.session.update_settings({"defaults": {"storage": "Nowhere"}})
    box.desk.scan(tde("a"))
    box.desk.scan(tde("b", 2))
    # It is no question about the product. Nothing is saved, and saving names what is missing.
    assert states(box) == {"a": ("ready", None), "b": ("ready", None)} and copies(box) == 0 and packs(box, opening) == {}
    with pytest.raises(SessionError) as refused:
        box.saver.save("main.json")
    assert refused.value.code == "storage_missing"
    box.session.edit(["a"], {"storage": "Box A"})
    box.desk.work()
    assert packs(box, opening) == {"a": 1} and states(box)["b"] == ("ready", None)
    # The storage is there again.
    collection = box.store.load_collection("main.json")
    collection.storage_definitions.append(StorageDefinition(name="Nowhere"))
    box.store.save_collection(collection, "main.json")
    box.desk.work()
    assert packs(box, opening) == {"a": 1, "b": 1} and copies(box) == 2


def test_a_product_still_marked_as_closed_is_asked_about_once(box):
    product = box.product()
    box.stock(product)
    box.desk.scan(tde("a"))
    [closed] = box.filer.still_closed()
    assert closed.product_id == product and closed.item_ids == ("a",) and states(box) == {"a": ("ready", None)}

    class FiledMeanwhile(list):
        def __iter__(self):
            box.filer._closed["later"] = []
            return super().__iter__()

    box.filer._closed["a"] = FiledMeanwhile(box.filer._closed["a"])
    assert box.filer.still_closed() == [closed]  # a page asks while another card is filed
    box.session.update_settings({"not_from": [product]})
    box.desk.work()
    assert box.filer.still_closed() == []


# --------------------------------------------------------------------------- the routes


@pytest.fixture
def web(box, server, monkeypatch):  # noqa: F811
    async def cards():
        return catalog()["en"]

    monkeypatch.setattr(common, "card_database", cards)
    for name, service in {"scan_session": box.session, "review_desk": box.desk.desk, "scan_saver": box.saver, "opening_filer": box.filer}.items():
        monkeypatch.setattr(scanning, name, service)
    client = server.browser()
    client.headers.update(WEB)

    def call(method, path, body=None, *, key=None, code=200):
        answer = client.request(method, f"/api/v1/scan{path}", json=body, headers={"Idempotency-Key": key} if key else {})
        assert answer.status_code == code, answer.text
        return answer.json()

    return call


def test_the_page_sees_and_corrects_where_a_card_went(web, box):
    opening = box.running_box()
    box.desk.scan(tde("a"))
    assert web("GET", "/items")["items"] == [], "agents see only what still waits"
    [item] = web("GET", "/items?filed=true")["items"]
    assert (item["state"], item["filed"], item["product"]["opening_id"], item["product"]["pack"]) == ("saved", True, opening, 1)
    products = web("GET", "/session")["products"]
    assert (products["filed"], products["waiting"], products["still_closed"]) == (1, 0, [])
    box.running_box(name="Another Box")
    assert web("GET", "/items/a/products")["products"] == [], "a product opened after the card was scanned is not offered"
    # Said once, however often it is sent; a page that saw an older card is refused.
    body = {"items": [{"id": "a", "revision": item["revision"]}], "opening_id": opening, "pack": 2}
    first = web("POST", "/items/product", body, key="move-it-1")
    assert web("POST", "/items/product", body, key="move-it-1") == first and packs(box, opening) == {"a": 2} and copies(box) == 1
    web("POST", "/items/product", {**body, "items": [{"id": "a", "revision": item["revision"] - 1}], "pack": 3}, code=409)
    [item] = web("GET", "/items?filed=true")["items"]
    web("POST", "/items/a/take-out", {"revision": item["revision"]}, key="take-it-out")
    web("POST", "/items/a/take-out", {"revision": item["revision"]}, key="take-it-out")
    assert copies(box) == 0 and packs(box, opening) == {} and web("GET", "/items?filed=true")["items"] == []


def test_the_question_which_product_is_answered_over_the_page(web, box):
    one, other = box.running_box(), box.running_box(name="Another Box")
    box.desk.scan(tde("a"))
    assert states(box) == {"a": ("needs_review", "product")}
    assert {choice["opening_id"] for choice in web("GET", "/items/a/products")["products"]} == {one, other}
    web("POST", "/items/product", {"items": [{"id": "a", "revision": box.session.item("a").revision}], "opening_id": other})
    box.desk.work()
    assert packs(box, other) == {"a": 1} and packs(box, one) == {} and copies(box) == 1
    web("POST", "/items/product", {"items": [{"id": "a", "revision": box.session.item("a").revision}], "opening_id": None})
    assert packs(box, other) == {} and copies(box) == 1, "it stays in the collection"


def test_a_scan_of_a_card_that_is_ticked_off_is_asked_about(box):
    fixed = [FixedCard(item=tde_card(number).item(), quantity=1) for number in (1, 2)]
    product = box.products.create(ProductInput(name="Test Deck", type="structure_deck", set_codes=["TDE"], fixed_cards=fixed)).result["id"]
    box.stock(product, 1, "10.00")
    opening = box.start(product)
    box.desk.scan(tde("before", 9))  # not from it
    box.filer.scanner.tick(opening, None, Place("main.json"), condition="Near Mint", language="EN", first_edition=False)
    box.desk.scan(tde("again", 1))
    assert states(box) == {"before": ("ready", None), "again": ("needs_review", "product")} and copies(box) == 2
    assert "ticked off in Test Deck" in box.session.item("again").product_note
    box.filer.say({"again": box.session.item("again").revision}, None)  # it is one more copy
    box.desk.work()
    assert states(box)["again"] == ("ready", None)


def test_a_correction_in_the_list_keeps_the_condition_the_copy_has_now(box):
    box.running_box()
    box.desk.scan(tde("a"))
    collection = box.store.load_collection("main.json")
    collection.cards[0].variants[0].entries[0].condition = "Played"
    box.store.save_collection(collection, "main.json")
    box.filer.correct("a", box.session.item("a").revision, {"first_edition": True})
    [entry] = [e for c in box.store.load_collection("main.json").cards for v in c.variants for e in v.entries]
    assert (entry.condition, entry.first_edition) == ("Played", True)


def test_a_full_disk_at_the_undo_list_does_not_deny_what_is_saved(box, monkeypatch):
    opening = box.running_box()
    box.desk.scan(tde("a"))

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(box.session, "note_operation", full)
    _, operation = box.filer.correct("a", box.session.item("a").revision, {"first_edition": True})
    assert operation and box.session.item("a").first_edition
    assert box.filer.say({"a": box.session.item("a").revision}, None) and packs(box, opening) == {}
    box.filer.say({"a": box.session.item("a").revision}, opening)
    assert box.filer.take_out("a", box.session.item("a").revision) and copies(box) == 0


def test_a_german_copy_in_a_pack_stays_german_when_the_list_corrects_its_edition(box):
    opening = box.running_box()
    box.desk.scan(tde("a", set_code=value("TDE-DE001"), language=value("DE")))
    if box.session.item("a").state != "saved":
        box.filer.say({"a": box.session.item("a").revision}, opening)
        box.desk.work()
    box.filer.correct("a", box.session.item("a").revision, {"first_edition": True})
    [(variant, entry)] = [(v, e) for c in box.store.load_collection("main.json").cards for v in c.variants for e in v.entries]
    assert (variant.set_code, entry.language, entry.first_edition) == ("TDE-DE001", "DE", True)


def test_cards_wait_while_their_collection_is_gone_and_go_into_no_other_one(box):
    opening = box.running_box()
    box.store.save_collection(Collection(name="other"), "other.json")
    box.store.delete_collection("main.json")
    box.desk.scan(tde("a"))
    assert states(box) == {"a": ("ready", None)}
    assert packs(box, opening) == {} and box.store.load_collection("other.json").cards == []
    box.session.update_settings({"collection": "other.json"})
    box.desk.work()
    assert box.session.item("a").collection == "other.json" and packs(box, opening) == {"a": 1}


def test_on_a_new_installation_scans_go_to_their_product_without_any_choice(box, tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "DATA_DIR", str(tmp_path / "new"))
    box.session.update_settings({"collection": None})
    opening = box.running_box()
    box.desk.scan(tde("a", 1))
    box.desk.scan(tde("b", 2))
    assert packs(box, opening) == {"a": 1, "b": 1} and copies(box) == 2
    assert box.session.item("a").collection == "main.json"


def test_scans_of_an_opened_product_are_not_saved_as_others_while_it_is_open_where_they_go(box):
    box.running_box()
    box.store.save_collection(Collection(name="other"), "other.json")
    box.store.delete_collection("main.json")
    box.desk.scan(tde("a", 1))
    assert not box.filer.step() and box.session.to_be_filed() == {"a"}
    with pytest.raises(SessionError, match="being put to the product"):
        box.saver.save("other.json")


def merged(box, into="all.json", name="main.json"):
    """``main`` becomes a part of ``into``, where its storage has another name, and is deleted."""
    box.store.save_collection(Collection(name="other", storage_definitions=[StorageDefinition(name="Box A")]), "other.json")
    moved, storages = ({}, {}), {}
    together = CollectionMerger.merge(*map(box.store.load_collection, ("other.json", name)), name="all", moved=moved, renamed_storages=storages,
                                      storage_conflict_policy=MergeStorageConflictPolicy.RENAME_B)
    box.store.save_collection(together, into)
    merges = CollectionMerges(box.store)
    merge_id = merges.add(into, {"other.json": moved[0], name: moved[1]}, {name: storages})
    merges.delete_sources(merge_id)
    return merge_id


def in_file(box, name):
    return [(v.set_code, e.storage_location, e.quantity) for c in box.store.load_collection(name).cards for v in c.variants for e in v.entries]


@pytest.mark.parametrize("then", ["", "moved", "renamed and moved"])
def test_a_filed_card_can_be_taken_out_after_its_collection_was_merged_and_deleted(box, then):
    opening = box.running_box()
    box.session.update_settings({"defaults": {"storage": "Box A"}})
    box.desk.scan(tde("a", 1))
    box.desk.scan(tde("b", 2))
    merged(box)
    name = "all.json"
    if "renamed" in then:
        name = "new.json"
        box.store.rename_collection("all.json", name)
    if "moved" in then:
        def move(collection):
            for card_ in collection.cards:
                for variant in card_.variants:
                    variant.entries[0].storage_location = None
            return True
        box.store.update_collection(name, move)
    if "renamed" in then:
        box.store.rename_collection(name, "last.json")
        name = "last.json"
    place = None if then else "Box A (main)"
    assert sorted(in_file(box, name)) == [("TDE-EN001", place, 1), ("TDE-EN002", place, 1)]
    box.filer.correct("b", box.session.item("b").revision, {"first_edition": True})
    box.filer.take_out("a", box.session.item("a").revision)
    assert in_file(box, name) == [("TDE-EN002", place, 1)] and packs(box, opening) == {"b": 1} and box.session.item("a").state == "removed"
    undo_last(box)
    assert len(in_file(box, name)) == 2 and packs(box, opening) == {"a": 1, "b": 1}


@pytest.mark.parametrize("then", ["", "another one took its old name", "renamed after the merge"])
def test_a_card_can_be_taken_out_if_its_collection_was_renamed_before_the_merge(box, monkeypatch, then):
    monkeypatch.setattr("src.core.changelog_manager.changelog_manager", box.operations.changelog)
    opening = box.running_box()
    box.desk.scan(tde("a", 1))
    box.store.rename_collection("main.json", "mine.json")
    if then.startswith("another"):  # an equal card, which is not the scanned one
        box.store.save_collection(Collection(name="main", cards=box.store.load_collection("mine.json").cards), "main.json")
        merged(box, "wrong.json")
        box.store.save_collection(Collection(name="mine", cards=box.store.load_collection("mine.json").cards), "main.json")
    if then.startswith("renamed"):
        moved = {}
        box.store.save_collection(CollectionMerger.merge(Collection(name="none"), box.store.load_collection("mine.json"), name="all", moved=({}, moved)), "all.json")
        merges = CollectionMerges(box.store)
        merge_id = merges.add("all.json", {"mine.json": moved})
        box.store.rename_collection("mine.json", "later.json")
        merges.delete_sources(merge_id)
    else:
        merged(box, name="mine.json")
    box.filer.take_out("a", box.session.item("a").revision)
    assert in_file(box, "all.json") == [] and packs(box, opening) == {}
    if then.startswith("another"):
        assert in_file(box, "wrong.json") == in_file(box, "main.json") == [("TDE-EN001", None, 1)]


def rename_storage(box, name, old, new):
    def rename(collection):
        for storage in collection.storage_definitions:
            storage.name = new if storage.name == old else storage.name
        return CollectionEditor.rename_storage_location(collection, old, new) or True
    box.store.update_collection(name, rename)


def equal_card(box, name, storage):
    """Somebody else's copy of the same printing lies there now."""
    def add(collection):
        if storage not in {one.name for one in collection.storage_definitions}:
            collection.storage_definitions.append(StorageDefinition(name=storage))
        entries = collection.cards[0].variants[0].entries
        entries.append(entries[0].model_copy(update={"storage_location": storage}))
        return True
    box.store.update_collection(name, add)


def merged_with_nothing(box, name, into):
    moved = {}
    box.store.save_collection(CollectionMerger.merge(Collection(name="none"), box.store.load_collection(name), name=into, moved=({}, moved)), into)
    merges = CollectionMerges(box.store)
    merges.delete_sources(merges.add(into, {name: moved}))


@pytest.mark.parametrize("way", ["renamed twice", "merged twice", "merged twice by an earlier version"])
def test_no_equal_card_is_taken_out_instead_whatever_had_its_name(box, monkeypatch, way):
    """The storage of the copy is called ``Box B`` by now, and an equal card lies in a new ``Box A``."""
    monkeypatch.setattr("src.core.changelog_manager.changelog_manager", box.operations.changelog)
    opening = box.running_box()
    box.session.update_settings({"defaults": {"storage": "Box A"}})
    box.desk.scan(tde("a", 1))
    step = box.store.rename_collection if way == "renamed twice" else lambda old, new: merged_with_nothing(box, old, new)
    step("main.json", "between.json")
    rename_storage(box, "between.json", "Box A", "Box B")
    equal_card(box, "between.json", "Box A")
    step("between.json", "last.json")
    both = [("TDE-EN001", "Box A", 1), ("TDE-EN001", "Box B", 1)]
    assert sorted(in_file(box, "last.json")) == both
    if "earlier" in way:  # it did not keep where the copies lay after the first merge, so nobody can say which one it is
        merges = CollectionMerges(box.store)
        for record in merges._all():
            merges._write({**{key: value for key, value in record.items() if key != "as"},
                           "sources": [{key: value for key, value in one.items() if key != "first"} for one in record["sources"]]})
        with pytest.raises(ValueError, match="not clear any more where this copy is. Nothing was changed"):
            box.filer.take_out("a", box.session.item("a").revision)
        assert sorted(in_file(box, "last.json")) == both and packs(box, opening) == {"a": 1} and box.session.item("a").state == "saved"
        return
    box.filer.take_out("a", box.session.item("a").revision)
    assert in_file(box, "last.json") == both[:1] and packs(box, opening) == {}
    undo_last(box)
    assert sorted(in_file(box, "last.json")) == both and packs(box, opening) == {"a": 1}


@pytest.fixture
def one_millisecond(monkeypatch):
    """Everything happens within the same millisecond, unless the app or the test goes on to the next one."""
    start, calls = datetime.now(timezone.utc).replace(microsecond=0), itertools.count()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start.astimezone(tz) + timedelta(microseconds=next(calls))

    for module in ("src.core.audit", "src.services.operations", "src.services.collection_merges"):
        monkeypatch.setattr(f"{module}.datetime", Clock)
    return lambda: [next(calls) for _ in range(1000)]


@pytest.mark.parametrize("way", ["merged twice", "merged twice by an earlier version"])
def test_the_history_tells_what_was_before_a_merge_and_what_after_however_fast_it_was(box, monkeypatch, one_millisecond, way):
    """It counts in milliseconds. If a merge has the same one as the deletion after it, nobody finds the copy any more."""
    test_no_equal_card_is_taken_out_instead_whatever_had_its_name(box, monkeypatch, way)


def test_a_change_right_after_a_merge_does_not_let_an_equal_card_be_taken_out(box, monkeypatch, one_millisecond):
    monkeypatch.setattr("src.core.changelog_manager.changelog_manager", box.operations.changelog)
    box.running_box()
    box.session.update_settings({"defaults": {"storage": "Box A"}})
    box.desk.scan(tde("a", 1))
    moved = {}
    box.store.save_collection(CollectionMerger.merge(Collection(name="none"), box.store.load_collection("main.json"), name="all", moved=({}, moved)), "all.json")
    merges = CollectionMerges(box.store)
    merge_id = merges.add("all.json", {"main.json": moved})
    rename_storage(box, "all.json", "Box A", "Box B")
    equal_card(box, "all.json", "Box A")
    one_millisecond()
    merges.delete_sources(merge_id)
    box.filer.take_out("a", box.session.item("a").revision)
    assert in_file(box, "all.json") == [("TDE-EN001", "Box A", 1)]


def test_a_card_can_be_taken_out_if_its_storage_was_renamed_after_the_merge(box, monkeypatch):
    monkeypatch.setattr("src.core.changelog_manager.changelog_manager", box.operations.changelog)
    box.running_box()
    box.session.update_settings({"defaults": {"storage": "Box A"}})
    box.desk.scan(tde("a", 1))
    merged_with_nothing(box, "main.json", "all.json")
    rename_storage(box, "all.json", "Box A", "Box B")
    box.filer.take_out("a", box.session.item("a").revision)
    assert in_file(box, "all.json") == []


def test_a_card_scanned_after_the_merge_is_not_looked_for_in_the_merged_one(box):
    """It was never copied there, so an equal card in it is another one."""
    box.running_box()
    box.desk.scan(tde("a", 1))
    box.store.save_collection(Collection(name="all", cards=box.store.load_collection("main.json").cards), "all.json")
    CollectionMerges(box.store).add("all.json", {"main.json": {}})
    box.desk.scan(tde("b", 1), began="laid")
    box.store.delete_collection("main.json")
    with pytest.raises(ValueError):
        box.filer.take_out("b", box.session.item("b").revision)
    assert in_file(box, "all.json") == [("TDE-EN001", None, 1)]
