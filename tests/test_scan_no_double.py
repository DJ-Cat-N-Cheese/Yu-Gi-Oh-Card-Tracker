"""No card counts twice: a second line of the same printing that nobody saw being laid down is asked about, never saved by itself."""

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


@pytest.mark.parametrize("began", [None, "moved"])
def test_a_second_line_that_nobody_saw_being_laid_down_is_a_question(scanner, began):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1), 2, began=began)
    assert states(scanner) == [YES, AGAIN] and scanner.session.counts()["ready"] == 1
    first, second = in_order(scanner)
    assert second.copy_of == first.id and second.open_parts == []
    lay(scanner, reads(2), 3)
    assert states(scanner) == [YES, AGAIN, YES]
    (counted,) = scanner.desk.one_more([second.id])
    assert counted.state == "ready" and scanner.session.counts()["ready"] == 3


def test_a_line_that_is_still_open_between_them_is_no_other_card(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1, "set_code", set_code=value(None)), 2)
    lay(scanner, reads(1), 3)
    assert states(scanner) == [YES, ("needs_review", "printing"), AGAIN]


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
    assert states(scanner) == [YES, AGAIN]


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


def test_a_better_picture_that_shows_the_card_before_is_asked_about(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    lay(scanner, reads(1, "set_code", more=True, set_code=value(None)), 2)
    lay(scanner, reads(1), 2)
    assert states(scanner) == [YES, AGAIN]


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
    assert states(scanner) == [YES, AGAIN]


def test_a_saved_neighbour_counts_and_a_removed_one_does_not(scanner):  # noqa: F811
    lay(scanner, reads(1), 1)
    first = in_order(scanner)[0].id
    scanner.session.mark_saved([first], "op", "main.json")
    lay(scanner, reads(1), 2)
    assert states(scanner)[1] == AGAIN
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
    assert states(scanner) == [YES, YES, AGAIN]


def test_a_picture_sent_as_one_more_copy_is_not_asked_about(scanner):  # noqa: F811
    for _ in range(2):
        scanner.scan(shows(seen(f"card{scanner.count}")), placement="1", force=True, at=5.0)
    assert states(scanner) == [YES, YES]


def test_an_opened_product_does_not_get_it_twice(box):  # noqa: F811
    opening = box.running_box()
    box.desk.scan(tde("a", 1))
    box.desk.scan(tde("b", 1))
    assert packs(box, opening) == {"a": 1} and copies(box) == 1
    assert box.session.item("b").question == "possible_copy"


def test_over_the_api_only_a_yes_brings_it_into_the_collection(app):  # noqa: F811
    app.client.patch(f"{API}/scan/session", json={"collection": "main.json"})
    app.scanner.engine.answers = [reads(1), reads(1)]
    for number in "12":
        send(app.client, name=f"p{number}", placement=number, card=True, at=float(number) * 5)
        app.scanner.work()
    first, second = in_order(app.scanner)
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
