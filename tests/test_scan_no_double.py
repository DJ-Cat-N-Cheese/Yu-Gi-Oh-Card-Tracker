"""No card counts twice. What the scanner sees a second time, and nobody saw being laid down, makes no line and no question:
the line of the card says that it was seen again. If a person makes a second line of the same printing, it is asked about."""

import pytest

from src.services.review_desk import Answer
from tests.scan_helpers import EngineError, seen, shows, value
from tests.test_scan_every_card import in_order, nothing, reads, scanner  # noqa: F401
from tests.test_scan_filing import box, copies, packs, tde  # noqa: F401
from tests.test_scan_session_api import API, app, now, send  # noqa: F401
from tests.web_helpers import server  # noqa: F401
from tests.ledger_helpers import world  # noqa: F401

DRAGON = Answer(card_id=1, set_code="AAA-EN001", rarity="Ultra Rare", language="EN", first_edition=True)
AGAIN, YES = ("needs_review", "possible_copy"), ("ready", None)


def lay(scanner, answer, place, **meta):  # noqa: F811
    scanner.scan(answer, placement=str(place), card=True, at=meta.pop("at", place * 5.0), **meta)


def states(scanner):  # noqa: F811
    return [(item.state, item.question if item.state == "needs_review" else None) for item in in_order(scanner)]


def marks(scanner):  # noqa: F811
    return [len(item.seen_again) for item in in_order(scanner)]


@pytest.mark.parametrize("began", [None, "moved"])
def test_a_card_that_nobody_saw_being_laid_down_again_makes_no_line_and_its_line_says_so(scanner, began):  # noqa: F811
    lay(scanner, reads(1), 1)
    for place in (2, 3):
        lay(scanner, reads(1), place, began=began)
    assert (states(scanner), marks(scanner)) == ([YES], [2]) and scanner.session.counts()["ready"] == 1
    lay(scanner, reads(2), 4)
    assert states(scanner) == [YES, YES]


def test_one_press_counts_one_more_and_the_line_says_nothing_any_more(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1), 2)
    line = in_order(scanner)[0]
    copy = scanner.session.add_copy(line.id, line.seen_again[0])
    assert states(scanner) == [YES, YES] and marks(scanner) == [0, 0]
    assert scanner.session.add_copy(line.id, line.seen_again[0]).id == line.id and states(scanner) == [YES, YES]  # pressed twice
    lay(scanner, reads(1), 2)                                   # what still comes of that placement changes nothing
    assert states(scanner) == [YES, YES] and marks(scanner) == [0, 0]
    scanner.session.undo()
    assert states(scanner) == [YES] and marks(scanner) == [1] and copy.id not in scanner.session.state.items


@pytest.mark.parametrize("read, wanted", [({"set_code": value("BBB-EN007"), "rarity": value("Rare")}, [YES, YES]), ({}, [YES, YES])])
def test_a_card_that_turns_out_to_be_another_one_gets_its_line_after_all(scanner, read, wanted):  # noqa: F811
    lay(scanner, reads(1), 1)
    first = in_order(scanner)[0].id
    lay(scanner, reads(1, "set_code", more=True, set_code=value(None), repeats=first), 2)
    assert states(scanner) == [YES] and marks(scanner) == [1]
    lay(scanner, reads(1, **read), 2, began="laid")
    assert states(scanner) == wanted and marks(scanner) == [0, 0]


def test_what_was_open_is_filled_in_when_the_same_card_is_read_well_after_it_was_moved(scanner):  # noqa: F811
    """A lamp mirrored on the set code, and a hand pushed the card between the pictures."""
    lay(scanner, reads(1, "set_code", set_code=value(None)), 1)
    first = in_order(scanner)[0]
    lay(scanner, reads(1, "same_card", repeats=first.id), 2, began="moved")
    (line,) = in_order(scanner)
    assert (line.id, line.state, line.set_code, len(line.seen_again)) == (first.id, "ready", "AAA-EN001", 1)
    lay(scanner, reads(1, "set_code", set_code=value(None)), 1)  # a late picture of before takes nothing away
    assert states(scanner) == [YES]


OPEN = ("needs_review", "printing")
OTHER_SET = {"set_code": value("BBB-EN007"), "rarity": value("Rare")}


@pytest.mark.parametrize("more", [False, True])
@pytest.mark.parametrize("read", [{}, OTHER_SET])
def test_a_picture_of_perhaps_another_copy_answers_no_question(scanner, read, more):  # noqa: F811
    """The set code of the first could not be read, and nobody knows whether the second is the same card: it is only suggested."""
    unread = {"set_code": value(None), "rarity": value(None)}
    lay(scanner, reads(1, "set_code", more, **unread), 1)
    first = in_order(scanner)[0]
    for _ in range(2):                                          # its later pictures say no more than its first
        lay(scanner, reads(1, "same_card", repeats=first.id, **read), 2)
        scanner.session.settle()
        (line,) = in_order(scanner)
        assert (line.id, line.set_code, states(scanner), marks(scanner)) == (first.id, None, [OPEN], [1])
        assert line.fits().set_code == read.get("set_code", value("AAA-EN001")).value
    lay(scanner, reads(1, "set_code", **unread), 1)             # a late picture of the first takes the suggestion not away
    (line,) = in_order(scanner)
    assert line.fits().set_code == read.get("set_code", value("AAA-EN001")).value and states(scanner) == [OPEN]
    lay(scanner, reads(1), 1)                                   # its own set code, read at last
    assert in_order(scanner)[0].set_code == "AAA-EN001"
    assert states(scanner) == ([YES, AGAIN] if read else [YES])


def test_two_suggestions_are_no_suggestion(scanner):  # noqa: F811
    lay(scanner, reads(1, "set_code", set_code=value(None), rarity=value(None)), 1)
    first = in_order(scanner)[0].id
    lay(scanner, reads(1, "same_card", repeats=first), 2)
    lay(scanner, reads(1, "same_card", repeats=first, **OTHER_SET), 3)
    (line,) = in_order(scanner)
    assert states(scanner) == [OPEN] and line.fits() is None and {one.set_code for one in line.likely if one.read} == {"AAA-EN001", "BBB-EN007"}


def test_a_card_moved_after_nobody_knew_which_it_is_answers_no_question(scanner):  # noqa: F811
    """It is the same as the one before it, but that one may be another copy."""
    lay(scanner, reads(1, "set_code", set_code=value(None), rarity=value(None)), 1)
    first = in_order(scanner)[0].id
    lay(scanner, reads(1, "set_code", repeats=first, set_code=value(None), rarity=value(None)), 2)
    lay(scanner, reads(1, "same_card", repeats=first, **OTHER_SET), 3, began="moved")
    assert states(scanner) == [OPEN] and marks(scanner) == [2]


@pytest.mark.parametrize("reason", [None, "same_card"])
def test_another_edition_is_no_card_seen_twice(scanner, reason):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1, reason, repeats=reason and in_order(scanner)[0].id, first_edition=value(True)), 2)
    assert states(scanner) == [YES, AGAIN] and marks(scanner) == [0, 0]


def test_a_line_that_is_still_open_between_them_is_no_other_card(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1, "set_code", set_code=value(None)), 2)
    lay(scanner, reads(1), 3)
    assert states(scanner) == [YES, ("needs_review", "printing")] and marks(scanner) == [1, 0]


def test_what_was_clearly_laid_down_counts_without_a_question(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    for place in (2, 3):
        lay(scanner, reads(1), place, began="laid")
    assert states(scanner) == [YES] * 3


def test_other_cards_are_never_asked_about(scanner):  # noqa: F811
    """Another card between them, another printing, another rarity."""
    lay(scanner, reads(1), 1)
    lay(scanner, reads(2), 2)
    lay(scanner, reads(1), 3)
    lay(scanner, reads(1, set_code=value("BBB-EN007"), rarity=value("Rare")), 4)
    lay(scanner, reads(1), 5)
    lay(scanner, reads(1, rarity=value("Common")), 6)
    assert states(scanner) == [YES] * 6


def test_nobody_lays_down_two_within_a_second(scanner):  # noqa: F811
    lay(scanner, reads(1), 1, at=10.0, began="laid")
    lay(scanner, reads(1), 2, at=10.4, began="laid")
    assert states(scanner) == [YES] and marks(scanner) == [1]


@pytest.mark.parametrize("unread", [[nothing()], [EngineError("recognition_failed")] * 3])
def test_an_unread_line_named_after_its_neighbour_is_asked_about_once(scanner, unread):  # noqa: F811
    scanner.engine.answers += unread
    scanner.send(placement="1", card=True, at=5.0)
    scanner.work()
    lay(scanner, reads(1), 2)
    line, card = in_order(scanner)
    (answered,) = scanner.desk.resolve([line.id], DRAGON)
    assert (answered.state, answered.question, answered.copy_of) == (*AGAIN, card.id)
    assert states(scanner) == [AGAIN, YES]
    (counted,) = scanner.desk.resolve([line.id], Answer())  # "Yes, one more copy": nothing else is open
    assert counted.state == "ready" and states(scanner) == [YES, YES]
    scanner.session.undo()
    assert states(scanner) == [AGAIN, YES]
    scanner.session.undo()
    assert states(scanner) == [("needs_review", "card"), YES]


def test_an_unread_line_named_after_a_neighbour_that_was_clearly_laid_on_it_counts(scanner):  # noqa: F811
    lay(scanner, nothing(), 1)
    lay(scanner, reads(1), 2, began="laid")
    scanner.desk.resolve([in_order(scanner)[0].id], DRAGON)
    assert states(scanner) == [YES, YES]


def test_an_answer_about_something_else_makes_no_second_copy(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1, "edition", first_edition=value(None)), 2)
    second = in_order(scanner)[1]
    assert (second.question, second.copy_of) == ("edition", None)
    scanner.desk.resolve([second.id], Answer(first_edition=True))
    assert states(scanner) == [YES, AGAIN]


def test_a_card_corrected_into_its_neighbour_is_asked_about(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(2), 2)
    second = in_order(scanner)[1].id
    scanner.session.edit([second], {"card_id": 1, "name": "Test Dragon", "set_code": "AAA-EN001", "rarity": "Ultra Rare"})
    assert states(scanner) == [YES, AGAIN]


def test_a_better_picture_that_shows_the_card_before_makes_no_line(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1, "set_code", more=True, set_code=value(None)), 2)
    assert len(states(scanner)) == 2
    lay(scanner, reads(1), 2)
    assert states(scanner) == [YES] and marks(scanner) == [1]


def test_the_same_picture_again_and_a_page_that_was_loaded_again(scanner):  # noqa: F811
    lay(scanner, reads(1), 1, capture_id="one")
    scanner.count -= 1
    scanner.send(placement="1", card=True, capture_id="one", at=5.0)  # the line broke before the answer came
    scanner.work()
    assert states(scanner) == [YES]
    session = scanner.session
    scanner.start()
    assert scanner.session is not session
    scanner.scan(reads(1), placement="new.1", card=True, at=0.5)
    assert states(scanner) == [YES] and marks(scanner) == [1]


def test_a_saved_neighbour_counts_and_a_removed_one_does_not(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    first = in_order(scanner)[0].id
    scanner.session.mark_saved([first], "op", "main.json")
    lay(scanner, reads(1), 2)
    assert states(scanner) == [("saved", None), AGAIN] and marks(scanner) == [0, 0]
    scanner.session.remove([in_order(scanner)[1].id])
    lay(scanner, reads(2), 3)
    third = in_order(scanner)[-1].id
    scanner.session.remove([third])
    lay(scanner, reads(2), 4)
    assert states(scanner)[-1] == YES


def test_one_more_copy_is_never_asked_about(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    scanner.session.add_copy(in_order(scanner)[0].id)
    assert states(scanner) == [YES, YES]
    lay(scanner, reads(1), 2)
    assert states(scanner) == [YES, YES] and marks(scanner) == [1, 0]


def test_a_picture_sent_as_one_more_copy_is_not_asked_about(scanner):  # noqa: F811
    for _ in range(2):
        scanner.scan(shows(seen(f"card{scanner.count}")), placement="1", force=True, at=5.0)
    assert states(scanner) == [YES, YES]


def test_an_opened_product_does_not_get_it_twice(box):  # noqa: F811
    opening = box.running_box()
    box.desk.scan(tde("a", 1))
    box.desk.scan(tde("b", 1))
    assert packs(box, opening) == {"a": 1} and copies(box) == 1
    assert box.session.item("b").question == "possible_copy" and box.session.item("a").seen_again == ()


def test_over_the_api_only_a_yes_brings_it_into_the_collection(app):  # noqa: F811
    app.client.patch(f"{API}/scan/session", json={"collection": "main.json"})
    app.scanner.engine.answers = [reads(1), reads(1)]
    for number in "12":
        send(app.client, name=f"p{number}", placement=number, card=True, at=float(number) * 5)
        app.scanner.work()
    (first,) = in_order(app.scanner)
    (line,) = app.client.get(f"{API}/scan/items").json()["items"]
    assert line["seen_again"] and line["state"] == "ready"
    # A person makes a second line of it: that is asked about.
    app.scanner.engine.answers = [reads(2)]
    send(app.client, name="p3", placement="3", card=True, at=15.0)
    app.scanner.work()
    second = in_order(app.scanner)[1]
    said = {"revision": second.revision, "card_id": 1, "set_code": "AAA-EN001", "rarity": "Ultra Rare"}
    assert app.client.patch(f"{API}/scan/items/{second.id}", json=said).status_code == 200
    asked = app.client.get(f"{API}/review/items/{second.id}").json()
    assert asked["asks"]["field"] == "possible_copy" and asked["pictured"]["id"] == first.id

    def in_collection():
        return sum(e.quantity for c in app.collections.load_collection("main.json").cards for v in c.variants for e in v.entries)

    app.client.post(f"{API}/scan/session/commit", json={"items": now(app, first.id, second.id)})
    app.client.post(f"{API}/scan/session/commit", json={"items": now(app, first.id)})
    assert in_collection() == 1
    app.client.post(f"{API}/review/batch", json={"action": "one_more_copy", "items": now(app, second.id), "min_confidence": 1})
    app.client.post(f"{API}/scan/session/commit", json={"items": now(app, second.id)})
    assert in_collection() == 2


def test_after_an_answer_the_question_says_which_card_it_is_like(app):  # noqa: F811
    app.scanner.engine.answers = [nothing(), reads(1)]
    for number in "12":
        send(app.client, name=f"p{number}", placement=number, card=True, at=float(number) * 5)
        app.scanner.work()
    line = in_order(app.scanner)[0]
    said = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Ultra Rare", "language": "EN", "first_edition": True}
    answered = app.client.post(f"{API}/review/items/{line.id}/resolve", json={**said, "revision": line.revision}).json()
    assert answered["items"][0]["state"] == "needs_review"
    assert app.client.get(f"{API}/review/items/{line.id}").json()["asks"]["text"] == "The card after it is the same. One more copy?"


def test_one_press_clears_only_its_own_mark(scanner):  # noqa: F811
    for place in (1, 2, 3):
        lay(scanner, reads(1), place)
    line = in_order(scanner)[0]
    scanner.session.add_copy(line.id, line.seen_again[0])
    assert states(scanner) == [YES, YES] and in_order(scanner)[0].seen_again == line.seen_again[1:]
    scanner.session.add_copy(line.id)                           # one more, whatever was seen
    assert states(scanner) == [YES, YES, YES] and marks(scanner)[0] == 1


OTHER = {"set code": {"set_code": value("BBB-EN007")}, "rarity": {"rarity": value("Rare")}, "language": {"language": value("DE")},
         "edition": {"first_edition": value(True)}, "artwork": {"image_id": 9}, "code that is in no catalog": {"read_code": "AAA-EN009", "set_code": value(None), "reason": "code_not_in_catalog", "rarity": value(None)}}


@pytest.mark.parametrize("order", ["first", "last"])
@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("what", OTHER)
def test_whatever_was_read_that_contradicts_the_line_makes_a_line_of_its_own(scanner, what, known, order):  # noqa: F811
    """``known``: the scanner itself says that it may be the card before."""
    one, other = {}, dict(OTHER[what])
    if order == "last":
        one, other = other, one
    reason = other.pop("reason", None)
    lay(scanner, reads(1, one.pop("reason", None), evidence=("name", "artwork"), **one), 1)
    first = in_order(scanner)[0].id
    lay(scanner, reads(1, reason or ("same_card" if known else None), repeats=first if known or reason else None, evidence=("name", "artwork"), **other), 2)
    assert len(states(scanner)) == 2 and marks(scanner) == [0, 0]


def test_what_is_read_later_on_the_line_sets_the_other_card_apart(scanner):  # noqa: F811
    lay(scanner, reads(1, "set_code", more=True, set_code=value(None), rarity=value(None)), 1)
    first = in_order(scanner)[0].id
    lay(scanner, reads(1, "set_code", set_code=value(None), rarity=value("Rare"), repeats=first), 2)
    assert marks(scanner) == [1]
    lay(scanner, reads(1), 1)
    assert states(scanner) == [YES, AGAIN] and marks(scanner) == [0, 0] and in_order(scanner)[1].rarity == "Rare"


@pytest.mark.parametrize("how", ["clear", "delete_all", "remove", "take_again"])
@pytest.mark.parametrize("restart", [False, True])
def test_late_pictures_of_a_card_that_was_seen_again_bring_nothing_back(scanner, how, restart):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1), 2)
    lay(scanner, reads(1), 3, began="moved")
    session = scanner.session
    if how in ("clear", "delete_all"):
        getattr(session, how)()
    else:
        session.remove([in_order(scanner)[0].id], again=how == "take_again")
    if restart:
        scanner.work()
        scanner.start()
    for place in (1, 2, 3):
        lay(scanner, reads(1), place)
        assert [item for item in in_order(scanner) if item.state != "removed"] == []


@pytest.mark.parametrize("change", [{"auto_slot": {"slot": 6}}, {"defaults": {"storage": "Box"}}])
def test_a_card_that_is_set_apart_later_gets_the_slot_that_was_shown_for_it(scanner, change):
    session = scanner.session

    def lay(answer, placement, slot, storage=None):
        scanner.scan(answer, placement=placement, card=True, at=float(placement) * 5, place={"condition": "Near Mint", "storage": storage, "slot": {"page": 1, "slot": slot}})

    session.update_settings({"auto_slot": {"enabled": True}})
    lay(reads(1, "set_code", more=True, set_code=value(None), rarity=value(None)), "1", 1)
    first = in_order(scanner)[0]
    lay(reads(1, "set_code", set_code=value(None), rarity=value("Rare"), repeats=first.id), "2", 2)
    assert [item.id for item in in_order(scanner)] == [first.id]
    session.update_settings(change)
    lay(reads(1), "1", 1)  # now it contradicts the second one
    now = session.state.settings
    lay(reads(3), "4", now.auto_slot.slot, now.defaults.storage)
    assert [(item.storage, item.position) for item in in_order(scanner)] == [(None, "P1-S1"), (None, "P1-S2"), (now.defaults.storage, now.auto_slot.position)]
