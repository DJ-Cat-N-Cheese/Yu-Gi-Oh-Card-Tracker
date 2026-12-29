"""The card database corrects a printing, or takes that back, while cards with it wait on the scan list.
All cards are invented."""

import json
import random

import pytest

from src.core import persistence
from src.core.utils import generate_variant_id
from src.services import printing_moves
from src.services.ledger.service import ConflictError
from src.services.operations import Parts
from src.services.review_desk import Answer
from src.services.scan_saving import ScanSaver
from src.services.scan_session import LikelyPrinting, NewPrinting, PictureKept, Proposal, ScanItem, SessionState, StorageReturn, UndoEntry
from tests.scan_helpers import Scanner, seen, shows, value
from tests.test_catalog_auto import env  # noqa: F401 (fixtures)
from tests.test_catalog_base import run
from tests.test_catalog_by_hand import swapped  # noqa: F401
from tests.test_catalog_repair import _lists, _regions, _stack, _update_only, world  # noqa: F401
from tests.test_catalog_repair_ledger import OLD, REAL, RIGHT, WRONG, fix, owned, shop, start, undo  # noqa: F401

CERTAIN = ("printing", "rarity", "language", "edition", "artwork")
WAS = dict(state="ready", card_id=1, name="First Dragon", set_code=WRONG[0], rarity=WRONG[1], variant_id=OLD, image_id=1, language="DE", certain=CERTAIN, source="camera")
IS = {**WAS, "set_code": REAL[0], "rarity": REAL[1], "variant_id": RIGHT}
OPEN = {**WAS, "state": "needs_review", "question": "printing", "set_code": None, "rarity": None, "variant_id": None, "certain": ()}
HOW = pytest.mark.parametrize("how", ["open", "only its file"])
FIRST = pytest.mark.parametrize("first", ["scan", "repair"])

# Fields that never name a printing of the catalog. ``read_code``: what is printed on the card, whatever the catalog says.
NO_PRINTING = {
    "id", "order", "revision", "person_revision", "created_at", "changed_at", "state", "source", "name", "language", "first_edition", "condition",
    "storage", "storage_choice", "position", "quantity", "certain", "question", "note", "for_all", "device", "laid_at", "laid_clearly", "unseen", "slot_due", "slot_shown",
    "derived", "read_code", "code_of_another", "looks_first", "looks_other", "evidence", "other_languages", "copy_of", "is_copy", "seen_again", "asked",
    "skipped", "edited", "review_entry", "from_import", "operation_id", "collection", "new_printing", "pictures_due", "taken_again", "leaving",
    "picture_problem", "picture_note", "product", "product_pack", "product_order", "product_note", "filed", "corrected", "scan_of"}
NO_PRINTING_IN_SESSION = {"version", "revision", "order", "settings", "captures", "results", "gone", "joined", "last_seen", "laid", "cleared", "taken_over",
                          "older_held", "kept_files", "hide_scans", "storage_returns"}
NO_PRINTING_IN_STEP = {"id", "at", "scope", "summary", "after", "captures", "by_scanner", "slot", "same", "device", "operation_id", "about", "named", "final"}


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
    assert set(LikelyPrinting.model_fields) == {*wrong, "read"} and set(Proposal.model_fields) == {*wrong, "read", "language", "first_edition"}
    assert set(NewPrinting.model_fields) == {"operation_id", "card_id", "set_code", "rarity", "image_id"}
    assert set(StorageReturn.model_fields) == {"names", "only"}
    pending = StorageReturn(names=[("Box", "Binder")])
    line = {**OPEN, **filled, "storage": "Box", "storage_choice": 1}
    with scanner.session.change("Scanned", by_person=False) as draft:
        draft.state.settings.collection = "merged.json"
        draft.state.settings.before_merge = "source.json"
        draft.state.storage_returns.append(pending.model_copy(deep=True))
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
    assert now.storage_choice == 1 and scanner.session.state.storage_returns == [pending]
    assert now.codes == (REAL[0], "ABC-EN001") and [one.read for one in now.likely] == [True, False]
    undo(shop)
    assert [i.model_dump(include=set(filled)) for i in scanner.items()] == before
    assert scanner.items()[0].storage_choice == 1 and scanner.session.state.storage_returns == [pending]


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


ARTWORK = {**WAS, "state": "needs_review", "question": "artwork", "image_id": None, "variant_id": None, "certain": ("printing", "rarity", "language", "edition")}


@HOW
@FIRST
def test_a_line_that_is_completed_after_the_correction_stays_whole(shop, scanner, how, first):  # noqa: F811
    """The artwork was said about the printing of now, so its code and its id stay together."""
    scanned(scanner, one=ARTWORK)
    fix(shop)
    with scanner.session.change("Answered", undo="scan") as draft:
        draft.change(draft.state.items["one"], state="ready", question=None, image_id=1, variant_id=RIGHT, certain=CERTAIN)
    restart(scanner, how)
    if first == "repair":
        undo(shop)
        assert lines(scanner) == [("one", "ready", None, *REAL, RIGHT, ())]
        scanner.session.undo(scope="scan")
    else:
        both_undone(shop, scanner, first)
    assert lines(scanner) == [("one", "needs_review", "artwork", *WRONG, None, ())]


@pytest.mark.parametrize("gone", ["", "clear", "restart", "clear restart"])
@pytest.mark.parametrize("order", ["save fix unsave unfix", "save fix unfix unsave", "fix save unfix unsave", "fix save unsave unfix"])
@pytest.mark.parametrize("read", [("WAS",), ("IS",), ("WAS", "IS")])
def test_the_undo_of_a_save_brings_back_what_was_read(shop, scanner, order, read, gone):  # noqa: F811
    """Whichever is undone first. A card that was read rightly never gets the wrong name, and two cards stay two."""
    saver = ScanSaver(scanner.session, shop.operations, lambda: None)
    scanner.session.update_settings({"collection": "Main.json"})
    scanned(scanner, **{name: {"WAS": WAS, "IS": IS}[name] for name in read})
    before, had = lines(scanner), copies(shop)
    for step in order.split():
        if step == "save":
            saved = saver.save("Main.json").operation_id
            assert copies(shop) == had + len(read)
            if "clear" in gone:
                scanner.session.pictures_stored({i.id: PictureKept() for i in scanner.session.pictures_due()}, scanner.session.pictures_due())
                scanner.session.clear()
                assert scanner.items() == []
            if "restart" in gone:
                scanner.start()
                saver.session = scanner.session
        elif step == "unsave" and order == "save fix unsave unfix" and "WAS" in read:  # its copy was corrected, so that is undone first
            with pytest.raises(ConflictError, match="undo \"Catalog repair"):
                shop.operations.undo(saved)
            undo(shop)
            shop.operations.undo(saved)
        elif step == "unsave":
            shop.operations.undo(saved)
        else:
            fix(shop) if step == "fix" else undo(shop)
    assert copies(shop) == had
    assert lines(scanner) == before


def copies(shop):  # noqa: F811
    return sum(v.total_quantity for c in shop.persistence.load_collection("Main.json").cards for v in c.variants)


@HOW
@pytest.mark.parametrize("way", ["another and back", "the same"])
def test_what_a_person_chose_after_the_correction_stays(shop, scanner, how, way):  # noqa: F811
    scanned(scanner, one=WAS, two=IS)
    fix(shop)
    if way == "another and back":
        scanner.session.edit(["one"], {"set_code": "XXX-DE001", "variant_id": "c" * 32})
    scanner.session.edit(["one"], {"set_code": REAL[0], "variant_id": RIGHT})
    scanner.session.edit(["one"], {"condition": "Played"})
    restart(scanner, how)
    undo(shop)
    assert lines(scanner) == [(name, "ready", None, *REAL, RIGHT, ()) for name in ("one", "two")]
    while any(step["possible"] for step in scanner.session.undo_list()):
        scanner.session.undo(scope="scan")
    assert lines(scanner)[0][3:6] == (*WRONG, OLD)  # nobody has chosen it then


@pytest.mark.parametrize("answer, stays", [({"choice_id": True}, True), ({"first_edition": True}, False)])
def test_an_answer_that_names_the_printing_is_a_choice(tmp_path, answer, stays):
    """Only the edition was open. Who says no more than that has not chosen the printing."""
    scanner, old, now = Scanner(tmp_path), ("AAA-G001", "Common"), ("AAA-EN001", "Common")
    ids = [generate_variant_id(1, *old, 1), "AAA-EN001-Common-1"]
    scanned(scanner, a={**WAS, "state": "needs_review", "question": "edition", "language": "EN", "certain": ("card", "printing", "rarity", "language", "artwork"),
                        "set_code": old[0], "rarity": old[1], "variant_id": ids[0]})
    (tmp_path / "moved-x.json").write_text("{}")
    printing_moves.files_follow(str(tmp_path), printing_moves.Moves([printing_moves.Move(1, *ids, *now, *old)]), str(tmp_path / "moved-x.json"))
    if "choice_id" in answer:
        best = next(p for p in scanner.desk.choices(scanner.session.item("a"))[0] if (p.set_code, p.rarity) == now)
        answer = {"choice_id": best.id, "first_edition": True}
    scanner.desk.resolve(["a"], Answer(**answer))
    printing_moves.files_back(str(tmp_path), str(tmp_path / "moved-x.json"))
    item = scanner.session.item("a")
    assert (item.state, item.set_code, item.variant_id) == ("ready", *((now[0], ids[1]) if stays else (old[0], ids[0])))


def test_what_an_operation_kept_goes_back_line_by_line():
    """The undo of a change to a saved card (``fields``) and of a save (``items``): only what was corrected goes back."""
    move = printing_moves.Move(1, OLD, RIGHT, *REAL, *WRONG)
    was, now = ({"card_id": 1, "set_code": code, "rarity": rarity, "image_id": 1, "variant_id": vid, "corrected": {}} for (code, rarity), vid in ((WRONG, OLD), (REAL, RIGHT)))

    def steps():
        return [{"store": "scan_session", "data": {"item_ids": ["a"], "fields": dict(line)}} for line in (was, now)] + [
            {"store": "scan_session", "data": {"items": [{**was, "id": "a"}, {**now, "id": "b"}]}}]

    kept = steps()
    printing_moves.kept_steps_follow(kept, printing_moves.Moves([move]), "x")
    first, second, both = kept[0]["data"]["fields"], kept[1]["data"]["fields"], kept[2]["data"]["items"]
    assert "id" not in first and [one["variant_id"] for one in (first, second, *both)] == [RIGHT] * 4
    printing_moves.kept_steps_follow(kept, printing_moves.Moves([move]).backwards("2026-01-01"), "x")
    assert kept == steps()


# any order of everything -------------------------------------------------------------

KINDS = [(1, "AAA-G050", "Super Rare"), (2, "BBB-DE001", "Common"), (3, "CCC-DE009", "Rare"), (1, "AAA-DE077", "Ultra Rare")]
SECOND = (1, "AAA-DE050", "Super Rare")
FOUR = {"code": (KINDS[0], SECOND), "again": (SECOND, (1, "AAA-DE050", "Ultra Rare")), "rarity": (KINDS[1], (2, "BBB-DE001", "Gold Rare")),
        "other card": (KINDS[2], (4, "CCC-DE009", "Rare"))}
JOINS = {"joins": (KINDS[0], KINDS[3])}


def id_of(card, code, rarity):
    return generate_variant_id(card, code, rarity, card)


class Side:
    """A scan list. Without ``corrects`` nothing is ever corrected: the lines have to be the same all the time."""

    def __init__(self, folder, corrections, corrects):
        folder.mkdir()
        self.data, self.corrections, self.corrects, self.on, self.scanner = folder, corrections, corrects, [], Scanner(folder)

    @property
    def session(self):
        return self.scanner.session

    def correct(self, name):
        old, new = self.corrections[name]
        self.on.append(name)
        if self.corrects:
            other = dict(to_card=new[0], old_image=old[0], new_image=new[0]) if old[0] != new[0] else {}
            move = printing_moves.Move(old[0], id_of(*old), id_of(*new), *new[1:], *old[1:], **other)
            printing_moves.files_follow(str(self.data), printing_moves.Moves([move]), str(self.data / f"moved-{len(self.on)}-{name}.json"))

    def back(self, name):
        if self.corrects:
            kept_at = next(self.data.glob(f"moved-*-{name}.json"), None)
            if kept_at:
                printing_moves.files_back(str(self.data), str(kept_at))
                kept_at.unlink()
        self.on.remove(name)

    def scan(self, number, kind, how, **meta):
        for old, new in (self.corrections[name] for name in self.on if self.corrects):
            kind = new if kind == old else kind
        card_id, code, rarity = kind
        read = dict(card_id=card_id, name=f"Card {code[:3]}", language=value("DE"), image_id=card_id, set_code=value(code), rarity=value(rarity))
        if how == "ready":
            seen_ = seen(f"c{number}", **read, variant_id=id_of(*kind))
        elif how == "artwork":
            seen_ = seen(f"c{number}", "artwork", **{**read, "image_id": None})
        else:
            seen_ = seen(f"c{number}", "set_code", **{**read, "set_code": value(None, options=(code, "XXX-DE001")), "rarity": value(None, options=(rarity, "Rare"))})
        self.scanner.scan(shows(seen_), placement=f"p{number}", card=True, **meta)

    def change(self, what, name):
        if what == "remove":
            return self.session.remove([name])
        with self.session.change("Answered", undo="scan") as draft:
            item = draft.state.items[name]
            if what == "artwork":
                draft.change(item, state="ready", question=None, image_id=item.card_id, variant_id=id_of(item.card_id, item.set_code, item.rarity), certain=CERTAIN, edited=True)
            else:
                draft.change(item, card_id=9, name="Nine", set_code="ZZZ-DE009", rarity="Rare", image_id=9, variant_id=id_of(9, "ZZZ-DE009", "Rare"), edited=True)

    def steps(self):
        return [step["id"] for step in self.session.undo_list(limit=1000) if step["possible"]]

    def undo(self, place):
        steps = self.steps()
        if place < len(steps):
            self.session.undo(steps[place])

    def lines(self):
        return [(i.id, i.state, i.question, len(i.seen_again)) for i in sorted(self.session.state.items.values(), key=lambda i: i.order)]

    def printings(self, without):
        return {i.id: (i.card_id, i.set_code, i.rarity, i.variant_id, i.image_id) for i in self.session.state.items.values() if i.id not in without}

    def torn(self):
        """Lines whose code and rarity do not go with their id."""
        return [line for _, line in printing_moves.scan_lines(self.session.state.model_dump(mode="json"))
                if line["variant_id"] and line["variant_id"] != id_of(line["card_id"], line["set_code"], line["rarity"])]


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("corrections", [FOUR, JOINS], ids=["four", "joins"])
def test_any_order_of_scans_corrections_and_undos(tmp_path, corrections, seed):
    """Beside a list in which nothing is corrected. Where two printings become one, only the lines around the correction are compared."""
    chance, log, late, since = random.Random(seed), [], [], set()  # since: read or answered while a correction stood
    one, plain = sides = [Side(tmp_path / name, corrections, name == "one") for name in ("one", "plain")]

    def both(name, *values):
        log.append((name, *values))
        for side in sides:
            getattr(side, name)(*values) if hasattr(side, name) else getattr(side.session, name)()
        check()

    def check():
        assert not one.torn(), log
        if corrections is FOUR:
            assert one.lines() == plain.lines(), log

    def corrected(name, which):
        before = one.lines()
        both(name, which)
        assert one.lines() == before, log

    def can_go_back():
        return [name for name in one.on if name != "code" or "again" not in one.on]

    def shot(number, kind, how, at, began):
        log.append(("scan", number, kind, how, began))
        if one.on:
            since.add(f"c{number}")
        for side in sides:
            side.scan(number, kind, how, at=at, began=began)
        check()

    for number in range(1, 29):
        step = chance.choice(["scan"] * 6 + ["correct"] * 2 + ["back", "remove", "clear", "delete_all", "undo", "undo", "restart", "artwork", "other", "late"])
        if step == "scan":
            kind, how = chance.choice(KINDS), chance.choice(["ready", "ready", "artwork", "open"])
            shot(number, kind, how, number * 5.0, chance.choice(["laid", "laid", "moved"]))
            late += [(number, kind)] if how != "ready" else []
        elif step == "late" and late:
            before, kind = late.pop(chance.randrange(len(late)))
            shot(before, kind, "ready", before * 5.0 + 1, "laid")
        elif step == "correct" and (free := [name for name in corrections if name not in one.on and (name != "again" or "code" in one.on)]):
            corrected("correct", chance.choice(free))
        elif step == "back" and can_go_back():
            corrected("back", chance.choice(can_go_back()))
        elif step in ("remove", "artwork", "other"):
            fits = {"remove": lambda i: i.state in ("ready", "needs_review"), "artwork": lambda i: i.state == "needs_review" and i.question == "artwork",
                    "other": lambda i: i.state == "ready"}[step]
            ids = [i.id for i in sorted(one.session.state.items.values(), key=lambda i: i.order) if fits(i) and i.id in plain.session.state.items]
            if ids:
                name = chance.choice(ids)
                since.update([name] if one.on and step == "artwork" else [])
                both("change", step, name)
        elif step in ("clear", "delete_all"):
            both(step)
        elif step == "undo":
            both("undo", chance.randrange(2))
        elif step == "restart":
            log.append("restart")
            for side in sides:
                side.scanner.start()
    while one.on or one.steps():
        if one.on and (chance.random() < 0.3 or not one.steps()):
            corrected("back", chance.choice(can_go_back()))
        else:
            both("undo", 0)
    if corrections is FOUR:
        assert one.printings(since) == plain.printings(since), log


@pytest.mark.parametrize("how", ["open", "only its file"])
def test_a_line_names_what_the_collection_gets_back_when_a_taking_out_is_undone(shop, scanner, how):  # noqa: F811
    """The copy comes back under the name it had when it was taken out. Its line follows, and the next repair corrects both."""
    saver = ScanSaver(scanner.session, shop.operations, lambda: None)
    saver.operations()
    shop.own(_stack(*WRONG, 3, vid=OLD), _stack(*WRONG, 1, vid=OLD, condition="Good"))  # the card of the line is the Good one
    scanned(scanner, one={**WAS, "state": "saved", "filed": True, "operation_id": "x", "collection": "Main.json"})

    def take_out(collection):
        variant, = (v for card in collection.cards for v in card.variants)
        variant.entries = [entry for entry in variant.entries if entry.condition != "Good"]
        step = {"store": "scan_session", "data": {"item_ids": ["one"]}}
        return Parts(summary="Taken out", follow=[{**step, "data": {**step["data"], "fields": {"state": "removed"}}}],
                     undo_follow=[{**step, "data": {**step["data"], "fields": {"state": "saved"}}}])

    gone = shop.operations.run("take out", take_out, collection="Main.json", uses_ledger=False, locks=[lambda: scanner.session.lock]).operation_id
    restart(scanner, how)
    saver.session = scanner.session
    fix(shop)
    assert [line[3:6] for line in named(scanner)] == [(*REAL, RIGHT)]
    shop.operations.undo(gone)
    line, = named(scanner)
    assert (line[1], *line[3:6]) == ("saved", *WRONG, OLD) and OLD in owned(shop)
    fix(shop)  # the next run of the repair takes both along
    assert [line[3:6] for line in named(scanner)] == [(*REAL, RIGHT)] and OLD not in owned(shop)


def named(scanner):
    return [(i.id, i.state, i.question, i.set_code, i.rarity, i.variant_id) for i in scanner.items()]
