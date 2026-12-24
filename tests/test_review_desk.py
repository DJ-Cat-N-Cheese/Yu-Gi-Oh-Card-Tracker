"""Answers to questions: nothing unclear is accepted silently, nothing is counted twice."""

from types import SimpleNamespace

import pytest

from src.core.utils import language_of_code
from src.services import scan_core
from src.services.review_desk import Answer
from src.services.review_queue import ReviewQueueService
from src.services.scan_session import LikelyPrinting, SessionError
from tests.scan_helpers import Scanner, seen, shows, value

CLEAR = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common", "image_id": 1, "language": "EN", "first_edition": False}


@pytest.fixture
def scanner(tmp_path):
    return Scanner(tmp_path)


def ask(scanner, item_id="a", reason="rarity", began=None, **changes):
    """By default everything but the rarity is certain; artwork is never, because the scanner stopped before it.
    ``began="laid"``: the page saw it being put down, so what may be one more copy is a question and no mark on the first line."""
    if reason == "rarity":
        changes.setdefault("rarity", value(None, options=("Ultra Rare", "Common")))
    scanner.scan(shows(seen(item_id, reason=reason, **changes)), began=began)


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
        said.update(set_code="AAA-001", not_in_catalog=True)  # a code that does not say it either, and the text looked German
        ask(scanner, "a", reason="no_card", card_id=None, name=None, language=value("DE", "suggested", ("DE", "EN")))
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


LETTERS = [("EN", "AAA-DE001", "AAA-EN001"), ("DE", "AAA-EN001", "AAA-DE001"), ("FR", "AAA-EN001", "AAA-FR001"), ("DE", "AAA-FR001", "AAA-DE001"),
           ("EN", "AAA-AE001", "AAA-AE001"), ("DE", "AAA-001", "AAA-DE001"), ("EN", "AAA-001", "AAA-EN001")]


@pytest.mark.parametrize("sure", [True, False])
@pytest.mark.parametrize("language, typed, stored", LETTERS)
def test_a_typed_code_chooses_the_printing_and_never_the_language(scanner, language, typed, stored, sure):
    """K1-01. In the scan list and in Review, also if the person says that the catalog lacks it."""
    if sure and typed == "AAA-001":
        stored = typed  # K3-01: the card really has no letters
    card = dict(set_code=value(f"BBB-{language}007"), language=value(language))
    scanner.scan(shows(seen(**card)))
    ask(scanner, "b", **card)
    (item,) = scanner.session.edit(["a"], scanner.desk.corrected_by_code("a", typed, "Common", image_id=1, not_in_catalog=sure))
    (answered,) = scanner.desk.resolve(["b"], Answer(set_code=typed, rarity="Common", image_id=1, not_in_catalog=sure))
    for one in (item, answered):
        assert (one.set_code, one.language, one.rarity) == (stored, language, "Common")
        assert one.new_printing is (sure and typed in ("AAA-FR001", "AAA-AE001", "AAA-001"))  # K2-01, K2-03: nothing goes into the owner's catalog unasked


@pytest.mark.parametrize("rarity, sure, stored", [("Common", False, None), ("Common", True, "ZZ99-012"), ("Secret Rare", True, "AAA-001")])
def test_a_typed_code_that_the_catalog_lacks_is_added_only_if_the_person_says_so(scanner, rarity, sure, stored):
    """K2-01. No sister in the catalog, or none in this rarity."""
    scanner.scan(shows(seen(**GERMAN)))
    ask(scanner, "b", **GERMAN)
    typed = "AAA-001" if rarity == "Secret Rare" else "ZZ99-012"
    if not sure:
        refused(lambda: scanner.desk.corrected_by_code("a", typed, rarity, image_id=1), "printing_unknown")
        refused(lambda: scanner.desk.resolve(["b"], Answer(set_code=typed, rarity=rarity, image_id=1)), "printing_unknown")
        return
    said = scanner.desk.corrected_by_code("a", typed, rarity, image_id=1, not_in_catalog=True)
    (answered,) = scanner.desk.resolve(["b"], Answer(set_code=typed, rarity=rarity, image_id=1, not_in_catalog=True))
    assert (said["set_code"], said["new_printing"]) == (answered.set_code, answered.new_printing) == (stored, True)
    assert answered.language == "DE"


@pytest.mark.parametrize("language", [value(None), value("DE", "suggested"), value("EN", "suggested")])
def test_a_typed_code_without_letters_says_no_language(scanner, language):
    ask(scanner, reason="set_code", set_code=value(None), language=language)
    said = dict(set_code="AAA-001", rarity="Common", image_id=1, first_edition=False)
    refused(lambda: scanner.desk.resolve(["a"], Answer(**said)), "language_needed")
    (item,) = scanner.desk.resolve(["a"], Answer(**said, language="DE"))
    assert (item.set_code, item.language, item.new_printing) == ("AAA-DE001", "DE", False)


def test_a_code_that_the_catalog_lists_without_letters_stays_as_it_is(scanner):
    from tests import scan_helpers

    cards = scan_helpers.catalog()
    cards["en"][0].card_sets.append(cards["en"][0].card_sets[0].model_copy(update={"set_code": "AAA-001", "variant_id": "old"}))
    scanner.desk.printings._cards = lambda: cards
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("c", **GERMAN)))
    said = scanner.desk.corrected_by_code("a", "AAA-001", "Ultra Rare", image_id=1)
    assert (said["set_code"], said["variant_id"], said["new_printing"]) == ("AAA-001", "old", False)
    refused(lambda: scanner.desk.corrected_by_code("c", "AAA-001", "Ultra Rare", image_id=1), "language_needed")


def test_the_language_that_is_sent_with_a_typed_code_counts(scanner):
    scanner.scan(shows(seen(**GERMAN)))
    ask(scanner, "b", **GERMAN)
    (item,) = scanner.session.edit(["a"], {"language": "EN", **scanner.desk.corrected_by_code("a", "AAA-EN001", "Common", language="EN")})
    (answered,) = scanner.desk.resolve(["b"], Answer(set_code="AAA-EN001", rarity="Common", image_id=1, language="EN"))
    assert [(one.set_code, one.language, one.derived) for one in (item, answered)] == [("AAA-EN001", "EN", ())] * 2


@pytest.mark.parametrize("typed", ["AAA-EN001", "AAA-DE001", "AAA-FR001"])
def test_a_language_the_picture_showed_stays_whatever_code_is_typed(scanner, typed):
    ask(scanner, reason="set_code", set_code=value(None), language=value("DE"))
    (item,) = scanner.desk.resolve(["a"], Answer(rarity="Ultra Rare", image_id=1, first_edition=False, set_code=typed))
    assert (item.set_code, item.language) == ("AAA-DE001", "DE")


GERMAN = dict(set_code=value("AAA-DE001"), language=value("DE"))


def printing(scanner, code, rarity, card_id=1):
    return next(p for p in scanner.desk.printings.of(card_id) if (p.set_code, p.rarity) == (code, rarity))


@pytest.mark.parametrize("code, rarity, card_id, written", [("AAA-EN001", "Common", 1, "AAA-DE001"), ("BBB-EN007", "Rare", 1, "BBB-DE007"),
                                                            ("AAA-EN002", "Common", 2, "AAA-DE002")])
def test_a_german_card_stays_german_when_only_its_printing_is_corrected(scanner, code, rarity, card_id, written):
    """The catalog names the printings by their English codes. Language, edition, condition and place of the card stay."""
    scanner.scan(shows(seen(**GERMAN, first_edition=value(True))))
    before = scanner.session.edit(["a"], {"condition": "Played", "storage": "Binder", "position": "P1"})[0]
    (item,) = scanner.session.edit(["a"], scanner.desk.corrected("a", printing(scanner, code, rarity, card_id).id, card_id))
    assert (item.set_code, item.rarity, item.card_id, item.language) == (written, rarity, card_id, "DE")
    kept = ("first_edition", "condition", "storage", "position", "derived", "state")
    assert [getattr(item, name) for name in kept] == [getattr(before, name) for name in kept] and item.condition == "Played"
    assert item.variant_id is None and not item.new_printing  # the English one of the catalog is another variant


@pytest.mark.parametrize("by_id", [True, False])
@pytest.mark.parametrize("code, rarity, image, written", [("AAA-EN001", "Common", 1, "AAA-DE001"), ("BBB-EN007", "Rare", 11, "BBB-DE007")])
def test_a_german_card_stays_german_when_only_its_printing_is_answered(scanner, by_id, code, rarity, image, written):
    ask(scanner, **GERMAN)
    wanted = next(p for p in scanner.desk.printings.of(1) if (p.set_code, p.rarity, p.image_id) == (code, rarity, image))
    (item,) = scanner.desk.resolve(["a"], Answer(choice_id=wanted.id) if by_id else Answer(set_code=code, rarity=rarity, image_id=image))
    assert (item.state, item.set_code, item.rarity, item.image_id, item.language) == ("ready", written, rarity, image, "DE")
    assert (item.derived, item.new_printing) == ((), False)


def test_another_language_is_said_not_concluded_from_the_catalog(scanner):
    scanner.scan(shows(seen(**GERMAN)))
    english = printing(scanner, "AAA-EN001", "Common").id
    for language, code in (("IT", "AAA-IT001"), ("EN", "AAA-EN001")):
        (item,) = scanner.session.edit(["a"], {"language": language, **scanner.desk.corrected("a", english, language=language)})
        assert (item.set_code, item.language) == (code, language)


def test_a_printing_that_does_not_exist_in_the_language_of_the_card_is_asked_about(scanner):
    from tests import scan_helpers

    cards = scan_helpers.catalog()
    cards["en"][0].card_sets.append(cards["en"][0].card_sets[0].model_copy(update={"set_code": "CCC-001", "variant_id": "old"}))
    scanner.desk.printings._cards = lambda: cards
    scanner.scan(shows(seen(**GERMAN)))
    ask(scanner, "b", **GERMAN)
    old = printing(scanner, "CCC-001", "Ultra Rare").id
    for error in (refused(lambda: scanner.desk.corrected("a", old), "language_needed"), refused(lambda: scanner.desk.resolve(["b"], Answer(choice_id=old)), "language_needed")):
        assert error.current["code_language"] == "EN"
    assert scanner.session.edit(["a"], {"language": "EN", **scanner.desk.corrected("a", old, language="EN")})[0].set_code == "CCC-001"
    assert scanner.desk.resolve(["b"], Answer(choice_id=old, language="EN"))[0].language == "EN"


def test_a_card_that_only_looks_german_is_asked_about_and_the_answer_writes_its_code(scanner):
    ask(scanner, reason="set_code", set_code=value(None), language=value("DE", "suggested"))
    choice = printing(scanner, "AAA-EN001", "Common").id
    assert refused(lambda: scanner.desk.resolve(["a"], Answer(choice_id=choice)), "language_needed").current["code_language"] == "DE"
    (item,) = scanner.desk.resolve(["a"], Answer(choice_id=choice, language="DE"))
    assert (item.set_code, item.language) == ("AAA-DE001", "DE")


def test_the_german_printing_of_the_catalog_is_taken_if_there_is_one(scanner):
    from tests import scan_helpers

    cards = scan_helpers.catalog()
    cards["en"][0].card_sets.append(cards["en"][0].card_sets[1].model_copy(update={"set_code": "AAA-DE001", "variant_id": "german"}))
    scanner.desk.printings._cards = lambda: cards
    scanner.scan(shows(seen(**GERMAN)))
    assert scanner.desk.corrected("a", printing(scanner, "AAA-EN001", "Common").id)["variant_id"] == "german"


@pytest.mark.parametrize("region,language", [("DE", "DE"), ("FR", "FR"), ("IT", "IT"), ("SP", "ES"), ("PT", "PT"), ("JP", "JP"), ("KR", "KR")])
def test_every_region_in_a_typed_code_says_the_language_if_none_is_known(scanner, region, language):
    ask(scanner, reason="set_code", set_code=value(None), language=value(None))
    answer = Answer(set_code=f"AAA-{region}001", rarity="Ultra Rare", image_id=1, first_edition=False)
    (answered,) = scanner.desk.resolve(["a"], answer)
    assert (answered.language, answered.derived) == (language, ("language",))


def test_an_open_language_follows_from_the_code_that_was_read(scanner):
    ask(scanner, set_code=value("AAA-DE001"), language=value(None))
    item = scanner.session.item("a")
    assert "language" in item.open_parts and scanner.desk.offered(item, None)["language"] == "DE"
    (answered,) = scanner.desk.resolve(["a"], Answer(rarity="Common", image_id=1))
    assert (answered.language, answered.derived) == ("DE", ("language",))


def test_text_that_only_looks_like_another_language_is_asked_about_with_that_one_first(scanner):
    ask(scanner, reason="set_code", set_code=value(None), language=value("DE", "suggested"))
    error = refused(lambda: scanner.desk.resolve(["a"], Answer(rarity="Ultra Rare", image_id=1, first_edition=False, set_code="AAA-FR001")), "language_needed")
    assert error.current["code_language"] == "DE"


@pytest.mark.parametrize("code,language", [("AAA-DE001", "EN"), ("AAA-DE001", "FR"), ("AAA-EN001", "DE"), ("AAA-JP001", "EN")])
def test_a_card_never_has_a_code_that_excludes_its_language(scanner, code, language):
    ask(scanner)
    (item,) = scanner.desk.resolve(["a"], Answer(**{**CLEAR, "set_code": code, "language": language}, not_in_catalog=True))
    assert (item.set_code, item.language) == (f"AAA-{language}001", language)  # the language is said, the code only chooses the printing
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
    ask(scanner, "b", "same_card", repeats="a", began="laid")
    ask(scanner, "c", "same_card", repeats="a", began="laid")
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


def test_discard_and_open_again_and_the_old_skip_changes_nothing(scanner):
    ask(scanner)
    before = scanner.session.item("a")
    assert scanner.desk.skip("a") == before == scanner.session.item("a")
    assert scanner.session.counts()["skipped"] == 0 and [i.id for i in scanner.desk.items("pending")] == ["a"]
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


def test_pictures_of_open_questions_stay(scanner):
    ask(scanner, "a")
    ask(scanner, "b")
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


# --------------------------------------------------------------------------- what the scanner thinks likely
def likely(code, rarity, image=1, read=False):
    return LikelyPrinting(set_code=code, rarity=rarity, image_id=image, read=read)


def proposal(**changes):
    return SimpleNamespace(**{**dict(set_code="AAA-EN001", rarity="Common", language="EN", first_edition=True, card_id=1, image_id=1, variant_id=None,
                                     exists=True, complete=True), **changes})


def put(scanner, item_id="a", likely=(), proposal=None, **changes):
    """As the scanner reports it, with the parts its interface does not have yet."""
    core = scanner.session.core
    read = core.read

    def with_more(picture, meta):
        reading = read(picture, meta)
        cards = []
        for card in reading.cards:
            object.__setattr__(card, "likely", likely)
            object.__setattr__(card, "proposal", proposal)
            cards.append(card)
        return reading

    core.read = with_more
    try:
        ask(scanner, item_id, **changes)
    finally:
        core.read = read
    return scanner.session.item(item_id)


OPEN_CODE = dict(reason="set_code", set_code=value(None), rarity=value(None), first_edition=value(None))


def test_the_likely_printings_come_first_and_none_is_chosen(scanner):
    item = put(scanner, likely=(likely("BBB-EN007", "Rare", 11, True), likely("AAA-EN001", "Common")), **OPEN_CODE)
    choices, best = scanner.desk.choices(item)
    assert [(c.set_code, c.rarity, c.image_id) for c in choices[:2]] == [("BBB-EN007", "Rare", 11), ("AAA-EN001", "Common", 1)]
    assert len(choices) == 4 and best is None and scanner.desk.likely(item) == [c.id for c in choices[:2]]
    refused(lambda: scanner.desk.resolve(["a"], Answer(choice_id=choices[0].id)), "edition_needed")


def test_every_rarity_of_the_read_code_comes_before_other_codes(scanner):
    item = put(scanner, likely=(likely("AAA-EN001", "Common", read=True), likely("BBB-EN007", "Rare", 11)), **OPEN_CODE)
    choices, best = scanner.desk.choices(item)
    first = scanner.desk.likely(item)
    assert [(c.set_code, c.rarity, c.image_id) for c in choices if c.id in first] == [("AAA-EN001", "Common", 1), ("AAA-EN001", "Ultra Rare", 1), ("BBB-EN007", "Rare", 11)]
    assert first == [c.id for c in choices[:3]] and best is None


@pytest.mark.parametrize("read, asks", [(value("EN", "suggested"), False), (value(None), False), (value("DE", "suggested", ("DE",)), True), (value("EN", "suggested", ("EN", "DE")), True),
                                        (value("DE", "certain"), True)])
def test_a_chosen_code_without_a_region_is_english_unless_the_text_says_something_else(scanner, monkeypatch, read, asks):
    from tests import scan_helpers

    old = scan_helpers.catalog()
    old["en"][0].card_sets.append(old["en"][0].card_sets[0].model_copy(update={"set_code": "AAA-001", "variant_id": "old"}))
    scanner.desk.printings._cards = lambda: old
    put(scanner, likely=(likely("AAA-EN001", "Common", read=True),), **{**OPEN_CODE, "language": read})
    said = Answer(card_id=1, set_code="AAA-001", rarity="Ultra Rare", image_id=1, first_edition=False)
    if asks:  # a German card has no such code, also if its text was read for certain
        refused(lambda: scanner.desk.resolve(["a"], said), "language_needed")
    else:
        (done,) = scanner.desk.resolve(["a"], said)
        assert (done.language, done.derived) == ("EN", ("language",))


@pytest.mark.parametrize("read", [False, True])
def test_the_other_rarities_of_a_code_that_is_only_supposed_are_shown_too(scanner, read):
    """N1-09. If no code was read, the page shows the first twelve."""
    item = put(scanner, likely=(likely("BBB-EN007", "Rare", 11, read=read),), proposal=proposal(), **OPEN_CODE)
    choices = scanner.desk.choices(item)[0]
    assert [(c.set_code, c.rarity) for c in choices[:3]] == [("AAA-EN001", "Common"), ("AAA-EN001", "Ultra Rare"), ("BBB-EN007", "Rare")]
    assert scanner.desk.likely(item) == ([c.id for c in choices[:3]] if read else [])


def test_an_order_without_a_read_code_says_nothing(scanner):
    item = put(scanner, likely=(likely("AAA-EN001", "Common"),), **OPEN_CODE)
    assert scanner.desk.likely(item) == []


def test_a_complete_proposal_is_one_press_and_still_a_press(scanner):
    item = put(scanner, proposal=proposal(), **OPEN_CODE)
    _, best = scanner.desk.choices(item)
    offered = scanner.desk.offered(item, best)
    assert item.state == "needs_review" and offered == {"language": "EN", "first_edition": True, "complete": True}
    (done,) = scanner.desk.resolve(["a"], Answer(choice_id=best.id, language=offered["language"], first_edition=offered["first_edition"]))
    assert (done.state, done.rarity, done.first_edition) == ("ready", "Common", True)


@pytest.mark.parametrize("wrong", [dict(complete=False), dict(exists=False), dict(card_id=2), dict(first_edition=None), dict(rarity="Secret Rare"),
                                   dict(set_code="AAA-DE001")])
def test_half_a_proposal_or_a_wrong_one_is_none(scanner, wrong):
    item = put(scanner, proposal=proposal(**wrong), **OPEN_CODE)
    best = scanner.desk.choices(item)[1]
    assert best is None and not scanner.desk.offered(item, best)["complete"]


def test_a_proposal_never_contradicts_what_was_read_or_said(scanner):
    assert put(scanner, "a", proposal=proposal(rarity="Ultra Rare"), rarity=value("Common"), reason="edition", first_edition=value(None)).proposal is None
    scanner.session.update_settings({"same_for_all": {"first_edition": False}})
    assert put(scanner, "b", proposal=proposal(), **OPEN_CODE).proposal is None


def test_one_more_copy_says_only_that(scanner):
    scanner.scan(shows(seen("a")))
    ask(scanner, "b", "same_card", repeats="a", began="laid")
    ask(scanner, "c", "rarity", repeats="a", began="laid")
    revisions = {i: scanner.session.item(i).revision for i in "bc"}
    refused(lambda: scanner.desk.one_more(["b"], {"b": 99}), "item_changed")
    refused(lambda: scanner.desk.one_more(["a"]), "no_question")
    assert [(i.state, i.question) for i in scanner.desk.one_more(["b", "c"], revisions)] == [("ready", "possible_copy"), ("needs_review", "rarity")]
    scanner.scan(shows(seen("c", reason="rarity", rarity=value(None), repeats="a")))
    assert scanner.session.item("c").question == "rarity", "the scanner had not heard it yet"
    refused(lambda: scanner.desk.one_more(["c"]), "no_question")


def test_one_more_copy_can_be_undone(scanner):
    ask(scanner, "b", "same_card", repeats="a")
    scanner.desk.one_more(["b"])
    scanner.session.undo(scope="review")
    assert (scanner.session.item("b").state, scanner.session.item("b").question) == ("needs_review", "possible_copy")


@pytest.mark.parametrize("late", [False, True, "again"])
def test_one_more_copy_can_be_undone_after_the_scanner_answered(scanner, late):
    card = scan_core._card(seen("b"))
    scanner.session.core.confirm_copy = lambda _item_id: True if late else card
    scanner.scan(shows(seen("a")))
    ask(scanner, "b", "rarity", repeats="a", language=value("EN"), began="laid")
    scanner.desk.one_more(["b"])
    step = scanner.session.undo_list()[0]["id"]
    scanner.work()
    if late == "again":  # the same card once more, as the next picture shows it
        scanner.scan(shows(seen("b", reason="same_card", repeats="a")))
    elif late:
        scanner.session.core.on_item(card)
        scanner.work()
    assert scanner.session.item("b").state == "ready"
    scanner.session.undo(step)
    now = scanner.session.item("b")
    assert (now.state, now.question, now.copy_of, now.is_copy, now.rarity) == ("needs_review", "possible_copy", "a", False, "Ultra Rare")
    scanner.desk.one_more(["b"])  # and it can be said again
    assert scanner.session.item("b").state == "ready"


def test_a_copy_that_was_still_being_read_is_a_question_after_undo(scanner):
    scanner.scan(shows(seen("a")))
    scanner.scan(shows(seen("b", reason="rarity", rarity=value(None), repeats="a"), more=True), began="laid")
    assert scanner.session.item("b").state == "reading"
    scanner.desk.one_more(["b"]) if scanner.session.item("b").asked else scanner.session.confirm_copies(["b"])
    step = scanner.session.undo_list()[0]["id"]
    scanner.session.settle()
    scanner.session.undo(step)
    assert (scanner.session.item("b").state, scanner.session.item("b").question) == ("needs_review", "possible_copy")


def confirmed(scanner, answer):
    told = []
    scanner.session.core.confirm_copy = lambda item_id: (told.append(item_id), answer)[1]
    ask(scanner, "b", "rarity", repeats="a")
    scanner.desk.one_more(["b"])
    scanner.work()
    assert told == ["b"]


def test_what_the_scanner_finds_out_after_that_counts(scanner):
    confirmed(scanner, scan_core._card(seen("b")))
    assert (scanner.session.item("b").state, scanner.session.item("b").rarity) == ("ready", "Ultra Rare")


@pytest.mark.parametrize("what", ["nothing", "answered", "removed", "saved", "unknown"])
def test_a_card_that_follows_later_changes_only_itself_and_nothing_a_person_did(scanner, what):
    confirmed(scanner, True)
    ask(scanner, "z")
    session = scanner.session
    if what == "answered":
        scanner.desk.resolve(["b"], Answer(rarity="Common", image_id=1))
    elif what == "removed":
        session.remove(["b"])
    elif what == "saved":
        scanner.desk.resolve(["b"], Answer(rarity="Common", image_id=1))
        session.mark_saved(["b"], "op", "test.json")
    before, order = {i.id: i for i in session.state.items.values()}, len(session.state.items)
    session.core.on_item(scan_core._card(seen("new" if what == "unknown" else "b", rarity=value("Ultra Rare"))))
    scanner.work()
    after = session.state.items
    assert len(after) == order and after["z"] == before["z"]
    if what == "nothing":
        assert (after["b"].state, after["b"].rarity) == ("ready", "Ultra Rare")
    else:
        assert after["b"] == before["b"]


def test_a_scanned_card_can_get_any_set_code_and_rarity(scanner):
    scanner.scan(shows(seen("a")))
    refused(lambda: scanner.desk.corrected_by_code("a", "AAA-EN001", "Secret Rare"), "printing_unknown")
    refused(lambda: scanner.desk.corrected_by_code("a", "lobe001", "Rare", not_in_catalog=True), "set_code_unclear")
    said = scanner.desk.corrected_by_code("a", "aaa en009", "Secret Rare", image_id=1, not_in_catalog=True)
    assert (said["set_code"], said["rarity"], said["new_printing"]) == ("AAA-EN009", "Secret Rare", True) and "language" not in said
    assert not scanner.desk.corrected_by_code("a", "AAA-EN001", "common", image_id=1)["new_printing"]
