"""If a card was in the picture there is one entry for it, at once, and it stays: whatever can be read, and whenever."""

import io

import pytest
from PIL import Image

from src.core import live
from src.services import scan_core, scan_session as module
from src.services.review_desk import Answer
from src.services.scan_core import Known
from src.services.scan_session import SessionError
from tests.scan_helpers import EngineError, Scanner, frame, seen, shows, value


@pytest.fixture
def scanner(tmp_path):
    return Scanner(tmp_path)


@pytest.fixture
def told(monkeypatch):
    news = []
    monkeypatch.setattr(live, "publish", lambda topic, kind, data=None: news.append((kind, data)))
    return news


def reads(card_id=1, reason=None, more=False, **changes):
    """The scanner reads this card, and gives it the id the app made for the placement."""
    names = {1: "Test Dragon", 2: "Test Trap", 3: "Test Twins"}
    return lambda meta: shows(seen(meta.item, reason, card_id=card_id, name=names[card_id], **changes), more=more)


def nothing(reason="blurry"):
    return [frame(None, accepted=False, reason=reason, more=True)]


def in_order(scanner):
    return sorted((item for item in scanner.items() if item.state != "removed"), key=lambda item: item.order)


def lines(scanner):
    """The list as the page shows it, in the order of laying down."""
    return [(item.name, item.state) for item in in_order(scanner)]


def test_the_entry_is_there_before_anything_is_read_and_becomes_the_card_in_its_place(scanner):
    for place in "123":
        scanner.send(placement=place, card=True)
    assert lines(scanner) == [(None, "reading")] * 3
    ids = list(scanner.session.state.items)
    assert all(scanner.session.frame(item_id) for item_id in ids)
    scanner.engine.answers += [reads(1), reads(2), reads(3)]
    scanner.work()
    assert lines(scanner) == [("Test Dragon", "ready"), ("Test Trap", "ready"), ("Test Twins", "ready")]
    assert list(scanner.session.state.items) == ids


def test_a_page_that_says_nothing_about_a_card_gets_its_entry_with_the_reading(scanner):
    scanner.send(placement="1")
    assert not scanner.items()
    scanner.engine.answers.append(nothing("no_card"))
    scanner.work()
    assert not scanner.items()


@pytest.mark.parametrize("answers", [[nothing()], [nothing("no_card"), nothing()], [EngineError("recognition_failed")] * module.MAX_TRIES])
def test_a_card_that_cannot_be_read_stays_as_a_question_with_its_picture(scanner, answers):
    scanner.engine.answers += answers
    for _ in range(1 if isinstance(answers[0], Exception) else len(answers)):
        scanner.send(placement="1", card=True)
        scanner.work()
    scanner.scan(reads(2), placement="2", card=True)
    first = in_order(scanner)[0]
    assert (first.state, first.question, first.card_id) == ("needs_review", "card", None)
    assert scanner.session.frame(first.id)
    assert not scanner.session.state.captures  # the entry asks, the picture does not ask beside it
    (answered,) = scanner.desk.resolve([first.id], Answer(card_id=1, set_code="AAA-EN001", rarity="Common", language="EN", first_edition=False))
    assert (answered.state, answered.name) == ("ready", "Test Dragon")
    scanner.session.remove([answered.id])
    assert lines(scanner) == [("Test Trap", "ready")]


@pytest.mark.parametrize("answered", [False, True])
def test_a_name_that_comes_later_is_a_suggestion_in_its_own_line_and_never_against_a_person(scanner, answered):
    """From the second look, without a new picture."""
    for place, answer in (("1", nothing()), ("2", reads(2))):
        scanner.scan(answer, placement=place, card=True)
    first = in_order(scanner)[0].id
    if answered:
        scanner.session.remove([first])
    scanner.session.core.on_item(scan_core._card(seen(first, "unconfirmed", card_id=1, name="Test Dragon", set_code=value(None), rarity=value(None))))
    scanner.work()
    if answered:
        assert lines(scanner) == [("Test Trap", "ready")]
        return
    item = in_order(scanner)[0]
    assert (item.id, item.name, item.state, item.question) == (first, "Test Dragon", "needs_review", "card") and not item.unseen
    choices, _best = scanner.desk.choices(item)
    done, = scanner.desk.resolve([first], Answer(choice_id=choices[0].id, language="EN", first_edition=False))
    assert (done.name, done.state) == ("Test Dragon", "ready") and lines(scanner)[1] == ("Test Trap", "ready")


@pytest.mark.parametrize("by", ["person", "scanner"])
@pytest.mark.parametrize("named", ["before", "after"])
def test_of_two_lines_of_one_card_the_one_read_well_counts(scanner, named, by):
    """As recorded: the first picture is unreadable, the second look names it, and then the same card is read well."""
    scanner.scan(nothing(), placement="1", card=True, began="laid", at=30.48)
    first = in_order(scanner)[0].id

    def name():
        scanner.session.core.on_item(scan_core._card(seen(first, "unconfirmed", card_id=1, name="Test Dragon", set_code=value(None), rarity=value(None))))
        scanner.work()
    if named == "before":
        name()
    scanner.scan(reads(1), placement="2", card=True, began=None, at=32.95)
    if named == "after":
        name()
    assert lines(scanner) == [("Test Dragon", "needs_review"), ("Test Dragon", "ready")]
    assert in_order(scanner)[0].question == "card"
    if by == "person":
        scanner.desk.resolve([first], Answer(card_id=1, set_code="AAA-EN001", rarity="Ultra Rare", language="EN", first_edition=False))
    else:
        scanner.session.core.on_item(scan_core._card(seen(first, card_id=1, name="Test Dragon")))
        scanner.work()
        (line,) = in_order(scanner)
        assert (line.state, line.seen_again) == ("ready", (first,))
        return
    asks, counts = in_order(scanner)
    assert (asks.state, asks.question, asks.copy_of) == ("needs_review", "possible_copy", counts.id) and counts.state == "ready"


def test_several_pictures_of_one_card_make_one_entry_better_in_its_place(scanner, told):
    scanner.send(placement="1", card=True)
    scanner.engine.answers += [nothing(), reads(1, "set_code", more=True), reads(1, "edition", more=True, first_edition=value(None)), reads(1)]
    scanner.work()
    for _ in range(3):
        scanner.send(placement="1", card=True)
        scanner.work()
        assert len(scanner.items()) == 1
    assert lines(scanner) == [("Test Dragon", "ready")]
    assert "item.removed" not in [kind for kind, _ in told]


def test_a_better_picture_that_waits_is_waited_for_before_anybody_is_asked(scanner, told):
    """The next card is read first, so that its entry is there soon."""
    scanner.scan(reads(1, "set_code", more=True), placement="1")
    scanner.send(placement="1")
    scanner.send(placement="2")
    scanner.engine.answers += [reads(2), reads(1)]
    scanner.session.step()
    assert lines(scanner) == [("Test Dragon", "reading"), ("Test Trap", "ready")]
    scanner.work()
    assert lines(scanner) == [("Test Dragon", "ready"), ("Test Trap", "ready")]
    assert "needs_review" not in [data["state"] for kind, data in told if kind == "item.changed"]


def test_the_same_card_moved_by_a_hand_joins_its_entry_and_the_page_hears_which(scanner, told):
    scanner.scan(reads(1), placement="1", card=True)
    (first,) = scanner.items()
    scanner.send(placement="2", card=True)
    assert len(scanner.items()) == 2
    scanner.engine.answers.append([frame(first.id)])
    scanner.work()
    assert [item.id for item in scanner.items()] == [first.id]
    (gone,) = [data for kind, data in told if kind == "item.removed"]
    assert gone["into"] == first.id
    scanner.send(placement="2", card=True)  # what still comes of the same movement makes no second line
    assert len(scanner.items()) == 1


def test_the_edge_of_the_next_card_makes_no_second_copy_of_the_one_below(scanner):
    scanner.scan(reads(1), placement="1", card=True, at=10.0)
    (first,) = scanner.items()
    scanner.scan(reads(1, "same_card", repeats=first.id), placement="2", card=True, at=20.0)
    scanner.scan(reads(2), placement="3", card=True, at=20.6)
    assert lines(scanner) == [("Test Dragon", "ready"), ("Test Trap", "ready")]
    scanner.scan(reads(2, "same_card", repeats=in_order(scanner)[-1].id), placement="4", card=True, at=30.0)
    scanner.scan(reads(3), placement="5", card=True, at=33.0)  # time enough to lay down a second one: its line says so
    assert lines(scanner) == [("Test Dragon", "ready"), ("Test Trap", "ready"), ("Test Twins", "ready")]
    assert [len(item.seen_again) for item in in_order(scanner)] == [1, 1, 0]  # and nothing goes without a word


@pytest.mark.parametrize("table", ["stack", "one by one", "mixed"])
def test_as_many_lines_as_cards_laid_down(scanner, table):
    """A stack, one card after the other with an empty table between, and both in one session; two alike in a row, too."""
    laid = [1, 2, 2, 3, 1, 1, 3]
    entries = []
    for number, card_id in enumerate(laid):
        if table == "one by one" or table == "mixed" and number % 3 == 0:
            scanner.scan(nothing("no_card"), placement=f"empty{number}")  # the page sees no card, so it announces none
        before = entries[-1] if entries and laid[number - 1] == card_id else None
        scanner.scan(reads(card_id, "same_card" if before else None, repeats=before), placement=f"{number}", card=True, at=number * 5.0, began="laid")
        entries.append(in_order(scanner)[-1].id)
    assert entries == [item.id for item in in_order(scanner)] and len(entries) == len(laid)
    assert [number for number, item_id in enumerate(entries) if scanner.session.item(item_id).question == "possible_copy"] == [2, 5]


def test_a_full_queue_and_a_restart_lose_no_line_and_change_no_order(scanner):
    for number in range(module.MAX_WAITING):
        assert scanner.send(placement=f"{number}", card=True)["accepted"]
    assert scanner.send(placement="more", card=True)["reason"] == "queue_full"
    before = list(scanner.session.state.items)
    scanner.start()
    assert list(scanner.session.state.items) == before and {state for _, state in lines(scanner)} == {"reading"}
    scanner.engine.answers += [reads(1 + number % 3) for number in range(module.MAX_WAITING)]
    scanner.work()
    assert [name for name, _ in lines(scanner)][:4] == ["Test Dragon", "Test Trap", "Test Twins", "Test Dragon"]
    assert len(scanner.items("ready")) == module.MAX_WAITING


@pytest.mark.parametrize("card", [True, False])
def test_slots_follow_the_order_of_laying_down_not_of_the_answers(scanner, card):
    """The binder would hold the cards in another order than the app says. ``False``: programs that announce no card."""
    scanner.session.update_settings({"auto_slot": {"enabled": True}})
    for place in "1223":
        scanner.send(placement=place, card=card)
    scanner.engine.answers += [reads(1), nothing(), reads(2), reads(3)]
    scanner.work()
    assert [(item.name, item.position) for item in in_order(scanner)] == [("Test Dragon", "P1-S1"), ("Test Trap", "P1-S2"), ("Test Twins", "P1-S3")]


def test_pictures_that_stay_blurred_do_not_hold_up_the_others(scanner):
    for place in "11112":
        scanner.send(placement=place)
    scanner.engine.answers += [nothing()] * 3 + [reads(2)] + [nothing()]
    scanner.work()
    assert [meta.placement for meta in scanner.engine.metas] == ["1", "1", "1", "2", "1"]


def test_after_a_restart_a_second_picture_still_belongs_to_its_card(scanner):
    for number in (1, 2, 3):
        scanner.scan(reads(number, "set_code", more=True), placement=f"{number}")
    scanner.scan(reads(1, "set_code", more=True), placement="1")  # late: card 3 lies on the table
    ids = [item.id for item in scanner.items()]
    scanner.start()
    scanner.scan(reads(3), placement="3")
    (told,) = [what[1] for what in scanner.engine.told if what[0] == "remember"]
    assert told == [Known(ids[0], 1, "phone", "1"), Known(ids[1], 2, "phone", "2"), Known(ids[2], 3, "phone", "3")]


def test_a_removed_or_answered_entry_is_not_changed_by_what_is_read_later(scanner):
    for place in "12":
        scanner.send(placement=place, card=True)
    first, second = scanner.items()
    scanner.session.remove([first.id])
    scanner.engine.answers += [reads(3), nothing()]
    scanner.work()
    scanner.session.settle()
    scanner.desk.resolve([second.id], Answer(card_id=1, set_code="AAA-EN001", rarity="Common", language="EN", first_edition=False))
    scanner.scan(reads(3), placement="2", card=True)
    assert lines(scanner) == [("Test Dragon", "ready")]


def test_an_answer_about_the_card_as_it_was_shown_counts_more_than_a_later_reading(scanner):
    scanner.scan(reads(1, "edition", first_edition=value(None)), placement="1", card=True)
    scanner.scan(reads(2), placement="2", card=True)
    shown = scanner.items("needs_review")[0]
    scanner.scan(reads(1, set_code=value("BBB-EN007"), rarity=value("Rare")), placement="1", card=True)
    late = scanner.session.item(shown.id)
    assert late.state == "ready" and late.revision > shown.revision >= late.person_revision
    (answered,) = scanner.desk.resolve([shown.id], Answer(first_edition=True), seen={shown.id: shown.revision})
    assert (answered.set_code, answered.rarity, answered.first_edition) == ("AAA-EN001", "Ultra Rare", True)
    with pytest.raises(SessionError) as error:  # now a person changed it
        scanner.session.remove([shown.id], seen={shown.id: shown.revision})
    assert error.value.code == "item_changed"


def test_the_picture_of_an_entry_stands_upright(scanner):
    out = io.BytesIO()
    Image.new("RGB", (400, 200)).save(out, "JPEG")
    scanner.session.submit("wide", out.getvalue(), {"placement": "1", "card": True, "rotation": 90}, "phone")
    (item,) = scanner.items()
    for _ in range(2):  # while it waits, and as it is kept
        with Image.open(io.BytesIO(scanner.session.frame(item.id))) as shown:
            assert shown.size == (200, 400)
        scanner.engine.answers.append(reads(1))
        scanner.work()


def test_discarding_the_only_picture_takes_the_entry_with_it(scanner):
    scanner.send(placement="1", card=True)
    (capture,) = scanner.session.state.captures
    scanner.session.discard_capture(capture)
    assert not scanner.items()


def test_nothing_that_happens_to_a_card_changes_the_order_of_laying_down(scanner):
    """An early picture that is read last, a later reading, an answer, one more copy, taking back, saving, a restart."""
    for place in "1234":
        scanner.send(placement=place, card=True)
    ids = [item.id for item in in_order(scanner)]
    session = scanner.session

    def listed():
        return [item.id for item in in_order(scanner) if item.id in ids]
    scanner.engine.answers += [nothing(), reads(1, "edition", first_edition=value(None)), reads(2), reads(3)]
    scanner.work()
    assert listed() == ids
    scanner.scan(reads(2), placement="1", card=True)                       # better, and long after the others
    scanner.desk.resolve([ids[1]], Answer(first_edition=True))
    copy = session.add_copy(ids[1])
    assert listed() == ids and in_order(scanner)[-1].id == copy.id         # laid now, so it is the newest
    session.remove([ids[2]])
    session.undo()
    assert listed() == ids
    session.mark_saved([ids[3]], "op", "main.json")
    assert listed() == ids
    session.mark_unsaved([item for item in scanner.items() if item.id == ids[3]], "op")
    scanner.start()
    assert listed() == ids


def test_from_which_product_can_be_said_although_the_card_was_read_again(scanner):
    scanner.scan(reads(1), placement="1", card=True)
    (shown,) = scanner.items()
    scanner.scan(reads(1, rarity=value("Common")), placement="1", card=True)
    assert scanner.session.item(shown.id).revision > shown.revision
    scanner.session.say_product({shown.id: shown.revision}, "opened-1", 1, None)
    assert scanner.session.item(shown.id).product == "opened-1"


def test_pictures_that_wait_for_a_card_that_is_clear_are_left_out_and_the_page_hears_it(scanner, told):
    for place, auto in (("1", True), ("1", True), ("1", False), ("2", True), ("2", True)):
        scanner.send(placement=place, card=True, auto=auto)
    scanner.engine.answers += [reads(1), reads(2, "edition", first_edition=value(None), more=True), reads(2), reads(1)]
    scanner.work()
    assert [meta.placement for meta in scanner.engine.metas] == ["1", "2", "2", "1"]  # the one with the button is read all the same
    assert lines(scanner) == [("Test Dragon", "ready"), ("Test Trap", "ready")]
    assert {data["capture_id"] for kind, data in told if kind == "capture.done"} == {"c1", "c2", "c3", "c4", "c5"}
    assert not scanner.session.state.captures


def test_the_first_picture_of_every_card_is_read_before_any_second_one(scanner):
    for place in "1111233":
        scanner.send(placement=place, card=True, auto=True)
    scanner.engine.answers += [reads(card, "edition", first_edition=value(None), more=True) for card in (1, 2, 3, 3, 1, 1, 1)]
    scanner.work()
    assert "".join(meta.placement for meta in scanner.engine.metas) == "1233111"


def test_an_unread_card_keeps_its_line_when_the_scanner_names_the_card_below(scanner):
    """It may be one more copy of that one."""
    scanner.scan(reads(1), placement="1", card=True)
    (first,) = scanner.items()
    scanner.scan(nothing(), placement="2", card=True, began="laid")
    scanner.scan([frame(first.id)], placement="3", card=True, began="moved")
    assert len(scanner.items()) == 2


def test_an_unread_card_keeps_its_line_when_another_is_laid_on_it(scanner):
    scanner.scan(reads(1), placement="1", card=True)
    scanner.scan(nothing(), placement="2", card=True, began="laid")
    for began in ("laid", None, "moved"):       # "moved" may be a mistake, and nothing was read that proves it
        scanner.scan(reads(2), placement=f"3{began}", card=True, began=began)
        assert len([item for item in scanner.items() if item.unseen]) == 1


@pytest.mark.parametrize("second", ["read", "blurred", "never sent"])
def test_a_card_that_could_not_be_read_keeps_its_line_when_the_next_one_is_moved(scanner, second):
    scanner.scan(nothing(), placement="a.1", card=True, began="laid")
    if second != "never sent":
        scanner.scan(reads(2) if second == "read" else nothing(), placement="a.2", card=True, began="laid")
    name = in_order(scanner)[-1].id
    for _ in range(2):
        scanner.scan([frame(name)] if second == "read" else reads(2, more=True), placement="a.3", card=True, began="moved")
        assert len(scanner.items()) == (3 if second == "blurred" else 2)  # nothing proves that the blurred one is the moved one
    assert in_order(scanner)[0].unseen
