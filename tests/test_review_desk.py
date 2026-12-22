"""Answers to questions: nothing unclear is accepted silently, nothing is counted twice."""

import pytest

from src.core.utils import language_of_code
from src.services.review_desk import Answer
from src.services.review_queue import ReviewQueueService
from src.services.scan_session import SessionError
from tests.scan_helpers import Scanner, seen, shows, value

CLEAR = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common", "image_id": 1, "language": "EN", "first_edition": False}


@pytest.fixture
def scanner(tmp_path):
    return Scanner(tmp_path)


def ask(scanner, item_id="a", reason="rarity", **changes):
    """By default everything but the rarity is certain; artwork is never, because the scanner stopped before it."""
    if reason == "rarity":
        changes.setdefault("rarity", value(None, options=("Ultra Rare", "Common")))
    scanner.scan(shows(seen(item_id, reason=reason, **changes)))


def refused(call, code):
    with pytest.raises(SessionError) as error:
        call()
    assert error.value.code == code
    return error.value


def test_choices_are_whole_printings_with_the_likely_first(scanner):
    ask(scanner)
    choices, best = scanner.desk.choices(scanner.session.item("a"))
    assert [(c.set_code, c.rarity) for c in choices] == [("AAA-EN001", "Ultra Rare"), ("AAA-EN001", "Common")] and best is None
    (answered,) = scanner.desk.resolve(["a"], Answer(choice_id=choices[1].id))
    assert (answered.state, answered.rarity, answered.image_id, answered.open_parts) == ("ready", "Common", 1, [])


@pytest.mark.parametrize("missing, code", [("card_id", "card"), ("set_code", "printing"), ("rarity", "rarity"), ("language", "language"),
                                           ("first_edition", "edition")])
def test_every_open_part_has_to_be_said(scanner, missing, code):
    ask(scanner, reason="no_card", card_id=None, name=None)
    said = {name: content for name, content in CLEAR.items() if name != missing}
    if missing == "language":
        said.update(set_code="AAA-001", not_in_catalog=True)  # a code that does not say it either
    refused(lambda: scanner.desk.resolve(["a"], Answer(**said)), f"{code}_needed")
    assert scanner.session.item("a").state == "needs_review"
    assert scanner.desk.resolve(["a"], Answer(**CLEAR))[0].state == "ready"


def test_the_artwork_is_asked_only_if_there_are_several(scanner):
    ask(scanner)
    known = {"card_id": 1, "set_code": "BBB-EN007", "rarity": "Rare", "language": "EN", "first_edition": False}
    refused(lambda: scanner.desk.resolve(["a"], Answer(**known)), "artwork_needed")
    assert scanner.desk.resolve(["a"], Answer(**known, image_id=11))[0].image_id == 11


def test_a_printing_without_a_known_artwork(scanner):
    ask(scanner)
    twins = {"card_id": 3, "set_code": "CCC-EN003", "rarity": "Common", "language": "EN", "first_edition": False}
    refused(lambda: scanner.desk.resolve(["a"], Answer(**twins)), "artwork_needed")
    refused(lambda: scanner.desk.resolve(["a"], Answer(**twins, image_id=5)), "artwork_unknown")
    assert scanner.desk.resolve(["a"], Answer(**twins, image_id=33))[0].image_id == 33


def test_another_card_needs_its_own_printing(scanner):
    ask(scanner)
    refused(lambda: scanner.desk.resolve(["a"], Answer(card_id=2, rarity="Common")), "printing_needed")


@pytest.mark.parametrize("typed, stored", [
    ("ds99 en007", "DS99-EN007"), ("DS99EN007", "DS99-EN007"), ("ds99\u2013en007", "DS99-EN007"), ("ds99 en 007", "DS99-EN007"), ("dds001", "DDS-001"),
    ("lobe001", None), ("ds99", None), ("007", None), ("some words", None)])
def test_a_set_code_the_catalog_lacks_is_written_as_on_a_card_or_refused(scanner, typed, stored):
    ask(scanner)
    said = Answer(**{**CLEAR, "set_code": typed, "language": "EN"}, not_in_catalog=True)
    if stored is None:
        assert refused(lambda: scanner.desk.resolve(["a"], said), "set_code_unclear").field == "set_code"
    else:
        assert scanner.desk.resolve(["a"], said)[0].set_code == stored


@pytest.mark.parametrize("typed, meant", [("zz99-enoo7", "ZZ99-EN007"), ("ZZ99-ENO61", "ZZ99-EN061"), ("zz99 eno61", "ZZ99-EN061"), ("CCC-ENOO3", "CCC-EN003")])
def test_the_letter_o_for_a_zero_is_refused_with_what_is_meant(scanner, typed, meant):
    ask(scanner)
    said = Answer(**{**CLEAR, "set_code": typed, "language": "EN"}, not_in_catalog=True)
    assert refused(lambda: scanner.desk.resolve(["a"], said), "set_code_unclear").current["meant"] == meant
    assert scanner.desk.printings.meant("OOO-EN001") is None, "an O in the name of a set is right"


def test_the_edition_for_all_is_one_step_with_its_card(scanner):
    unread = {"card_id": 2, "set_code": value("AAA-EN002"), "rarity": value("Common"), "image_id": 2, "first_edition": value(None, options=(False, True))}
    for name in "abc":
        ask(scanner, name, reason="edition", **unread)
    session = scanner.session
    before = [(item.id, item.state, item.first_edition) for item in scanner.items()]
    done = scanner.desk.resolve(["b"], Answer(first_edition=True, edition_for_all=True))
    assert [item.id for item in done] == ["b"] and session.state.settings.same_for_all.first_edition is True
    assert [item.first_edition for item in scanner.items()] == [True] * 3
    assert "2 more cards" in session.undo_list()[0]["summary"] and session.undo_list()[0]["scope"] == "review"
    session.undo()
    assert [(item.id, item.state, item.first_edition) for item in scanner.items()] == before and session.state.settings.same_for_all.first_edition is None


def test_a_printing_the_catalog_lacks_has_to_be_confirmed(scanner):
    ask(scanner)
    said = {**CLEAR, "rarity": "Secret Rare"}
    refused(lambda: scanner.desk.resolve(["a"], Answer(**said)), "printing_unknown")
    assert scanner.desk.resolve(["a"], Answer(**said, not_in_catalog=True))[0].rarity == "Secret Rare"


@pytest.mark.parametrize("typed", ["aaa-en001", "AAA EN001", " aaaen001 "])
def test_a_set_code_is_understood_as_people_type_it(scanner, typed):
    ask(scanner)
    assert scanner.desk.resolve(["a"], Answer(set_code=typed, rarity="Common", image_id=1))[0].set_code == "AAA-EN001"


def test_an_open_rarity_or_edition_is_never_preselected(scanner):
    ask(scanner, "a", card_id=2, name="Test Trap", set_code=value("AAA-EN002"), rarity=value("Common", "suggested"),
        first_edition=value(True, "suggested"))  # the catalog knows one rarity only, and still it was not read
    item = scanner.session.item("a")
    choices, best = scanner.desk.choices(item)
    assert len(choices) == 1 and best is None and "edition" in item.open_parts  # shown first, but to be checked


def test_a_choice_without_an_artwork_takes_the_one_that_is_said(scanner):
    ask(scanner, **{**UNREAD_EDITION, "card_id": 3, "name": "Test Twins", "set_code": value("CCC-EN003"), "rarity": value("Common"), "image_id": None})
    choice = scanner.desk.choices(scanner.session.item("a"))[0][0]
    said = dict(choice_id=choice.id, first_edition=False)
    refused(lambda: scanner.desk.resolve(["a"], Answer(**said)), "artwork_needed")
    refused(lambda: scanner.desk.resolve(["a"], Answer(**said, image_id=1)), "artwork_unknown")
    assert scanner.desk.resolve(["a"], Answer(**said, image_id=33))[0].image_id == 33


def test_a_choice_with_another_artwork_than_said_is_refused(scanner):
    ask(scanner, **UNREAD_EDITION)
    choice = scanner.desk.choices(scanner.session.item("a"))[0][0]
    refused(lambda: scanner.desk.resolve(["a"], Answer(choice_id=choice.id, image_id=11, first_edition=False)), "answers_differ")


def test_undoing_an_answer_leaves_no_copy_in_review(scanner):
    ask(scanner, **UNREAD_EDITION)
    scanner.desk.resolve(["a"], Answer(first_edition=False, image_id=1, quantity=3))
    scanner.session.undo()
    assert [(i.id, i.state) for i in scanner.items()] == [("a", "needs_review")] and not scanner.desk.items("discarded")


UNREAD_EDITION = dict(reason="edition", first_edition=value(None))


def test_the_language_of_a_corrected_code_is_taken_from_the_code(scanner):
    """EN was only known from the code that the person says is wrong."""
    ask(scanner, **UNREAD_EDITION)
    (answered,) = scanner.desk.resolve(["a"], Answer(set_code="AAA-DE001", rarity="Ultra Rare", image_id=1, first_edition=False))
    assert (answered.set_code, answered.language, answered.derived) == ("AAA-DE001", "DE", ("language",))


def test_a_corrected_code_without_a_region_leaves_the_language_open(scanner):
    ask(scanner, **UNREAD_EDITION)
    answer = dict(set_code="AAA-001", rarity="Ultra Rare", image_id=1, first_edition=False)
    refused(lambda: scanner.desk.resolve(["a"], Answer(**answer)), "language_needed")
    (answered,) = scanner.desk.resolve(["a"], Answer(**answer, language="DE"))
    assert (answered.language, answered.derived) == ("DE", ())


def test_a_language_the_picture_showed_must_not_contradict_the_code(scanner):
    ask(scanner, reason="set_code", set_code=value(None), language=value("DE"))
    answer = dict(rarity="Ultra Rare", image_id=1, first_edition=False)
    refused(lambda: scanner.desk.resolve(["a"], Answer(**answer, set_code="AAA-EN001")), "language_needed")
    assert scanner.desk.resolve(["a"], Answer(**answer, set_code="AAA-DE001"))[0].language == "DE"


def test_correcting_a_ready_card_to_another_region_changes_its_language(scanner):
    scanner.scan(shows(seen(set_code=value("AAA-DE001"), language=value("DE"))))
    english = next(p for p in scanner.desk.printings.of(1) if p.set_code == "AAA-EN001")
    (item,) = scanner.session.edit(["a"], scanner.desk.corrected("a", english.id))
    assert (item.set_code, item.language, item.derived) == ("AAA-EN001", "EN", ("language",))
    said = {**scanner.desk.corrected("a", english.id, language="IT"), "language": "IT"}
    refused(lambda: scanner.session.edit(["a"], said), "contradiction")


@pytest.mark.parametrize("region,language", [("DE", "DE"), ("FR", "FR"), ("IT", "IT"), ("SP", "ES"), ("PT", "PT"), ("JP", "JP"), ("KR", "KR")])
@pytest.mark.parametrize("read", [value("EN"), value(None), value("EN", "unsure")])
def test_every_region_in_a_chosen_code_says_the_language(scanner, region, language, read):
    ask(scanner, reason="set_code", set_code=value("AAA-EN001", "unsure") if read.value else value(None), language=read)
    answer = Answer(set_code=f"AAA-{region}001", rarity="Ultra Rare", image_id=1, first_edition=False)
    (answered,) = scanner.desk.resolve(["a"], answer)
    assert (answered.language, answered.derived) == (language, ("language",))


def test_an_open_language_follows_from_the_code_that_was_read(scanner):
    ask(scanner, set_code=value("AAA-DE001"), language=value(None))
    item = scanner.session.item("a")
    assert "language" in item.open_parts and scanner.desk.offered(item, None)["language"] == "DE"
    (answered,) = scanner.desk.resolve(["a"], Answer(rarity="Common", image_id=1))
    assert (answered.language, answered.derived) == ("DE", ("language",))


def test_text_in_another_language_is_asked_about_with_the_one_of_the_code_first(scanner):
    ask(scanner, reason="set_code", set_code=value(None), language=value("DE"))
    error = refused(lambda: scanner.desk.resolve(["a"], Answer(rarity="Ultra Rare", image_id=1, first_edition=False, set_code="AAA-FR001")), "language_needed")
    assert error.current["code_language"] == "FR"


@pytest.mark.parametrize("code,language", [("AAA-DE001", "EN"), ("AAA-DE001", "FR"), ("AAA-EN001", "DE"), ("AAA-JP001", "EN")])
def test_a_code_and_a_language_that_exclude_each_other_are_refused_everywhere(scanner, code, language):
    ask(scanner)
    error = refused(lambda: scanner.desk.resolve(["a"], Answer(**{**CLEAR, "set_code": code, "language": language}, not_in_catalog=True)), "contradiction")
    assert code in str(error) and language in str(error)
    scanner.scan(shows(seen("b", set_code=value(code), language=value(language_of_code(code)))))
    before = scanner.session.item("b")
    assert before.state == "ready"
    refused(lambda: scanner.session.edit(["b"], {"language": language}), "contradiction")
    assert scanner.session.item("b") == before
    scanner.scan(shows(seen("c", set_code=value(code), language=value(language))))  # the scanner itself
    item = scanner.session.item("c")
    assert (item.state, item.question) == ("needs_review", "language") and code in item.note


def test_a_language_said_for_all_does_not_overrule_a_code(scanner):
    scanner.session.update_settings({"same_for_all": {"language": "DE"}})
    scanner.scan(shows(seen("a", language=value(None))))
    assert (scanner.session.item("a").state, scanner.session.item("a").question) == ("needs_review", "language")
    error = refused(lambda: scanner.desk.resolve(["a"], Answer(image_id=1)), "language_needed")  # somebody said German
    assert error.current["code_language"] == "EN"
    assert scanner.desk.resolve(["a"], Answer(image_id=1, language="EN"))[0].state == "ready"
    scanner.scan(shows(seen("b", set_code=value("AAA-DE001"), language=value(None))))
    assert scanner.session.item("b").state == "ready"


def test_a_choice_that_is_gone_is_refused(scanner):
    ask(scanner)
    refused(lambda: scanner.desk.resolve(["a"], Answer(choice_id="0" * 16)), "choices_changed")


def test_a_repeated_card_is_accepted_as_it_was_read_or_discarded(scanner):
    scanner.scan(shows(seen("a")))
    ask(scanner, "b", "same_card", repeats="a")
    ask(scanner, "c", "same_card", repeats="a")
    assert scanner.desk.resolve(["b"], Answer())[0].copy_of == "a"
    scanner.desk.discard(["c"])
    assert scanner.session.counts()["ready"] == 2


def test_more_copies_are_cards_of_their_own(scanner):
    ask(scanner)
    items = scanner.desk.resolve(["a"], Answer(rarity="Common", image_id=1, quantity=3))
    assert items[0].id == "a" and len({i.id for i in items}) == 3 == scanner.session.counts()["ready"]
    scanner.session.undo(scope="review")
    assert scanner.session.counts()["ready"] == 0 and scanner.session.item("a").state == "needs_review"


def test_answering_twice_counts_once(scanner):
    ask(scanner)
    scanner.desk.resolve(["a"], Answer(rarity="Common", image_id=1))
    refused(lambda: scanner.desk.resolve(["a"], Answer(rarity="Common", image_id=1)), "already_answered")
    assert scanner.session.counts()["ready"] == 1


def test_one_answer_for_several_is_all_or_none(scanner):
    ask(scanner, "a")
    ask(scanner, "b")
    ask(scanner, "c", "edition", first_edition=value(None))  # its rarity was read
    refused(lambda: scanner.desk.resolve(["a", "b", "c"], Answer(rarity="Common", image_id=1, first_edition=False)), "answers_differ")
    assert scanner.session.counts()["ready"] == 0
    assert len(scanner.desk.resolve(["a", "b"], Answer(rarity="Common", image_id=1))) == 2


def test_skip_discard_and_open_again(scanner):
    ask(scanner)
    scanner.desk.skip("a")
    assert scanner.session.counts()["skipped"] == 1 and not scanner.desk.items("pending")
    scanner.session.clear()
    scanner.desk.reopen("a")
    scanner.desk.discard(["a"])
    assert [i.id for i in scanner.desk.items("discarded")] == ["a"]
    scanner.desk.reopen("a")
    refused(lambda: scanner.desk.reopen("a"), "not_closed")
    assert scanner.session.item("a").state == "needs_review"


def test_search_counts_and_groups(scanner):
    ask(scanner, "a")
    ask(scanner, "b")
    ask(scanner, "c", "no_card", card_id=None, name=None)
    found, counts = scanner.desk.list(question="rarity")
    assert len(found) == 2 and counts["question"] == {"rarity": 2, "card": 1}
    assert not scanner.desk.list(q="trap")[0] and len(scanner.desk.list(q="dragon aaa")[0]) == 2
    first = scanner.desk.groups()[0]
    assert ([item["id"] for item in first["items"]], first["rarities"]) == (["a", "b"], ["Common", "Ultra Rare"])


def test_pictures_of_skipped_questions_stay(scanner):
    ask(scanner, "a")
    ask(scanner, "b")
    scanner.desk.skip("a")
    scanner.desk.discard(["b"])
    assert scanner.session.delete_finished_pictures() == 1
    assert scanner.session.frame("a") and not scanner.session.frame("b")


def test_only_older_questions_with_nothing_open_are_accepted_together(tmp_path):
    queue = ReviewQueueService(str(tmp_path / "review_queue.json"))
    choice = {"card_id": 1, "name": "Test Dragon", "set_code": "AAA-EN001", "rarity": "Common", "image_id": 1, "confidence": 0.97,
              "language": "EN", "first_edition": False}
    read = {"language": 1.0, "edition": 1.0}
    safe = queue.enqueue(candidates=[choice], field_confidences=read, overall_confidence=0.97, reason="low_confidence")
    queue.enqueue(candidates=[choice], overall_confidence=0.97, reason="low_confidence")  # edition and language were not read
    queue.enqueue(candidates=[choice, {**choice, "rarity": "Rare"}], field_confidences=read, overall_confidence=0.97,
                  rarity_candidates=["Common", "Rare"], reason="ambiguous_rarity")
    queue.enqueue(candidates=[{**choice, "confidence": 0.5}], field_confidences=read, overall_confidence=0.5, reason="low_confidence")
    scanner = Scanner(tmp_path, old_queue=lambda: queue)
    scanner.scan(shows(seen("new", reason="rarity")))
    assert [i.id for i in scanner.desk.accept_safe(None, 0.9)] == [f"review-{safe.id}"]
    assert scanner.session.counts()["needs_review"] == 4
