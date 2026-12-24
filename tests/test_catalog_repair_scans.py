"""The card database corrects a printing, or takes that back, while cards with it wait on the scan list.
All cards are invented."""

import json

import pytest

from src.core import persistence
from src.core.utils import generate_variant_id
from src.services import printing_moves
from src.services.scan_session import LikelyPrinting, NewPrinting, Proposal, ScanItem, SessionState, UndoEntry
from tests.scan_helpers import Scanner, seen, shows, value
from tests.test_catalog_auto import env  # noqa: F401 (fixtures)
from tests.test_catalog_base import run
from tests.test_catalog_by_hand import swapped  # noqa: F401
from tests.test_catalog_repair import _lists, _regions, _stack, _update_only, world  # noqa: F401
from tests.test_catalog_repair_ledger import OLD, REAL, RIGHT, WRONG, fix, shop, start, undo  # noqa: F401

CERTAIN = ("printing", "rarity", "language", "edition", "artwork")
WAS = dict(state="ready", card_id=1, name="First Dragon", set_code=WRONG[0], rarity=WRONG[1], variant_id=OLD, image_id=1, language="DE", certain=CERTAIN, source="camera")
IS = {**WAS, "set_code": REAL[0], "rarity": REAL[1], "variant_id": RIGHT}
OPEN = {**WAS, "state": "needs_review", "question": "printing", "set_code": None, "rarity": None, "variant_id": None, "certain": ()}
HOW = pytest.mark.parametrize("how", ["open", "only its file"])
FIRST = pytest.mark.parametrize("first", ["scan", "repair"])

# Fields that never name a printing of the catalog. ``read_code``: what is printed on the card, whatever the catalog says.
NO_PRINTING = {
    "id", "order", "revision", "person_revision", "created_at", "changed_at", "state", "source", "name", "language", "first_edition", "condition",
    "storage", "position", "quantity", "certain", "question", "note", "for_all", "device", "laid_at", "laid_clearly", "unseen", "slot_due", "slot_shown",
    "derived", "read_code", "code_of_another", "looks_first", "looks_other", "evidence", "other_languages", "copy_of", "is_copy", "seen_again", "asked",
    "skipped", "edited", "review_entry", "from_import", "operation_id", "collection", "new_printing", "pictures_due", "taken_again", "leaving",
    "picture_problem", "picture_note", "product", "product_pack", "product_order", "product_note", "filed", "corrected", "scan_of"}
NO_PRINTING_IN_SESSION = {"version", "revision", "order", "settings", "captures", "results", "gone", "joined", "last_seen", "laid", "cleared", "taken_over",
                          "older_held", "kept_files", "hide_scans"}
NO_PRINTING_IN_STEP = {"id", "at", "scope", "summary", "after", "captures", "by_scanner", "slot", "same", "device", "operation_id", "about"}


@pytest.fixture
def scanner(shop, monkeypatch):  # noqa: F811
    it = Scanner(shop.data)
    monkeypatch.setattr(persistence, "locks_before_moving", [lambda: it.session.lock])  # as scanning.py does
    return it


def scanned(scanner, **lines):
    with scanner.session.change("Scanned", by_person=False) as draft:
        for name, fields in lines.items():
            draft.add(name, **fields)


def restart(scanner, how):
    if how != "open":
        scanner.start()


def lines(scanner):
    return [(i.id, i.state, i.question, i.set_code, i.rarity, i.variant_id, i.seen_again) for i in scanner.items() if i.state != "removed"]


def take_off(scanner, way):
    scanner.session.remove([i.id for i in scanner.items()]) if way == "remove" else getattr(scanner.session, way)()


def both_undone(shop, scanner, first):  # noqa: F811
    for step in ("scan", "repair") if first == "scan" else ("repair", "scan"):
        scanner.session.undo(scope="scan") if step == "scan" else undo(shop)


def no_wrong_name(scanner):
    """Nothing in the whole session names the wrong printing, but what it takes to undo that."""
    state = scanner.session.state.model_dump(mode="json")
    for _, line in printing_moves.scan_lines(state):
        line["corrected"] = {}
    return WRONG[0] not in json.dumps(state) and OLD not in json.dumps(state)


@HOW
def test_a_line_seen_again_stays_one_line(shop, scanner, how):  # noqa: F811
    with scanner.session.change("Scanned", by_person=False) as draft:
        line, read = draft.add("one", **WAS), draft.add("again", **WAS)
        del draft.state.items["again"]
        draft.see_again(line, read)
    before = lines(scanner)
    restart(scanner, how)
    fix(shop)
    with scanner.session.change(by_person=False) as draft:  # the scanner says more about it
        draft.follow_scanner(draft.state.items["one"], laid_clearly=True)
    assert lines(scanner) == [("one", "ready", None, *REAL, RIGHT, ("again",))] and no_wrong_name(scanner)
    undo(shop)
    assert lines(scanner) == before == [("one", "ready", None, *WRONG, OLD, ("again",))]


@HOW
@pytest.mark.parametrize("two", ["the right one", "a question"])
@pytest.mark.parametrize("between", [False, True])
def test_two_lines_that_become_one_printing_stay_two_cards(shop, scanner, how, two, between):  # noqa: F811
    """Neither the correction, nor what comes after it, joins them or asks about them."""
    other = {**WAS, "card_id": 2, "name": "Second Dragon", "set_code": "ABC-EN001", "rarity": "Rare", "variant_id": "b" * 32}
    asked = {**IS, "state": "needs_review", "question": "edition", "certain": ("printing", "rarity", "language", "artwork")}
    scanned(scanner, one=WAS, **({"other": other} if between else {}), two=asked if two == "a question" else IS)
    before = lines(scanner)
    restart(scanner, how)
    fix(shop)
    after = [(name, state, question, *REAL, RIGHT, ()) if name == "one" else (name, state, question, *rest) for name, state, question, *rest in before]
    assert lines(scanner) == [tuple(line) for line in after]
    if two == "a question":
        with scanner.session.change("Answered", undo="scan") as draft:
            draft.change(draft.state.items["two"], state="ready", question=None, first_edition=True, certain=CERTAIN)
        assert [line[1:3] for line in lines(scanner) if line[0] in ("one", "two")] == [("ready", None)] * 2
        scanner.session.undo(scope="scan")
    scanner.session.delete_all()
    restart(scanner, how)
    scanner.session.undo(scope="scan")
    assert lines(scanner) == [tuple(line) for line in after]
    undo(shop)
    assert lines(scanner) == before


@HOW
def test_two_lines_that_become_one_printing_while_they_are_off_the_list(shop, scanner, how):  # noqa: F811
    scanned(scanner, one=WAS, two=IS)
    scanner.session.delete_all()
    restart(scanner, how)
    fix(shop)
    scanner.session.undo(scope="scan")
    assert lines(scanner) == [(name, "ready", None, *REAL, RIGHT, ()) for name in ("one", "two")]


def test_the_next_card_after_a_correction_is_asked_about_as_ever(shop, scanner):  # noqa: F811
    scanned(scanner, one=WAS, two=IS)
    fix(shop)
    with scanner.session.change("Typed") as draft:
        draft.add("three", **IS)
    assert [line[:3] for line in lines(scanner)] == [("one", "ready", None), ("two", "ready", None), ("three", "needs_review", "possible_copy")]


@HOW
@FIRST
@pytest.mark.parametrize("way", ["clear", "remove", "delete_all"])
def test_both_undone_in_either_order(shop, scanner, how, first, way):  # noqa: F811
    """Corrected, then taken off the list."""
    scanned(scanner, one=WAS, two=IS)
    before = lines(scanner)
    fix(shop)
    take_off(scanner, way)
    assert lines(scanner) == []
    restart(scanner, how)
    both_undone(shop, scanner, first)
    assert lines(scanner) == before
    assert not any(item.corrected for item in scanner.items())


@HOW
@FIRST
@pytest.mark.parametrize("was, now", [(WAS, IS), (IS, WAS)])
def test_a_printing_that_a_person_changed_before_the_correction(shop, scanner, how, first, was, now):  # noqa: F811
    """What was right already is not made wrong when the correction is undone."""
    scanned(scanner, one=was)
    with scanner.session.change("Changed", undo="scan") as draft:
        draft.change(draft.state.items["one"], **now)
    restart(scanner, how)
    fix(shop)
    assert no_wrong_name(scanner)
    both_undone(shop, scanner, first)
    assert lines(scanner) == [("one", "ready", None, was["set_code"], was["rarity"], was["variant_id"], ())]


@HOW
def test_an_open_question_about_one_more_copy_follows(shop, scanner, how):  # noqa: F811
    scanned(scanner, one=WAS, two={**WAS, "state": "needs_review", "question": "possible_copy", "copy_of": "one", "asked": True})
    restart(scanner, how)
    fix(shop)
    assert [line[:6] for line in lines(scanner)] == [("one", "ready", None, *REAL, RIGHT), ("two", "needs_review", "possible_copy", *REAL, RIGHT)]


@HOW
def test_everything_in_a_session_that_can_name_a_printing_follows(shop, scanner, how):  # noqa: F811
    """A new field has to be entered here, or in one of the lists above if it never names a printing."""
    wrong = dict(set_code=WRONG[0], rarity=WRONG[1], image_id=1, variant_id=OLD)
    filled = {**wrong, "card_id": 1, "codes": (WRONG[0], "ABC-EN001", REAL[0]), "rarities": ("Common", WRONG[1]),
              "likely": (LikelyPrinting(**wrong, read=True), LikelyPrinting(set_code=WRONG[0], rarity=WRONG[1])),
              "proposal": Proposal(**wrong, language="DE", first_edition=True)}
    assert filled.keys() | NO_PRINTING == set(ScanItem.model_fields) and not filled.keys() & NO_PRINTING
    assert {"items", "hidden", "undo", "new_printings"} | NO_PRINTING_IN_SESSION == set(SessionState.model_fields)
    assert {"before", "saved_from"} | NO_PRINTING_IN_STEP == set(UndoEntry.model_fields)
    line = {**OPEN, **filled}
    with scanner.session.change("Scanned", by_person=False) as draft:
        one, read = draft.add("one", **line), draft.add("again", **line)
        del draft.state.items["again"]
        draft.see_again(one, read)
        draft.state.new_printings.append(NewPrinting(operation_id="op", card_id=1, set_code=WRONG[0], rarity=WRONG[1], image_id=1))
    with scanner.session.change("Changed", undo="scan") as draft:
        draft.change(draft.state.items["one"], condition="Played")
        draft.state.undo.append(UndoEntry(id="filed", at=draft.now, scope="scan", summary="", before={}, after={}, slot=(draft.state.settings.auto_slot,) * 2,
                                          saved_from={"one": ScanItem.model_validate(line | {"id": "one", "order": 1, "created_at": "", "changed_at": ""})}))
    before = [i.model_dump(include=set(filled)) for i in scanner.items()]
    restart(scanner, how)
    fix(shop)
    assert no_wrong_name(scanner)
    now = scanner.items()[0]
    assert now.codes == (REAL[0], "ABC-EN001") and [one.read for one in now.likely] == [True, False]
    undo(shop)
    assert [i.model_dump(include=set(filled)) for i in scanner.items()] == before


@HOW
@pytest.mark.parametrize("with_id", [True, False])
def test_only_the_name_of_the_rarity_changes(shop, scanner, how, with_id):  # noqa: F811
    """Also where the artwork is still open, so that the line has no printing of the catalog yet."""
    _lists(shop, *_regions((60, 61), ("Gold Rare",)))
    shop.own(_stack("GAM-DE060", "Common", 3, vid=OLD))
    shop.go()
    right = generate_variant_id(1, "GAM-DE060", "Gold Rare", 1)
    line = {**WAS, "set_code": "GAM-DE060", "rarity": "Common", "rarities": ("Common", "Rare")}
    if not with_id:
        line.update(state="needs_review", question="artwork", image_id=None, variant_id=None, certain=("printing", "rarity"))
    scanned(scanner, one=line, two={**line, "card_id": 2})
    restart(scanner, how)
    before = scanner.items()
    fix(shop)
    now, other = scanner.items()
    assert (now.set_code, now.rarity, now.variant_id, now.rarities) == ("GAM-DE060", "Gold Rare", right if with_id else None, ("Gold Rare", "Rare"))
    assert (now.state, now.question) == (line["state"], line.get("question")) and other == before[1]
    undo(shop)
    assert (scanner.items()[0].rarity, scanner.items()[0].rarities) == ("Common", ("Common", "Rare"))


@HOW
@FIRST
def test_a_printing_that_belongs_to_another_card(swapped, monkeypatch, how, first):  # noqa: F811
    swapped.own_named(_stack("GAM-DE060", "Super Rare", 3))
    _update_only(swapped, monkeypatch)
    shop = start(swapped)  # noqa: F811
    scanner = Scanner(shop.data)
    monkeypatch.setattr(persistence, "locks_before_moving", [lambda: scanner.session.lock])
    ids = [generate_variant_id(n, "GAM-DE060", "Super Rare", n) for n in (1, 2)]
    scanned(scanner, one={**WAS, "name": swapped.names[1], "set_code": "GAM-DE060", "rarity": "Super Rare", "variant_id": ids[0]})

    def named():
        return [(i.card_id, i.name, i.set_code, i.image_id, i.variant_id) for i in scanner.items() if i.state == "ready"]

    before = named()
    restart(scanner, how)
    run(shop.repair.run(["en"]))
    assert named() == [(2, swapped.names[1], "GAM-DE060", 2, ids[1])]
    scanner.session.delete_all()
    both_undone(shop, scanner, first)
    assert named() == before == [(1, swapped.names[1], "GAM-DE060", 1, ids[0])]


@pytest.mark.parametrize("undone", [False, True])
@pytest.mark.parametrize("neighbour", [False, True])
def test_a_picture_that_is_being_read_meanwhile(shop, scanner, undone, neighbour):  # noqa: F811
    """The scanner still answers with the printing of before; its next answer is one of today."""
    wrong = dict(card_id=1, name="First Dragon", set_code=value(WRONG[0]), rarity=value(WRONG[1]), variant_id=OLD, language=value("DE"))
    if neighbour:
        scanned(scanner, before={**WAS, "first_edition": False})

    def corrected_meanwhile(_meta):
        fix(shop)
        if undone:
            undo(shop)
        return shows(seen("a", **wrong))

    scanner.scan(corrected_meanwhile)
    now = (*WRONG, OLD) if undone else (*REAL, RIGHT)
    assert [line[3:6] for line in lines(scanner)] == [now] and scanner.session.state.captures == {}
    if neighbour:  # seen again, as without a correction
        assert lines(scanner)[0][6] == ("a",)
    if not undone:
        scanner.scan(shows(seen("b", **wrong)))
        assert lines(scanner)[-1][3:6] == (*WRONG, OLD)


def test_a_correction_that_was_begun_twice_is_undone_as_one():
    moves, places = printing_moves.Moves([printing_moves.Move(1, OLD, RIGHT, *REAL, *WRONG)]), []
    line = {"id": "one", "state": "ready", "card_id": 1, "set_code": WRONG[0], "rarity": WRONG[1], "variant_id": OLD}
    session = {"items": {"one": dict(line)}}
    assert printing_moves.scans_follow(session, moves, "a", places) and not printing_moves.scans_follow(session, moves, "a", places)
    assert session["items"]["one"]["variant_id"] == RIGHT and not printing_moves.scans_back(session, places, "b")
    assert printing_moves.scans_back(session, places, "a") and session["items"]["one"] == {**line, "corrected": {}}
