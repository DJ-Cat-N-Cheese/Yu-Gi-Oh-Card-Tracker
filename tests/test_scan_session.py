"""The scan session: never a wrong card silently, never one lost or counted twice."""

import json
import os
import random
import sys
from collections import deque
from types import ModuleType, SimpleNamespace

import pytest

from src.core import live
from src.core.persistence import persistence
from src.services import scan_session as module
from src.services.review_queue import ReviewQueueService
from src.services import lab_scanner, scan_core
from src.services.scan_core import Known, ScanCore
from src.services.review_desk import Answer, ReviewDesk
from src.services.scan_session import PictureKept, SessionError, acting_device
from tests.scan_helpers import EngineError, ReaderUnavailable, Scanner, catalog, frame, in_threads, jpeg, seen, shows, value


@pytest.fixture
def scanner(tmp_path):
    return Scanner(tmp_path)


def refused(call, code):
    with pytest.raises(SessionError) as error:
        call()
    assert error.value.code == code
    return error.value


# ---------------------------------------------------------------- what counts as certain
def test_a_persons_choice_reaches_the_scanner_for_the_next_picture(scanner):
    scanner.scan(shows(seen(reason="unconfirmed")))
    scanner.desk.resolve(["a"], Answer(card_id=2, set_code="AAA-EN002", rarity="Common", image_id=2, language="EN", first_edition=False))
    scanner.work()
    assert ("forget", "a", False, 2) in scanner.engine.told


def test_a_certain_card_is_ready(scanner):
    scanner.scan(shows(seen()))
    (item,) = scanner.items()
    assert (item.state, item.id, item.set_code, item.rarity, item.first_edition, item.open_parts) == ("ready", "a", "AAA-EN001", "Ultra Rare", False, [])


@pytest.mark.parametrize("changes, question", [
    ({"card_id": None}, "card"), ({"set_code": value("AAA-EN001", "suggested")}, "printing"), ({"rarity": value(None)}, "rarity"),
    ({"rarity": value("Ultra Rare", "suggested")}, "rarity"), ({"first_edition": value(None)}, "edition"), ({"image_id": None}, "artwork"),
    ({"language": value(None)}, "language"), ({"repeats": "z"}, "possible_copy"),
])
def test_ready_is_not_believed_if_a_part_is_missing(scanner, changes, question):
    scanner.scan(shows(seen(**changes)))
    (item,) = scanner.items()
    assert (item.state, item.question) == ("needs_review", question)


@pytest.mark.parametrize("reason, question", [("no_card", "card"), ("set_code", "printing"), ("language", "language"), ("from_the_future", "card")])
def test_a_doubt_becomes_a_question(scanner, reason, question):
    scanner.scan(shows(seen(reason=reason)))
    (item,) = scanner.items()
    assert (item.state, item.question) == ("needs_review", question)
    assert question in item.open_parts
    if question == "card":
        assert len(item.open_parts) == 6


@pytest.mark.parametrize("code, spoken, state, derived", [
    ("AAA-001", value("EN", "suggested"), "ready", ("language",)),  # an English card of the first years
    ("IOC-SE1", value("EN", "suggested"), "ready", ("language",)), ("TAMA-IN051", value("EN", "suggested"), "ready", ("language",)),
    ("AAA-001", value("EN", "suggested", ("DE",)), "needs_review", ()), ("AAA-001", value("DE", "suggested"), "needs_review", ()),
    ("AAA-EN001", value("EN", "suggested"), "needs_review", ()), ("AAA-EN001", value("EN"), "ready", ()), ("AAA-SP001", value("SP"), "ready", ())])
def test_a_language_that_was_not_read_counts_only_where_the_code_implies_it(scanner, code, spoken, state, derived):
    scanner.scan(shows(seen(set_code=value(code), language=spoken)))
    item = one(scanner)
    assert (item.state, item.question, item.derived) == (state, None if state == "ready" else "language", derived)
    assert item.language != "SP"  # the app calls Spanish ES
    if derived:
        scanner.session.edit(["a"], {"language": "IT"})
        assert one(scanner).derived == ()


def test_a_second_doubt_beside_a_possible_copy_stays_open(scanner):
    scanner.scan(shows(seen(reason="rarity", repeats="z")))
    assert (one(scanner).question, one(scanner).open_parts[0]) == ("possible_copy", "rarity")


FIRST = {"same_for_all": {"first_edition": True}}
UNREAD = dict(reason="edition", first_edition=value(None))
HINT = dict(reason="edition", first_edition=value(None, options=(True,)))  # the word was seen, not the "1st"


def one(scanner):
    (item,) = scanner.items()
    return item


def test_nothing_is_the_same_for_all_cards_at_the_start(scanner):
    assert scanner.session.state.settings.same_for_all.model_dump() == {"language": None, "first_edition": None, "mixed_editions": False}
    scanner.scan(shows(seen(card_id=2, **UNREAD)))
    assert (one(scanner).state, one(scanner).question, one(scanner).first_edition) == ("needs_review", "edition", None)


def test_what_the_owner_says_about_all_cards_fills_what_was_not_read(scanner):
    scanner.session.update_settings(FIRST)
    scanner.scan(shows(seen(card_id=2, **HINT)))
    assert (one(scanner).state, one(scanner).first_edition, one(scanner).open_parts) == ("ready", True, [])


@pytest.mark.parametrize("changes, question", [
    (dict(HINT, card_id=1), "artwork"),  # two artworks: the scanner names one doubt only, this one could hide behind it
    (dict(HINT, card_id=2, rarity=value(None)), "rarity"), (dict(HINT, card_id=2, language=value("EN", "suggested")), "language"),
    (dict(HINT, card_id=2, repeats="z"), "possible_copy"), (dict(reason="set_code", set_code=value(None)), "printing"),
    (dict(reason="no_card", card_id=None), "card"),
])
def test_it_answers_nothing_else(scanner, changes, question):
    scanner.session.update_settings(FIRST)
    scanner.scan(shows(seen(**changes)))
    assert (one(scanner).state, one(scanner).question) == ("needs_review", question)
    assert question == "possible_copy" or question in one(scanner).open_parts


@pytest.mark.parametrize("same, changes, question", [
    (FIRST, {}, "edition"), ({"same_for_all": {"first_edition": False}}, {"first_edition": value(True)}, "edition"),
    ({"same_for_all": {"language": "DE"}}, {}, "language"),
    ({"same_for_all": {"language": "DE"}}, {"reason": "language", "language": value("FR", "suggested")}, "language"),
])
def test_a_picture_that_shows_something_else_wins(scanner, same, changes, question):
    scanner.session.update_settings(same)
    scanner.scan(shows(seen(**changes)))
    item = one(scanner)
    assert (item.state, item.question, "something else" in item.note) == ("needs_review", question, True)
    assert question in item.open_parts and "printing" not in item.open_parts


def test_the_language_can_be_the_same_for_all(scanner):
    scanner.session.update_settings({"same_for_all": {"language": "DE"}})
    scanner.scan(shows(seen(card_id=2, reason="language", set_code=value("AAA-002"), language=value(None))))
    assert (one(scanner).state, one(scanner).language) == ("ready", "DE")


def test_a_later_picture_can_still_object(scanner):
    scanner.session.update_settings(FIRST)
    scanner.scan(shows(seen(card_id=2, **HINT), more=True))
    assert one(scanner).state == "reading"  # not to be saved yet
    scanner.scan(shows(seen(card_id=2)))
    assert (one(scanner).state, one(scanner).question) == ("needs_review", "edition")


def test_without_a_later_picture_it_is_ready(scanner):
    scanner.session.update_settings(FIRST)
    scanner.scan(shows(seen(card_id=2, **HINT), more=True))
    scanner.session.settle()
    assert (one(scanner).state, one(scanner).asked) == ("ready", False)


def waiting(scanner):
    return {item.id: (item.state, item.question, item.first_edition) for item in scanner.items()}


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("read, first, state", [
    (value(None), True, "needs_review"), (value(None), False, "ready"),  # a mixed pile: nothing speaks for a 1st Edition
    (value(None, options=(False,)), True, "needs_review"), (value(None, options=(False,)), False, "ready"),
    (value(None, options=(True,)), True, "ready"), (value(None, options=(True,)), False, "needs_review"),
    (value(False, "suggested"), False, "ready"), (value(True, "suggested"), True, "ready"),
])
def test_what_is_said_for_all_completes_a_card_only_if_its_picture_supports_it(scanner, read, first, state, before):
    said = {"same_for_all": {"first_edition": first}}
    if before:
        scanner.session.update_settings(said)
    scanner.scan(shows(seen(card_id=2, reason="edition", first_edition=read)))
    if not before:
        scanner.session.update_settings(said)
    item = one(scanner)
    assert item.state == state
    if state != "ready":
        assert "edition" in item.open_parts
        assert ReviewDesk(scanner.session, lambda: {}).offered(item, None)["first_edition"] is (None if read.options else first), "what only looks like something is never chosen beforehand"


def test_one_answer_about_the_edition_settles_every_card_that_waits_for_it(scanner):
    for card in (seen("a", card_id=2, **HINT), seen("b", card_id=2, **HINT), seen("c", card_id=2, reason="rarity", rarity=value(None), first_edition=HINT["first_edition"])):
        scanner.scan(shows(card), began="laid")
    assert scanner.session.counts()["asks_edition"] == 3
    scanner.session.update_settings(FIRST)
    assert waiting(scanner) == {"a": ("ready", "edition", True), "b": ("ready", "edition", True), "c": ("needs_review", "rarity", True)}
    assert scanner.session.item("c").open_parts == ["rarity"]
    assert scanner.session.counts()["asks_edition"] == 0
    scanner.scan(shows(seen("d", card_id=2, **HINT)), began="laid")
    assert waiting(scanner)["d"] == ("ready", None, True)


def test_the_answer_about_the_edition_can_be_undone_and_given_again(scanner):
    scanner.scan(shows(seen(card_id=2, **HINT)))
    scanner.session.update_settings(FIRST)
    step = scanner.session.state.undo[-1]
    assert step.summary == "1st Edition for 1 card"
    scanner.session.undo(step.id)
    assert waiting(scanner) == {"a": ("needs_review", "edition", None)}
    assert scanner.session.state.settings.same_for_all.first_edition is None
    scanner.session.update_settings(FIRST)
    assert waiting(scanner)["a"][::2] == ("ready", True)


def test_undone_it_leaves_nothing_behind_that_a_later_picture_was_filled_up_with(scanner):
    card = dict(card_id=2, reason="rarity", rarity=value(None), first_edition=HINT["first_edition"])
    scanner.scan(shows(seen(**card)))
    scanner.session.update_settings(FIRST)
    step = scanner.session.state.undo[-1]
    scanner.scan(shows(seen(**{**card, "rarity": value("Ultra Rare", "suggested")})))
    scanner.session.undo(step.id)
    assert "edition" in one(scanner).open_parts and one(scanner).first_edition is None


@pytest.mark.parametrize("card, first", [
    (dict(HINT, card_id=2), False), (dict(card_id=2, reason="edition", first_edition=value(True, "suggested")), False),
    (dict(card_id=2, reason="edition", first_edition=value(False, "suggested")), True)])
@pytest.mark.parametrize("before", [True, False])
def test_a_card_that_looks_different_keeps_its_question(scanner, card, first, before):
    said = {"same_for_all": {"first_edition": first}}
    if before:
        scanner.session.update_settings(said)
    scanner.scan(shows(seen(**card)))
    if not before:
        scanner.session.update_settings(said)
    assert (one(scanner).state, one(scanner).question, "edition" in one(scanner).open_parts) == ("needs_review", "edition", True)


def test_what_looks_like_a_first_edition_is_not_chosen_but_fits_the_answer(scanner):
    scanner.scan(shows(seen(card_id=2, **HINT)))
    assert (one(scanner).first_edition, one(scanner).looks_first) == (None, True)
    scanner.session.update_settings(FIRST)
    assert (one(scanner).state, one(scanner).first_edition) == ("ready", True)


@pytest.mark.parametrize("line, open_", [(value(True), False), (value(True, "suggested"), True), (value(None), True)])
def test_a_card_that_is_not_confirmed_is_not_asked_about_the_edition_that_was_read(scanner, line, open_):
    scanner.scan(shows(seen(reason="unconfirmed", first_edition=line)))
    assert one(scanner).question == "card" and ("edition" in one(scanner).open_parts) is open_


def test_the_catalog_is_known_right_after_a_start_and_while_it_is_updated(monkeypatch):
    """Without it a code and a language that exclude each other would pass."""
    monkeypatch.setattr(scan_core, "_all_cards", lambda _service: catalog())
    service = SimpleNamespace(_cards_cache={})  # nobody has opened the catalog yet
    core = ScanCore(service)
    assert core.one_artwork(2) and core.contradiction(2, "AAA-DE002", "EN")
    service._cards_cache["en"] = [card for card in catalog()["en"] if card.id != 2]
    assert not core.one_artwork(2)
    service._cards_cache["en"].append(next(card for card in catalog()["en"] if card.id == 2))
    service._cards_cache["en"] = list(service._cards_cache["en"])
    assert core.one_artwork(2)
    service._cards_cache.clear()
    assert core.one_artwork(2)


def test_a_card_goes_where_the_page_said_when_its_picture_was_taken(scanner):
    """Also if it is read, or arrives, after the next place was chosen (G2-S-01)."""
    scanner.session.update_settings({"defaults": {"storage": "Old", "condition": "Good"}, "auto_slot": {"enabled": True}})
    scanner.engine.answers += [shows(seen("a")), shows(seen("b", card_id=2)), shows(seen("c")), shows(seen("d", card_id=2))]
    scanner.send(placement="1")
    scanner.session.update_settings({"defaults": {"storage": "New", "condition": "Mint"}})
    scanner.send(placement="2", place={"condition": "Good", "storage": "Old"})  # sent late
    scanner.send(placement="3", place={"condition": "Mint", "storage": None})
    scanner.send(placement="4")
    scanner.work()
    assert [(item.storage, item.condition, item.position) for item in scanner.items()] == [
        ("Old", "Good", None), ("Old", "Good", None), (None, "Mint", None), ("New", "Mint", "P1-S1")]


def test_an_unread_picture_that_becomes_a_question_keeps_its_place(scanner):
    scanner.session.update_settings({"defaults": {"storage": "Old"}})
    scanner.engine.answers += [EngineError("x")] * 9
    scanner.send(capture_id="u")
    scanner.session.update_settings({"defaults": {"storage": "New"}})
    scanner.work()
    assert scanner.session.item(scanner.session.ask_about("u")).storage == "Old"


def test_a_card_skipped_before_the_update_or_in_a_restored_backup_waits_like_the_others(scanner):
    scanner.scan(shows(seen(card_id=2, **HINT)))
    scanner.session.edit(["a"], {"condition": "Good"})
    with open(scanner.session.path, encoding="utf-8") as file:
        stored = json.load(file)
    stored["items"]["a"]["skipped"] = True
    for step in stored["undo"]:  # taking back a later step must not hide it again
        for before in filter(None, step["before"].values()):
            before["skipped"] = True
    with open(scanner.session.path, "w", encoding="utf-8") as file:
        json.dump(stored, file)
    scanner.start()
    counts = scanner.session.counts()
    assert (counts["needs_review"], counts["skipped"], counts["asks_edition"]) == (1, 0, 1)
    desk = ReviewDesk(scanner.session, lambda: {})
    assert [item.id for item in desk.items("pending")] == ["a"] and not desk.items("skipped")
    scanner.session.undo()
    assert not one(scanner).skipped and one(scanner).condition == "Near Mint"


def test_a_card_without_a_name_is_not_asked_about_the_edition_again(scanner):
    scanner.session.update_settings(FIRST)
    scanner.scan(shows(seen(reason="no_card", card_id=None, name=None, first_edition=HINT["first_edition"])))
    assert one(scanner).question == "card" and "edition" not in one(scanner).open_parts


def test_it_ends_with_the_list(scanner):
    scanner.session.update_settings(FIRST)
    scanner.scan(shows(seen(card_id=2, **HINT)))
    scanner.start()  # a restart is not the end
    assert scanner.session.state.settings.same_for_all.first_edition is True
    scanner.session.mark_saved(["a"], "co-1", "main.json")
    assert scanner.session.state.settings.same_for_all.first_edition is None
    scanner.session.update_settings(FIRST)
    scanner.session.clear()
    assert scanner.session.state.settings.same_for_all.first_edition is None


def test_defaults_never_answer_for_the_scanner(scanner):
    scanner.session.update_settings({"defaults": {"language": "DE", "condition": "Good", "storage": "Box"}})
    scanner.scan(shows(seen(reason="edition", first_edition=value(None))))
    (item,) = scanner.items()
    assert (item.first_edition, item.language, item.condition, item.storage) == (None, "EN", "Good", "Box")


# ---------------------------------------------------------------- pictures of one card
def test_a_card_being_read_is_updated_and_not_added_again(scanner):
    scanner.scan(shows(seen(reason="set_code", set_code=value(None)), more=True))
    assert scanner.items()[0].state == "reading"
    scanner.scan(shows(seen()))
    (item,) = scanner.items()
    assert item.state == "ready"


def test_the_next_card_turns_an_unclear_one_into_a_question(scanner):
    scanner.scan(shows(seen("a", reason="rarity"), more=True))
    scanner.scan(shows(seen("b")))
    assert [(i.id, i.state) for i in scanner.items()] == [("a", "needs_review"), ("b", "ready")]


def test_without_new_pictures_an_unclear_card_becomes_a_question(scanner, monkeypatch):
    scanner.scan(shows(seen(reason="rarity"), more=True))
    monkeypatch.setattr(module, "SETTLE_SECONDS", -1)
    scanner.work()
    assert scanner.items()[0].state == "needs_review"


def test_a_possible_repeat_is_asked_about_if_it_was_seen_being_laid_down(scanner):
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("c", card_id=2)))
    scanner.scan(shows(seen("b", reason="same_card", repeats="a")), began="laid")
    second = scanner.items()[2]
    assert (second.state, second.question, second.copy_of, second.open_parts) == ("needs_review", "possible_copy", "a", [])


@pytest.mark.parametrize("decide", [
    lambda s: s.edit(["a"], {"rarity": "Common"}), lambda s: s.remove(["a"]), lambda s: s.mark_saved(["a"], "op", "main.json"), lambda s: s.clear()])
def test_later_pictures_do_not_change_what_a_person_decided(scanner, decide):
    scanner.scan(shows(seen()))
    decide(scanner.session)
    before = scanner.items()
    scanner.scan(shows(seen(name="Other", card_id=2)))
    assert scanner.items() == before


# ---------------------------------------------------------------- pictures are not lost
def test_a_picture_survives_a_crash_before_it_was_read(scanner):
    assert scanner.send() == {"accepted": True, "reason": None, "queue": 1, "item_id": None}
    scanner.start()
    scanner.engine.answers = [shows(seen())]
    scanner.work()
    assert len(scanner.items("ready")) == 1 and not scanner.session.state.captures


def test_the_same_picture_sent_twice_is_one(scanner):
    scanner.engine.answers = [shows(seen())]
    for _ in range(2):
        assert scanner.session.submit("same", jpeg(5), {}, "phone")["accepted"]
    scanner.work()
    assert scanner.session.submit("same", jpeg(5), {}, "phone")["accepted"]
    assert not scanner.session.step() and len(scanner.items()) == 1
    refused(lambda: scanner.session.submit("same", jpeg(6), {}, "phone"), "capture_id_reused")


def test_a_failed_picture_is_read_again_later_and_then_waits_for_a_person(scanner):
    scanner.engine.answers = [EngineError("timeout"), shows(seen("b")), EngineError("timeout"), EngineError("timeout")]
    scanner.send(placement="1")
    scanner.send(placement="2")
    scanner.work()
    assert [meta.placement for meta in scanner.engine.metas] == ["1", "2", "1", "1"]
    (unread,) = scanner.session.state.captures.values()
    assert (unread.state, unread.problem, scanner.session.counts()["unread_pictures"]) == ("unread", "timeout", 1)
    scanner.start()
    scanner.engine.answers = [shows(seen("c", card_id=2))]
    scanner.session.try_again(unread.id)
    scanner.work()
    assert [i.id for i in scanner.items()] == ["b", "c"]


def test_a_card_whose_picture_was_not_read_stays_visible(scanner):
    unclear = seen("a", reason="not_read", card_id=None, name=None)
    scanner.engine.answers = [shows(unclear, accepted=False, reason="not_read", more=True)] * 3
    scanner.send()
    scanner.work()
    scanner.session.settle()
    (item,) = scanner.items()
    assert (item.state, item.question) == ("needs_review", "card")
    assert not scanner.session.state.captures  # the card asks, so the picture must not ask a second time


def test_not_read_and_no_card_shown_leaves_the_picture(scanner):
    scanner.engine.answers = [[frame("x", accepted=False, reason="not_read")]] * 3
    scanner.send()
    scanner.work()
    assert scanner.session.counts()["unread_pictures"] == 1


def test_an_unread_picture_can_become_a_question_or_go(scanner):
    scanner.engine.answers = [EngineError("x")] * 6
    scanner.send()
    scanner.send()
    scanner.work()
    item_id = scanner.session.ask_about("c1")
    assert scanner.session.frame(item_id)
    assert scanner.session.item(item_id).open_parts == list(module.PARTS)
    scanner.session.discard_capture("c2")
    assert not scanner.session.state.captures and len(scanner.items()) == 1


@pytest.mark.parametrize("decide", ["discard_capture", "ask_about"])
def test_deciding_about_a_picture_can_be_undone(scanner, decide, monkeypatch):
    scanner.engine.answers = [EngineError("x")] * 3
    scanner.send()
    scanner.work()
    for _ in range(2):  # and be done again
        getattr(scanner.session, decide)("c1")
        assert not scanner.session.state.captures
        scanner.session.undo()
        assert list(scanner.session.state.captures) == ["c1"] and not scanner.items()
        assert scanner.session.capture_picture("c1")
    scanner.engine.answers = [shows(seen("a"))]
    scanner.session.try_again("c1")
    scanner.work()
    assert [i.id for i in scanner.items("ready")] == ["a"]
    assert not [name for name in os.listdir(scanner.session.frames) if name.startswith("capture-")]


def test_a_discarded_picture_is_deleted_once_it_cannot_come_back(scanner, monkeypatch):
    monkeypatch.setattr(module, "KEPT_UNDO", 1)
    for number in "12":
        scanner.send()
        scanner.session.discard_capture(f"c{number}")
    assert len(os.listdir(scanner.session.frames)) == 1


def test_a_waiting_picture_can_be_discarded_but_not_the_one_being_read(scanner):
    """Otherwise its card would appear after it was thrown away."""
    scanner.send()
    scanner.send()
    scanner.session.discard_capture("c2")
    refusals = []

    def reading(_image, _meta):
        refusals.append(refused(lambda: scanner.session.discard_capture("c1"), "being_read"))
        return shows(seen("a"))

    scanner.engine.add_frame = reading
    scanner.work()
    assert refusals and [i.id for i in scanner.items()] == ["a"]


def test_pictures_wait_while_the_scanner_does_not_work(scanner, monkeypatch):
    scanner.engine.answers = [ReaderUnavailable("no"), shows(seen())]
    scanner.send()
    assert scanner.session.step() and not scanner.session.step()
    assert scanner.session.state.captures["c1"].tries == 0
    monkeypatch.setattr(scanner.session, "_blocked_until", 0.0)
    scanner.work()
    assert len(scanner.items("ready")) == 1


def test_a_full_disk_neither_loses_nor_doubles_a_card(scanner, monkeypatch):
    write = persistence._atomic_write_text
    scanner.engine.answers = [shows(seen())]
    scanner.send()

    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(persistence, "_atomic_write_text", full)
    with pytest.raises(OSError):
        scanner.session.step()
    with pytest.raises(OSError):
        scanner.session.step()
    with pytest.raises(OSError):
        scanner.send()
    assert not scanner.items() and list(scanner.session.state.captures) == ["c1"]
    monkeypatch.setattr(persistence, "_atomic_write_text", write)
    scanner.work()
    assert len(scanner.items("ready")) == 1 and len(scanner.engine.metas) == 1


def test_the_queue_has_an_end_and_pausing_refuses(scanner):
    for _ in range(module.MAX_WAITING):
        assert scanner.send()["accepted"]
    assert scanner.send() == {"accepted": False, "reason": "queue_full", "queue": module.MAX_WAITING, "item_id": None}
    scanner.session.update_settings({"paused": True})
    assert scanner.send()["reason"] == "paused"


def test_only_one_device_sends(scanner):
    session = scanner.session
    session.take_camera("phone", "Phone")
    assert session.submit("x", jpeg(), {}, "tablet")["reason"] == "other_camera"
    refused(lambda: session.take_camera("tablet", "Tablet"), "camera_in_use")
    session.take_camera("tablet", "Tablet", take_over=True)
    assert scanner.send()["reason"] == "other_camera"
    session.release_camera("phone")
    assert session.camera_now().name == "Tablet"


def test_a_card_laid_down_before_a_pause_or_a_take_over_is_taken(scanner):
    session = scanner.session
    session.take_camera("phone", "Phone")
    session.update_settings({"paused": True})
    assert scanner.send()["reason"] == "paused" and scanner.send(camera="held")["accepted"] and scanner.send(camera="holds")["accepted"]
    session.take_camera("tablet", "Tablet", take_over=True)
    seen = session.camera_now().seen
    assert scanner.send()["reason"] == "other_camera" and scanner.send(camera="held")["accepted"] and scanner.send(camera="holds")["accepted"]
    assert (session.camera_now().id, session.camera_now().seen) == ("tablet", seen), "it does not hold the camera for the tablet"
    session.release_camera("tablet")
    assert scanner.send(camera="held")["accepted"] and session.camera_now() is None, "a late picture does not take the camera again"
    assert scanner.send(camera="holds")["accepted"] and session.camera_now().id == "phone"


def test_a_card_read_after_the_pause_does_not_wait_for_a_better_picture(scanner):
    scanner.session.update_settings({"paused": True})
    scanner.scan(shows(seen(set_code=value("AAA-EN001", "suggested")), more=True), camera="held")
    assert [item.state for item in scanner.items()] == ["needs_review"]


def test_more_copies_are_one_step(scanner):
    scanner.scan(shows(seen()))
    first = scanner.session.item("a")
    session = scanner.session
    session.edit(["a"], {"condition": "Good"}, seen={"a": first.revision}, more_copies=29)
    assert len(scanner.items("ready")) == 30 and {item.condition for item in scanner.items("ready")} == {"Good"}
    assert len({item.id for item in scanner.items()}) == 30
    refused(lambda: session.edit(["a"], {}, seen={"a": first.revision}, more_copies=1), "item_changed")
    session.undo()
    assert [(item.id, item.condition) for item in scanner.items("ready")] == [("a", first.condition)]


def test_many_pictures_at_the_same_moment(scanner):
    results = in_threads(*[lambda n=n: scanner.session.submit(f"p{n % 4}", jpeg(n % 4), {}, "phone") for n in range(12)])
    assert all(result["accepted"] for result in results)
    assert len(scanner.session.state.captures) == 4


# ---------------------------------------------------------------- the stored session
def test_a_restart_keeps_everything_and_asks_about_the_card_on_the_table(scanner):
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("b", reason="rarity"), more=True))
    scanner.session.update_settings({"collection": "main.json"})
    scanner.start()
    assert [(i.id, i.state) for i in scanner.items()] == [("a", "ready"), ("b", "needs_review")]
    assert scanner.session.state.settings.collection == "main.json"


def test_a_damaged_file_is_kept(scanner):
    scanner.scan(shows(seen()))
    with open(scanner.session.path, "w") as file:
        file.write('{"items": ')
    scanner.start()
    assert not scanner.items() and "damaged" in scanner.session.notice
    assert [name for name in os.listdir(os.path.dirname(scanner.session.path)) if "damaged" in name]


@pytest.mark.parametrize("harm", ["cut off", "a state of another version", "file gone"])
def test_a_damaged_session_throws_no_picture_away(scanner, harm):
    scanner.scan(shows(seen("a", reason="rarity")))
    scanner.send()
    pictures = sorted(os.listdir(scanner.session.frames))
    path = scanner.session.path
    if harm == "file gone":
        os.unlink(path)
    else:
        content = json.load(open(path))
        content["items"]["a"]["state"] = "traded"
        with open(path, "w") as file:
            file.write(json.dumps(content) if "state" in harm else "{")
    for _ in range(3):  # also over later starts
        scanner.start()
        assert not scanner.items() and scanner.session.counts()["unread_pictures"] == 1
        assert sorted(os.listdir(scanner.session.frames)) == pictures
    (found,) = scanner.session.state.captures
    assert scanner.session.capture_picture(found)
    scanner.engine.answers = [shows(seen("b"))]
    scanner.session.try_again(found)
    scanner.work()
    assert [i.id for i in scanner.items("ready")] == ["b"] and os.path.exists(scanner.session.picture_path("a"))


def test_a_crash_right_after_a_damaged_file_was_put_aside(scanner):
    scanner.send()
    os.replace(scanner.session.path, f"{scanner.session.path}.damaged-1")  # and no new session yet
    scanner.start()
    assert scanner.session.counts()["unread_pictures"] == 1 and "damaged-1" in scanner.session.notice


def test_pictures_are_private_and_unneeded_ones_go(scanner):
    scanner.scan(shows(seen()))
    path = scanner.session.picture_path("a")
    assert os.stat(path).st_mode & 0o777 == 0o600 and os.stat(scanner.session.frames).st_mode & 0o777 == 0o700
    with open(os.path.join(scanner.session.frames, "old.jpg"), "wb") as file:
        file.write(b"x")
    scanner.start()
    scanner.items()
    assert sorted(os.listdir(scanner.session.frames)) == ["a.card.jpg", "a.jpg"]


def test_a_mirrored_lamp_is_not_told_where_another_line_was_seen(scanner):
    light = SimpleNamespace(sharpness=90.0, brightness=20.0, glare=0.1, advice="move_lamp")
    scanner.scan(shows(seen(reason="edition", first_edition=value(None, options=(False,)), open=("edition",)), light=light))
    assert [result.lamp for result in scanner.session.state.results.values()] == [False]


@pytest.mark.parametrize("advice, reason, said, lamp", [
    ("move_lamp", "edition", None, True), ("more_light", "edition", None, False), (None, "edition", None, False),
    ("move_lamp", None, None, False),       # the edition was read all the same
    ("move_lamp", "edition", False, False),  # "Unlimited" for all settles the card
    ("move_lamp", "edition", True, True),   # "1st Edition" for all needs a sign of it, which the lamp hides
])
def test_a_mirrored_lamp_is_only_told_while_it_hides_the_edition(scanner, monkeypatch, advice, reason, said, lamp):
    told = []
    monkeypatch.setattr(live, "publish", lambda topic, kind, data=None: told.append(data) if kind == "capture.done" else None)
    if said is not None:
        scanner.session.update_settings({"same_for_all": {"first_edition": said}})
    edition = dict(reason="edition", first_edition=value(None), open=("edition",)) if reason else {}
    scanner.scan(shows(seen(**edition), light=SimpleNamespace(sharpness=90.0, brightness=20.0, glare=0.1, advice=advice)))
    assert [data["lamp"] for data in told] == [lamp]
    assert [result.lamp for result in scanner.session.state.results.values()] == [lamp]


def test_after_reading_a_picture_again_nothing_older_is_taken_back(scanner):
    scanner.scan(shows(seen("a")))
    scanner.engine.answers = [EngineError("timeout")] * 3
    scanner.send(placement="2")
    scanner.work()
    (unread,) = scanner.session.state.captures.values()
    scanner.engine.answers = [[frame(None, accepted=False, reason="no_card")]]
    scanner.session.try_again(unread.id)
    scanner.work()
    last = scanner.session.undo_list()[0]
    assert (last["summary"], last["possible"]) == ("Read a picture again", False) and last["reason"]
    with pytest.raises(SessionError):
        scanner.session.undo(scope="scan")
    assert [item.state for item in scanner.items()] == ["ready"]


def test_every_card_is_read_once_before_any_is_read_again(scanner):
    """On a slow computer the next cards come while earlier ones are still read."""
    for placement in ("1", "2"):
        scanner.engine.answers.append(shows(seen(placement, reason="set_code")))
        scanner.send(placement=placement)
        scanner.work()
    for name, meta in {"old": {"placement": "1"}, "now": {"placement": "2"}, "new": {"placement": "3"}, "newer": {"placement": "4"},
                       "pressed": {"placement": "2", "force": True}}.items():
        scanner.engine.answers.append(shows(seen(f"{len(scanner.engine.answers)}", card_id=2)))
        scanner.send(capture_id=name, **meta)
    scanner.work()
    assert [meta.capture_id for meta in scanner.engine.metas][2:] == ["new", "newer", "pressed", "now", "old"]


def test_events_name_what_changed(scanner, monkeypatch):
    told = []
    monkeypatch.setattr(live, "publish", lambda topic, kind, data=None: told.append((topic, kind)))
    scanner.scan(shows(seen(reason="rarity")))
    assert {("scan", "capture.queued"), ("scan", "capture.done"), ("scan", "item.changed"), ("scan", "session.changed"),
            ("review", "review.changed")} <= set(told)


# ---------------------------------------------------------------- what people do
def test_an_unclear_card_is_answered_in_review_only(scanner):
    scanner.scan(shows(seen(reason="edition", first_edition=value(None))))
    error = refused(lambda: scanner.session.edit(["a"], {"first_edition": True}), "needs_review")
    assert error.current == {"item_ids": ["a"]}
    assert scanner.session.edit(["a"], {"storage": "Box"})[0].state == "needs_review"


def test_a_change_for_several_is_all_or_none(scanner):
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("b", reason="rarity")))
    refused(lambda: scanner.session.edit(["a", "b"], {"language": "DE"}), "needs_review")
    assert scanner.session.item("a").language == "EN"
    refused(lambda: scanner.session.edit(["a"], {"condition": "Good"}, seen={"a": 99}), "item_changed")


def test_one_more_copy_is_a_card_of_its_own(scanner):
    scanner.scan(shows(seen()))
    copy = scanner.session.add_copy("a")
    assert copy.id != "a" and copy.state == "ready" and scanner.session.counts()["ready"] == 2
    assert scanner.session.frame(copy.id, card=True)


def test_clear_keeps_open_questions(scanner):
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("b", reason="rarity"), more=True))
    assert scanner.session.clear()[0] == 1
    assert [(i.id, i.state) for i in scanner.items()] == [("b", "needs_review")]
    scanner.work()
    assert ("clear",) in scanner.engine.told
    scanner.session.undo()
    assert len(scanner.items("ready")) == 1


def test_undo_goes_back_step_by_step_and_never_over_a_later_change(scanner):
    session = scanner.session
    session.update_settings({"auto_slot": {"enabled": True, "slot": 9}})
    scanner.scan(shows(seen()))
    assert session.item("a").position == "P1-S9" and session.state.settings.auto_slot.page == 2
    session.edit(["a"], {"condition": "Good"})
    first = session.undo_list()[-1]
    assert not first["possible"]
    refused(lambda: session.undo(first["id"]), "cannot_undo")
    session.undo()
    assert session.item("a").condition == "Near Mint"
    session.mark_saved(["a"], "op", "main.json")
    assert "saving" in refused(lambda: session.undo(first["id"]), "cannot_undo").args[0]
    assert refused(session.undo, "is_a_save").current == {"operation_id": "op"}  # the latest thing done is the save, nothing before it


def test_each_device_is_offered_what_it_did_itself(scanner):
    session = scanner.session
    scanner.scan(shows(seen("a")))
    acting_device.set("desk")
    session.edit(["a"], {"condition": "Good"})
    scanner.scan(shows(seen("b", card_id=2)))
    assert [s["summary"].split()[0] for s in session.undo_list(device="desk")] == ["Changed"]
    assert [(s["summary"].split()[0], s["possible"]) for s in session.undo_list(device="phone")] == [("Scanned", True), ("Scanned", False)]
    assert session.undo_list(device="tablet") == [] and len(session.undo_list()) == 3
    acting_device.set(None)


def test_what_was_only_said_for_all_can_be_told_from_what_was_read(scanner):
    session = scanner.session
    scanner.scan(shows(seen("a", card_id=2, **UNREAD)))
    session.update_settings({"same_for_all": {"first_edition": False}})
    scanner.scan(shows(seen("b", card_id=1, **UNREAD)))
    scanner.scan(shows(seen("c", card_id=2, first_edition=value(False))))
    assert [item.for_all for item in scanner.items()] == [("edition",), ("edition",), ()]
    session.edit(["a"], {"first_edition": True})
    assert session.item("a").for_all == ()


def test_mixed_editions_end_the_one_question_and_the_one_answer(scanner):
    session = scanner.session
    scanner.scan(shows(seen(card_id=2, **UNREAD)))
    assert session.counts()["asks_edition"] == 1
    session.update_settings({"same_for_all": {"mixed_editions": True}})
    assert session.counts()["asks_edition"] == 0 and one(scanner).question == "edition"
    session.update_settings(FIRST)
    assert not session.state.settings.same_for_all.mixed_editions
    session.update_settings({"same_for_all": {"mixed_editions": True}})
    assert session.state.settings.same_for_all.first_edition is None


def test_clearing_can_be_undone_however_many_cards_follow(scanner, monkeypatch):
    monkeypatch.setattr(module, "KEPT_UNDO", 3)
    session = scanner.session
    scanner.scan(shows(seen("a")))
    _, undo_id = session.clear()
    for number in range(6):
        scanner.scan(shows(seen(f"b{number}")), began="laid")
    assert [step["summary"].split()[0] for step in session.undo_list()] == ["Scanned"] * 3 + ["Cleared"]
    session.undo(undo_id)
    assert session.item("a").state == "ready"


def test_a_forgotten_step_leaves_none_behind_that_can_never_be_undone(scanner, monkeypatch):
    monkeypatch.setattr(module, "KEPT_UNDO", 3)
    session = scanner.session
    for number, name in enumerate("ab", 1):
        scanner.scan(shows(seen(name, card_id=number)))
    for item, condition in (("a", "Good"), ("b", "Good"), ("b", "Poor"), ("b", "Played")):
        session.edit([item], {"condition": condition})
    # "Changed a" is forgotten; "Scanned a" could only be undone after it. The first change of b is still there.
    assert [step["summary"].split()[0] for step in session.undo_list()] == ["Changed"] * 3 + ["Scanned"]
    while session.undo_list():
        session.undo()
    assert [(i.id, i.condition) for i in scanner.items("ready")] == [("a", "Good")]


def test_no_picture_stays_when_its_card_has_left(scanner, monkeypatch):
    """Without a restart: a server may run for months."""
    monkeypatch.setattr(module, "KEPT_FINISHED_CARDS", 3)
    session = scanner.session
    for number in range(8):
        scanner.scan(shows(seen(f"a{number}")), began="laid")
    session.mark_saved([i.id for i in session.ready()], "op", "main.json")
    session.pictures_stored({i.id: PictureKept() for i in session.pictures_due()}, session.pictures_due())
    session.clear()
    monkeypatch.setattr(module, "KEPT_UNDO", 2)
    for number in range(2):
        scanner.scan(shows(seen(f"b{number}")), began="laid")
    left = ["a5.card.jpg", "a6.card.jpg", "a7.card.jpg", "b0.card.jpg", "b0.jpg", "b1.card.jpg", "b1.jpg"]
    assert sorted(os.listdir(session.frames)) == left
    session.remove(["b0"])
    session.undo()
    assert os.path.exists(session.picture_path("b0"))  # an undo step needed it


@pytest.mark.parametrize("answer, state", [
    ([frame(None, accepted=False, reason="blurry", more=True)], "reading"), ([frame(None, accepted=False, reason="unsure")], "reading"),
    ([frame(None, accepted=False, reason="no_card")], "needs_review"), (shows(seen("b"), more=True), "needs_review")])
def test_only_another_card_an_empty_table_or_time_ends_the_reading(scanner, monkeypatch, answer, state):
    scanner.scan(shows(seen("a", reason="rarity"), more=True))
    scanner.scan(answer)
    assert scanner.session.item("a").state == state
    monkeypatch.setattr(module, "SETTLE_SECONDS", -1)
    scanner.scan([frame(None, accepted=False, reason="blurry", more=True)])  # they may go on for minutes
    assert scanner.session.item("a").state == "needs_review"


def later(scanner, card):
    """What the second reader says about a card, without a new picture."""
    scanner.session.core.on_item(scan_core._card(card))
    scanner.work()


def test_a_partial_answer_without_a_picture_does_not_end_the_reading(scanner, monkeypatch):
    scanner.scan(shows(seen("a", reason="set_code", set_code=value(None), rarity=value(None)), more=True))
    later(scanner, seen("a", reason="rarity", rarity=value(None)))
    item = one(scanner)
    assert (item.state, item.set_code, item.asked, scanner.session.undo_list()) == ("reading", "AAA-EN001", False, [])
    monkeypatch.setattr(module, "SETTLE_SECONDS", -1)  # no further picture: the answers do not make it wait longer
    later(scanner, seen("a", reason="rarity", rarity=value(None)))
    assert (one(scanner).state, one(scanner).question, len(scanner.session.undo_list())) == ("needs_review", "rarity", 1)


def test_an_answer_without_a_picture_gives_no_more_time(scanner):
    scanner.scan(shows(seen("a", reason="rarity"), more=True))
    began = scanner.session._busy_at
    later(scanner, seen("a", reason="rarity"))
    assert (one(scanner).state, scanner.session._busy_at) == ("reading", began)


@pytest.mark.parametrize("answer, state", [(dict(first_edition=value(True)), "ready"), (dict(card_id=2, **HINT), "reading")])
def test_only_a_certain_answer_without_a_picture_makes_it_ready_at_once(scanner, answer, state):
    scanner.session.update_settings(FIRST)  # filled up with this, a card waits: a later picture may show something else
    scanner.scan(shows(seen("a", card_id=2, reason="rarity", first_edition=value(True)), more=True))
    later(scanner, seen("a", **answer))
    assert one(scanner).state == state


def test_an_answer_about_an_earlier_card_leaves_the_present_one_alone(scanner):
    scanner.scan(shows(seen("a", reason="rarity"), more=True))
    scanner.scan(shows(seen("b", reason="rarity"), more=True))
    later(scanner, seen("a", reason="edition"))
    assert [(item.id, item.state) for item in scanner.items()] == [("a", "needs_review"), ("b", "reading")]


def test_undo_takes_back_step_after_step(scanner):
    session = scanner.session
    scanner.scan(shows(seen()))
    session.edit(["a"], {"condition": "Good"})
    session.edit(["a"], {"condition": "Poor"})
    session.add_copy("a")
    session.remove(["a"])
    session.clear()
    seen_after = []
    while session.undo_list():
        session.undo()
        seen_after.append([(item.state, item.condition) for item in scanner.items() if item.state != "removed"])
    ready = "ready"
    assert seen_after == [[(ready, "Poor")], [(ready, "Poor")] * 2, [(ready, "Poor")], [(ready, "Good")], [(ready, "Near Mint")], []]


def test_a_better_picture_does_not_block_the_undo(scanner):
    session = scanner.session
    scanner.scan(shows(seen("a", reason="rarity", rarity=value(None))))
    session.edit(["a"], {"storage": "Box"})
    session.edit(["a"], {"condition": "Good"})
    scanner.scan(shows(seen("a")))  # now the rarity can be read
    for storage, condition in (("Box", "Near Mint"), (None, "Near Mint")):
        session.undo()
        item = session.item("a")
        assert (item.state, item.rarity, item.storage, item.condition) == ("ready", "Ultra Rare", storage, condition)
    session.undo()
    assert not scanner.items("ready") and not session.undo_list()


def test_steps_before_an_undone_save_can_still_be_undone(scanner):
    session = scanner.session
    scanner.scan(shows(seen()))
    session.edit(["a"], {"condition": "Good"})
    before = session.item("a")
    session.mark_saved(["a"], "op", "main.json")
    session.pictures_stored({"a": PictureKept()}, [session.item("a")])
    session.mark_unsaved([before], "op")
    session.undo()
    assert (session.item("a").state, session.item("a").condition) == ("ready", "Near Mint")


def test_undoing_clear_brings_back_what_was_said_for_all_cards(scanner):
    scanner.scan(shows(seen()))
    scanner.session.update_settings({"same_for_all": {"first_edition": True}})
    scanner.session.clear()
    assert scanner.session.state.settings.same_for_all.first_edition is None
    scanner.session.undo()
    assert scanner.session.state.settings.same_for_all.first_edition is True


@pytest.mark.parametrize("later", [False, True])
def test_a_restart_keeps_the_corrected_name_on_all_placements(scanner, later):
    scanner.scan(shows(seen(reason="unconfirmed")), placement="p1")
    scanner.scan([frame("a", more=True)], placement="p2")
    scanner.desk.resolve(["a"], Answer(card_id=2, set_code="AAA-EN002", rarity="Common", image_id=2, language="EN", first_edition=False))
    scanner.work()
    if later:
        scanner.scan(shows(seen("b")), placement="p3")
    scanner.start()
    assert scanner.session.known_cards() == [Known("a", 2, "phone", "p1"), Known("a", 2, "phone", "p2")] + (
        [Known("b", 1, "phone", "p3")] if later else [])


@pytest.mark.parametrize("then", ["ready", "saved", "cleared"])
def test_after_a_restart_the_scanner_knows_the_card_on_the_table(scanner, then):
    scanner.scan(shows(seen("a")), placement="p1")
    scanner.scan(shows(seen("b", card_id=2)), placement="p2")
    if then == "saved":
        scanner.session.mark_saved(["b"], "op", "main.json")
    if then == "cleared":
        scanner.session.clear()
    scanner.scan([frame("b", more=True)], placement="p3")  # it was moved
    scanner.start()
    scanner.scan([frame("b")], placement="p3")
    (told,) = [what[1] for what in scanner.engine.told if what[0] == "remember"]
    assert told[-1] == Known("b", 2, "phone", "p3")
    # and the names under which more pictures of the cards may still come
    assert told[:-1] == ([] if then == "cleared" else [Known("a", 1, "phone", "p1")]) + [Known("b", 2, "phone", "p2")]


def test_undo_in_a_message_means_its_own_change(scanner):
    scanner.scan(shows(seen("a")))
    removed, undo_id = scanner.session.clear()
    scanner.scan(shows(seen("b")), began="laid")  # scanned while the message still stands there
    scanner.session.undo(undo_id)
    assert removed == 1 and [i.id for i in scanner.items("ready")] == ["b", "a"]
    assert scanner.session.clear()[1] and scanner.session.clear() == (0, None)


def test_undoing_a_scan_takes_the_card_and_its_slot_back(scanner):
    session = scanner.session
    session.update_settings({"auto_slot": {"enabled": True}})
    scanner.scan(shows(seen()))
    session.undo()
    assert session.item("a").state == "removed" and session.state.settings.auto_slot.slot == 1
    refused(session.undo, "nothing_to_undo")


def test_cards_of_an_unfinished_save_cannot_be_changed(scanner):
    scanner.scan(shows(seen()))
    scanner.session.being_saved = lambda: ["a"]
    for change in (lambda: scanner.session.remove(["a"]), lambda: scanner.session.edit(["a"], {"condition": "Good"}), scanner.session.clear):
        refused(change, "being_saved")
    scanner.scan(shows(seen(name="Other")))
    assert scanner.session.item("a").name == "Test Dragon"


# ---------------------------------------------------------------- delete all
def lines(scanner):
    """What stands in the list, and what it is."""
    return {i.id: (i.state, i.name, i.set_code, i.position) for i in scanner.items() if i.state != "removed" and not i.leaving}


def test_delete_all_takes_every_line_and_one_undo_brings_all_of_it_back(scanner):
    session = scanner.session
    session.update_settings({"auto_slot": {"enabled": True}})
    scanner.scan(shows(seen("a")), placement="p1")
    scanner.scan(shows(seen("b", card_id=2, set_code=value("AAA-EN002", "missing"))), placement="p2")
    scanner.send(placement="p3", card=True)  # laid down, not read yet
    scanner.send(placement="p4")  # waits without a line
    before, pictures, slot = lines(scanner), set(session._picture_files()), session.state.settings.auto_slot
    assert sorted(state for state, *_ in before.values()) == ["needs_review", "reading", "ready"]
    count, undo_id = session.delete_all()
    assert count == 3 and lines(scanner) == {} and not session.state.captures and session.state.settings.auto_slot.slot == 1
    assert set(session._picture_files()) == pictures
    session.undo(undo_id)
    assert lines(scanner) == before and len(session.state.captures) == 2 and session.state.settings.auto_slot == slot
    # And what was not read yet is read into its own line.
    laid = next(name for name, (state, *_) in before.items() if state == "reading")
    scanner.engine.answers = [lambda meta: shows(seen(meta.item, card_id=3, name="Third")), shows(seen("d", card_id=4, name="Fourth"))]
    scanner.work()
    assert [name for _, name, *_ in lines(scanner).values()].count("Third") == 1 and lines(scanner)[laid][1] == "Third" and len(lines(scanner)) == 4
    assert session.delete_all()[0] == 4 and session.delete_all() == (0, None)


@pytest.mark.parametrize("fails", [False, True])
def test_a_picture_that_is_read_while_all_is_deleted_brings_nothing_back(scanner, fails):
    session = scanner.session

    def meanwhile(meta):
        session.delete_all()
        if fails:
            raise RuntimeError("no luck")
        return shows(seen(meta.item))

    scanner.scan(meanwhile, placement="p1", card=True)
    assert lines(scanner) == {} and not session.state.captures
    scanner.scan(lambda meta: shows(seen(meta.item)), placement="p1", card=True)  # a later picture of the same card
    assert lines(scanner) == {}
    assert [told for told in scanner.engine.told if told[0] == "forget"][0][2:] == (True,)
    scanner.scan(lambda meta: shows(seen(meta.item)), placement="p2", card=True, began="laid")  # laid down once more
    assert [state for state, *_ in lines(scanner).values()] == ["ready"]
    session.undo()  # that card
    session.undo()  # and all that was deleted
    assert len(lines(scanner)) == 1


@pytest.mark.parametrize("how", ["delete_all", "take_again"])
def test_after_a_restart_the_scanner_does_not_ask_about_a_line_that_was_deleted(scanner, how):
    session = scanner.session
    for name, number in (("a", 1), ("b", 2)):
        scanner.scan(lambda meta, number=number: shows(seen(meta.item, card_id=number)), placement=name, card=True)
    undo_id = session.delete_all()[1] if how == "delete_all" else session.remove(list(lines(scanner)), again=True) and session.undo_list()[0]["id"]
    scanner.start()
    assert scanner.session.known_cards() == []
    scanner.scan(lambda meta: shows(seen(meta.item, card_id=2)), placement="b", card=True)  # a late picture brings nothing back
    assert lines(scanner) == {} and [told[2:] for told in scanner.engine.told if told[0] == "forget"] == [(True,)]
    scanner.session.undo(undo_id)
    assert [known.card_id for known in scanner.session.known_cards()] == [1, 2]


def test_delete_all_leaves_what_is_being_saved_and_counts_what_another_device_scanned(scanner):
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("b", card_id=2)))
    scanner.session.being_saved = lambda: ["a"]
    assert scanner.session.delete_all()[0] == 1 and list(lines(scanner)) == ["a"]
    scanner.session.being_saved = lambda: []
    scanner.scan(shows(seen("c", card_id=3)), device="tablet")
    count, undo_id = scanner.session.delete_all()
    scanner.scan(shows(seen("d", card_id=4)), device="tablet")
    scanner.session.undo(undo_id)
    assert count == 2 and sorted(lines(scanner)) == ["a", "c", "d"]


# ---------------------------------------------------------------- what the older pages left
def test_older_scans_and_questions_are_taken_over_once(tmp_path):
    (tmp_path / "scans").mkdir()
    entry = {"condition": "Good", "language": "EN", "first_edition": True, "quantity": 2, "storage_location": "Box", "storage_position": None}
    older = json.dumps({"cards": [{"card_id": 1, "name": "Test Dragon", "variants": [
        {"variant_id": "v", "set_code": "AAA-EN001", "rarity": "Ultra Rare", "image_id": 1, "entries": [entry]},
        {"variant_id": "w", "set_code": "AAA-EN001", "rarity": "Unknown", "image_id": 1, "entries": [{**entry, "quantity": 1}]}]}]})
    (tmp_path / "scans" / "scans_temp.json").write_text(older)
    queue = ReviewQueueService(str(tmp_path / "review_queue.json"))
    waiting = queue.enqueue(name="Test Trap", card_id=2, set_code="AAA-EN002", quantity=3, reason="ambiguous_rarity")
    gone = queue.enqueue(name="Gone")
    queue.discard_item(gone.id)
    scanner = Scanner(tmp_path, old_queue=lambda: queue)
    for _ in range(2):
        assert len(scanner.items("ready")) == 2 and scanner.session.counts()["needs_review"] == 4
        scanner.start()
    (question,) = [i for i in scanner.items() if i.review_entry]
    assert (question.id, question.question, question.quantity, question.language) == (f"review-{waiting.id}", "rarity", 3, None)
    assert (tmp_path / "scans" / "scans_temp.json").read_text() == older
    scanner.session.clear()
    scanner.start()
    assert not scanner.items("ready")
    # The older page was used again: some of its cards may be here already, so they are not taken a second time.
    (tmp_path / "scans" / "scans_temp.json").write_text(older.replace("Good", "Mint"))
    scanner.start()
    assert not scanner.items("ready") and "not taken over" in scanner.session.notice


def test_home_counts_what_waits_in_review_and_old_questions_only_until_they_are_answered(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from src.api import routes_home

    queue = ReviewQueueService(str(tmp_path / "review_queue.json"))
    for name in ("Test Trap", "Test Dragon"):
        queue.enqueue(name=name, card_id=2, set_code="AAA-EN002", reason="ambiguous_rarity")
    before = (tmp_path / "review_queue.json").read_text()
    scanner = Scanner(tmp_path, old_queue=lambda: queue)
    monkeypatch.setattr(routes_home, "scanning", SimpleNamespace(scan_session=scanner.session))
    assert routes_home._scans_to_check() == 2
    first, second = [item.id for item in scanner.items("needs_review")]
    scanner.session.remove([first])
    assert routes_home._scans_to_check() == 1
    scanner.session.remove([second])
    assert routes_home._scans_to_check() == 0 and (tmp_path / "review_queue.json").read_text() == before


def test_an_older_card_whose_code_and_language_exclude_each_other_is_asked_about(tmp_path):
    (tmp_path / "scans").mkdir()
    row = {"card_id": 1, "name": "T", "set_code": "AAA-EN001", "rarity": "Common", "image_id": 1, "language": "DE"}
    (tmp_path / "scans" / "scans_temp.json").write_text(json.dumps([row]))
    scanner = Scanner(tmp_path)
    (item,) = scanner.items()
    assert (item.state, item.question, item.open_parts) == ("needs_review", "language", ["language"]) and "AAA-EN001" in item.note
    (answered,) = scanner.desk.resolve([item.id], Answer(card_id=1, set_code="AAA-DE001", rarity="Common", image_id=1))
    assert (answered.state, answered.language) == ("ready", "DE")


def older_page(tmp_path):
    (tmp_path / "scans").mkdir()
    (tmp_path / "scans" / "scans_temp.json").write_text(json.dumps([{"card_id": 1, "name": "T", "set_code": "AAA-EN001", "rarity": "Common"}]))
    return Scanner(tmp_path)


def damage(scanner):
    with open(scanner.session.path, "w") as file:
        file.write("{")


@pytest.mark.parametrize("marks", [True, False])
def test_after_a_damaged_session_older_cards_come_only_if_a_person_says_so(tmp_path, marks):
    scanner = older_page(tmp_path)
    scanner.session.mark_saved([scanner.items("ready")[0].id], "co-1", "main.json")
    damage(scanner)
    if not marks:
        os.unlink(scanner.session.marks)
    for _ in range(2):
        scanner.start()
        assert not scanner.items() and scanner.session.asks_about_older
    scanner.session.take_over(leave=True)
    assert not scanner.session.asks_about_older
    scanner.start()
    assert not scanner.items()


def test_older_cards_known_as_taken_over_do_not_come_twice(tmp_path):
    scanner = older_page(tmp_path)
    assert len(scanner.items("ready")) == 1
    damage(scanner)
    scanner.start()
    scanner.session.take_over()
    assert not scanner.items()


def test_nothing_is_taken_over_while_the_older_pages_exist(tmp_path):
    (tmp_path / "scans").mkdir()
    (tmp_path / "scans" / "scans_temp.json").write_text(json.dumps([{"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common"}]))
    assert not Scanner(tmp_path, take_over=False).items()


def test_the_scan_lab_hears_of_every_picture_and_can_change_the_pace(tmp_path, monkeypatch):
    monkeypatch.setattr(lab_scanner, "_decisions", deque(maxlen=5))
    monkeypatch.setattr(lab_scanner, "_limits", {})
    monkeypatch.setattr(lab_scanner, "_changed", {})
    core = ModuleType("core")
    core.ScanSession = SimpleNamespace(LIMITS={"SLOW": (0.5, 10.0), "UNKNOWN": (0, 1)})
    monkeypatch.setitem(sys.modules, "src.services.scanner.core.session", core)
    scanner, pace = Scanner(tmp_path), []
    scanner.engine.set_limits = pace.append
    light = SimpleNamespace(sharpness=88.0, brightness=120.0, glare=0.0, problems=())
    scanner.scan([frame("a", light=light), SimpleNamespace(type="item", item=seen("a"))])
    scanner.scan([frame(None, accepted=False, reason="no_card", light=light)])
    refused, used = lab_scanner.decisions()
    assert (refused["used"], refused["reason"], refused["card"]) == (False, "no_card", None)
    assert (used["used"], used["reason"], used["card"], used["measured"]["sharpness"]) == (True, None, seen("a").name, 88)
    assert [limit["name"] for limit in lab_scanner.limits()] == ["SLOW"]
    assert lab_scanner.change("SLOW", 4) and pace == [{"SLOW": 4.0}]


# ---------------------------------------------------------------- pictures of which no second one follows
NO_CARD = [frame(None, accepted=False, reason="no_card", more=True)]


def no_name(meta):
    """Text was read, but no name. The core shows such a card only when a second picture agrees."""
    return [frame(meta.item or "somewhere", more=True)]


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    return now


def reader(scanner, accurate, simple=True):
    scanner.session.core._start()
    scanner.engine.prepare = lambda: scanner.engine.told.append(("prepare",))
    scanner.engine.details = lambda: {"status": "ready", "message": None, "reader": "test", "simple": simple, "accurate": accurate}


@pytest.mark.parametrize("nothing", [NO_CARD, no_name])
def test_a_chosen_picture_waits_for_the_accurate_reader(clock, scanner, nothing):
    reader(scanner, "preparing")
    scanner.scan(nothing, file=True, placement="file.1")
    (waiting,) = scanner.session.state.captures.values()
    assert (waiting.state, waiting.problem) == ("waiting", "reader_preparing")
    assert not scanner.session.step()  # not at once
    clock[0] += module.BETTER_AGAIN
    scanner.work()
    assert (len(scanner.engine.metas), scanner.engine.told[-1], scanner.session.counts()["waiting_pictures"]) == (1, ("prepare",), 1)
    scanner.scan(shows(seen("b", card_id=2)), placement="1")  # others are read meanwhile
    reader(scanner, "ready", simple=False)
    scanner.engine.answers = [shows(seen())]
    clock[0] += module.BETTER_AGAIN
    scanner.work()
    assert [item.id for item in scanner.items("ready")] == ["b", "a"] and not scanner.session.state.captures


def test_it_waits_also_over_a_restart_but_not_for_ever(clock, scanner):
    reader(scanner, "preparing")
    scanner.scan(no_name, file=True, placement="file.1")
    scanner.start()
    reader(scanner, "preparing")
    scanner.engine.answers = [no_name, no_name]
    scanner.work()
    assert scanner.session.counts()["waiting_pictures"] == 1
    clock[0] += module.BETTER_SECONDS
    scanner.work()
    (unread,) = scanner.session.state.captures.values()
    assert (unread.state, unread.problem) == ("unread", "not_named")


def test_only_some_wait_and_they_do_not_stop_the_camera(clock, scanner, monkeypatch):
    monkeypatch.setattr(module, "MAX_KEPT", 3)
    monkeypatch.setattr(module, "MAX_WAITING", 3)
    reader(scanner, "preparing")
    for number in range(4):
        scanner.scan(no_name, file=True, placement=f"file.{number}")
    assert [(one.state, one.problem) for one in scanner.session.state.captures.values()] == [("waiting", "reader_preparing")] * 3 + [("unread", "not_named")]
    scanner.scan(shows(seen("b", card_id=2)), placement="1")  # the queue is free
    clock[0] += module.BETTER_AGAIN
    scanner.work()
    assert scanner.engine.told.count(("prepare",)) == 1  # not once for each picture
    kept = [one.id for one in scanner.session.state.captures.values() if one.state == "waiting"]
    scanner.session.discard_capture(kept[0])
    clock[0] += module.BETTER_AGAIN
    scanner.work()
    assert list(scanner.session._for_better) == kept[1:]


def test_the_card_of_a_kept_picture_does_not_turn_up_in_the_next_list(clock, scanner):
    reader(scanner, "preparing")
    scanner.scan(no_name, file=True, placement="file.1")
    scanner.session.clear()
    reader(scanner, "ready", simple=False)
    clock[0] += module.BETTER_AGAIN
    scanner.work()
    (unread,) = scanner.session.state.captures.values()
    assert (unread.state, unread.problem, scanner.items()) == ("unread", "reader_preparing", [])
    scanner.session.try_again(unread.id)
    scanner.engine.answers = [shows(seen())]
    scanner.work()
    assert one(scanner).state == "ready" and not scanner.session.state.captures


@pytest.mark.parametrize("accurate, nothing, problem", [("ready", NO_CARD, "no_card"), ("space", no_name, "not_named"), (None, no_name, "not_named")])
@pytest.mark.parametrize("meta", [{"file": True, "placement": "file.1"}, {"card": True}])
def test_a_picture_that_stands_alone_never_ends_in_silence(scanner, accurate, nothing, problem, meta):
    reader(scanner, accurate, simple=accurate == "space")
    scanner.scan(nothing, **meta)
    (unread,) = scanner.session.state.captures.values()
    assert (unread.state, unread.problem) == ("unread", problem)
    scanner.session.try_again(unread.id)
    scanner.engine.answers = [shows(seen())]
    scanner.work()
    assert one(scanner).state == "ready" and not scanner.session.state.captures


def test_a_second_reader_can_name_the_card_of_a_kept_picture(clock, scanner):
    reader(scanner, "preparing")
    scanner.scan(no_name, file=True, placement="file.1")
    (kept,) = scanner.session.state.captures.values()
    scanner.session.core.on_item(scan_core._card(seen(kept.meta["item"])))
    scanner.work()
    assert (one(scanner).state, scanner.session.has_frame(one(scanner)), scanner.session.state.captures) == ("ready", True, {})


HAND = [frame(None, accepted=False, reason="blurry", more=True)]
MOVES = pytest.mark.parametrize("began, lines", [("moved", 1), ("laid", 2), (None, 2)])


def with_the_card_again(scanner):
    scanner.scan(shows(seen("a")), placement="s.3", card=True, began="moved")
    scanner.session.settle()
    return [item.card_id for item in scanner.items()]


@MOVES
def test_a_hand_over_a_card_that_was_only_moved_has_no_line_once_the_card_is_seen_again(scanner, began, lines):
    scanner.scan(shows(seen("a")), placement="s.1", card=True)
    scanner.scan(HAND, placement="s.2", card=True, **({"began": began} if began else {}))
    assert len(with_the_card_again(scanner)) == lines


def test_a_card_not_read_that_the_page_calls_moved_keeps_its_line_if_nothing_confirms_it(scanner):
    scanner.scan(shows(seen("a")), placement="s.1", card=True)
    scanner.scan(HAND, placement="s.2", card=True, began="moved")
    scanner.session.settle()
    assert [item.card_id for item in scanner.items()] == [1, None]
    scanner.scan(shows(seen("b", card_id=2, name="Test Trap")), placement="s.3", card=True, began="moved")  # not the card from before
    scanner.session.settle()
    assert [item.card_id for item in scanner.items()] == [1, None, 2]


@MOVES
@pytest.mark.parametrize("first", [HAND, no_name])
def test_a_finger_on_the_card_first_leaves_one_line_if_the_card_was_only_moved(scanner, first, began, lines):
    scanner.scan(first, placement="s.1", card=True)
    scanner.scan(shows(seen("a")), placement="s.2", card=True, **({"began": began} if began else {}))
    scanner.session.settle()
    assert len(scanner.items()) == lines
    assert [(item.card_id, item.state) for item in scanner.items() if item.card_id] == [(1, "ready")]


def test_a_card_not_read_that_was_clearly_put_down_keeps_its_line_when_the_next_one_is_moved(scanner):
    scanner.scan(HAND, placement="s.1", card=True, began="laid")
    scanner.scan(shows(seen("a")), placement="s.2", card=True, began="moved")
    scanner.session.settle()
    assert len(scanner.items()) == 2


def test_a_card_moved_twice_under_a_hand_ends_on_one_line(scanner):
    scanner.scan(HAND, placement="s.1", card=True)
    scanner.scan(HAND, placement="s.2", card=True, began="moved")
    scanner.scan(shows(seen("a")), placement="s.3", card=True, began="moved")
    scanner.session.settle()
    assert [item.card_id for item in scanner.items()] == [1]


def test_a_line_not_read_stays_unless_the_next_placement_is_that_very_card_moved(scanner):
    scanner.scan(HAND, placement="s.1", card=True)
    scanner.scan(shows(seen("a")), placement="s.3", card=True, began="moved")  # a placement between them is unknown here
    scanner.session.settle()
    assert len(scanner.items()) == 2


def test_a_line_that_somebody_answered_stays_when_the_card_is_moved(scanner):
    scanner.scan(HAND, placement="s.1", card=True)
    scanner.session.settle()
    (unread,) = scanner.items()
    scanner.desk.resolve([unread.id], Answer(card_id=2, set_code="AAA-EN002", rarity="Common", image_id=2, language="EN", first_edition=False))
    scanner.scan(shows(seen("a")), placement="s.2", card=True, began="moved")
    scanner.session.settle()
    assert len(scanner.items()) == 2


def test_a_card_not_read_that_lay_on_a_card_keeps_its_line_when_that_one_shows_again(scanner):
    scanner.scan(shows(seen("a")), placement="s.1", card=True)
    scanner.scan(HAND, placement="s.2", card=True)  # the page does not know whether another card was put down
    assert with_the_card_again(scanner) == [1, None]


@pytest.mark.parametrize("settled", [False, True])
def test_the_card_takes_the_slot_of_the_line_it_swallows(scanner, settled):
    scanner.session.update_settings({"auto_slot": {"enabled": True}})

    def lay(number, answer, began):
        slot = scanner.session.state.settings.auto_slot
        scanner.scan(answer, placement=f"s.{number}", card=True, began=began,
                     place={"condition": "Near Mint", "storage": None, "slot": {"page": slot.page, "slot": slot.slot}})

    lay(1, HAND, None)
    if settled:
        scanner.session.settle()
    lay(2, shows(seen("a")), "moved")
    lay(3, shows(seen("b", card_id=2, name="Test Trap")), "laid")
    lay(4, shows(seen("c", card_id=2, name="Test Trap")), "laid")
    scanner.session.settle()
    assert [item.position for item in scanner.items()] == ["P1-S1", "P1-S2", "P1-S3"]


@pytest.mark.parametrize("repeats", ["a", None])
def test_a_second_copy_laid_exactly_on_the_first_is_noted_and_one_press_counts_it(scanner, repeats):
    """The page cannot tell it from the first card left where it was, so it says neither ``laid`` nor ``moved``."""
    scanner.scan(shows(seen("a")), placement="s.1", card=True)
    scanner.scan(shows(seen("b", repeats=repeats)), placement="s.2", card=True)
    scanner.session.settle()
    (line,) = scanner.items()
    assert len(line.seen_again) == 1
    scanner.session.add_copy(line.id, line.seen_again[0])
    assert [(item.card_id, item.state) for item in scanner.items()] == [(1, "ready")] * 2 and not scanner.items()[0].seen_again


def test_what_is_read_after_a_move_without_a_line_before_it_gets_its_line(scanner):
    scanner.scan(NO_CARD, placement="s.1")  # an empty table
    scanner.scan(HAND, placement="s.2", card=True, began="moved")
    scanner.session.settle()
    assert len(scanner.items()) == 1


@pytest.mark.parametrize("nothing", [NO_CARD, no_name])
def test_the_camera_keeps_the_line_of_a_card_while_the_accurate_reader_is_prepared(scanner, nothing):
    reader(scanner, "preparing")
    scanner.scan(nothing, placement="1", card=True)
    scanner.session.settle()
    assert (one(scanner).state, one(scanner).question, scanner.session.state.captures) == ("needs_review", "card", {})
    scanner.scan(nothing, placement="2")  # the page saw no card in this one: nothing got lost
    assert len(scanner.items()) == 1 and not scanner.session.state.captures


def _slots(scanner):
    return [(item.storage, item.position) for item in scanner.items()]


def _shown(slot, page=1, storage=None):
    return {"condition": "Near Mint", "storage": storage, "slot": slot and {"page": page, "slot": slot}}


@pytest.mark.parametrize("card", [True, False])
def test_a_slot_chosen_after_a_card_was_laid_down_is_for_the_next_card(scanner, card):
    """Its picture was still on the way (SS1-02). Two laid down quickly saw the same slot and still get two."""
    session = scanner.session
    session.update_settings({"auto_slot": {"enabled": True, "slot": 2}})
    scanner.send(placement="1", card=card, began="laid", place=_shown(2))
    session.update_settings({"auto_slot": {"slot": 6}})
    scanner.send(placement="2", card=card, began="laid", place=_shown(2))
    scanner.send(placement="3", card=card, began="laid", place=_shown(6))
    scanner.start()  # also after a restart
    scanner.engine.answers += [shows(seen(name)) for name in "abcd"]
    scanner.send(placement="4", card=card, began="laid", place=_shown(6))
    scanner.work()
    assert [position for _, position in _slots(scanner)] == ["P1-S2", "P1-S3", "P1-S6", "P1-S7"]
    assert scanner.session.state.settings.auto_slot.slot == 8


def _next(session):
    slot = session.state.settings.auto_slot
    return slot.page, slot.slot


def test_a_typed_slot_that_a_card_has_moves_on_at_once(scanner):
    """So the page shows the slot that the next card gets. Undo gives the slot of its card back."""
    session = scanner.session
    session.update_settings({"auto_slot": {"enabled": True, "slot": 2}})
    for name in "abc":
        scanner.scan(shows(seen(name)), placement=name, began="laid", place=_shown(_next(session)[1]))
    session.update_settings({"auto_slot": {"page": 1, "slot": 1}})
    assert _next(session) == (1, 1)
    session.update_settings({"auto_slot": {"page": 1, "slot": 3}})
    assert _next(session) == (1, 5)
    scanner.scan(shows(seen("d")), placement="d", began="laid", place=_shown(3))  # the page did not know it yet
    assert session.item("d").position == "P1-S5" and _next(session) == (1, 6)
    session.undo()
    assert _next(session) == (1, 5)
    session.edit(["c"], {"position": "P1-S5"})
    assert _next(session) == (1, 6)


def test_a_late_card_and_a_storage_chosen_there_and_back_give_no_slot_twice(scanner):
    session = scanner.session
    session.update_settings({"defaults": {"storage": "Box"}, "auto_slot": {"enabled": True, "slot": 4}})
    scanner.send(placement="1", card=True, began="laid", place=_shown(4, storage="Box"))
    scanner.send(placement="2", card=True, began="laid", place=_shown(4, storage="Box"))
    session.update_settings({"defaults": {"storage": "Other"}})
    scanner.engine.answers += [shows(seen("a")), shows(seen("b"))]
    scanner.work()
    assert _next(session) == (1, 4)  # there it is free
    session.update_settings({"defaults": {"storage": "Box"}})
    assert _next(session) == (1, 6)
    scanner.scan(shows(seen("c")), placement="3", began="laid", place=_shown(6, storage="Box"))
    assert [position for _, position in _slots(scanner)] == ["P1-S4", "P1-S5", "P1-S6"]


@pytest.mark.parametrize("how", ["clear", "delete_all"])
def test_an_emptied_list_starts_the_slots_anew_whatever_was_typed_before(scanner, how):
    session = scanner.session
    session.update_settings({"auto_slot": {"enabled": True}})
    names = iter("abcdefg")

    def lay():
        name = next(names)
        scanner.scan(shows(seen(name)), placement=name, began="laid", place=_shown(_next(session)[1], _next(session)[0]))

    lay()
    lay()
    session.update_settings({"auto_slot": {"page": 1, "slot": 6}})
    lay()
    getattr(session, how)()
    assert _next(session) == (1, 1)
    seen_on_page = []
    for _ in range(4):
        seen_on_page.append("P{}-S{}".format(*_next(session)))
        lay()
    assert seen_on_page == [item.position for item in scanner.items("ready")] == ["P1-S1", "P1-S2", "P1-S3", "P1-S4"]


def test_slots_of_saved_cards_are_taken_in_their_collection_only(scanner):
    session = scanner.session
    session.update_settings({"collection": "main.json", "auto_slot": {"enabled": True}})
    scanner.scan(shows(seen("a")), placement="1", began="laid", place=_shown(1))
    session.mark_saved(["a"], "op", "main.json")
    session.update_settings({"auto_slot": {"page": 1, "slot": 1}})
    assert _next(session) == (1, 2)
    session.update_settings({"collection": "other.json", "auto_slot": {"page": 1, "slot": 1}})
    assert _next(session) == (1, 1)


def test_a_late_card_keeps_storage_and_slot_and_one_laid_down_without_slots_gets_none(scanner):
    session = scanner.session
    session.update_settings({"defaults": {"storage": "Old"}})
    scanner.engine.answers += [shows(seen(name)) for name in "abc"]
    scanner.send(placement="1", began="laid", place=_shown(None, storage="Old"))
    session.update_settings({"auto_slot": {"enabled": True, "slot": 3}})
    scanner.send(placement="2", began="laid", place=_shown(3, storage="Old"))
    session.update_settings({"defaults": {"storage": "New"}, "auto_slot": {"slot": 1}})
    session.rename_storages("any.json", {"Old": "Older"}, True)
    scanner.send(placement="3", began="laid", place=_shown(1, storage="New"))
    scanner.work()
    assert _slots(scanner) == [("Older", None), ("Older", "P1-S3"), ("New", "P1-S1")]


@pytest.mark.parametrize("seed", range(6))
def test_random_choices_and_late_pictures_never_give_one_slot_twice(scanner, seed):
    """Two devices show what they last heard, and type forward and back; cards are removed, and storages chosen."""
    chance, session = random.Random(seed), scanner.session
    session.update_settings({"auto_slot": {"enabled": True}})

    def heard():
        return _shown(_next(session)[1], _next(session)[0], session.state.settings.defaults.storage)

    shown, late = [heard(), heard()], []
    for number in range(80):
        for device in (0, 1):
            if chance.random() < 0.4:
                shown[device] = heard()
        if chance.random() < 0.2:
            session.update_settings({"auto_slot": {"page": chance.randint(1, 3), "slot": chance.randint(1, 9)}})
        if chance.random() < 0.1:
            session.update_settings({"defaults": {"storage": chance.choice([None, "Box"])}})
        if chance.random() < 0.1 and scanner.items("ready"):
            session.remove([chance.choice(scanner.items("ready")).id])
        late.append((number, chance.choice(shown)))
        while late and chance.random() < 0.6:
            name, place = late.pop(chance.randrange(len(late)))
            scanner.scan(shows(seen(f"r{name}")), placement=f"r{name}", began="laid", place=place)
            lines = [(item.storage, item.position) for item in scanner.items("ready")]
            assert None not in [position for _, position in lines] and len(set(lines)) == len(lines)
            now = session.state.settings
            assert (now.defaults.storage, now.auto_slot.position) not in lines  # what the page shows is free
