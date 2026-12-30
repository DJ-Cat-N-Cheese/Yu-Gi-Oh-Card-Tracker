"""Recognition core on invented cards and drawn pictures."""
import json
import os
import pickle
import sys
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.core.models import ApiCard
from src.services.scanner.core import readers
from src.services.scanner.core import second as second_module
from src.services.scanner.core.align import CARD_H, CARD_W, Picture, outline_shift, place_by_name, place_by_text
from src.services.scanner.core.catalog import CoreCatalog, code_language, fold, spanish_form
from src.services.scanner.core.light import measure
from src.services.scanner.core.portrait import from_frame
from src.services.scanner.core.rarity import by_likelihood
from src.services.scanner.core.readers import Line, ReaderUnavailable
from src.services.scanner.core.second import SecondLook, Waiting
from src.services.scanner.core.helper import Answer
from src.services.scanner.core.session import FrameMeta, Known, ScanSession
from src.services.scanner.core.small_print import GlyphNet, PrintEvidence, PrintLook, ctc_score, read_edition

LANTERN = "Reveal one lantern from your hand; every harbour keeper gains brightness until the evening tide returns"
CLOCK = "Wind this clockwork heron twice, then banish any rusted spring found beneath the northern observatory"


def record(card_id, name, text, sets, language_type="Effect Monster", images=None):
    return ApiCard(id=card_id, name=name, type=language_type, frameType="effect", desc=text,
                   card_images=[dict(id=i, image_url="", image_url_small="") for i in images or [card_id]],
                   card_sets=[dict(set_name="Invented", set_code=code, set_rarity=rarity,
                                   set_rarity_code="", set_price="0", variant_id=f"{code}-{rarity}",
                                   image_id=(images or [card_id])[0]) for code, rarity in sets])


@pytest.fixture
def catalog():
    english = [
        record(10000001, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Super Rare"), ("TSTB-EN044", "Common")]),
        record(10000002, "Clockwork Heron", CLOCK, [("TSTA-EN002", "Ultra Rare"), ("TSTA-EN002", "Secret Rare")]),
        # The same card twice, the printed code only on the second record.
        record(10000003, "Mill of the Three Winds", "Turn the sails and draw", [("TSTC-EN003", "Common")]),
        record(10000004, "Mill of the Three Winds", "Turn the sails and draw", [("TSTD-EN108", "Ultra Rare")]),
    ]
    german = [record(10000001, "Laternenhüterin Ondra",
                     "Zeige eine Laterne aus deiner Hand; jede Hafenwache leuchtet heller bis zur abendlichen Flut", [])]
    return CoreCatalog({"en": english, "de": german})


def line(text, x=0., y=0., width=100., height=10.):
    return Line(text, 1., (x, y, x + width, y, x + width, y + height, x, y + height))


def code_line(text, x=220., y=286.):
    """A code at its place, as read in the straightened lower part of the card."""
    from src.services.scanner.core.small_print import _LOWER_SCALE, _LOWER_TOP
    width, height = 50 * _LOWER_SCALE, 9 * _LOWER_SCALE
    return line(text, x * _LOWER_SCALE - width / 2, (y - _LOWER_TOP) * _LOWER_SCALE - height / 2, width, height)


def picture_of(card_id, tmp_path):
    """A drawn catalogue picture with plenty of detail, unique per card."""
    rng = np.random.default_rng(card_id)
    card = np.full((CARD_H, CARD_W), 190, np.uint8)
    for _ in range(170):
        x, y = rng.integers(34, 230), rng.integers(74, 272)
        cv2.circle(card, (int(x), int(y)), int(rng.integers(2, 13)), int(rng.integers(0, 255)), -1)
    cv2.rectangle(card, (32, 71), (237, 277), 40, 2)
    cv2.imwrite(str(tmp_path / f"{card_id}.jpg"), card)
    return card


def photo(card, shift=(0, 0), angle=0., scale=2.6):
    matrix = cv2.getRotationMatrix2D((CARD_W / 2, CARD_H / 2), angle, scale)
    matrix[:, 2] += [540 - CARD_W / 2 + shift[0], 820 - CARD_H / 2 + shift[1]]
    return cv2.warpAffine(card, matrix, (1080, 1920), borderValue=120)


class ScriptedReader:
    """Answers whole pictures and straightened lower cards with prepared lines."""
    name = "scripted"

    def __init__(self):
        self.whole, self.lower, self.calls = [], [], 0

    def read(self, gray):
        self.calls += 1
        return list(self.whole if gray.shape[0] > 1000 else self.lower)

    def close(self):
        pass

    def show(self, name, text, code=None, edition=True, passcode=None):
        self.whole = [line(name, 200, 100), line(text, 200, 1200)] if name else []
        self.lower = [line(code, 760, 40)] if code else []
        if edition:
            self.lower.append(line("1st Edition", 200, 420))
        if passcode:
            self.lower.append(line(passcode, 40, 420))


@pytest.fixture
def table(catalog, tmp_path):
    reader = ScriptedReader()
    counter = iter(range(1, 99))
    session = ScanSession(catalog, reader, str(tmp_path), new_id=lambda: f"item-{next(counter)}")
    cards = {i: picture_of(i, tmp_path) for i in (10000001, 10000002, 10000004)}
    return session, reader, cards


class SeesText:
    """Stands in for the small network: a fixed score per text, or one from ``other``."""

    def __init__(self, scores, other=lambda text: -20.):
        self.scores, self.other = scores, other

    def views(self, crops, temperature):
        return [None]

    def explain_codes(self, views, codes):
        return self.explain(views, codes)

    def explain(self, views, texts, worst=-20.):
        return {text: self.scores[text] if text in self.scores else self.other(text) for text in texts}


def items(events):
    return [e.item for e in events if e.type == "item"]


def test_a_card_is_ready_only_after_two_agreeing_reads_of_the_code(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    first = items(session.add_frame(photo(cards[10000001]), FrameMeta("a", placement="1")))[-1]
    assert (first.state, first.reason, first.name) == ("needs_review", "set_code", "Lantern Keeper Ondra")
    second = items(session.add_frame(photo(cards[10000001]), FrameMeta("b", placement="1")))[-1]
    assert second.id == first.id and second.state == "ready"
    assert (second.set_code.value, second.rarity.value, second.language.value, second.first_edition.value) == (
        "TSTA-EN001", "Super Rare", "EN", True)
    assert second.variant_id == "TSTA-EN001-Super Rare"


def test_unclear_rarity_goes_to_review_with_everything_else_filled_in(table):
    session, reader, cards = table
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    for name in "ab":
        events = session.add_frame(photo(cards[10000002]), FrameMeta(name, placement="1"))
    item = items(events)[-1]
    assert (item.state, item.reason, item.rarity.value) == ("needs_review", "rarity", None)
    assert item.rarity.options == ("Ultra Rare", "Secret Rare")
    assert (item.set_code.state, item.language.state, item.first_edition.state) == ("certain",) * 3
    assert item.variant_id is None and not events[0].more


def test_a_card_listed_twice_finds_the_printing_of_the_other_record(table):
    session, reader, cards = table
    reader.show("Mill of the Three Winds", "Turn the sails and draw", "TSTD-EN108")
    for name in "ab":
        events = session.add_frame(photo(cards[10000004]), FrameMeta(name, placement="1"))
    item = items(events)[-1]
    assert (item.state, item.card_id, item.set_code.value) == ("ready", 10000004, "TSTD-EN108")


def test_a_clear_code_missing_from_the_catalogue_is_reported_not_replaced(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTZ-EN255")
    for name in "ab":
        events = session.add_frame(photo(cards[10000001]), FrameMeta(name, placement="1"))
    item = items(events)[-1]
    assert (item.reason, item.read_code, item.set_code.value) == ("code_not_in_catalog", "TSTZ-EN255", None)


def test_every_artwork_of_a_card_is_tried(catalog, tmp_path):
    reader = ScriptedReader()
    old, new = picture_of(501, tmp_path), picture_of(502, tmp_path)
    cards = CoreCatalog({"en": [record(10000005, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Common")],
                                       images=[501, 502])]})
    session = ScanSession(cards, reader, str(tmp_path))
    reader.show("Lantern Keeper Ondra", LANTERN)
    assert items(session.add_frame(photo(new), FrameMeta("a")))[-1].image_id == 502
    assert Picture(photo(old)).locate([501, 502], str(tmp_path)).image_id == 501


def test_a_clearly_read_name_is_reported_without_the_artwork_but_never_ready(table):
    session, reader, _ = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    blank = np.full((1920, 1080), 140, np.uint8)
    item = items(session.add_frame(blank, FrameMeta("a")))[-1]
    assert (item.name, item.state, item.reason) == ("Lantern Keeper Ondra", "needs_review", "unconfirmed")


def test_a_strong_title_in_its_place_names_the_card_for_review(table):
    session, reader, _ = table
    reader.show("Lantern Keeper Ondra", "nothing else readable")
    item = items(session.add_frame(np.full((1920, 1080), 140, np.uint8), FrameMeta("a")))[-1]
    assert (item.name, item.state, item.set_code.value) == ("Lantern Keeper Ondra", "needs_review", None)


def test_a_quoted_name_or_a_family_text_is_not_a_name(table):
    session, reader, _ = table
    blank = np.full((1920, 1080), 140, np.uint8)
    quoted = [line(t, 200, y) for t, y in (("Another Unknown Card", 100), ("SPELLCASTER", 900), ("adds one", 1100),
                                           ("Lantern Keeper Ondra", 1200))]
    for number, lines in enumerate((quoted, [line("Unknown Title Words", 200, 100),
                                               line("Reveal one lantern and turn the sails", 200, 1200)])):
        session.clear()
        reader.whole = lines
        session.add_frame(blank, FrameMeta(f"{number}a"))
        found = items(session.add_frame(blank, FrameMeta(f"{number}b")))
        assert all(item.card_id is None and item.state == "needs_review" for item in found)


@pytest.mark.parametrize("code, language, reason", [
    ("TSTA-FR001", "FR", None),               # no French catalogue: the printed code decides
    ("TSTA-DE001", "DE", "language"),         # German code under an English text
])
def test_the_language_comes_from_the_code_and_must_not_contradict_the_text(table, code, language, reason):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", "unreadable" if reason is None else LANTERN, code)
    for name in "ab":
        events = session.add_frame(photo(cards[10000001]), FrameMeta(name))
    item = items(events)[-1]
    assert (item.language.value, item.reason) == (language, reason)


def test_two_artworks_that_fit_alike_go_to_review(tmp_path):
    picture_of(501, tmp_path)
    (tmp_path / "502.jpg").write_bytes((tmp_path / "501.jpg").read_bytes())
    cards = CoreCatalog({"en": [record(10000005, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Common")],
                                       images=[501, 502])]})
    reader = ScriptedReader()
    session = ScanSession(cards, reader, str(tmp_path))
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name in "ab":
        events = session.add_frame(photo(cv2.imread(str(tmp_path / "501.jpg"), 0)), FrameMeta(name))
    item = items(events)[-1]
    assert (item.state, item.reason, item.variant_id) == ("needs_review", "artwork", None)


def test_an_artwork_the_catalogue_does_not_list_for_the_code_goes_to_review(tmp_path):
    picture_of(501, tmp_path), picture_of(502, tmp_path)
    cards = CoreCatalog({"en": [record(10000005, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Common")],
                                       images=[501, 502])]})
    reader = ScriptedReader()
    session = ScanSession(cards, reader, str(tmp_path))
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name in "ab":
        events = session.add_frame(photo(cv2.imread(str(tmp_path / "502.jpg"), 0)), FrameMeta(name))
    assert (items(events)[-1].reason, items(events)[-1].image_id) == ("artwork", 502)


def test_late_pictures_improve_their_own_card_until_the_user_took_over(table):
    session, reader, cards = table
    page = dict(device="page-1")
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    first = items(session.add_frame(photo(cards[10000001]), FrameMeta("a", placement="1", **page)))[-1]
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    second = items(session.add_frame(photo(cards[10000002]), FrameMeta("b", placement="2", covered=.9, **page)))[-1]
    taken = session.add_frame(photo(cards[10000002]), FrameMeta("c", placement="1", **page))
    assert {(e.accepted, e.item_id) for e in taken} == {(True, second.id)}         # it shows the card that lies there: used for that
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    late = items(session.add_frame(photo(cards[10000001]), FrameMeta("d", placement="1", **page)))[-1]
    assert (late.id, late.state) == (first.id, "ready")
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    assert session.add_frame(photo(cards[10000002]), FrameMeta("e", placement="2", **page))[0].item_id == second.id
    session.forget(first.id)
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    assert not items(session.add_frame(photo(cards[10000001]), FrameMeta("f", placement="1", **page)))


def test_repeating_a_doubtful_reading_never_makes_it_certain(tmp_path):
    where = Picture(photo(picture_of(1, tmp_path))).locate([1], str(tmp_path))
    reader = ScriptedReader()

    net = SeesText({"TSTA-EN001": -3., "TSTA-EN007": -4.2})

    evidence = PrintEvidence({"TSTA-EN001": "", "TSTA-EN007": ""}, False, net)
    for _ in range(30):
        evidence.add(np.full((1920, 1080), 90, np.uint8), where.matrix, reader.whole, reader.lower)
    assert evidence.code() is None


def test_german_names_and_codes(table):
    session, reader, cards = table
    reader.show("LATERNENHUTERIN ONDRA", "Zeige eine Laterne aus deiner Hand; jede Hafenwache leuchtet heller",
                "TSTA-DE001", edition=False)
    reader.lower.append(line("1. Auflage", 200, 420))
    for name in "ab":
        events = session.add_frame(photo(cards[10000001]), FrameMeta(name))
    item = items(events)[-1]
    assert (item.state, item.set_code.value, item.language.value) == ("ready", "TSTA-DE001", "DE")
    assert item.variant_id is None      # the catalogue has only the English printing


def ready(session, reader, cards, placement="1"):
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name in "ab":
        events = session.add_frame(photo(cards[10000001]), FrameMeta(f"{placement}{name}", placement=placement))
    return items(events)[-1]


def test_an_uncovered_card_is_not_announced_again(table):
    session, reader, cards = table
    ready(session, reader, cards)
    events = session.add_frame(photo(cards[10000001], (4, 3)), FrameMeta("later", placement="2", covered=.1))
    assert [e.type for e in events] == ["frame"]


@pytest.mark.parametrize("shift, covered", [((120, 80), .8), ((4, 3), .8), ((4, 3), None)])
def test_the_same_card_after_a_hand_is_a_question(table, shift, covered):
    """Also for a copy laid exactly on top, and when the device does not know how much was covered."""
    session, reader, cards = table
    first = ready(session, reader, cards)
    for name in "nm":
        events = session.add_frame(photo(cards[10000001], shift), FrameMeta(name, placement="2", covered=covered))
    copy = items(events)[-1]
    assert copy.id != first.id and (copy.state, copy.reason, copy.repeats) == ("needs_review", "same_card", first.id)
    assert not events[0].more and not items(session.add_frame(photo(cards[10000001], shift),
                                                              FrameMeta("o", placement="2")))
    added = session.confirm_copy(copy.id)                # nothing has to be read again
    assert (added.id, added.state, added.repeats) == (copy.id, "ready", None)
    assert not items(session.add_frame(photo(cards[10000001], shift), FrameMeta("p", placement="2")))


def test_pictures_taken_while_the_camera_refocuses_do_not_use_up_the_budget(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    sharp = photo(cards[10000001])
    blurred = cv2.GaussianBlur(sharp, (0, 0), 9)
    for number in range(7):
        assert session.add_frame(blurred, FrameMeta(f"b{number}"))[0].more
    answers = [session.add_frame(sharp, FrameMeta(f"s{number}"))[0] for number in range(5)]
    assert answers[0].more and answers[0].after == 0
    assert not answers[-1].more                           # and it ends: twelve pictures at most


def test_a_card_lying_still_is_read_on_at_a_slower_pace(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    answers = [session.add_frame(photo(cards[10000001]), FrameMeta(f"s{number}"))[0] for number in range(12)]
    assert [a.after for a in answers] == [0.] * 5 + [2.] * 6 + [0.] and [a.more for a in answers] == [True] * 11 + [False]


def test_a_complete_text_names_a_card_whose_title_is_hidden_unless_another_shares_it(tmp_path):
    blank, reader = np.full((1920, 1080), 140, np.uint8), ScriptedReader()
    reader.whole = [line(LANTERN, 200, 1200)]
    one = record(1, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Common")])
    other = record(2, "Clockwork Heron", CLOCK, [("TSTA-EN002", "Common")])
    twin = record(3, "Lantern Keeper Bruna", LANTERN + " silently", [("TSTA-EN003", "Common")])
    for cards, name in (([one, other], "Lantern Keeper Ondra"), ([one, other, twin], None)):
        session = ScanSession(CoreCatalog({"en": cards}), reader, str(tmp_path))
        session.add_frame(blank, FrameMeta("a"))
        item = session._table.shown or items(session.add_frame(blank, FrameMeta("b")))[-1]
        assert (item.name, item.state) == (name, "needs_review")


def test_the_title_of_a_covered_card_is_not_the_name(table):
    """In a pile the card underneath looks out above the one on top."""
    session, reader, _ = table
    reader.whole = [line("Clockwork Heron", 200, 100, 500, 60), line("Unreadabl Tit", 190, 200, 500, 60),
                    line("illegible", 200, 1200, 600, 25)]
    blank = np.full((1920, 1080), 140, np.uint8)
    for name in "ab":
        assert all(item.card_id is None for item in items(session.add_frame(blank, FrameMeta(name))))
    session.clear()
    reader.whole[1] = line("Lantern Keeper Ondra", 190, 200, 500, 60)
    assert items(session.add_frame(blank, FrameMeta("c")))[-1].name == "Lantern Keeper Ondra"
    session.clear()
    reader.whole[1] = line("[SPELL CARD]", 450, 175, 240, 34)      # the line under a title is smaller and to the right
    assert items(session.add_frame(blank, FrameMeta("d")))[-1].name == "Clockwork Heron"


@pytest.mark.parametrize("pause, count", [(.6, 1), (3., 2)])
def test_a_card_still_arriving_and_the_same_card_at_rest_are_one_item(table, pause, count):
    session, reader, cards = table
    reader.show("Illegible", "smeared")
    first = [e for name in "ab" for e in session.add_frame(np.full((1920, 1080), 140, np.uint8),
                                                          FrameMeta(name, placement="1", at=10.))]
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    second = session.add_frame(photo(cards[10000001]), FrameMeta("c", placement="2", at=10. + pause, covered=.9))
    assert len({item.id for item in items(first + second)}) == count


def test_a_card_that_nobody_could_read_is_not_taken_for_the_one_right_after_it(table):
    """The page saw both at rest, and gave each a line."""
    session, reader, cards = table
    reader.show("Illegible", "smeared")
    first = session.add_frame(np.full((1920, 1080), 140, np.uint8), FrameMeta("a", device="p", placement="1", at=10., item="laid-1"))[0]
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    second = session.add_frame(photo(cards[10000001]), FrameMeta("b", device="p", placement="2", at=10.5, covered=.9, item="laid-2"))[0]
    assert (first.item_id, second.item_id) == ("laid-1", "laid-2")


def test_a_card_that_cannot_be_read_right_after_another_is_not_taken_for_that_one(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    first = items(session.add_frame(photo(cards[10000001]), FrameMeta("a", device="p", placement="7", at=50.)))[-1]
    reader.show("Illegible", "smeared")
    blank = np.full((1920, 1080), 140, np.uint8)
    frame = session.add_frame(blank, FrameMeta("u", device="p", placement="8", at=50.7, covered=1., item="laid-8"))[0]
    assert frame.item_id == "laid-8" != first.id
    pushed = session.add_frame(blank, FrameMeta("v", device="p", placement="9", at=51., covered=1., item="laid-9", began="moved"))[0]
    assert pushed.item_id == "laid-8"


def test_a_nudge_without_a_hand_over_the_card_is_the_same_card(table):
    session, reader, cards = table
    ready(session, reader, cards)
    events = session.add_frame(photo(cards[10000001], (60, 0)), FrameMeta("n", placement="2", covered=.1))
    assert not items(events)


def test_the_user_can_force_one_more_copy(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    more = items(session.add_frame(photo(cards[10000001]), FrameMeta("extra", placement="1", force=True)))
    assert more and more[-1].id != first.id


def test_two_different_cards_that_look_alike_from_afar_are_two_items(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    other = photo(cards[10000002])
    other[300:800] = 255                                  # the same reflection over both artworks
    second = items(session.add_frame(other, FrameMeta("x", placement="2", covered=.9)))[-1]
    assert second.id != first.id and second.name == "Clockwork Heron"


def test_a_repeated_capture_has_no_second_effect(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    once = session.add_frame(photo(cards[10000001]), FrameMeta("same"))
    calls = reader.calls
    assert session.add_frame(photo(cards[10000001]), FrameMeta("same")) is once and reader.calls == calls
    assert items(once)[-1].state == "needs_review"        # one picture stays one vote
    json.dumps(once[-1].to_dict())


def test_an_empty_table_is_not_a_card(table):
    session, reader, _ = table
    reader.show(None, None, edition=False)
    events = session.add_frame(np.full((1920, 1080), 90, np.uint8), FrameMeta("empty"))
    assert [(e.type, e.accepted) for e in events] == [("frame", False)]


def test_an_empty_looking_edition_place_says_nothing(catalog, tmp_path):
    card = picture_of(10000001, tmp_path)
    where = Picture(photo(card)).locate([10000001], str(tmp_path))
    reader = ScriptedReader()
    reader.show("x", "x", "TSTA-EN001", edition=False)

    nothing = SeesText({"": 0.}, lambda text: -9.)        # a network that sees no edition line
    for passcode in (None, "10000001"):                  # however well the number beside it was read
        reader.show("x", "x", "TSTA-EN001", edition=False, passcode=passcode)
        evidence = PrintEvidence({"TSTA-EN001": "TSTA-EN001"}, False, nothing)
        for _ in range(2):
            evidence.add(photo(card), where.matrix, reader.whole, reader.lower)
        assert (evidence.first_edition(), evidence.edition_hint()) == (None, None)


def test_conflicting_codes_are_a_question(catalog):
    evidence = PrintEvidence({"TSTA-EN001": "", "TSTB-EN044": ""}, False, None)
    evidence.reads.update({"TSTA-EN001": 2, "TSTB-EN044": 1})
    assert evidence.code() is None


def colour(gray):
    return cv2.merge([gray, (gray * .8).astype(np.uint8), (gray * .6).astype(np.uint8)])


def test_the_best_straight_colour_picture_comes_with_the_item(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    flat, sharp = cards[10000001], photo(cards[10000001], angle=7)
    glare = sharp.copy()
    glare[500:900, 200:900] = 255
    for name, image in (("blurred", cv2.GaussianBlur(sharp, (0, 0), 3)), ("glare", glare), ("best", sharp),
                        ("later", cv2.GaussianBlur(sharp, (0, 0), 2))):
        item_id = session.add_frame(colour(image), FrameMeta(name, placement="1"))[0].item_id
    picture = session.picture(item_id)
    assert (picture.capture_id, picture.colour, picture.image_id) == ("best", True, 10000001)
    straight = cv2.imdecode(np.frombuffer(picture.jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert straight.shape[:2] == (picture.height, picture.width) == (1095, 750)
    small = cv2.resize(straight[..., 0], (CARD_W, CARD_H), interpolation=cv2.INTER_AREA)
    assert np.corrcoef(small[20:-20, 20:-20].ravel(), flat[20:-20, 20:-20].ravel())[0, 1] > .95
    assert b"Exif" not in picture.jpeg and session.picture("unknown") is None


def test_a_card_partly_outside_loses_against_a_complete_one(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    for name, shift in (("outside", (-330, 0)), ("complete", (0, 0))):
        item_id = session.add_frame(photo(cards[10000001], shift), FrameMeta(name, placement="1"))[0].item_id
        picture = session.picture(item_id)
        assert picture.capture_id == name and (picture.complete == 1) == (name == "complete")


def test_the_picture_never_comes_from_a_possible_second_copy(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    before = session.picture(first.id)
    for number in (2, 3):
        session.add_frame(colour(photo(cards[10000001], (120, 80))), FrameMeta(f"n{number}", placement="2", covered=.8))
    assert session.picture(first.id) == before


def test_a_review_frame_is_straightened_once_the_card_is_known(tmp_path):
    frame = photo(picture_of(1, tmp_path), angle=-9)
    picture_of(2, tmp_path)
    assert from_frame(colour(frame), [1], str(tmp_path)).width == 750
    assert from_frame(frame, [2], str(tmp_path)) is None


def test_only_the_first_picture_compares_all_artworks(tmp_path, monkeypatch):
    old, _ = picture_of(501, tmp_path), picture_of(502, tmp_path)
    cards = CoreCatalog({"en": [record(10000005, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Common")],
                                       images=[501, 502])]})
    reader, asked = ScriptedReader(), []
    locate = Picture.locate
    monkeypatch.setattr(Picture, "locate", lambda self, ids, folder: asked.append(list(ids)) or locate(self, ids, folder))
    session = ScanSession(cards, reader, str(tmp_path))
    reader.show("Lantern Keeper Ondra", LANTERN)
    for name in "ab":
        session.add_frame(photo(old), FrameMeta(name))
    assert asked == [[501, 502], [501]]


def test_rotation_and_bad_pictures(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    sideways = cv2.rotate(photo(cards[10000001]), cv2.ROTATE_90_COUNTERCLOCKWISE)
    assert items(session.add_frame(cv2.cvtColor(sideways, cv2.COLOR_GRAY2BGR), FrameMeta("r", rotation=90)))
    for bad in (np.zeros((10, 10), np.uint8), None):
        with pytest.raises(ValueError):
            session.add_frame(bad, FrameMeta("bad"))
    with pytest.raises(ValueError):
        session.add_frame(sideways, FrameMeta("angle", rotation=45))


def test_glare_darkness_and_blur_get_different_advice(tmp_path):
    card = photo(picture_of(1, tmp_path))
    assert measure(card).advice is None and measure(card).problems == ()
    glare = card.copy()
    glare[400:900, 150:950] = 255
    assert measure(glare).advice == "tilt_camera"
    starved = (card * .25).astype(np.uint8)
    starved[400:900, 150:950] = 255
    assert measure(starved).advice == "move_lamp"
    assert measure(starved).problems == ("reflection", "dark")
    assert measure((card * .2).astype(np.uint8)).advice == "more_light"
    assert measure(cv2.GaussianBlur(card, (0, 0), 12)).advice == "hold_still"
    where = Picture(card).locate([1], str(tmp_path))
    edge = card.copy()
    edge[int(where.outline[3][1]) - 60:] //= 12
    assert measure(edge, where.matrix).problems == ("dark_edge",)
    lit = card.copy()
    x, y = where.outline[0]
    cv2.rectangle(lit, (int(x), int(y)), (int(x) + 640, int(y) + 125), 255, -1)
    assert "name" in measure(lit, where.matrix).hidden


def test_codes_and_look_alike_glyphs():
    assert fold("RAOS-ENO44") == fold("RA05-EN044")
    assert [code_language(c) for c in ("TSTA-DE001", "TSTA-G001", "TSTA-001")] == ["DE", "DE", None]


def test_ctc_prefers_the_spelled_text():
    log = np.log(np.full((8, 4), .02))
    for step, symbol in enumerate((3, 0, 3, 1, 1, 3, 2, 3)):
        log[step, symbol] = np.log(.94)
    assert ctc_score(log, [0, 1, 2], 3) > max(ctc_score(log, x, 3) for x in ([0, 2], [1, 0, 2], []))
    assert ctc_score(log, [0] * 9, 3) == -99.


def test_a_damaged_network_file_is_not_used(tmp_path):
    (tmp_path / "glyphs.onnx").write_bytes(b"changed")
    (tmp_path / "glyphs.json").write_text(json.dumps(dict(vocabulary="ab", mean=[0] * 3, std=[1] * 3, sha256="0" * 64)))
    assert GlyphNet.load(str(tmp_path)) is None


@pytest.mark.parametrize("system, reader", [("darwin", None), ("linux", "doctr"), ("win32", "doctr")])
def test_doctr_is_the_reader_outside_macos_only(monkeypatch, system, reader):
    monkeypatch.setattr(readers.sys, "platform", system)
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda folder="": None))
    monkeypatch.setattr(readers.DoctrReader, "installed", staticmethod(lambda: True))
    if reader is None:
        with pytest.raises(ReaderUnavailable):
            readers.create_reader()
    else:
        assert readers.create_reader().name == reader
    assert readers.create_reader("doctr").name == "doctr"


class Page:
    """What docTR returns for one line."""
    def __init__(self, *words):
        words = [SimpleNamespace(value=word, confidence=.9) for word in words]
        self.pages = [SimpleNamespace(blocks=[SimpleNamespace(lines=[SimpleNamespace(words=words, geometry=((.1, .2), (.5, .3)))])])]


def test_doctr_loads_beside_the_pictures_and_tries_again_after_a_failure(monkeypatch):
    ready, answers = threading.Event(), [OSError("no connection"), lambda pictures: Page("TSTA-", "EN001")]

    def load():
        ready.wait(5)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    reader, picture = readers.DoctrReader(load), np.zeros((100, 200), np.uint8)
    monkeypatch.setattr(reader, "WAIT", .05)
    assert reader.state == "cold"
    with pytest.raises(TimeoutError):
        reader.read(picture)
    assert reader.state == "preparing"
    ready.set()
    reader._loading.join(5)
    with pytest.raises(TimeoutError):
        reader.read(picture)
    assert reader.state == "failing" and len(answers) == 1          # not again with every picture
    monkeypatch.setattr(reader, "RETRY", 0.)
    monkeypatch.setattr(reader, "WAIT", 5.)
    assert [found.text for found in reader.read(picture)] == ["TSTA-EN001"] and reader.state == "ready"
    reader.deadline = time.monotonic() - 1
    with pytest.raises(TimeoutError):
        reader.read(picture)


@pytest.mark.parametrize("proof, code, first", [(True, "TSTA-EN023", True), (False, None, None)])
def test_what_a_weaker_reader_read_is_a_proposal_and_no_proof(tmp_path, proof, code, first):
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTA-EN025": -5.5})
    printed = [replace(found, proof=proof) for found in (line("TSTA-EN023", 760, 40), line("1st Edition", 200, 420))]
    for network in (net, None):
        evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], network, 1 if network else 3, printed)
        assert (evidence.code(), evidence.first_edition()) == (code, first)
        assert evidence.ranking()[0][0] == "TSTA-EN023" and evidence.edition_hint() is True


def test_repeating_it_or_a_small_lead_of_the_network_does_not_make_it_one(tmp_path):
    printed = line("TSTA-EN023", 760, 40)
    near = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -3.4})
    for codes, network in ((["TSTA-EN023"], None), (["TSTA-EN023", "TSTB-EN044"], near)):
        found = [evidence_of(tmp_path, codes, network, 3, [replace(printed, proof=proof)]).code() for proof in (True, False)]
        assert found == ["TSTA-EN023", None]


def test_the_network_looks_at_an_edition_line_a_weaker_reader_has_read(tmp_path):
    printed = [replace(line("1st Edition", 200, 420), proof=False)]
    assert evidence_of(tmp_path, ["TSTA-EN001"], edition_net(["first"]), 1, printed).first_edition()


def test_a_card_becomes_ready_when_the_better_reader_is_back(table):
    session, reader, cards = table
    reader.show(*A)
    better = reader.whole, reader.lower
    reader.whole, reader.lower = ([replace(one, proof=False) for one in lines] for lines in better)
    for name in "abc":
        session.add_frame(photo(cards[10000001]), FrameMeta(name))
    shown = session._table.shown
    assert shown.state == "needs_review" and shown.set_code.value == shown.likely[0].set_code == "TSTA-EN001"
    assert shown.proposal.set_code is None          # what it repeats may be the same misreading every time
    reader.whole, reader.lower = better
    for name in "de":
        session.add_frame(photo(cards[10000001]), FrameMeta(name))
    assert session._table.shown.state == "ready" and session._table.shown.id == shown.id


class Second(ScriptedReader):
    """docTR as the session sees it."""
    state = "ready"

    def __init__(self):
        super().__init__()
        self.gate, self.deadlines = threading.Event(), []
        self.gate.set()

    def read(self, gray, deadline=None):
        self.gate.wait(10)
        self.deadlines.append(deadline)
        return super().read(gray)


@pytest.fixture
def helped(table):
    """The first reader, a weak one, reads the name but not the code. The second one reads it all."""
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, edition=False)
    reader.whole = [replace(one, proof=False) for one in reader.whole]
    reader.second = Second()
    reader.second.show(*A)
    yield session, reader, cards
    session._second.close()


def looked(session, picture, *names):
    """The events of the pictures, and what the second reader changed after each."""
    found = []
    for name in names:
        events = session.add_frame(picture, FrameMeta(name))
        end = time.monotonic() + 10
        while (session._second._waiting or session._second._now) and time.monotonic() < end:
            time.sleep(.002)
        found.append((items(events), session.second_opinions()))
    return found


def test_the_first_reader_names_the_card_and_the_second_makes_it_ready(helped):
    session, reader, cards = helped
    found = looked(session, photo(cards[10000001]), "a", "b", "c")
    first = found[0][0][0]
    assert (first.card_id, first.state) == (10000001, "needs_review")
    assert [one.state for _, later in found for one in later] == ["ready"]          # told once, when it is
    last = session._table.shown
    assert (last.state, last.set_code.value, last.id) == ("ready", "TSTA-EN001", first.id) and last.pictures <= 3
    assert not session.waiting and session._table.second is None
    asked = reader.second.calls
    assert not looked(session, photo(cards[10000001]), "d")[0][1] and reader.second.calls == asked      # settled


def test_a_person_does_not_wait_for_the_second_reader(helped):
    session, reader, cards = helped
    reader.second.gate.clear()
    try:
        shown, = items(session.add_frame(photo(cards[10000001]), FrameMeta("a")))
        assert shown.card_id == 10000001 and session.waiting and not session.second_opinions()
        for name in "bcde":
            session.add_frame(photo(cards[10000001]), FrameMeta(name))
        assert len(session._second._waiting) <= 1       # one picture for each card, whatever comes
    finally:
        reader.second.gate.set()


@pytest.mark.parametrize("what", ["other name", "other code", "no first edition"])
def test_the_second_reader_does_not_overrule_what_the_first_one_read(helped, what):
    session, reader, cards = helped
    if what == "other name":
        reader.second.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    elif what == "other code":
        reader.lower = [replace(line("TSTA-EN002", 760, 40), proof=False)]
    else:
        reader.lower = [replace(line("Limited Edition", 200, 420), proof=False)]
    looked(session, photo(cards[10000001]), "a", "b", "c", "d")
    shown = session._table.shown
    assert shown.card_id == 10000001 and shown.state == "needs_review"
    assert what != "other name" or session._table.second is None


@pytest.mark.parametrize("how", ["forget", "clear"])
def test_a_card_a_person_dealt_with_is_not_touched_any_more(helped, how):
    session, reader, cards = helped
    reader.second.gate.clear()
    shown, = items(session.add_frame(photo(cards[10000001]), FrameMeta("a")))
    placed = session._table
    session.forget(shown.id) if how == "forget" else session.clear()
    reader.second.gate.set()
    wait = time.monotonic() + 10
    while session._second._now and time.monotonic() < wait:
        time.sleep(.002)
    assert session.second_opinions() == [] and not session.waiting
    assert placed.second is None and (how == "clear" or placed.picture is None)


def test_a_card_that_is_ready_stays_as_it_is(helped):
    session, reader, cards = helped
    session.add_frame(photo(cards[10000001]), FrameMeta("a"))
    while not session._second._read:
        time.sleep(.002)
    ready = session._table.shown = replace(session._table.shown, state="ready", reason=None)         # by the first reader meanwhile
    assert session._table.done
    session._touched.clear()
    assert session.second_opinions() == [] and session._table.shown is ready and not session._touched


def test_the_second_reader_is_not_asked_when_the_better_one_reads_or_none_is_there(helped):
    session, reader, cards = helped
    reader.whole = [replace(one, proof=True) for one in reader.whole]
    looked(session, photo(cards[10000001]), "a")
    assert reader.second.calls == 0
    session.clear()
    reader.whole = [replace(one, proof=False) for one in reader.whole]
    second, reader.second = reader.second, None         # too little memory, or the accurate level is back
    looked(session, photo(cards[10000001]), "b")
    assert second.calls == 0 and session._table.shown.card_id == 10000001


def test_readings_that_come_after_the_better_reader_are_dropped(helped):
    session, reader, cards = helped
    session.add_frame(photo(cards[10000001]), FrameMeta("a"))
    while not session._second._read:
        time.sleep(.002)
    reader.second = None
    assert session.second_opinions() == [] and not session.waiting and session._table.second is None


@pytest.mark.parametrize("moment", ["between two readings", "as a reading begins"])
def test_docTR_is_not_loaded_again_when_the_better_reader_returns_in_the_middle_of_a_picture(helped, moment):
    """One picture takes several readings. What a reading loads after the return would stay until the process ends."""
    session, reader, cards = helped
    loads, readings = [], []

    class Doctr(readers.DoctrReader):
        def read(self, gray, deadline=None):
            readings.append(1)
            if moment == "as a reading begins" and len(readings) == 2:
                back()
            super().read(gray, deadline)
            if moment == "between two readings" and len(readings) == 1:
                back()
            return reader.second_lines.read(gray)

    def back():
        reader.second = None
        doctr.close()
    doctr = Doctr(lambda: loads.append(1) or (lambda pictures: SimpleNamespace(pages=[SimpleNamespace(blocks=[])])))
    reader.second_lines, reader.second = reader.second, doctr
    looked(session, photo(cards[10000001]), "a")
    assert len(readings) == (1 if moment == "between two readings" else 2)
    assert len(loads) == len(readings) and doctr.state == "cold"
    assert session._table.second is None and not session.waiting


@pytest.mark.parametrize("fails", [False, True])
def test_a_load_that_ends_after_closing_is_dropped(fails):
    go = threading.Event()

    def load():
        go.wait(10)
        if fails:
            raise OSError("no connection")
        return "models"
    reader = readers.DoctrReader(load)
    loading = reader._start()
    reader.close()
    go.set()
    loading.join(5)
    assert (reader.state, reader.reason) == ("cold", None)


def test_a_single_picture_uses_the_second_reader_only_when_it_is_loaded(helped):
    session, reader, cards = helped
    reader.deadline = 123.
    reader.whole, reader.second.state = [], "cold"
    session.images_dir = "nowhere"
    assert session.read_picture(photo(cards[10000001])).card_id is None and reader.second.calls == 0
    reader.second.state = "ready"
    assert session.read_picture(photo(cards[10000001])).card_id == 10000001
    assert set(reader.second.deadlines) == {123.}       # it may take no longer than the picture


def test_what_the_second_reader_saw_survives_a_restart(helped):
    session, reader, cards = helped
    looked(session, photo(cards[10000001]), "a")
    assert session._table.second is not None
    kept = pickle.loads(pickle.dumps(session.changes()))
    again = ScanSession(session.catalog, reader, session.images_dir, session.net)
    again.restore(kept[1], kept[2])
    looked(again, photo(cards[10000001]), "b", "c")
    assert again._table.shown.state == "ready"
    again._second.close()


def test_the_queue_reads_one_at_a_time_a_card_only_so_often_and_keeps_the_sharpest():
    reading, most, read, gate = [0], [0], [], threading.Event()

    def look(reader, one):
        reading[0] += 1
        most[0] = max(most[0], reading[0])
        gate.wait(10)
        read.append((one.item_id, one.sharpness))
        reading[0] -= 1
        return "seen"
    second = SecondLook(look, lambda: "reader")
    second.MOST_WAITING = 2

    def add(item_id, sharpness=1.):
        second.add(Waiting(item_id, None, None, None, sharpness))

    def until(condition):
        end = time.monotonic() + 10
        while not condition() and time.monotonic() < end:
            time.sleep(.002)
        assert condition()
    add("a")
    until(lambda: second._now == "a")
    for item_id, sharpness in (("b", 1.), ("c", 3.), ("c", 2.), ("d", 1.)):
        add(item_id, sharpness)
    gate.set()
    until(lambda: not second._waiting and second._now is None)
    assert read == [("a", 1.), ("c", 3.), ("d", 1.)] and most == [1]            # "b" made room
    for _ in range(4):
        add("a")
        until(lambda: not second._waiting and second._now is None)
    assert [one for one, _ in read].count("a") == second.READINGS
    assert len(second.collect()) == 5 and not second.busy
    second.close()


def test_the_second_reader_works_at_low_priority(monkeypatch):
    low = []
    for module in (readers, second_module):
        monkeypatch.setattr(module, "stand_back", lambda: low.append(threading.current_thread().name))
    second = SecondLook(lambda reader, one: low.append("read"), lambda: "reader")
    second.add(Waiting("a", None, None, None, 1.))
    end = time.monotonic() + 10
    while second.busy and time.monotonic() < end:
        time.sleep(.002)
    second.close()
    assert low == ["second-reader", "read"]
    for background in (True, False):
        reader = readers.DoctrReader(lambda: None, background=background)
        reader._start()
        reader._loading.join(5)
    assert low[2:] == ["doctr"]
    monkeypatch.undo()
    monkeypatch.setattr(readers.DoctrReader, "installed", staticmethod(lambda: True))
    helping = [one for one in readers.MacReader().inner if isinstance(one, readers.DoctrReader)]
    assert [(one.background, one._load.args) for one in helping] == [(True, (1,))]


@pytest.mark.skipif(sys.platform != "darwin", reason="the priority of a thread on a Mac")
def test_low_priority_reaches_the_system_and_only_this_thread():
    import ctypes
    now = ctypes.CDLL(None).qos_class_self
    before, seen = now(), []

    def work():
        readers.stand_back()
        seen.append(now())
    thread = threading.Thread(target=work)
    thread.start()
    thread.join(5)
    assert seen == [0x11] and now() == before


def test_a_reader_that_still_loads_is_waited_for_and_one_that_fails_is_not():
    reader = SimpleNamespace(state="preparing")
    asked = []

    def look(reader, one):
        asked.append(one.item_id)
        if len(asked) < 3 or one.item_id == "b":
            raise TimeoutError
        reader.state = "ready"
        return "seen"
    second = SecondLook(look, lambda: reader)
    second.AGAIN = .01
    for item_id in "ab":
        second.add(Waiting(item_id, None, None, None, 1.))
    end = time.monotonic() + 10
    while (second._waiting or second._now) and time.monotonic() < end:
        time.sleep(.002)
    assert asked == ["a", "a", "a", "b"] and [one.item_id for one, _ in second.collect()] == ["a"]
    second.close()


def test_likely_rarities_come_first_and_two_spellings_are_one():
    assert by_likelihood(["Starlight Rare", "Secret Rare", "Unheard-of Rare", "Ultra Rare"]) == (
        "Ultra Rare", "Secret Rare", "Unheard-of Rare", "Starlight Rare")
    assert by_likelihood(["PLatinum Secret Rare", "Platinum Secret Rare"]) == ("PLatinum Secret Rare",)


def test_a_missing_reader_is_a_clear_message(monkeypatch):
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda folder="": None))
    monkeypatch.setattr(readers.DoctrReader, "installed", staticmethod(lambda: False))
    with pytest.raises(ReaderUnavailable) as error:
        readers.create_reader()
    assert error.value.code == "reader_missing" and "Mac" in str(error.value)


def test_reader_process_that_dies_is_restarted(tmp_path, monkeypatch):
    script = tmp_path / "helper.py"
    script.write_text("import sys\nsys.stdin.readline()\nprint('[[\"TITLE\", 1.0, [0,0,9,0,9,9,0,9], []]]', flush=True)\n")
    import sys
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda folder="": [sys.executable, str(script)]))
    reader = readers.AppleVisionReader(first_timeout=20, timeout=5)
    picture = np.zeros((300, 300), np.uint8)
    assert reader.read(picture)[0].text == "TITLE"
    with pytest.raises((OSError, EOFError)):
        reader.read(picture)                              # the helper ended after one answer
    assert reader.read(picture)[0].text == "TITLE"
    reader.close()


def test_outline_shift_is_relative_to_the_card():
    square = np.float32([[0, 0], [70, 0], [70, 100], [0, 100]])
    assert outline_shift(square, square + [0, 10]) == pytest.approx(.1)


# -- nothing doubled, nothing lost ---------------------------------------

A, B = ("Lantern Keeper Ondra", LANTERN, "TSTA-EN001"), ("Clockwork Heron", CLOCK, "TSTA-EN002")


def lay(session, reader, cards, card, placement, names="ab", **meta):
    reader.show(*card)
    picture = photo(cards[10000001 if card is A else 10000002])
    return [event for name in names for event in session.add_frame(
        picture, FrameMeta(f"{meta.get('device')}{placement}{name}", placement=placement, **meta))]


def test_a_saved_card_that_still_lies_there_is_no_second_item(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    session.forget(first.id)
    later = lay(session, reader, cards, A, "1", "cd") + lay(session, reader, cards, A, None, "ef")
    assert not items(later) and {e.item_id for e in later} == {first.id} and not any(e.more for e in later)
    again = items(lay(session, reader, cards, A, "2", covered=.9))[-1]        # and a real second copy is not lost
    assert again.repeats == first.id and session.confirm_copy(again.id).state == "ready"


def test_every_saved_card_can_be_forgotten_in_any_order(table):
    session, reader, cards = table
    found = [items(lay(session, reader, cards, card, str(n), covered=.9, device="p"))[-1].id
             for n, card in enumerate((A, B, A, B))]
    for item_id in (found[1], found[0], found[0], "unknown", found[3], found[2]):
        session.forget(item_id)
    assert not items(lay(session, reader, cards, A, "0", "z", device="p"))
    assert session.confirm_copy(found[2]) is None


@pytest.mark.parametrize("known", [
    Known("saved-1", 10000001),                                     # only what the server keeps anyway
    Known("saved-1", 10000001, device="p", placement="7"),          # the same page is still open
])
def test_after_a_restart_the_card_still_lying_there_is_not_ready_again(table, known):
    session, reader, cards = table
    session.remember([Known("saved-0", 10000002), Known("gone", 99999999), known])
    shown = items(lay(session, reader, cards, A, "7", "abc", device="p"))
    if known.placement:
        assert not shown
        assert items(lay(session, reader, cards, A, "8", device="p", covered=.9))[-1].repeats == "saved-1"
    else:
        assert (shown[-1].state, shown[-1].reason, shown[-1].repeats) == ("needs_review", "same_card", "saved-1")
    assert items(lay(session, reader, cards, B, "9", device="p", covered=.9))[-1].repeats == "saved-0"
    session.restore(*session.changes()[1:])


def test_one_misread_picture_makes_no_entry_and_does_not_repeat_the_card(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    reader.show(*B)                                        # the title of another card over this artwork
    event, = session.add_frame(photo(cards[10000001]), FrameMeta("x", placement="1"))      # which is seen, and says more
    assert (event.accepted, event.item_id) == (True, first.id)
    hidden, = session.add_frame(np.full((1920, 1080), 140, np.uint8), FrameMeta("y", placement="1"))
    assert (hidden.accepted, hidden.reason, hidden.more, hidden.item_id) == (False, "unsure", True, first.id)
    assert not items(lay(session, reader, cards, A, "1", "cd"))


def test_a_card_the_device_did_not_notice_is_found_without_the_artwork_too(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    reader.show(*B)
    blank = np.full((1920, 1080), 140, np.uint8)
    found = [items(session.add_frame(blank, FrameMeta(name, placement="1"))) for name in "xy"]
    assert not found[0] and found[1][-1].name == B[0] and found[1][-1].id != first.id


def test_a_misread_first_picture_stays_as_a_question_beside_the_right_card(table):
    """It may as well have been another card, taken away before the device noticed."""
    session, reader, cards = table
    reader.show(*B)
    wrong = items(session.add_frame(photo(cards[10000001]), FrameMeta("x", placement="1")))[-1]
    right = items(lay(session, reader, cards, A, "1"))[-1]
    assert (wrong.name, wrong.reason) == (B[0], "unconfirmed")
    assert right.id != wrong.id and (right.name, right.state, right.repeats) == (A[0], "ready", None)
    assert session._known[wrong.id].shown == wrong


def test_lifting_the_top_card_and_putting_it_back_is_never_ready_by_itself(table):
    session, reader, cards = table
    found = [items(lay(session, reader, cards, card, str(n), covered=.9))[-1] for n, card in enumerate((A, B, A, B))]
    assert [item.repeats for item in found] == [None, None, found[0].id, found[1].id]
    assert found[0].state == "ready" and found[2].reason == "same_card" and found[3].state == "needs_review"


@pytest.mark.parametrize("devices", [("page-1", "page-2"), (None, None)])
def test_after_a_reload_the_counter_starts_again_and_no_card_is_dropped(table, devices):
    session, reader, cards = table
    before, after = (dict(device=name) for name in devices)
    first = items(lay(session, reader, cards, A, "1", covered=.9, **before))[-1]
    lay(session, reader, cards, B, "2", covered=.9, **before)
    copy = items(lay(session, reader, cards, A, "1", "cd", covered=.9, **after))[-1]
    assert copy.id != first.id and copy.repeats == first.id
    other = items(lay(session, reader, cards, B, "2", "cd", covered=.9, **after))[-1]
    assert other.id not in (first.id, copy.id)


def test_a_second_copy_never_changes_the_first_and_another_printing_is_no_question(table):
    session, reader, cards = table
    reader.show(A[0], A[1])
    first = items(session.add_frame(photo(cards[10000001]), FrameMeta("a", placement="1")))[-1]
    second = ("Lantern Keeper Ondra", LANTERN, "TSTB-EN044")
    reader.show(*second)
    for name in "bcde":
        session.add_frame(photo(cards[10000001], (90, 60)), FrameMeta(name, placement="2", covered=.9))
    copy = session._table.shown
    assert (copy.set_code.value, copy.reason, copy.repeats) == ("TSTB-EN044", "same_card", first.id)
    assert session._known[first.id].shown == first
    session.clear()
    first = ready(session, reader, cards)
    reader.show(*second)
    for name in "fg":
        events = session.add_frame(photo(cards[10000001], (90, 60)), FrameMeta(name, placement="2", covered=.9))
    other = items(events)[-1]
    assert other.id != first.id and (other.state, other.repeats) == ("ready", None)


def test_two_pictures_of_one_tap_are_one_more_copy(table):
    session, reader, cards = table
    ready(session, reader, cards)
    made = [e.item_id for tap in "xy" for n in range(2) for e in session.add_frame(
        photo(cards[10000001]), FrameMeta(tap, sequence=n, placement="1", force=True))]
    assert len(set(made)) == 2 and session._table.shown.state == "ready"


class Failing(ScriptedReader):
    def __init__(self):
        super().__init__()
        self.fail = lambda gray: False

    def read(self, gray):
        if self.fail(gray):
            raise TimeoutError("text recognition did not answer")
        return super().read(gray)


@pytest.fixture
def slow(table):
    session, _, cards = table
    session.reader = Failing()
    return session, session.reader, cards


@pytest.mark.parametrize("part", ["whole", "lower"])
def test_a_picture_the_reader_missed_leaves_the_card_open_and_counts_nothing(slow, part):
    session, reader, cards = slow
    reader.show(*A)
    reader.whole.append(line("TSTA-EN001", 720, 1030))
    reader.fail = lambda gray: (gray.shape[0] > 1000) == (part == "whole")
    for _ in range(3):
        events = session.add_frame(photo(cards[10000001]), FrameMeta("x", placement="1"))
        assert (events[0].accepted, events[0].reason, events[0].more) == (False, "not_read", True)
    open_item = session._table.shown
    assert (open_item.state, open_item.reason) == ("needs_review", "not_read")
    reader.fail = lambda gray: False
    item = items(session.add_frame(photo(cards[10000001]), FrameMeta("x", placement="1")))[-1]    # the same capture
    assert (item.id, item.reason, item.pictures) == (open_item.id, "set_code", 1)                 # still one vote
    assert session._table.evidence.reads == {"TSTA-EN001": 1}


@pytest.mark.parametrize("read", [[], [line("vmbxqz", 300, 300), line("kkwpfh", 300, 700), line("zzgrw", 300, 1000)]])
def test_the_same_picture_can_be_read_by_a_better_reader_if_no_card_was_named(table, read):
    """As the simple reader of macOS sees a card that lies upside down: no text, or such that says nothing."""
    session, reader, cards = table
    reader.whole = reader.lower = read
    first = session.add_frame(photo(cards[10000001]), FrameMeta("x", placement="1", item="own"))
    assert not items(first) and first[0].accepted == bool(read)
    reader.show(*A)
    named = items(session.add_frame(photo(cards[10000001]), FrameMeta("x", placement="1", item="own")))[-1]
    assert (named.id, named.name) == ("own", A[0])


def test_a_reader_that_stumbles_once_costs_nothing(slow):
    session, reader, cards = slow
    calls = iter([True])
    reader.fail = lambda gray: next(calls, False)
    assert items(lay(session, reader, cards, A, "1"))[-1].state == "ready"


def test_an_unread_picture_of_a_new_card_does_not_vanish_behind_the_one_before(slow):
    session, reader, cards = slow
    first = ready(session, reader, cards)
    reader.fail = lambda gray: True
    events = session.add_frame(photo(cards[10000002]), FrameMeta("n", placement="2", covered=.9))
    assert items(events)[-1].id != first.id and items(events)[-1].reason == "not_read"
    assert not items(session.add_frame(photo(cards[10000002]), FrameMeta("m", placement="3", covered=.1)))


# -- no wrong printing ---------------------------------------------------

# -- a helper reads what stays open --------------------------------------------------------------


@pytest.fixture
def asked(table):
    """The name is read, the code and the edition are not, and somebody answers questions."""
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, edition=False)
    session.use_helper(True)
    return session, reader, cards


def ask(session, picture, name, **meta):
    session.add_frame(picture, FrameMeta(name, **meta))
    return session.take_questions()


def test_a_card_that_stays_open_is_a_question_with_pictures_of_both_places(asked):
    session, _reader, cards = asked
    question, = ask(session, photo(cards[10000001]), "a")
    assert (question.item_id, question.card_id) == ("item-1", 10000001) and {"TSTA-EN001", "TSTB-EN044"} < set(question.codes)
    sizes = [cv2.imdecode(np.frombuffer(one, np.uint8), 0).shape for one in (question.code, *question.edition)]
    assert sizes == [(288, 864), (150, 828), (180, 828)]
    assert ask(session, photo(cards[10000001]), "b") == []          # no sharper than the one before
    session.use_helper(False)
    assert ask(session, photo(cards[10000002]), "c", placement="2") == []


def test_what_the_helper_read_settles_the_card_like_any_other_evidence(asked):
    session, _reader, cards = asked
    ask(session, photo(cards[10000001]), "a")
    session._touched.clear()
    item = session.take_help(Answer("item-1", 10000001, "TSTA-EN001"))
    assert (item.set_code.value, item.rarity.value, item.open) == ("TSTA-EN001", "Super Rare", ("edition",)) and session._touched == {"item-1"}
    item = session.take_help(Answer("item-1", 10000001, None, True))
    assert item.state == "ready" and item.first_edition.value is True
    assert session.take_help(Answer("item-1", 10000001, "TSTB-EN044")) is None and session._table.shown is item
    settled, = session.take_questions()
    assert not settled and settled.item_id == "item-1"
    session.add_frame(photo(cards[10000001]), FrameMeta("b"))
    assert session._table.shown.set_code.value == "TSTA-EN001"


def test_it_counts_for_a_card_that_lies_there_no_more(asked):
    session, _reader, cards = asked
    ask(session, photo(cards[10000001]), "a", device="d", placement="1")
    placed = session._table
    placed.evidence.release()                                       # as for every older card
    session.add_frame(photo(cards[10000002]), FrameMeta("b", device="d", placement="2"))
    assert session.take_help(Answer(placed.id, 10000001, "TSTA-EN001", True)).state == "ready"


def test_nothing_is_asked_about_a_card_that_is_taken_again_but_about_the_new_one(asked):
    session, _reader, cards = asked
    ask(session, photo(cards[10000001]), "a", device="d", placement="1")
    session.forget("item-1", again=True)
    assert [bool(one) for one in session.take_questions()] == [False]
    assert ask(session, photo(cards[10000001]), "late", device="d", placement="1") == []
    assert session.take_help(Answer("item-1", 10000001, "TSTA-EN001", True)) is None
    question, = ask(session, photo(cards[10000001]), "b", device="d", placement="2")
    assert question and question.item_id == session._table.id != "item-1"


@pytest.mark.parametrize("why", ["person", "cleared", "unknown item", "another card", "code of another card", "another code in between"])
def test_an_answer_that_comes_too_late_or_fits_nothing_changes_nothing(asked, why):
    session, reader, cards = asked
    ask(session, photo(cards[10000001]), "a")
    shown, answer = session._table.shown, Answer("item-1", 10000001, "TSTA-EN001", True)
    if why == "person":
        session.forget("item-1")
    elif why == "cleared":
        session.clear()
    elif why == "unknown item":
        answer = replace(answer, item_id="item-9")
    elif why == "another card":
        answer = replace(answer, card_id=10000002)
    elif why == "code of another card":
        answer = replace(answer, code="TSTC-EN003", first_edition=False)
    else:
        session._table.other = session._table.evidence
    if why in ("person", "cleared"):
        assert [bool(one) for one in session.take_questions()] == [False]       # nobody has to look any more
    assert session.take_help(answer) is None
    assert session._table is None or session._table.shown == shown


@pytest.mark.parametrize("read, times, code", [
    ("TSTA-EN001", 1, "TSTA-EN001"), ("TSTA-ENOOI", 1, "TSTA-EN001"), ("TSTB-EN044", 1, None),     # another one of this card
    ("TSTA-EN007", 1, None), ("ZZTA-EN003", 2, None)])                                             # another digit; a code the catalogue lacks
def test_the_helper_never_stands_against_what_was_read(tmp_path, read, times, code):
    evidence = evidence_of(tmp_path, ["TSTA-EN001", "TSTB-EN044"], None, times, lower=[line(read, 760, 40)])
    evidence.help("TSTA-EN001", False)
    assert evidence.code() == code


def test_the_edition_of_the_helper_does_not_stand_against_another_line_and_adds_no_language(tmp_path):
    limited = evidence_of(tmp_path, ["TSTA-EN001"], None, lower=[line("Limited Edition", 200, 420)])
    nothing = evidence_of(tmp_path, ["TSTA-EN001"], None)
    for evidence, first in ((limited, False), (nothing, True)):
        evidence.help(None, True)
        assert evidence.first_edition() is first and evidence.language is None and evidence.code() is None


@pytest.fixture
def unknown(table):
    """The reader sees nothing at all, but the device saw a card being laid down, and somebody answers questions."""
    session, reader, cards = table
    session.use_helper(True)
    return session, reader, cards


def put(session, picture, name, number=1, **meta):
    meta = {"device": "d", "placement": str(number), "item": f"laid-{number}", "card": True, "began": "laid", **meta}
    session.add_frame(picture, FrameMeta(name, **meta))
    return [one for one in session.take_questions() if one]


def blank_picture(shade=120):
    return np.full((1920, 1080, 3), shade, np.uint8)


def test_a_card_nothing_was_read_of_is_a_question_with_the_whole_picture(unknown):
    session, _reader, cards = unknown
    question, = put(session, photo(cards[10000001]), "a")
    assert (question.item_id, question.card_id, question.code, question.edition) == ("laid-1", 0, None, ())
    assert cv2.imdecode(np.frombuffer(question.whole, np.uint8), 0).shape == (1024, 576)
    assert not session._known and put(session, photo(cards[10000001]), "b") == []       # no sharper than the one before


@pytest.mark.parametrize("meta", [{"card": False}, {"began": "moved"}, {"item": None}])
def test_an_empty_table_or_a_moved_card_is_not_asked_about(unknown, meta):
    session, _reader, cards = unknown
    assert put(session, photo(cards[10000001]), "a", **meta) == []


def test_without_a_helper_nothing_is_asked_kept_or_changed(table):
    session, _reader, cards = table
    assert put(session, photo(cards[10000001]), "a") == [] and not session._unread and not session._known
    assert session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra")) is None


@pytest.mark.parametrize("name", ["Lantern Keeper Ondra", "LANTERN KEEPER 0NDRA", "Laternenhüterin Ondra"])
def test_the_name_of_the_helper_counts_when_the_artwork_fits(unknown, name):
    session, _reader, cards = unknown
    put(session, photo(cards[10000001]), "a")
    item = session.take_help(Answer("laid-1", 0, name=name))
    assert (item.id, item.name) == ("laid-1", "Lantern Keeper Ondra") and "unconfirmed" not in item.open and "artwork" in item.evidence
    question, = session.take_questions()                            # now what is printed on it can be asked
    assert question.card_id == 10000001 and question.code and question.edition


@pytest.mark.parametrize("name, code, reason", [
    ("Lantern Keeper Ondra", None, "unconfirmed"),                  # the name alone
    ("Lantern Keeper Ondra", "TSTA-FN001", "set_code"),             # and its code, with a small misreading
    ("Lantern Keeper Ondra", "TSTA-EN002", "unconfirmed"),          # the code of another card
    ("Lantern Keeper Ondra", "BT-068 SR", "unconfirmed")])          # no code at all
def test_without_the_artwork_only_its_set_code_confirms_the_name(unknown, name, code, reason):
    session, _reader, _cards = unknown
    put(session, blank_picture(), "a")
    item = session.take_help(Answer("laid-1", 0, code, name=name))
    assert (item.name, item.reason, item.state) == ("Lantern Keeper Ondra", reason, "needs_review")
    assert item.set_code.state != "certain"


def test_the_code_of_another_card_stands_against_name_and_artwork(unknown):
    session, _reader, cards = unknown
    put(session, photo(cards[10000001]), "a")
    assert session.take_help(Answer("laid-1", 0, "TSTA-EN002", name="Lantern Keeper Ondra")).reason == "unconfirmed"


@pytest.mark.parametrize("name", ["Harbour of the Silent Bell", "王の記憶", "SPELLCASTER/FUSION/EFFECT", "Lan"])
def test_a_name_no_card_has_brings_up_no_card(unknown, name):
    session, _reader, cards = unknown
    put(session, photo(cards[10000001]), "a")
    assert session.take_help(Answer("laid-1", 0, "TSTA-EN001", name=name)) is None and not session._known


@pytest.mark.parametrize("same", [True, False])
def test_what_the_scanner_reads_itself_counts_more_than_a_guess(unknown, same):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra" if same else "Clockwork Heron"))
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name in "bc":
        event, *_ = session.add_frame(photo(cards[10000001]), FrameMeta(name, device="d", placement="1", item="laid-1", card=True))
    shown = session._known["laid-1"].shown
    assert event.item_id == "laid-1" and len(session._known) == 1 and (shown.name, shown.state) == ("Lantern Keeper Ondra", "ready")


@pytest.mark.parametrize("why", ["read meanwhile", "person", "cleared", "switched off"])
def test_a_name_that_comes_too_late_changes_nothing(unknown, why):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    if why == "read meanwhile":
        reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
        put(session, photo(cards[10000001]), "b")
    elif why == "person":
        session.forget("laid-1")
    elif why == "cleared":
        session.clear()
    else:
        session.use_helper(False)
    before = {item_id: placed.shown for item_id, placed in session._known.items()}
    assert session.take_help(Answer("laid-1", 0, "TSTA-EN002", name="Clockwork Heron")) is None
    assert {item_id: placed.shown for item_id, placed in session._known.items()} == before


def test_a_late_name_goes_to_its_own_card_and_not_to_the_one_that_lies_there_now(unknown):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    put(session, photo(cards[10000002]), "b", 2)
    table = session._table
    item = session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    assert (item.id, item.name) == ("laid-1", "Lantern Keeper Ondra") and session._table is table and table.shown.name == "Clockwork Heron"


@pytest.mark.parametrize("answered", ["before", "after"])
def test_a_second_card_that_could_not_be_read_keeps_its_own_entry_when_moved(unknown, answered):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    if answered == "before":
        session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    put(session, blank_picture(), "b", 2)
    if answered == "after":
        session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    for name in "cd":
        put(session, photo(cards[10000002]), name, 3, began="moved", item="laid-2")
    guess = session._known["laid-1"]
    assert guess.guessed and guess.shown.name == "Lantern Keeper Ondra"
    assert [one.shown.name for item_id, one in session._known.items() if item_id != "laid-1"] == ["Clockwork Heron"]


@pytest.mark.parametrize("answered", ["before", "after"])
def test_a_card_read_well_does_not_ask_about_the_line_only_the_helper_named(unknown, answered):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    if answered == "before":
        session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name, began in (("b", None), ("c", "moved"), ("d", "moved")):
        put(session, photo(cards[10000001]), name, 2, began=began)
    if answered == "after":
        session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    guess, good = session._known["laid-1"], session._known["laid-2"]
    assert (good.shown.state, good.shown.repeats) == ("ready", None) and guess.guessed and guess.shown.state == "needs_review"


@pytest.mark.parametrize("corrected", [False, True])
def test_movement_after_a_person_settled_a_guess(unknown, corrected):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    if corrected:
        session.forget("laid-1", card_id=10000002)
    else:
        session.forget("laid-1")
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    for name in "bc":
        put(session, photo(cards[10000002]), name, 2, began="moved")
    if corrected:
        assert list(session._known) == ["laid-1"]   # the card the person chose is still there
        assert session._table.id == "laid-1"
    else:
        assert list(session._known) == ["laid-1", "laid-2"]
        assert session._known["laid-1"].shown.name == "Lantern Keeper Ondra"
        assert session._known["laid-2"].shown.name == "Clockwork Heron"


def test_a_line_named_by_the_helper_and_confirmed_by_a_person_is_asked_about(unknown):
    session, reader, cards = unknown
    put(session, blank_picture(), "a")
    session.take_help(Answer("laid-1", 0, name="Lantern Keeper Ondra"))
    session.forget("laid-1")
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name in "bc":
        put(session, photo(cards[10000001]), name, 2, began=None)
    assert [(one.shown.reason, one.shown.repeats) for item_id, one in session._known.items() if item_id != "laid-1"] == [("same_card", "laid-1")]


def test_only_the_newest_pictures_wait_for_the_helper(unknown):
    session, _reader, _cards = unknown
    for number in range(1, 10):
        put(session, blank_picture(), f"{number}", number)
    assert list(session._unread) == [f"laid-{number}" for number in range(4, 10)]


def evidence_of(tmp_path, codes, net, frames=1, lower=(), whole=(), **options):
    card = photo(picture_of(1, tmp_path))
    where = Picture(card).locate([1], str(tmp_path))
    evidence = PrintEvidence(dict.fromkeys(codes, ""), False, net, **options)
    for _ in range(frames):
        evidence.add(card, where.matrix, whole, lower)
    return evidence


@pytest.mark.parametrize("neighbour, accepted", [(-9., None), (-3.5, None), (-6.5, "TSTA-EN023")])
def test_a_code_one_digit_off_is_not_taken_for_the_listed_one(tmp_path, neighbour, accepted):
    """...025 is printed and missing in the catalogue; ...023 is listed. Its score alone looks fine."""
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTA-EN025": 0. if neighbour == -9. else neighbour})
    assert evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net).code() == accepted


@pytest.mark.parametrize("other, located, scores, accepted", [
    ("TSTB-EN044", True, {}, "TSTA-EN023"),                                     # too blurred for the network, and nothing alike
    ("TSTA-EN025", True, {}, None), ("TSTC-EN023", True, {}, None),             # one misread character could make it of the other
    ("TSTB-EN044", False, {}, None),                                            # which card it is, is not certain itself
    ("TSTB-EN044", True, {"TSTA-EN023": -5., "TSTA-EN026": -2.}, None),         # the network clearly sees another one
    ("TSTB-EN044", True, None, None)])                                          # nobody had a second look
def test_a_code_read_once_is_enough_if_no_other_printing_is_like_it(tmp_path, other, located, scores, accepted):
    evidence = evidence_of(tmp_path, ["TSTA-EN023", other], None if scores is None else SeesText(scores), lower=[line("TSTA-EN023", 760, 40)])
    evidence.located = located
    assert evidence.code() == accepted


def test_the_neighbour_in_a_series_is_not_as_good_as_its_artwork():
    """"LV2" and "LV4" share type, effect and all but one character of the title; the one printed may be missing in the catalogue."""
    from src.services.scanner.core.catalog import NameMatch
    sure = NameMatch(None, 1., .9, False, "EN", True, False, 12.)
    assert sure.confirmed and not replace(sure, title=.96).confirmed


def test_the_passcode_beside_the_title_is_as_good_as_the_artwork():
    """A spell has no type, ATK or DEF to agree with, and a reflection or a thumb can hide its artwork."""
    from src.services.scanner.core.catalog import NameMatch
    seen = NameMatch(None, .85, 0., True, "EN")
    assert seen.confirmed
    assert not replace(seen, title=.7).confirmed            # it may stand on a card below this one
    assert not replace(seen, passcode=False).confirmed


def test_the_only_rarity_of_a_likely_code_is_shown_but_not_certain(tmp_path):
    item = suggested(tmp_path, "TSTA-EN001", pictures="a", sets=("TSTA-EN001", "TSTA-EN007"))
    assert (item.set_code.state, item.rarity.value, item.rarity.state, item.state) == ("suggested", "Common", "suggested", "needs_review")


def test_a_code_cannot_be_on_a_card_if_only_others_have_it_or_no_set_does():
    catalog = CoreCatalog({"en": [record(1, "Tin Owl", LANTERN, [("TSTA-EN023", "Common"), ("OLD-012", "Common"), ("TSTB-EN050", "Common")]),
                                  record(2, "Tin Fox", CLOCK, [("TSTA-EN025", "Common"), ("OLD-013", "Common"), ("TSTB-EN050", "Rare")])]})
    owl = catalog.by_id[1]
    assert all(catalog.cannot_be_on(code, owl) for code in ("TSTA-EN025", "TSTA-DE025", "OLD-013", "OLD-G013", "TSTX-EN023"))
    assert not any(catalog.cannot_be_on(code, owl) for code in ("TSTA-EN023", "TSTA-DE023", "TSTB-EN050", "TSTA-EN026", "OLD-014"))


@pytest.mark.parametrize("located, listed, accepted", [(True, True, "TSTA-EN023"), (False, True, None), (True, False, None)])
def test_a_code_of_another_card_is_no_rival_once_the_artwork_says_which_card_it_is(tmp_path, located, listed, accepted):
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTA-EN025": -3.5})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, impossible=lambda code: listed and code == "TSTA-EN025")
    evidence.located = located
    assert evidence.code() == accepted


@pytest.mark.parametrize("missing, accepted", [(-2.5, "TSTA-EN023"), (-1.5, None)])
def test_a_code_of_a_set_the_catalogue_lacks_makes_a_question_if_it_is_seen_better(tmp_path, missing, accepted):
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTX-EN023": missing})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, impossible=lambda code: code.startswith("TSTX"))
    evidence.located = True
    assert evidence.code() == accepted


@pytest.mark.parametrize("read, proof, accepted", [
    ("TSTA-EN023", True, "TSTA-EN023"), ("TSTA-EN023", False, None),    # only of a reader that may prove something
    ("TSTX-EN023", True, None), (None, True, None)])
def test_a_reader_that_read_the_code_settles_it_against_a_set_nobody_lists(tmp_path, read, proof, accepted):
    from dataclasses import replace as changed
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTX-EN023": 5.})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, impossible=lambda code: code.startswith("TSTX"),
                           lower=[changed(code_line(read), proof=proof)] if read else [])
    evidence.located = True
    assert evidence.code() == accepted


def seen_glyphs(*texts):
    """A network without a file, and what it would see if it read each of these texts."""
    from src.services.scanner.core.small_print import View
    net = GlyphNet.__new__(GlyphNet)
    net._columns = {char: at for at, char in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")}
    blank, views = len(net._columns), []
    for text in texts:
        log = np.full((2 * len(text) + 1, blank + 1), -9.)
        for at, char in enumerate(text):
            log[2 * at, blank] = log[2 * at + 1, net._columns[char]] = -.01
        log[-1, blank] = -.01
        views.append(View(log.astype(np.float16), float(log.max(1).sum())))
    return net, views


@pytest.mark.parametrize("seen, printed, other", [
    ("TSTAFENOS7", "TSTA-EN057", "TSTA-EN037"),     # the dash, the 0 and the 5
    ("TSTFENII3", "TSTI-EN113", "TSTF-EN113"),      # "I-" as one letter, the 1
    ("TSTA-ENTT3", "TSTA-EN113", "TSTA-EN123"),     # the 1 without its foot
    ("TSTAEN0A8", "TSTA-EN048", "TSTA-EN068"),      # no dash at all, the 4
    ("TSTA-ENUTS", "TSTA-EN078", "TSTA-EN079"),     # the 0, the 7 and the 8
])
def test_the_network_is_known_to_misread_small_glyphs(seen, printed, other):
    net, views = seen_glyphs(seen)
    fits = net.explain_codes(views, [printed, other])
    assert fits[printed] > -9 and fits[printed] > fits[other] + 1.5
    assert net.explain(views, [printed])[printed] < -9              # as ordinary print it is not that text
    net, views = seen_glyphs(printed)
    plain, known = net.explain(views, [printed]), net.explain_codes(views, [printed])
    assert abs(plain[printed] - known[printed]) < .1                # what is read as printed gains nothing


@pytest.mark.parametrize("read, accepted", [([], "TSTA-EN023"), (["TSTX-EN023"], None)])
def test_a_read_code_of_an_unknown_set_needs_less_to_make_it_a_question(tmp_path, read, accepted):
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTX-EN023": -2.})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, impossible=lambda code: code.startswith("TSTX"),
                           lower=[code_line(text) for text in read])
    evidence.located = True
    assert evidence.code() == accepted


def test_a_code_the_catalogue_lists_on_the_card_can_be_on_it_whatever_its_form():
    catalog = CoreCatalog({"en": [record(1, "Tin Owl", LANTERN, [("TSTA-SE1", "Common"), ("TS49", "Common")])]})
    assert not catalog.cannot_be_on("TSTA-SE1", catalog.by_id[1]) and not catalog.cannot_be_on("TS49", catalog.by_id[1])


@pytest.mark.parametrize("own, gap, located, accepted", [
    (-6.5, -8., True, "TSTA-EN023"), (-6.5, -8., False, None),      # clearly seen, and few codes are left
    (-7.5, -9., True, None), (-6.5, -7., True, None),               # not clearly seen; a number missing in the catalogue close by
])
def test_a_clearly_seen_code_needs_a_smaller_lead_once_the_card_is_located(tmp_path, own, gap, located, accepted):
    net = SeesText({"TSTA-EN023": own, "TSTB-EN044": -19., "TSTA-EN025": gap})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, impossible=lambda code: code[:4] not in ("TSTA", "TSTB"))
    evidence.located = located
    assert evidence.code() == accepted


@pytest.mark.parametrize("read, times, accepted", [("TSTA-EN027", 1, "TSTA-EN023"), ("TSTA-EN025", 1, None), ("TSTA-EN027", 2, None)])
def test_a_misreading_that_cannot_be_on_this_card_is_no_contradiction_unless_repeated(tmp_path, read, times, accepted):
    net = SeesText({"TSTA-EN023": -1., "TSTB-EN044": -19.})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, frames=times, lower=[line(read, 760, 40)],
                           impossible=lambda code: code == "TSTA-EN027")
    evidence.located = True
    assert evidence.code() == accepted


def test_what_cannot_be_on_the_card_is_known_again_after_a_restart(table, tmp_path):
    session, reader, cards = table
    lay(session, reader, cards, A, "1")
    _, placed, rest = session.changes()
    other = ScanSession(session.catalog, reader, str(tmp_path))
    other.restore(pickle.loads(pickle.dumps(placed)), pickle.loads(pickle.dumps(rest)))
    (one,) = other._known.values()
    assert one.evidence.located and one.evidence._impossible("TSTA-EN002") and not one.evidence._impossible("TSTA-EN003")


@pytest.mark.parametrize("language, other, accepted", [
    (None, 0., None), ("EN", 0., "TSTA-EN023"), ("FR", 0., None),   # the text says which region it can be
    ("EN", -4.5, None),                                             # but the neighbour one digit away still counts
])
def test_the_language_of_the_text_rules_out_other_regions(tmp_path, language, other, accepted):
    near = -20. if other == 0. else other
    net = SeesText({"TSTA-EN023": -3., "TSTA-FR023": -5., "TSTB-EN044": -19., "TSTA-EN025": near})
    evidence = evidence_of(tmp_path, ["TSTA-EN023", "TSTA-FR023", "TSTB-EN044"], net)
    evidence.language = language
    assert evidence.code() == accepted


@pytest.mark.parametrize("read, accepted", [(False, None), (True, "TSTA-EN023")])
def test_without_any_reading_the_lead_over_neighbours_must_be_larger(tmp_path, read, accepted):
    net = SeesText({"TSTA-EN023": -3., "TSTB-EN044": -19., "TSTA-EN025": -5.5})
    lower = [line("TSTA-EN023", 760, 40)] if read else []
    assert evidence_of(tmp_path, ["TSTA-EN023", "TSTB-EN044"], net, lower=lower).code() == accepted


def test_a_single_reading_of_another_code_stops_the_network(tmp_path):
    net = SeesText({"TSTA-EN023": 0.})
    printed = [line("TSTA-EN025", 760, 40)]
    assert evidence_of(tmp_path, ["TSTA-EN023"], net).code() == "TSTA-EN023"
    assert evidence_of(tmp_path, ["TSTA-EN023"], net, lower=printed).code() is None


@pytest.mark.parametrize("read, accepted", [("SDK-007", None), ("SDK-001", "SDK-001"), ("RA05-044", "SDK-001")])
def test_old_codes_without_a_region_are_compared_as_well(tmp_path, read, accepted):
    codes = ["SDK-001"] if read.startswith("SDK") else ["TSTA-EN044"]
    evidence = evidence_of(tmp_path, codes, SeesText({codes[0]: 0.}), lower=[line(read, 760, 40)])
    assert evidence.code() == (accepted if read.startswith("SDK") else codes[0])


def test_a_code_counts_only_at_its_place_on_this_card(table):
    session, reader, cards = table
    for foreign in ((700, 1700), (60, 1000), (430, 500)):   # beside the card, left of it, on its artwork
        session.clear()
        reader.show(A[0], A[1])
        reader.whole.append(line("TSTB-EN044", *foreign))
        for name in "abc":
            session.add_frame(photo(cards[10000001]), FrameMeta(f"{foreign}{name}"))
        assert session._table.shown.reason == "set_code" and not session._table.evidence.reads
    session.clear()
    reader.show(A[0], A[1])
    reader.whole.append(line("TSTA-EN001", 720, 1030))      # where it is printed
    for name in "xy":
        events = session.add_frame(photo(cards[10000001]), FrameMeta(name))
    assert items(events)[-1].state == "ready"


def test_one_picture_is_one_vote_however_often_the_code_is_read_in_it(table):
    session, reader, cards = table
    reader.show(*A)
    reader.whole.append(line("TSTA-EN001", 720, 1030))
    item = items(session.add_frame(photo(cards[10000001]), FrameMeta("x")))[-1]
    assert (item.state, item.reason) == ("needs_review", "set_code")


@pytest.mark.parametrize("sets, options", [
    ([("TSTA-EN001", "Ultra Rare"), ("TSTA-EN001", "Secret Rare"), ("TSTA-DE001", "Ultra Rare")],
     ("Ultra Rare", "Secret Rare")),
    ([("TSTA-DE001", "New")], ()),
    ([("TSTA-DE001", "Reprint"), ("TSTA-EN001", "Common")], ("Common",)),
    ([("TSTA-DE001", "Common"), ("TSTA-EN001", "Common")], None),
])
def test_an_incomplete_regional_listing_does_not_decide_the_rarity(tmp_path, sets, options):
    card, reader = photo(picture_of(10000001, tmp_path)), ScriptedReader()
    session = ScanSession(CoreCatalog({"en": [record(10000001, A[0], LANTERN, sets)]}), reader, str(tmp_path))
    reader.show(A[0], "unreadable", "TSTA-DE001")
    for name in "ab":
        session.add_frame(card, FrameMeta(name))
    item = session._table.shown
    if options is None:
        assert (item.state, item.rarity.value) == ("ready", "Common")
    else:
        assert (item.reason, item.rarity.value, item.rarity.options) == ("rarity", None, options)


@pytest.mark.parametrize("text, first", [
    *((text, True) for text in ("1st Edition", "Ist Edition", "lst Edition", "1. Auflage", "1a Edizione",
                                "1ª Edición", "1a Edição", "1re Édition", "1e Edition", "1ère édition",
                                "8963139 1st Edition")),
    *((text, False) for text in ("Limited Edition", "Limlted Edition", "Llmited Edition", "LIMITED EDITION",
                                 "Limitierte Auflage", "Llmitierte Auflagc", "Edizione Limitata", "Duel Termlnal Edition", "Unlimited Edition")),
    *((text, None) for text in ("Lirnited Edition", "Edition",
                                "L EDITION", "I EDITION", "1 EDITION", "|EDITION 1", "Lre Auflage", "Due l l Edifion",
                                "8963139 1 Edition")),       # what is left of other words, or a number before it
])
def test_only_a_line_that_says_first_is_a_first_edition(tmp_path, text, first):
    evidence = evidence_of(tmp_path, ["TSTA-EN001"], None, 3, lower=[line(text, 200, 420)])
    assert evidence.first_edition() is first


@pytest.mark.parametrize("text, first", [
    ("12345678 1st Edition", True), ('345678 1" Edition', True), ("5678 1 Edition", True), ("12345678 1. Auflage", True),
    ("12345678 LIMITED EDITION", None),                     # no place, so it only stops a wrong "first"
    ("87654321 1st Edition", None), ("4321 1 Edition", None),   # another card's
    ("12345678 1 EDITION", None), ("12345678 I Edition", None), ("12345678", None), ("1st Edition", None),
])
def test_the_line_behind_the_passcode_of_this_card_needs_no_place(tmp_path, text, first):
    evidence = PrintEvidence({"TSTA-EN001": "TSTA-EN001"}, False, None, passcodes=[12345678])
    evidence.count(evidence.look(None, None, [line(text, 200, 420)], []))
    assert evidence.first_edition() is first and evidence.pictures == 0


def test_the_line_behind_the_passcode_counts_on_a_placed_card_wherever_it_is_read(tmp_path):
    evidence = evidence_of(tmp_path, ["TSTA-EN001"], None, whole=[line("12345678 1st Edition", 900, 900)], passcodes=[12345678])
    assert evidence.pictures == 1 and evidence.first_edition() is True


def test_a_line_read_in_full_is_no_answer_beside_a_first_edition(tmp_path):
    evidence = evidence_of(tmp_path, ["TSTA-EN001"], None, lower=[line("1st Edition", 200, 420)])
    more = evidence_of(tmp_path, ["TSTA-EN001"], None, lower=[line("LIMITED EDITION", 200, 420)])
    evidence.count(more._editions[0])
    assert evidence.first_edition() is None


def test_another_edition_is_only_certain_from_a_reader_that_may_prove_something(tmp_path):
    from dataclasses import replace as changed
    for proof, first in ((True, False), (False, None)):
        evidence = evidence_of(tmp_path, ["TSTA-EN001"], None, lower=[changed(line("LIMITED EDITION", 200, 420), proof=proof)])
        assert evidence.first_edition() is first and evidence.edition_hint() is False


def passcode_line(text="12345678", x=27., y=379.):
    from src.services.scanner.core.small_print import _LOWER_SCALE, _LOWER_TOP
    middle, height, width = (y - _LOWER_TOP) * _LOWER_SCALE, 8 * _LOWER_SCALE, 34 * _LOWER_SCALE
    return line(text, x * _LOWER_SCALE - width / 2, middle - height / 2, width, height)


class WordAt(SeesText):
    """The code is clear; "Edition" explains its place by ``word`` better than nothing."""
    def __init__(self, code, word):
        super().__init__({code: 0., "": 0., "Edition": word}, lambda text: -50.)


@pytest.mark.parametrize("code, word, lower, first", [
    ("TSTA-EN001", -5., [passcode_line()], False),
    ("TSTA-001", 3., [passcode_line()], False),
    ("TSTA-EN001", 7., [passcode_line()], None),                    # a trace of something
    ("TSTA-EN001", -5., [], None),                                  # the bottom of the card is not known to be visible
    ("TSTA-EN001", -5., [passcode_line("87654321")], None),         # another card lies there
    ("TSTA-EN001", -5., [passcode_line(x=90.)], None),              # the card is not where it was thought to be
    ("TSTA-EN001", -5., [passcode_line(y=350.)], None),
    ("TSTA-FR001", -5., [passcode_line()], None),                   # the network was never tried on such a line
])
def test_an_empty_place_is_an_answer_only_where_the_passcode_is_readable(tmp_path, code, word, lower, first):
    evidence = evidence_of(tmp_path, [code], WordAt(code, word), lower=lower, passcodes=[12345678])
    assert evidence.code() == code and evidence.first_edition() is first


@pytest.mark.parametrize("left, top, shade, first", [
    (48, 374, 130, False),                  # like the rest of the card
    (48, 374, 255, None), (26, 280, 255, None),     # a reflection, at the bottom or under the picture
    (48, 374, 60, None), (26, 280, 60, None),       # a finger or a shadow
])
def test_a_place_lit_differently_from_the_rest_is_not_taken_for_empty(left, top, shade, first):
    card = np.full((CARD_H, CARD_W), 130, np.uint8)
    card[top - 2:top + 13, left:left + 50] = shade
    evidence = PrintEvidence({"TSTA-EN001": ""}, False, WordAt("TSTA-EN001", -5.), passcodes=[12345678])
    evidence.add(card, np.eye(3), [], [passcode_line()])
    assert evidence.code() == "TSTA-EN001" and evidence.first_edition() is first


def edition_look(code="TSTA-EN001", hints=(), **seen):
    from src.services.scanner.core.small_print import PrintLook
    seen = {"edition_at_bottom": seen.get("edition_word", False), **seen}
    return PrintLook(set(hints), True, {code} if code else set(), supported={code} if code else set(), **seen)


@pytest.mark.parametrize("more", [dict(edition_trace=True), dict(edition_read=True), dict(edition_word=True),
                                  dict(edition_other=True), dict(code=None, edition_trace=True)])
def test_one_picture_with_something_in_the_empty_place_makes_it_a_question(more):
    for order in (1, -1):
        evidence = PrintEvidence({"TSTA-EN001": "TSTA-EN001"}, False, None)
        for look in (edition_look(edition_empty=True), edition_look(), edition_look(**more))[::order]:
            evidence.count(look)
        assert evidence.code() == "TSTA-EN001" and evidence.first_edition() is None


@pytest.mark.parametrize("code, language, first", [
    ("TSTA-EN001", None, True), ("TSTA-DE001", None, True), ("TSTA-001", None, True), ("TSTA-001", "EN", True),
    ("TSTA-FR001", None, None), ("TSTA-001", "FR", None), ("TSTA-IT001", "IT", None)])
def test_where_the_word_comes_first_in_every_line_a_clear_first_is_needed(code, language, first):
    """"Édition Limitée" with glare on its end: the word alone does not tell it from "1re Édition"."""
    evidence = PrintEvidence({code: code}, False, None)
    evidence.language, evidence.located = language, True
    for _ in range(2):
        evidence.count(edition_look(code, edition_word=True))
    assert (evidence.code(), evidence.first_edition(), evidence.edition_hint()) == (code, first, True)
    evidence.count(edition_look(code, edition_word=True, edition_first=True))
    assert evidence.first_edition() is True


@pytest.mark.parametrize("bottom, first", [(True, True), (False, None)])
def test_under_the_picture_a_clear_first_is_needed(bottom, first):
    """Nobody has measured where the word stands in a "Limited Edition" there."""
    evidence = PrintEvidence({"TSTA-EN001": "TSTA-EN001"}, False, None)
    for _ in range(2):
        evidence.count(edition_look(edition_word=True, edition_at_bottom=bottom))
    assert (evidence.first_edition(), evidence.edition_hint()) == (first, True)
    evidence.count(edition_look(edition_word=True, edition_first=True, edition_at_bottom=bottom))
    assert evidence.first_edition() is True

    class Net(SeesText):
        calls = 0

        def explain(self, views, texts, worst=-20.):
            if "" in texts and "1st" not in texts and "Edition" in texts:
                Net.calls += 1
                return {text: (30. if bottom or Net.calls > 6 else -30.) if text == "Edition" else 0. if text == "" else -50. for text in texts}
            return {text: 0. if text in ("", "1st", "1stEdition") else -50. for text in texts}
    seen = read_edition(np.zeros((1564, 1072), np.uint8), np.diag([4., 4., 1.]), Net({}))
    assert (seen.has_word, seen.is_first, seen.at_bottom) == (True, False, bottom)


@pytest.mark.parametrize("shown, other, first", [
    (dict(edition_word=True), dict(code=None, edition_word=True, edition_first=True), True),
    (dict(), dict(code=None, edition_word=True, edition_first=True), None),     # perhaps another copy
    (dict(edition_word=True), dict(), True),
    (dict(edition_word=True), dict(edition_other=True), None),
    (dict(), dict(code=None, free={"TSTB-EN002"}, edition_word=True, edition_first=True), None),
    (dict(), dict(code=None, hints={"TSTB-EN002"}, edition_word=True, edition_first=True), None),
])
def test_a_picture_without_a_code_adds_only_to_a_line_that_is_seen(shown, other, first):
    evidence = PrintEvidence({"TSTA-EN001": "TSTA-EN001"}, False, None, impossible=lambda code: code == "TSTB-EN002")
    evidence.located = True
    for look in (edition_look(**shown), edition_look(**shown), edition_look(**other)):
        evidence.count(look)
    assert evidence.code() == "TSTA-EN001" and evidence.first_edition() is first


@pytest.mark.parametrize("word, one, limited, first", [
    (30., 5., -20., True),
    (30., -.5, -20., True),         # hardly to be read, but no more like the end of "Limited"
    (30., -9., -20., None),         # something else stands before it
    (-5., 5., -20., None),
    (30., 5., -4., None),           # may just as well be "Limited Edition"
])
def test_the_network_must_see_the_word_nothing_else_before_it_and_no_other_line(tmp_path, word, one, limited, first):
    class Net(SeesText):
        def explain(self, views, texts, worst=-20.):
            if "1st" in texts:
                return {text: one if text == "1st" else 0. if text == "" else -50. for text in texts}
            if "LimitedEdit" in texts:
                return {text: limited if text == "LimitedEdit" else 0. if text == "1stEdition" else -99. for text in texts}
            if "Edition" in texts:
                return {text: word if text == "Edition" else 0. if text == "" else -50. for text in texts}
            return super().explain(views, texts, worst)

    evidence = evidence_of(tmp_path, ["TSTA-EN001"], Net({}), 3)
    evidence.language = "EN"
    assert evidence.first_edition() is first
    assert (evidence.edition_hint() is True) is (word > 0 and limited < -10 and one > -1)


def edition_net(states):
    """One answer per picture: ``word`` only, the ``first`` too, or ``other`` wording."""
    class Net(SeesText):
        turn = -1

        def views(self, crops, temperature):
            self.turn += temperature == 2.                          # the code is looked at once in every picture
            return super().views(crops, temperature)

        def explain(self, views, texts, worst=-20.):
            if "" in texts and "1st" not in texts:
                return {text: 30. if text == "Edition" else 0. if text == "" else -50. for text in texts}
            state = states[self.turn]
            if "1st" in texts:
                return {text: (5. if state == "first" else 0.) if text == "1st" else 0. if text == "" else -50. for text in texts}
            if "LimitedEdit" in texts:
                return {text: (9. if state == "other" else -20.) if text == "LimitedEdit"
                        else 0. if text == "1stEdition" else -99. for text in texts}
            return super().explain(views, texts, worst)
    return Net({})


@pytest.mark.parametrize("states, first, hint", [
    (["word", "word", "word"], True, True),
    (["word", "first", "word"], True, True),
    (["word", "word", "other"], None, False),
    (["word", "first", "other"], None, False),                      # unless another picture contradicts
])
def test_the_edition_is_collected_over_pictures(tmp_path, states, first, hint):
    evidence = evidence_of(tmp_path, ["TSTA-EN001"], edition_net(states), len(states))
    evidence.language = "EN"
    assert (evidence.first_edition(), evidence.edition_hint()) == (first, hint)


def test_a_first_edition_whose_1st_is_hard_to_read_is_no_question(table):
    session, reader, cards = table
    session.net = edition_net(["word"] * 9)
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001", edition=False)
    for name in "ab":
        session.add_frame(photo(cards[10000001]), FrameMeta(name))
    item = session._table.shown
    assert (item.state, item.first_edition) == ("ready", type(item.first_edition)(True, "certain"))


@pytest.mark.parametrize("set_name, rarity, state", [
    ("Invented Set", "Common", "ready"), ("Duel Terminal 9", "Common", "needs_review"),
    ("Invented Limited Edition 1", "Common", "needs_review"),
    ("Invented Set", "Duel Terminal Normal Parallel Rare", "needs_review")])
def test_a_printing_that_never_had_a_first_edition_is_not_read_as_one(tmp_path, set_name, rarity, state):
    card, reader = photo(picture_of(10000001, tmp_path)), ScriptedReader()
    catalogue = record(10000001, A[0], LANTERN, [("TSTA-EN001", rarity)])
    catalogue.card_sets[0].set_name = set_name
    from src.services.scanner.core.engine import slim
    session = ScanSession(CoreCatalog(slim({"en": [catalogue]})), reader, str(tmp_path))
    reader.show(*A)
    for name in "ab":
        session.add_frame(card, FrameMeta(name))
    item = session._table.shown
    assert item.state == state and (state == "ready" or (item.reason, item.first_edition.value) == ("edition", None))


def test_a_damaged_artwork_file_is_a_question_like_a_missing_one(tmp_path):
    card, reader = photo(picture_of(501, tmp_path)), ScriptedReader()
    (tmp_path / "502.jpg").write_bytes(b"\xff\xd8broken")
    session = ScanSession(CoreCatalog({"en": [record(10000005, A[0], LANTERN, [("TSTA-EN001", "Common")],
                                                     images=[501, 502])]}), reader, str(tmp_path))
    reader.show(*A)
    for name in "ab":
        session.add_frame(card, FrameMeta(name))
    assert session._table.shown.reason == "artwork"


@pytest.mark.parametrize("change", [lambda p: p.astype(np.uint16) * 256, lambda p: p / 255.,
                                    lambda p: np.dstack([p] * 2)])
def test_only_pictures_with_8_bits_are_taken(table, change):
    with pytest.raises(ValueError):
        table[0].add_frame(change(photo(table[2][10000001])), FrameMeta("a"))


@pytest.mark.parametrize("change", [lambda p: p[..., None], lambda p: cv2.cvtColor(p, cv2.COLOR_GRAY2BGRA)])
def test_usual_colour_layouts_are_taken(table, change):
    session, reader, cards = table
    reader.show(*A)
    assert items(session.add_frame(change(photo(cards[10000001])), FrameMeta("a")))


def test_after_the_last_picture_more_of_the_same_add_nothing(table):
    session, reader, cards = table
    reader.show(A[0], LANTERN)
    for number in range(16):
        session.add_frame(photo(cards[10000001]), FrameMeta(str(number)))
    assert session._table.evidence.pictures == ScanSession.MOST_PICTURES


def test_a_picture_refused_by_a_helper_that_worked_before_restarts_it(tmp_path, monkeypatch):
    import sys
    script = tmp_path / "helper.py"
    script.write_text("import sys\nanswers = iter(['[]', 'null'])\nfor _ in sys.stdin:\n    print(next(answers), flush=True)\n")
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda folder="": [sys.executable, str(script)]))
    reader = readers.AppleVisionReader(first_timeout=20, timeout=5)
    picture = np.zeros((300, 300), np.uint8)
    assert reader.read(picture) == [] and reader.state == "ready"
    with pytest.raises(OSError):
        reader.read(picture)
    assert reader.state == "cold" and reader.read(picture) == []
    reader.close()


@pytest.mark.parametrize("answer", ["[[1]]", "{}", "[[\"T\", 1.0, [0, 0], []]]", "5", "[[\"T\", null, null, null]]"])
def test_a_helper_answer_of_the_wrong_shape_restarts_it(tmp_path, monkeypatch, answer):
    import sys
    script = tmp_path / "helper.py"
    script.write_text(f"import sys\nfor _ in sys.stdin:\n    print({answer!r}, flush=True)\n")
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda folder="": [sys.executable, str(script)]))
    reader = readers.AppleVisionReader(first_timeout=20, timeout=5)
    if answer == "{}":
        assert reader.read(np.zeros((300, 300), np.uint8)) == []
    else:
        with pytest.raises(OSError):
            reader.read(np.zeros((300, 300), np.uint8))
        assert reader._process is None
    reader.close()


def test_one_finished_picture_is_read_without_touching_the_table(table):
    session, reader, cards = table
    first = ready(session, reader, cards)
    before = session._table.id, len(session._known), len(session._answered)
    session.net = SeesText({"TSTA-EN002": 0., "": -50.}, lambda text: -9.)
    reader.show(*B)
    item = session.read_picture(photo(cards[10000002]))
    assert (item.name, item.reason, item.set_code.value, item.repeats) == (B[0], "rarity", "TSTA-EN002", None)
    reader.show(*A)
    assert session.read_picture(photo(cards[10000001])).repeats is None
    assert (session._table.id, len(session._known), len(session._answered)) == before
    reader.show(None, None, edition=False)
    assert session.read_picture(np.full((1920, 1080), 90, np.uint8)).reason == "no_card" and first


def printed(matrix, text, x0, x1, y, size=9.):
    """A line of text where it stands on the card, seen through ``matrix``."""
    box = np.float32([[[x0, y - size / 2], [x1, y - size / 2], [x1, y + size / 2], [x0, y + size / 2]]])
    return Line(text, 1., tuple(map(float, cv2.perspectiveTransform(box, matrix)[0].ravel())))


@pytest.mark.parametrize("angle", [0, 12, -20])
def test_two_printed_lines_place_the_lower_card_when_the_artwork_is_hidden(tmp_path, angle):
    matrix = np.vstack([cv2.getRotationMatrix2D((134, 195), angle, 2.6) + [[0, 0, 400], [0, 0, 600]], [0, 0, 1]])
    kind = printed(matrix, "[MACHINE/SYNCHRO/EFFECT]", 19.1, 160, 301)
    values = printed(matrix, "ATK/2800 DEF/1600", 142, 249.1, 364.3)
    place = place_by_text([kind, values, printed(matrix, "Some effect text", 19, 240, 320)])
    code = np.float32([[[190, 281], [240, 281], [50, 381]]])
    assert np.abs(cv2.perspectiveTransform(code, place) - cv2.perspectiveTransform(code, matrix)).max() < 1
    other = printed(np.diag([2.6, 2.6, 1.]), "ATK/2800 DEF/1600", 300, 407, 500)      # of a card lying differently
    for lines in ([kind], [values], [kind, values, values], [kind, other] if angle else [kind]):
        assert place_by_text(lines) is None

    spell = [printed(matrix, "FROZEN SONAR", 18.2, 120, 30.4), printed(matrix, "[SPELL CARD]", 148, 243.3, 56.6),
             printed(matrix, "Add one invented card from your deck to your hand", 19.3, 249, 301.6),
             printed(matrix, "and then shuffle it, as every such text says", 19.3, 249, 312)]
    place = place_by_text(spell)
    assert np.abs(cv2.perspectiveTransform(code, place) - cv2.perspectiveTransform(code, matrix)).max() < 1
    spell[0] = printed(matrix, "SONAR", 70, 120, 30.4)              # the title was read only in part
    assert place_by_text(spell) is None

    names = record(7, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Common")])
    reader = ScriptedReader()
    session = ScanSession(CoreCatalog({"en": [names]}), reader, str(tmp_path))
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    reader.whole += [kind, values]
    blank = np.full((1920, 1080), 140, np.uint8)
    shown = [items(session.add_frame(blank, FrameMeta(name)))[-1] for name in "ab"]
    assert (shown[0].reason, shown[1].state, shown[1].image_id) == ("set_code", "ready", 7)
    session.clear()
    reader.show("Lantern Keeper Ondra", LANTERN)                    # placed, but nothing confirms the name
    reader.whole += [kind, values]
    assert [items(session.add_frame(blank, FrameMeta(name)))[-1].reason for name in "c"] == ["unconfirmed"]


SONAR = "Add one invented card from your deck to your hand, then shuffle it."


def off_place(place, matrix):
    """How many card pixels the code and the edition line are off."""
    points = np.float64([[[224, 286], [72, 380]]])
    seen = cv2.perspectiveTransform(cv2.perspectiveTransform(points, matrix), np.linalg.inv(place))
    return np.linalg.norm(seen - points, axis=2).max()


@pytest.mark.parametrize("angle", [0, 12, -20])
def test_the_known_name_and_text_place_a_card_whose_other_lines_are_unreadable(angle):
    matrix = np.vstack([cv2.getRotationMatrix2D((134, 195), angle, 2.6) + [[0, 0, 400], [0, 0, 600]], [0, 0, 1]])
    names, starts = {"FR0ZEN50NAR"}, {fold(SONAR)}
    title = printed(matrix, "FROZEN S0NAR", 18.2, 120, 30.4)
    text = printed(matrix, "Add one invented card from your deck to", 19.3, 249, 301.6)
    second = printed(matrix, "your hand, then shuffle it.", 19.3, 180, 312)
    noise = printed(matrix, "20-", 200, 215, 250)
    assert off_place(place_by_name([noise, title, second, text], names, starts), matrix) < 1
    assert place_by_text([noise, title, second, text]) is None
    kind = printed(matrix, "[MACHINE/SYNCHRO/EFFECT]", 19.1, 160, 301)
    values = printed(matrix, "ATK/2800 DEF/1600", 142, 249.1, 364.3)
    for lines in ([title, kind], [title, values], [title, kind, values]):
        assert off_place(place_by_name(lines, names, ()), matrix) < 1

    far = printed(np.diag([2.6, 2.6, 1.]), "ATK/2800 DEF/1600", 300, 407, 700)        # of a card lying elsewhere
    low = printed(matrix, "[MACHINE/SYNCHRO/EFFECT]", 19.1, 160, 350)
    small = np.diag([.25, .25, 1.]) @ matrix
    start, _, end = cv2.perspectiveTransform(np.float64([[[19.3, 301.6], [0, 0], [249, 301.6]]]), matrix)[0]
    side = cv2.getRotationMatrix2D(tuple(start), 8, 1.) @ [*end, 1.]
    slanted = Line(SONAR, 1., tuple(map(float, (*start, *side, *side, *start))))
    for lines in ([title], [text], [second, title], [title, title, text], [title, text, text], [title, kind, far],
                  [title, low, values], [title, slanted],
                  [printed(matrix, "BURNING HARBOUR", 18.2, 120, 30.4), text],
                  [title, printed(matrix, "Banish every spring found in the observatory", 19.3, 249, 301.6)],
                  [printed(small, "FROZEN SONAR", 18.2, 120, 30.4), printed(small, SONAR, 19.3, 249, 301.6)]):
        assert place_by_name(lines, names, starts) is None


def test_a_place_from_the_name_shows_the_printing_and_is_known_to_be_rough(tmp_path, monkeypatch):
    from src.services.scanner.core import small_print
    matrix, rough = np.array([[2.6, 0., 200.], [0., 2.6, 300.], [0., 0., 1.]]), []
    crops = small_print.line_crops
    monkeypatch.setattr(small_print, "line_crops", lambda *a: rough.append(a[3]) or crops(*a))
    reader, name = ScriptedReader(), "Frozen Sonar"
    spell = record(7, name, SONAR, [("TSTA-EN001", "Common")], "Spell Card")
    session = ScanSession(CoreCatalog({"en": [spell, record(8, "Tin Owl", LANTERN, [])]}), reader, str(tmp_path),
                          net=SeesText({"TSTA-EN001": -1.}))
    reader.show(name, SONAR, "TSTA-EN001")
    reader.whole = [printed(matrix, name.upper(), 18.2, 120, 30.4), printed(matrix, SONAR, 19.3, 249, 301.6),
                    printed(matrix, "20-", 200, 215, 250), printed(matrix, "15-", 200, 215, 230)]
    blank = np.full((1920, 1080), 140, np.uint8)
    shown = items(session.add_frame(blank, FrameMeta("a")))[-1]
    assert (shown.set_code.value, shown.set_code.state, rough) == ("TSTA-EN001", "certain", [True])
    card = picture_of(7, tmp_path)                                  # its artwork is seen: the place is exact
    session.clear()
    session.add_frame(photo(card), FrameMeta("c"))
    assert rough[1:] == [False]


def test_the_slant_of_the_lines_shows_the_tilt_of_the_card():
    """A picture taken from the side leans the card: a turn and a size alone would miss the code."""
    lean = np.array([[2.6, 0., 400.], [.13, 2.6, 600.], [0., 0., 1.]])
    lines = [printed(lean, "FROZEN SONAR", 18.2, 120, 30.4), printed(lean, SONAR, 19.3, 249, 301.6)]
    assert off_place(place_by_name(lines, {fold("Frozen Sonar")}, {fold(SONAR)}), lean) < 4


def test_the_catalogue_knows_names_in_every_language_and_how_spells_begin():
    spell = record(1, "Frozen Sonar", SONAR, [("TSTA-EN001", "Common")], "Spell Card")
    german = record(1, "Eisiges Echolot", "Füge eine Karte hinzu.", [], "Spell Card")
    beast = record(2, "Tin Owl", LANTERN, [("TSTA-EN002", "Common")])
    catalog = CoreCatalog({"en": [spell, beast], "de": [german]})
    assert catalog.by_id[1].names == {fold("Frozen Sonar"), fold("Eisiges Echolot")}
    assert len(catalog.by_id[1].text_starts) == 2 and any(start.startswith(fold(SONAR)[:20]) for start in catalog.by_id[1].text_starts)
    assert not catalog.by_id[2].text_starts            # above its text stands the type line


@pytest.mark.parametrize("by_lines", [True, False])
def test_black_text_on_the_bright_box_does_not_hide_a_dim_code_where_the_place_is_rough(by_lines):
    from src.services.scanner.core.small_print import line_crops
    code = np.full((391 * 4, 268 * 4), 40, np.uint8)
    for x in range(180 * 4, 246 * 4, 12):
        code[281 * 4:286 * 4, x:x + 5] = 8              # dark on a dark frame
    both = code.copy()
    both[1158:] = 230
    for x in range(180 * 4, 246 * 4, 20):
        both[1162:1184, x:x + 9] = 10                   # the text below: black on white
    only, seen = (line_crops(picture, np.diag([4., 4., 1.]), by_lines=by_lines)[1][6:26] for picture in (code, both))
    assert (np.corrcoef(only.ravel(), seen.ravel())[0, 1] > .8) == by_lines


def test_few_reference_pictures_are_kept_in_memory():
    from src.services.scanner.core.align import _reference
    assert _reference.cache_info().maxsize <= 64            # nearly 1 MB each


def look(session, card, *names):
    for name in names:
        session.add_frame(photo(card), FrameMeta(name))
    return session._table.shown


@pytest.mark.parametrize("states, hint", [(["other"] * 2, (False,)), (["word", "other"], (False,)),
                                          (["first", "other"], (False,)), (None, ())])
def test_the_edition_question_says_what_was_seen(table, states, hint):
    """Nothing seen is no contradiction, but no proof either: a choice for the whole session must not fill it."""
    session, reader, cards = table
    session.net = edition_net(states * 2) if states else None
    reader.show("Lantern Keeper Ondra", LANTERN, None if states else "TSTA-EN001", edition=False)       # read once is enough
    look(session, cards[10000001], "a")
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001", edition=False)
    item = look(session, cards[10000001], "b")
    assert (item.state, item.open) == ("needs_review", ("edition",))
    assert (item.first_edition.value, item.first_edition.options) == (None, hint)
    # Another line is an answer, unless a second line was read, too.
    answered = states == ["other"] * 2
    assert item.proposal.first_edition is (False if answered else None)
    assert item.proposal.exists and item.proposal.complete is answered


def test_what_is_only_assumed_is_open(tmp_path):
    """Two artworks and no artwork found, no effect text read: neither may look certain."""
    picture_of(10000001, tmp_path)
    catalogue = record(10000001, A[0], LANTERN, [("TSTA-EN001", "Common"), ("TSTB-EN044", "Common")])
    catalogue.card_images = [SimpleNamespace(id=10000001), SimpleNamespace(id=10000009)]
    session = ScanSession(CoreCatalog({"en": [catalogue]}), ScriptedReader(), str(tmp_path))
    session.reader.whole = [line(A[0], 200, 100), line("nothing readable", 200, 1200)]
    session.add_frame(np.full((1600, 1080), 128, np.uint8), FrameMeta("a"))
    item = session._item(session._table)
    assert item.name == A[0] and {"set_code", "edition", "language", "artwork"} <= set(item.open)
    assert not item.proposal.complete


def test_the_whole_card_can_be_confirmed_at_once(tmp_path):
    card, reader = photo(picture_of(10000001, tmp_path)), ScriptedReader()
    sets = [("TSTA-EN001", "Starlight Rare"), ("TSTA-EN001", "Ultra Rare")]
    session = ScanSession(CoreCatalog({"en": [record(10000001, A[0], LANTERN, sets)]}), reader, str(tmp_path))
    session.net = edition_net(["word"] * 9)
    reader.show(*A, edition=False)
    for name in "ab":
        session.add_frame(card, FrameMeta(name))
    item = session._table.shown
    assert item.state == "needs_review" and item.open == ("rarity",)
    best = item.proposal
    assert (best.set_code, best.rarity, best.first_edition, best.exists, best.complete) == (
        "TSTA-EN001", None, True, True, False), "the usual rarity is no reading"
    assert item.rarity.options == ("Ultra Rare", "Starlight Rare")


def suggested(tmp_path, code, scores=None, text=LANTERN, sets=("TSTA-EN001", "TSTB-EN044"), pictures="ab"):
    """A card, seen twice at first, with "Limited Edition" on it. What does its proposal say?"""
    card, reader = photo(picture_of(10000001, tmp_path)), ScriptedReader()
    net = edition_net(["other"] * 9)
    if scores:
        class Net(type(net)):
            def explain(self, views, texts, worst=-20.):
                if any("-" in one for one in texts):
                    return {one: scores.get(one, -40.) for one in texts}
                return super().explain(views, texts, worst)
        net = Net({})
    session = ScanSession(CoreCatalog({"en": [
        record(10000001, A[0], LANTERN, [(one, "Common") for one in sets]), record(10000002, B[0], CLOCK, [("TSTA-EN002", "Common")])]}), reader, str(tmp_path), net)
    reader.show(A[0], text, code, edition=False)
    for name in pictures:
        session.add_frame(card, FrameMeta(name))
    return session._item(session._table)


def test_a_code_is_proposed_as_complete_only_if_it_was_read(tmp_path):
    """The name alone says nothing about which printing it is, and a guess must not look like an answer."""
    assert suggested(tmp_path, "TSTA-EN001").proposal.complete
    near = "TSTA-EN001", "TSTA-EN007"
    assert not suggested(tmp_path, "TSTA-EN001", pictures="a", sets=near).proposal.complete     # one reading may be wrong
    assert suggested(tmp_path, "TSTA-EN001", {"TSTA-EN001": -2.}, pictures="a").proposal.complete
    item = suggested(tmp_path, None)
    assert (item.proposal.set_code, item.proposal.rarity, item.proposal.language, item.proposal.complete) == (
        None, None, "EN", False)
    assert {"TSTA-EN001", "TSTB-EN044"} <= set(item.set_code.options)
    assert suggested(tmp_path, None, {"TSTB-EN044": -2.}).proposal.complete
    for unclear in ({"TSTA-EN001": -2., "TSTB-EN044": -2.5}, {"TSTA-EN001": -30.}):
        assert suggested(tmp_path, None, unclear).proposal.set_code is None


def test_a_contradicted_code_is_no_proposal(tmp_path):
    """One tap must not save a guess."""
    def of(codes, scores, *pictures, near=-20., proof=True):
        evidence = PrintEvidence(dict.fromkeys(codes, ""), False, SeesText(scores, lambda text: near) if scores else None)
        card = photo(picture_of(1, tmp_path))
        where = Picture(card).locate([1], str(tmp_path))
        for code in pictures:
            evidence.add(card, where.matrix, [], [replace(line(code, 760, 40), proof=proof)] if code else [])
        return evidence.may_propose(codes[0])

    one, both = ["TSTA-EN001"], ["TSTA-EN001", "TSTB-EN044"]
    twice = ["TSTA-EN001"] * 2
    assert of(both, None, *twice) and not of(both, None, "TSTA-EN001") and not of(both, None, *twice, proof=False)
    assert not of(both, None, *twice, "TSTB-EN044")                 # another listed code was read once
    assert not of(one, None, *twice, "TSTA-EN033")                  # or one the catalogue does not list
    # Read once, the network must prefer it, clearly if only the weaker reader read it. Read twice, it may differ a bit.
    for near, once, weaker, two in ((-5., True, True, True), (-3., True, False, True), (-1.5, False, False, True), (1., False, False, False)):
        scores = {"TSTA-EN001": -2.}
        assert of(one, scores, "TSTA-EN001", near=near) is once and of(one, scores, *twice, near=near) is two
        assert of(one, scores, "TSTA-EN001", near=near, proof=False) is weaker
        assert of(one, scores, *twice, near=near, proof=False) is weaker
    # The other codes of the card count like the neighbours, however different they are.
    assert not of(both, {"TSTA-EN001": -8., "TSTB-EN044": -.5}, "TSTA-EN001")
    assert not of(one, {"TSTA-EN001": -6., "TSTA-EN007": -1.}, "TSTA-EN001")            # the network sees another
    assert not of(one, {"TSTA-EN001": -6., "TSTA-EN007": -1.}, None)                    # nothing read at all
    assert of(one, {"TSTA-EN001": -2.}, None, near=-5.) and not of(one, {"TSTA-EN001": -2.}, None, near=-3.)


def test_without_a_complete_proposal_printings_are_offered_in_order(tmp_path):
    def session_of(sets, images=(10000001,)):
        for image in images:
            picture_of(image, tmp_path)
        listed = record(10000001, A[0], LANTERN, sets, images=images)
        for printing, image in zip(listed.card_sets, images * len(sets)):
            printing.image_id = image
        return ScanSession(CoreCatalog({"en": [listed, record(10000002, B[0], CLOCK, [])]}), ScriptedReader(), str(tmp_path))

    many = [(f"TSTB-EN0{n}", "Common") for n in range(10, 18)]
    session = session_of([*many, ("TSTA-EN001", "Starlight Rare"), ("TSTA-EN001", "Ultra Rare")])
    session.reader.show(*A)
    item = look(session, picture_of(10000001, tmp_path), "a", "b")
    assert [(one.set_code, one.rarity, one.read) for one in item.likely] == [
        ("TSTA-EN001", "Ultra Rare", True), ("TSTA-EN001", "Starlight Rare", True)]      # the code is certain
    assert all(one.variant_id for one in item.likely)

    session = session_of([*many, ("TSTA-EN001", "Common")])
    session.reader.show(A[0], LANTERN, "TSTA-EN001", edition=False)
    item = look(session, picture_of(10000001, tmp_path), "a")
    assert not item.proposal.complete and len(item.likely) == 5
    assert item.likely[0].set_code == "TSTA-EN001" and item.likely[0].read

    session = session_of([("TSTA-EN001", "Common"), ("TSTB-EN044", "Common")], (10000001, 10000009))
    session.reader.show(A[0], LANTERN)
    item = look(session, picture_of(10000009, tmp_path), "a")
    assert [one.image_id for one in item.likely] == [10000009, 10000001] and not any(one.read for one in item.likely)

    # Without a code the printings in the language of the text come first. Set letters alone are no reading of a code.
    unread = session_of([("TSTA-DE001", "Common"), ("TSTA-EN001", "Common")])
    unread.reader.show(A[0], "smeared")
    assert look(unread, picture_of(10000001, tmp_path), "a").likely[0].set_code == "TSTA-EN001"
    session = session_of([("TSTA-DE001", "Common"), ("TSTA-FR001", "Common"), ("TSTB-EN044", "Common"), ("TSTB-EN045", "Common")])
    session.reader.show(A[0], LANTERN)
    assert [one.set_code for one in look(session, picture_of(10000001, tmp_path), "a").likely[:2]] == ["TSTB-EN044", "TSTB-EN045"]
    german = CoreCatalog({"en": [], "de": [record(10000001, A[0], LANTERN, [
        ("TSTA-EN001", "Common"), ("TSTB-EN044", "Common"), ("TSTB-DE044", "Common"), ("TSTC-FR001", "Common")]), record(10000002, B[0], CLOCK, [])]})
    session, plain = ScanSession(german, session.reader, str(tmp_path)), session
    assert [one.set_code for one in look(session, picture_of(10000001, tmp_path), "a").likely][-1] == "TSTC-FR001"
    assert session._table.shown.likely[0].set_code == "TSTB-DE044"
    session = plain
    session.clear()
    session.reader.show(A[0], LANTERN, "TSTB-EN0")
    item = look(session, picture_of(10000001, tmp_path), "b")
    assert item.likely[0].set_code == "TSTB-EN044" and not any(one.read for one in item.likely)


def test_ready_complete_and_unlisted_cards_offer_nothing(table):
    session, reader, cards = table
    reader.show(*A)
    assert look(session, cards[10000001], "a", "b").likely == ()
    session.clear()
    reader.show(A[0], A[1], "ZZZZ-EN777")
    assert look(session, cards[10000001], "c", "d").likely == ()


def test_one_of_two_artworks_is_no_proposal(tmp_path):
    picture_of(10000001, tmp_path)
    catalogue = record(10000001, A[0], LANTERN, [("TSTA-EN001", "Common")])
    catalogue.card_images = [SimpleNamespace(id=10000001), SimpleNamespace(id=10000009)]
    session = ScanSession(CoreCatalog({"en": [catalogue]}), ScriptedReader(), str(tmp_path))
    session.reader.show(*A)
    session.reader.lower.append(line("Limited Edition", 200, 420))
    session.add_frame(np.full((1920, 1080), 128, np.uint8), FrameMeta("a"))
    item = session._item(session._table)
    assert "artwork" in item.open and item.proposal
    assert (item.proposal.image_id, item.proposal.variant_id, item.proposal.complete) == (None, None, False)


@pytest.mark.parametrize("devices, codes", [
    (("x", "y"), ("TSTA-EN001", "TSTA-EN001")), (("x", "y"), ("TSTA-EN001", "TSTB-EN044")), (("x", "x"), ("TSTA-EN001",) * 2)])
def test_a_card_is_never_a_repeat_of_itself(table, devices, codes):
    """Two alike, on two devices in turns, or on one with late pictures: only one of them asks about the other."""
    session, reader, cards = table
    for turn in range(3):
        for number, (device, code) in enumerate(zip(devices, codes)):
            reader.show(A[0], LANTERN, code)
            meta = FrameMeta(f"{turn}{number}", placement=str(1 + 2 * number), device=device)
            session.add_frame(photo(cards[10000001]), meta)
            if not turn and not number:
                reader.show(*B)
                session.add_frame(photo(cards[10000002]), FrameMeta("between", placement="2", device=device))
    alike = [placed.shown for placed in session._known.values() if placed.card.name == A[0]]
    first, second = alike
    assert first.state == "ready" and first.repeats is None
    assert (second.state, second.repeats) == (("needs_review", first.id) if codes[0] == codes[1] else ("ready", None))


@pytest.mark.parametrize("code, text, language", [
    ("TSTA-EN001", LANTERN, "EN"), ("TST-103", LANTERN, "EN"), ("TST-103", "nothing readable", None),
    ("TSTA-DE001", "nothing readable", "DE")])
def test_a_language_is_proposed_only_from_what_was_read(tmp_path, code, text, language):
    """An old code without a region says nothing if the text was not read."""
    proposal = suggested(tmp_path, code, text=text, sets=(code,)).proposal
    assert (proposal.set_code, proposal.language, proposal.complete) == (code, language, language is not None)


def test_where_code_and_text_disagree_about_the_language_it_is_asked(tmp_path, table):
    assert not suggested(tmp_path, "TSTA-DE001", sets=("TSTA-DE001",)).proposal.complete
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-DE001")
    proposal = look(session, cards[10000001], "a", "b").proposal
    assert (proposal.set_code, proposal.language, proposal.complete) == ("TSTA-DE001", None, False)


def test_a_certain_card_and_an_unknown_code_have_no_proposal(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    assert look(session, cards[10000001], "a", "b").proposal is None
    session.clear()
    reader.show("Lantern Keeper Ondra", LANTERN, "ZZZZ-EN777")
    item = look(session, cards[10000001], "c", "d")
    assert (item.reason, item.proposal) == ("code_not_in_catalog", None)


def test_readable_set_letters_order_the_codes_and_decide_nothing(tmp_path):
    codes = ["TSTA-DE001", "TSTA-EN001", "TSTB-EN044", "TSTC-EN007"]
    evidence = evidence_of(tmp_path, codes, None, 3, lower=[line("TSTC-E", 760, 40)])
    assert evidence.suggestions()[0] == "TSTC-EN007" and evidence.readable()
    assert evidence.code() is None                                  # it may be a code the catalogue lacks


def test_codes_of_the_language_read_come_first(tmp_path):
    evidence = evidence_of(tmp_path, ["TSTA-DE001", "TSTA-EN001"], None)
    evidence.language = "EN"
    assert evidence.suggestions() == ["TSTA-EN001", "TSTA-DE001"]


def test_the_answer_says_where_the_code_is_while_more_pictures_help(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN)
    frame = photo(cards[10000001])
    event = session.add_frame(frame, FrameMeta("a"))[0]
    where = Picture(frame).locate([10000001], session.images_dir)
    x, y = cv2.perspectiveTransform(np.float32([[[212, 286]]]), where.matrix)[0][0] / frame.shape[1::-1]
    x0, y0, x1, y1 = event.code_area
    assert x0 < x < x1 and y0 < y < y1 and (x1 - x0) * (y1 - y0) < .05
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    session.add_frame(frame, FrameMeta("b"))
    assert session.add_frame(frame, FrameMeta("c"))[0].code_area is None        # ready, nothing more to read


# -- third review: another copy never borrows evidence and never disappears -----------------

A2 = ("Lantern Keeper Ondra", LANTERN, "TSTB-EN044")


def lay_a(session, reader, cards, card, placement, names="ab", **meta):
    reader.show(*card)
    return [e for name in names for e in session.add_frame(photo(cards[10000001]), FrameMeta(
        f"{placement}{card[2]}{name}", device="p", placement=placement, **{"covered": .9, **meta}))]


@pytest.mark.parametrize("saved", [False, True])
def test_the_same_print_again_after_another_card_is_a_question_also_when_saved(table, saved):
    session, reader, cards = table
    first = items(lay_a(session, reader, cards, A, "1"))[-1]
    if saved:
        session.forget(first.id)
    second = items(lay_a(session, reader, cards, A2, "2"))[-1]
    if saved:
        session.forget(second.id)
    again = items(lay_a(session, reader, cards, A, "3"))[-1]
    fourth = items(lay_a(session, reader, cards, A2, "4"))[-1]
    assert (first.state, second.state, second.repeats) == ("ready", "ready", None)
    assert (again.reason, again.repeats) == ("same_card", first.id)
    assert (fourth.reason, fourth.repeats) == ("same_card", second.id)


def test_a_card_seen_long_ago_is_still_known_and_can_still_be_answered(tmp_path):
    names = "Harbor Velvet Copper Marble Willow Ember Frost Thunder Crimson Meadow Silver Quartz Raven Canyon Saffron".split()
    records = [record(20000000 + n, f"{w} Sentinel {w[::-1].title()}", " ".join(
        f"{w.lower()}{x}" for x in ("alpha", "bravo", "delta", "gamma", "omega", "sigma", "theta")),
        [(f"TSTC-EN{n:03}", "Common")]) for n, w in enumerate(names)]
    pictures = {one.id: photo(picture_of(one.id, tmp_path)) for one in records}
    reader = ScriptedReader()
    session = ScanSession(CoreCatalog({"en": records}), reader, str(tmp_path))

    def put(one, placement, names="ab"):
        reader.show(one.name, one.desc, one.card_sets[0].set_code)
        return items([e for name in names for e in session.add_frame(
            pictures[one.id], FrameMeta(name + placement, device="p", placement=placement, covered=.9))])[-1]

    open_one = put(records[0], "0", "a")
    first = [put(one, str(n)) for n, one in enumerate(records[1:], 1)]
    assert session.picture(open_one.id) is not None and session.confirm_copy(open_one.id).name == open_one.name
    assert put(records[1], "99").repeats == first[0].id


def test_another_printing_put_on_a_finished_card_unnoticed_becomes_an_item_of_its_own(table, monkeypatch):
    import src.services.scanner.core.session as session_module

    monkeypatch.setattr(session_module.portrait, "take", lambda image, m, i, capture, *_: SimpleNamespace(name=capture))
    session, reader, cards = table
    first = items(lay_a(session, reader, cards, A, "1"))[-1]
    picture = session.picture(first.id)
    doubt = lay_a(session, reader, cards, A2, "1", "a")
    assert [(e.type, e.again, e.more, e.item_id) for e in doubt] == [("frame", True, True, first.id)]
    second = items(lay_a(session, reader, cards, A2, "1", "bc"))[-1]
    assert second.id != first.id and (second.set_code.value, second.state, second.pictures) == ("TSTB-EN044", "ready", 1)
    assert session._known[first.id].shown == first and session.picture(first.id) is picture


def of_device(session, picture, device, placement, name, **meta):
    events = session.add_frame(photo(picture), FrameMeta(f"{device}{name}", device=device, placement=placement, **meta))
    return events, {event.item_id for event in events if event.item_id}


@pytest.mark.parametrize("again", [False, True])
def test_two_devices_in_turns_keep_the_same_card_apart(table, again):
    """Late pictures of a phone arrive between those of another one, which shows the same card. ``again``: and the
    helper process starts anew after every picture."""
    session, reader, cards = table
    ids = {}
    for number in range(3):
        for device in ("phone", "tablet"):
            # Only the pictures of the phone show an edition line and a code.
            reader.show(*(A if device == "phone" else (A[0], A[1], None)), edition=device == "phone")
            _, seen = of_device(session, cards[10000001], device, "1", number)
            ids.setdefault(device, set()).update(seen)
            if again:
                _, items_, rest = session.changes()
                known = {**session._known, **items_}
                session.restore(known, rest)
    assert [len(one) for one in ids.values()] == [1, 1] and ids["phone"] != ids["tablet"]
    phone, tablet = (session._known[ids[device].copy().pop()] for device in ("phone", "tablet"))
    assert (phone.evidence.pictures, phone.evidence.reads["TSTA-EN001"], phone.evidence.first_edition()) == (2, 2, True)
    assert (tablet.evidence.pictures, sum(tablet.evidence.reads.values()), tablet.evidence.first_edition()) == (3, 0, None)
    assert tablet.repeats == phone.id, "one card more, or the same one: only a person can tell"


def test_a_new_card_is_compared_with_the_last_one_of_its_own_device(table):
    session, reader, cards = table
    reader.show(*A)
    _, first = of_device(session, cards[10000001], "phone", "1", "a")
    _, other = of_device(session, cards[10000001], "tablet", "1", "a")
    _, nudged = of_device(session, cards[10000001], "phone", "2", "b", covered=.05)
    assert nudged == first != other, "hardly covered: still the card on the table of the phone"


def test_a_picture_without_a_name_does_not_make_the_next_one_belong_to_the_other_device(table):
    session, reader, cards = table
    reader.show(None, None, edition=False)
    reader.whole = [line("unreadable", 200, 100), line("glare", 200, 1200)]
    blank = np.full((391, 268), 128, np.uint8)
    of_device(session, blank, "phone", "1", "a")
    reader.show(*A)
    _, tablet = of_device(session, cards[10000001], "tablet", "1", "a")
    events, phone = of_device(session, cards[10000001], "phone", "1", "b")
    assert events[0].accepted and phone != tablet


def test_a_doubt_about_one_device_is_not_confirmed_by_another(table):
    """One picture that names another card in the middle of a placement needs a second one of the same device."""
    session, reader, cards = table
    blank = np.full((391, 268), 128, np.uint8)
    for device in ("phone", "tablet"):
        reader.show(*A)
        of_device(session, cards[10000001], device, "1", "a")
    before = len(session._known)
    for device in ("phone", "tablet"):
        reader.show(*B)
        events, _ = of_device(session, blank, device, "1", "b")
        assert (events[0].accepted, events[0].reason) == (False, "unsure")
    assert len(session._known) == before
    events, _ = of_device(session, blank, "phone", "1", "c")
    assert events[0].accepted and len(session._known) == before + 1


def test_the_edition_of_one_copy_never_counts_for_the_next(table):
    session, reader, cards = table
    reader.show(A[0], A[1], None)                       # the first copy: a readable edition line, no readable code
    session.add_frame(photo(cards[10000001]), FrameMeta("a", placement="1"))
    reader.show(*A2, edition=False)                     # put on it unnoticed: a copy without that line
    item = look(session, cards[10000001], "b", "c")
    assert item.set_code.value == "TSTB-EN044"
    assert (item.state, item.open, item.first_edition.value) == ("needs_review", ("edition",), None)


def test_two_unlike_codes_of_an_unfinished_card_leave_both_open_or_apart(table, monkeypatch):
    import src.services.scanner.core.session as session_module
    session, reader, cards = table
    first = items(lay_a(session, reader, cards, A, "1", "a"))[-1]
    monkeypatch.setattr(session_module.portrait, "take", lambda image, m, i, capture, *_: SimpleNamespace(capture_id=capture))
    session._known[first.id].picture = "of the first copy"
    found = items(lay_a(session, reader, cards, A2, "1", "abc"))
    assert session.picture(first.id) == "of the first copy" and "TSTB" in session.picture(found[-1].id).capture_id
    old, new = session._known[first.id].shown, found[-1]
    assert new.id != first.id and new.set_code.value == "TSTB-EN044"
    assert (old.state, old.set_code.state) == ("needs_review", "suggested")
    assert new.state == "needs_review" and new.repeats == first.id


@pytest.mark.parametrize("meta", [dict(at=10.8), dict(covered=.2)])
def test_a_copy_that_looks_like_a_nudge_is_not_dropped_silently(table, meta):
    """Put down within a second or hardly covering anything: another printing is found, a like one is reported."""
    session, reader, cards = table
    first = items(lay_a(session, reader, cards, A, "1", at=10.))[-1]
    same = lay_a(session, reader, cards, A, "2", **meta)
    assert same[0].again and not same[1].again and {e.item_id for e in same} == {first.id}
    other = items(lay_a(session, reader, cards, A2, "3", **{**meta, **({"at": 11.} if "at" in meta else {})}))[-1]
    assert other.id != first.id and other.set_code.value == "TSTB-EN044"


def test_the_same_capture_name_of_two_devices_is_two_pictures(table):
    session, reader, cards = table
    reader.show(*A)
    one = session.add_frame(photo(cards[10000001]), FrameMeta("1", device="d1", placement="1"))
    reader.show(*B)
    two = session.add_frame(photo(cards[10000002]), FrameMeta("1", device="d2", placement="1"))
    assert two is not one and items(two)[-1].name == B[0]


@pytest.mark.parametrize("card_id", [None, [1], "x", 99999999])
def test_an_item_that_cannot_be_named_after_a_restart_is_a_question_too(table, card_id):
    session, reader, cards = table
    session.remember([Known("saved-1", card_id)])
    assert items(lay(session, reader, cards, A, "7"))[-1].repeats == "saved-1"
    session.clear()
    session.remember([Known("saved-2", "10000001")])
    assert items(lay(session, reader, cards, A, "8"))[-1].repeats == "saved-2"


def test_a_card_can_never_be_answered_away(table):
    """Whoever says "the same card again" to every question must keep one item, over any number of steps."""
    session, reader, cards = table
    def lay_one(placement, name, device="chain"):
        return items(lay(session, reader, cards, A, placement, name, covered=.9, device=device))[-1]

    def one_step(answer):
        session.clear()
        reader.show(*A)
        page = answer.__name__
        first, second = lay_one("1", "a", page), lay_one("2", "a", page)
        assert second.repeats == first.id
        answer(second.id)
        assert lay_one("1", "b", page).repeats is None  # late pictures of the first must not ask about the second
    one_step(session.forget)
    one_step(session.confirm_copy)

    session.clear()
    first, second, third = (lay_one(n, "a") for n in "123")
    session._known[third.id].repeats = second.id        # a chain, as after answers in another order
    session.forget(third.id)
    session.forget(second.id)
    assert lay_one("1", "b").repeats is None


@pytest.mark.parametrize("languages, language, read", [
    (("de", "en", "fr"), "EN", True), (("en", "fr", "de"), "EN", True), (("fr", "de"), "DE", False), (("de", "fr"), "DE", False)])
def test_languages_that_fit_equally_well_are_answered_the_same_way_every_time(languages, language, read):
    """Records of other languages often have the English text. Between two others nothing decides: it is asked."""
    same = [record(10000001, A[0], LANTERN, [("TSTA-EN001", "Common")]), record(10000002, B[0], CLOCK, [("TSTA-EN002", "Common")])]
    match = CoreCatalog({name: same for name in languages}).identify([A[0], *LANTERN.split(". ")], headings=[A[0]])[0]
    assert match.text >= .3 and (match.language, match.language_read) == (language, read)


def test_the_same_picture_gives_the_same_answer_in_every_process(tmp_path):
    """Sets of texts have another order in every process."""
    import subprocess
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    program = """if True:
        import sys; sys.path[:0] = sys.argv[1:]
        from test_scanner_core import CLOCK, LANTERN, CoreCatalog, record
        words = (LANTERN + ' ' + CLOCK).split()
        cards = {name: [record(10000001 + i, 'Card ' + words[i] + name * (i % 2), ' '.join(words[i:i + 9]), []) for i in range(12)]
                 for name in ('de', 'fr', 'it')}
        found = CoreCatalog(cards).identify([' '.join(words[3:14])], limit=9)
        print([(one.card.name, one.score, one.language, one.tied) for one in found])"""
    said = {subprocess.run([sys.executable, "-B", "-c", program, here, os.path.dirname(here)], env={**os.environ, "PYTHONHASHSEED": seed}, check=True,
                           capture_output=True, text=True).stdout for seed in "1234"}
    assert len(said) == 1 and "True" in said.pop()


@pytest.mark.parametrize("other, accepted", [(-4.5, "TSTA-EN001"), (-.5, None)])
def test_a_code_read_twice_is_a_question_when_the_network_sees_another_listed_one(tmp_path, other, accepted):
    """Also if the two have nothing in common, not only one character away."""
    net = SeesText({"TSTA-EN001": -5., "TSTB-EN044": other}, lambda text: -30.)
    evidence = evidence_of(tmp_path, ["TSTA-EN001", "TSTB-EN044"], net, 2, lower=[line("TSTA-EN001", 760, 40)])
    assert evidence.code() == accepted and evidence.may_propose("TSTA-EN001") is (accepted is not None)


def test_a_twin_code_one_set_letter_away_needs_the_letters(tmp_path):
    """CORI and CORE, MAMO and MAMS: the listed one is not taken when the other explains the picture as well."""
    def code(twin, codes=("TSTA-EN023", "ZZZZ-EN044"), **options):
        return evidence_of(tmp_path, codes, SeesText({"TSTA-EN023": -3., "TSTE-EN023": twin, "ZZZZ-EN044": -19.}), **options).code()
    assert code(-3.5) is None and code(-9.) == "TSTA-EN023"
    assert code(-3.5, ("TSTA-EN023", "TSTE-EN023")) is None


def test_a_code_the_network_clearly_reads_differently_is_a_question_even_when_read_twice(tmp_path):
    read = [line("TSTA-EN001", 760, 40)]
    for other, accepted in ((0., None), (-9., "TSTA-EN001")):
        net = SeesText({"TSTA-EN007": other, "TSTA-EN001": -5.})
        assert evidence_of(tmp_path, ["TSTA-EN001"], net, 3, lower=read).code() == accepted


@pytest.mark.parametrize("pendulum, first", [(False, True), (True, None)])
def test_older_cards_have_the_edition_under_the_picture(tmp_path, pendulum, first):
    under = [line("1st Edition", 104, 44)]
    evidence = evidence_of(tmp_path, ["TSTA-EN001"], None, 2, lower=under, pendulum=pendulum)
    assert evidence.first_edition() is first


def test_a_region_that_was_never_printed_is_a_misread_code_and_not_another_one(tmp_path):
    def code(second):
        evidence = evidence_of(tmp_path, ["TSTA-EN001"], None, 2, lower=[line("TSTA-EN001", 760, 40)])
        evidence.count(PrintLook(set(), True))
        evidence.count(evidence.look(np.zeros((1564, 1072), np.uint8), np.diag([4., 4., 1.]), [], [line(second, 760, 40)]))
        return evidence.code()
    assert code("TSTA-FN001") == "TSTA-EN001"
    assert all(code(f"TSTA-{region}001") is None for region in ("DE", "JP", "KR", "AE"))


def test_a_picture_too_blurred_for_any_code_takes_no_certainty_away():
    """Its noise prefers one of the neighbours. Only a picture in which one of them is legible contradicts."""
    class Net(SeesText):
        def explain(self, views, texts, worst=-20.):
            return {text: views[0].get(text, views[0][""]) for text in texts}

    def code(second):
        evidence = PrintEvidence({"TSTA-EN001": ""}, False, Net({}))
        evidence.reads["TSTA-EN001"] = 1
        for view in ({"TSTA-EN001": 0., "": -4.}, second):
            evidence.count(PrintLook(set(), True, views=[view], values={"TSTA-EN001": view["TSTA-EN001"]}))
        return evidence.code()
    assert code({"TSTA-EN001": -15., "": -11.}) == "TSTA-EN001"
    assert code({"TSTA-EN001": -10., "": -6.}) is None


class SeesInk(SeesText):
    """Finds "1st Edition" in a strip with ink, and nothing at all in an empty one."""

    def views(self, crops, temperature):
        return [crop.std() > 9 for crop in crops]

    def explain_codes(self, views, codes):
        return self.explain(views, codes)

    def explain(self, views, texts, worst=-20.):
        if any("-" in text for text in texts):
            return super().explain(views, texts, worst)
        good = {"1st", "Edition", "1stEdition"}
        return {text: max(-2. if ink and text in good or not ink and not text else -60. for ink in views) for text in texts}


def edition_seen(middle, left=0, **options):
    """An empty card with a dark bar as high as print, where the line would be. ``middle``: of the bar."""
    card = np.full((391 * 4, 268 * 4), 200, np.uint8)
    cv2.rectangle(card, ((47 - left) * 4, int((middle - 1) * 4)), ((96 - left) * 4, int((middle + 1) * 4)), 20, -1)
    evidence = PrintEvidence({"TSTA-EN001": ""}, options.get("link", False), SeesInk({"TSTA-EN001": -2.}),
                             options.get("pendulum", False))
    evidence.add(card, np.diag([4., 4., 1.]), [], [])
    return evidence.first_edition()


@pytest.mark.parametrize("middle", [373, 377, 382, 388])
def test_an_empty_strip_beside_the_edition_line_does_not_hide_it(middle):
    assert edition_seen(middle) is True


def test_the_network_reads_the_edition_line_under_the_picture_of_older_cards():
    assert edition_seen(287, 22) is True
    assert edition_seen(330) is None
    assert edition_seen(287, 22, link=True) is None and edition_seen(287, 22, pendulum=True) is None


def test_speed_duel_under_the_picture_is_no_edition_line(tmp_path):
    first = line("51534754 1st Edition", 200, 420)
    def evidence(under):
        return evidence_of(tmp_path, ["TSTA-EN001"], None, 2, lower=[line(under, 104, 44), first])
    assert evidence("SPEED DUEL").first_edition() is True and evidence("SPEEDDUEL").first_edition() is True
    for other in ("DUEL TERMINAL", "Duel", "Limited Edition"):
        assert (evidence(other).first_edition(), evidence(other).edition_hint()) == (None, False)


def test_a_reading_that_lost_its_first_letter_contradicts_nothing(tmp_path):
    def code(*reads):
        return evidence_of(tmp_path, ["TSTA-EN001"], None, 2, lower=[line(one, 760, 40) for one in reads]).code()
    assert code("TSTA-EN001", "STA-EN001") == "TSTA-EN001"
    assert code("TSTA-EN001", "STB-EN001") is None and code("STA-EN001") is None


def test_a_line_no_reader_can_read_is_not_reported_as_missing(tmp_path):
    card = picture_of(10000001, tmp_path)
    cv2.putText(card, "1st Edition", (26, 288), cv2.FONT_HERSHEY_SIMPLEX, .34, 20, 1)
    where = Picture(photo(card)).locate([10000001], str(tmp_path))
    evidence = PrintEvidence({"TSTA-EN001": ""}, False, SeesText({"": 0.}, lambda text: -9.))
    evidence.add(photo(card), where.matrix, [], [line("10000001", 40, 420)])
    assert (evidence.first_edition(), evidence.edition_hint()) == (None, None)


def test_memory_handed_over_piece_by_piece_goes_on_like_the_whole(table):
    session, reader, cards = table
    memory, rest = {}, None
    for card, placement in ((A, "1"), (B, "2"), (A, "3")):
        for name in "ab":
            lay(session, reader, cards, card, placement, name, covered=.9, device="p")
            cleared, changed, rest = session.changes()
            memory.update(changed)
            assert not cleared and len(changed) <= 2         # not the whole session with every picture
    other = ScanSession(session.catalog, reader, session.images_dir)
    other.restore(memory, rest)
    assert list(other._known) == list(session._known) and other._table.id == session._table.id
    assert items(lay(other, reader, cards, B, "4", covered=.9, device="p"))[-1].repeats == list(session._known)[1]


def test_the_installed_app_uses_the_helper_it_brings_along(tmp_path, monkeypatch):
    monkeypatch.setattr(readers.sys, "platform", "darwin")
    monkeypatch.setattr(readers, "__file__", str(tmp_path / "readers.py"))
    monkeypatch.setattr(readers, "build_helper", lambda folder: pytest.fail("nothing to build, there is no source"))
    assert readers.AppleVisionReader.command(str(tmp_path / "models")) is None
    (tmp_path / "text_reader").write_text("program")
    assert readers.AppleVisionReader.command(str(tmp_path / "models")) == [str(tmp_path / "text_reader")]


def test_a_picture_under_an_old_name_completes_the_card_that_lies_there(table):
    """The page may use a name twice. Six good pictures were once thrown away, and the card kept its question."""
    session, reader, cards = table
    phone = dict(device="phone")
    lay(session, reader, cards, B, "1", covered=.9, **phone)
    reader.show(A[0], A[1])                                                         # without a code
    opened = items(session.add_frame(photo(cards[10000001]), FrameMeta("open", placement="2", covered=.9, **phone)))[-1]
    assert opened.state == "needs_review"
    reader.show(*A)
    done = [event for name in "xy" for event in session.add_frame(photo(cards[10000001]), FrameMeta(name, placement="1", **phone))]
    assert (items(done)[-1].id, items(done)[-1].set_code.value) == (opened.id, A[2]) and len(session._known) == 2


def test_two_alike_in_a_row_keep_their_own_late_pictures(table):
    session, reader, cards = table
    first, second = (items(lay(session, reader, cards, A, n, covered=.9, device="p", began="laid"))[-1] for n in "12")
    late = session.add_frame(photo(cards[10000001]), FrameMeta("late", placement="1", device="p"))
    assert first.id != second.id and late[0].item_id == first.id


def test_the_device_knows_that_the_card_was_only_moved_or_that_one_more_was_laid_on_it(table):
    session, reader, cards = table
    lay(session, reader, cards, B, "0", covered=.9, device="p")
    first = items(lay(session, reader, cards, A, "1", covered=.9, device="p"))[-1]
    moved = [e for n in "234" for e in lay(session, reader, cards, A, n, covered=1., device="p", began="moved")]
    assert {event.item_id for event in moved} == {first.id} and not any(event.again for event in moved)
    assert session.add_frame(photo(cards[10000001]), FrameMeta("late", placement="2", device="p"))[0].item_id == first.id
    second = items(lay(session, reader, cards, A, "5", covered=.4, device="p", began="laid"))[-1]
    assert second.id != first.id and (second.state, second.repeats) == ("ready", None)
    asked = items(lay(session, reader, cards, A, "6", covered=.9, device="p"))[-1]
    assert (asked.reason, asked.repeats) == ("same_card", second.id)


def test_a_card_that_is_seen_clearly_is_never_taken_for_the_one_below_it(table):
    session, reader, cards = table
    first = items(lay(session, reader, cards, A, "1", covered=.9, device="p"))[-1]
    wrong = items(lay(session, reader, cards, B, "2", covered=.9, device="p", began="moved"))[-1]
    assert first.id != wrong.id and (first.name, wrong.name) == (A[0], B[0])


def test_a_card_that_nobody_touched_is_never_two_whatever_is_read(table):
    session, reader, cards = table
    reader.show(*B)
    blank = np.full((1920, 1080), 140, np.uint8)
    wrong = items(session.add_frame(blank, FrameMeta("a", placement="1", watched=True)))[-1]
    session._known[wrong.id].certain = False
    reader.show(*A)
    right = [e for name in "bcd" for e in session.add_frame(photo(cards[10000001]), FrameMeta(name, placement="1", watched=True))]
    item = items(right)[-1]
    assert (item.id, item.name, item.set_code.value) == (wrong.id, A[0], A[2]) and len(session._known) == 1
    reader.show(*A2)                                                                 # and another code is a question, not a card
    for name in "efg":
        session.add_frame(photo(cards[10000001]), FrameMeta(name, placement="1", watched=True))
    assert len(session._known) == 1


def test_a_card_gets_the_id_the_app_gave_it_unless_that_is_taken(table):
    session, reader, cards = table
    first = items(lay(session, reader, cards, A, "1", covered=.9, item="mine"))[-1]
    second = items(lay(session, reader, cards, B, "2", covered=.9, item="mine"))[-1]
    assert first.id == "mine" != second.id


# -- a card that a person takes once more -------------------------------

@pytest.fixture
def desk(catalog, tmp_path):
    """The recognition and the scan session together; ``lay`` sends a picture as the page does."""
    from src.services.scan_core import ScanCore
    from src.services.scan_session import ScanSession as Session

    reader = ScriptedReader()
    core = ScanSession(catalog, reader, str(tmp_path), new_id=iter(f"item-{n}" for n in range(1, 99)).__next__)
    engine = SimpleNamespace(status="ready", details=lambda: {"status": "ready", "message": None, "reader": "test"}, picture=lambda item_id: SimpleNamespace(jpeg=b""),
                             stop=lambda: None, catalog_changed=lambda: None, **{name: getattr(core, name) for name in ("add_frame", "forget", "remember", "clear")})
    english = [record(10000001, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Super Rare"), ("TSTB-EN044", "Common")])]
    session = Session(str(tmp_path / "session"), str(tmp_path / "frames"), start_worker=False,
                      core=ScanCore(SimpleNamespace(_cards_cache={"en": english}), make_engine=lambda *a, **k: engine))
    card, count = photo(picture_of(10000001, tmp_path)), iter(range(1, 99))

    def lay(placement, *times, **meta):
        for at in times:
            number = next(count)
            jpeg = cv2.imencode(".jpg", card)[1].tobytes()
            assert session.submit(f"c{number}", jpeg, {"placement": placement, "card": True, "at": at, "watched": True, "sequence": number, **meta}, "phone")["accepted"]
            while session.step():
                pass
        session.settle()
        return [item for item in session.state.items.values() if item.state != "removed"]
    return SimpleNamespace(session=session, reader=reader, lay=lay)


@pytest.mark.parametrize("again", [{}, {"covered": 1.0, "began": "laid"}])
@pytest.mark.parametrize("readable", [True, False])
def test_an_unread_card_that_is_taken_again_has_a_line(desk, readable, again):
    desk.reader.show("Smeared", "nothing that any card says")
    desk.reader.whole *= 2
    (unread,) = desk.lay("a.1", 10., 11.)
    desk.session.remove([unread.id], again=True)
    if readable:
        desk.reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    (item,) = desk.lay("a.2", 20., 21., 22., **again)
    assert item.id != unread.id and (item.name == "Lantern Keeper Ondra") == readable


def test_a_known_card_that_is_taken_again_is_not_asked_about_its_removed_line(desk):
    desk.reader.show("Lantern Keeper Ondra", LANTERN, edition=False)
    (first,) = desk.lay("a.1", 10., 11., 12.)
    desk.session.remove([first.id], again=True)
    desk.reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    (item,) = desk.lay("a.2", 20., 21., 22.)
    assert item.id != first.id and item.question != "possible_copy"
    desk.lay("a.1", 12.5)                       # a late picture of before
    assert len([one for one in desk.session.state.items.values() if one.state != "removed"]) == 1


def test_a_card_that_is_only_removed_does_not_come_back(desk):
    desk.reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    (first,) = desk.lay("a.1", 10., 11.)
    desk.session.remove([first.id])
    assert desk.lay("a.1", 12., 13.) == []


# -- one card on the table, however often it is seen ----------------------

def side_by_side(front, beside, shift=(640, 60)):
    """One card in the frame, and next to it a part of another one."""
    picture, other = photo(front), photo(beside, shift)
    edge = int(540 + shift[0] - 134 * 2.6)
    picture[:, edge:] = other[:, edge:]
    return picture


def test_with_two_cards_in_view_the_one_in_the_frame_is_scanned(table):
    """Which of the two titles is read changes from picture to picture, and the page notices the hand again and again."""
    session, reader, cards = table
    both = side_by_side(cards[10000001], cards[10000002])
    for number, title in enumerate((A, B, A, B, B, A)):
        reader.show(*title)
        session.add_frame(both, FrameMeta(f"{number}", device="p", placement=str(1 + number // 2), covered=.9))
    assert {one.card.names and one.shown.name for one in session._known.values()} == {A[0]}


def test_the_card_that_is_scanned_stays_the_one_while_nothing_is_laid_down(table):
    session, reader, cards = table
    first = items(lay(session, reader, cards, A, "1", device="p"))[-1]
    matrix = np.float32([[.62, 0, 40], [0, .62, 380]])
    small = [cv2.warpAffine(photo(cards[i]), matrix + [[0, 0, dx], [0, 0, 0]], (1080, 1920), borderValue=120) for i, dx in ((10000001, 0), (10000002, 330))]
    both = np.where(np.arange(1080) < 540, *small).astype(np.uint8)
    reader.show(*B[:2])
    for name in "xyz":
        event = session.add_frame(both, FrameMeta(name, device="p", placement="1"))[0]
        assert event.item_id == first.id
    assert len(session._known) == 1


def test_a_card_with_nearly_the_same_name_is_another_card(tmp_path):
    """Nothing but the title was read, and there is a card for each."""
    long, short = "Right Wing of the Meadow", "Light Wing of the Meadow"
    picture_of(1, tmp_path)
    reader = ScriptedReader()
    session = ScanSession(CoreCatalog({"en": [record(1, long, LANTERN, [("TSTA-EN001", "Common")]), record(2, short, CLOCK, [("TSTA-EN002", "Common")])]}),
                          reader, str(tmp_path), new_id=iter("abcdef").__next__)
    reader.show(long, LANTERN, "TSTA-EN001")
    for name in "12":
        session.add_frame(photo(picture_of(1, tmp_path)), FrameMeta(name, device="p", placement="1"))
    reader.show(short, CLOCK)
    other = items(session.add_frame(np.full((1920, 1080), 140, np.uint8), FrameMeta("3", device="p", placement="2", covered=.9)))[-1]
    assert (other.name, other.repeats) == (short, None)


def test_another_card_under_a_name_that_was_used_before_is_not_swallowed(table):
    """The page says that nothing was changed, because its counter began again."""
    session, reader, cards = table
    first = items(lay(session, reader, cards, A, "1.1", device="p", watched=True))[-1]
    session.forget(first.id)
    other = items(lay(session, reader, cards, B, "1.1", "cd", device="p", watched=True))[-1]
    assert other.name == B[0] and other.id != first.id


@pytest.mark.parametrize("late", [False, True])
def test_a_card_laid_on_another_one_asks_about_the_one_before_whichever_is_read_first(table, late):
    session, reader, cards = table
    blank, pictures = np.full((1920, 1080), 140, np.uint8), [("1", None, A), ("2", "laid", B), ("3", "laid", A)]
    if late:
        reader.show("Illegible", "smeared")
        for number, (name, began, _card) in enumerate(pictures):
            session.add_frame(blank, FrameMeta(f"u{name}", device="p", placement=name, at=10. * number, covered=.9, began=began, item=f"laid-{name}"))
        pictures = pictures[::-1]
    for name, began, card in pictures:
        lay(session, reader, cards, card, name, device="p", covered=.9, began=began, item=f"laid-{name}")
    assert [one.shown.repeats for one in session._known.values()] == [None, None, "laid-1"]


def test_what_was_read_first_but_laid_down_later_did_not_lie_below(table):
    """Then it is no copy that was laid on the same card: it may be the same one, moved."""
    session, reader, cards = table
    after = items(lay(session, reader, cards, A, "2", "ab", device="p", at=10., covered=.9))[-1]
    before = items(lay(session, reader, cards, A, "1", "cd", device="p", at=0., covered=.9, began="laid"))[-1]
    assert before.repeats == after.id


@pytest.mark.parametrize("late", [False, True])
def test_a_copy_that_was_seen_being_laid_down_counts_also_if_the_one_below_is_read_later(table, late):
    session, reader, cards = table
    blank = np.full((1920, 1080), 140, np.uint8)
    pictures = [(1, "1", None), (2, "2", "laid"), (3, "3", None)]
    if late:                                                # of each its first picture says nothing, and the newest is read first
        reader.show("Illegible", "smeared")
        for number, name, began in pictures:
            session.add_frame(blank, FrameMeta(f"u{name}", device="p", placement=name, at=10. * number, covered=.9, began=began, item=f"laid-{name}"))
        pictures = pictures[::-1]
    for number, name, began in pictures:
        lay(session, reader, cards, A, name, device="p", at=10. * number, covered=.9, began=began, item=f"laid-{name}")
    counted = [one.id for one in session._known.values() if one.shown.repeats is None]
    assert counted == ["laid-1", "laid-2"]


def test_a_card_taken_for_the_one_before_is_its_own_once_the_code_of_that_one_is_read(table):
    session, reader, cards = table
    lay_a(session, reader, cards, (*A[:2], None), "1")
    second = items(lay_a(session, reader, cards, A2, "2"))[-1]
    assert second.repeats == "item-1"
    changed = items(lay_a(session, reader, cards, A, "1", "cd"))
    assert (changed[-1].id, changed[-1].state, changed[-1].repeats) == (second.id, "ready", None)


@pytest.mark.parametrize("laid_meanwhile", [False, True])
def test_a_card_brought_back_after_it_was_removed_is_known_again_when_it_is_moved(table, laid_meanwhile):
    """"Delete all" and then "Undo": the card still lies there, and moving it is no further copy."""
    session, reader, cards = table
    first = ready(session, reader, cards)
    session.forget(first.id, again=True)
    if laid_meanwhile:  # then it is that card that lies there, whatever comes back
        reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
        for name in "cd":
            session.add_frame(photo(cards[10000002]), FrameMeta(name, placement="2", began="laid"))
    session.forget(first.id)
    assert (session._table.id == first.id) is not laid_meanwhile
    if laid_meanwhile:
        return
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    for name in "ef":
        events = session.add_frame(photo(cards[10000001], (40, 30)), FrameMeta(name, placement="2", covered=.8, began="moved"))
        assert not items(events)
    assert list(session._known) == [first.id]


def spanish(table, lower, code=None, whole=(), names=("a", "b")):
    """The lantern card with these lines on its straightened lower part, twice the same picture."""
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, code, edition=False)
    reader.lower += [line(text, 200, 500) for text in lower]
    reader.whole += [line(text, 200, 1500) for text in whole]
    return look(session, cards[10000001], *names)


@pytest.mark.parametrize("words", ["1ª Edición", "[DEMONIO/EFECTO]", "Carta de Trampa", "1a EDICION"])
def test_printed_spanish_words_suggest_spanish_where_no_code_says_the_language(table, words):
    item = spanish(table, [words])
    assert (item.language.value, item.language.state) == ("SP", "suggested")
    assert item.state == "needs_review"


@pytest.mark.parametrize("words", [
    "1ª Edição", "[DEMÔNIO/EFEITO]", "Card de Armadilha", "você pode ativar 1 Carta Mágica",       # Portuguese
    "1ª Edizione", "[DEMONE/EFFETTO]", "CARTA TRAPPOLA",                                           # Italian
    "1re Édition", "[DÉMON/EFFET]", "CARTE PIÈGE", "1st Edition", "[FIEND/EFFECT]"])
def test_the_words_of_other_languages_are_not_spanish(table, words):
    assert spanish(table, [words]).language.value != "SP"


def test_spanish_words_beside_the_card_say_nothing_about_it(table):
    assert spanish(table, [], whole=["1ª Edición"]).language.value != "SP"


@pytest.mark.parametrize("code, language", [("TSTA-EN001", "EN"), ("TSTA-DE001", "DE")])
def test_a_certain_code_counts_more_than_spanish_words(table, code, language):
    without = spanish(table, [], code)
    table[0].clear()
    item = spanish(table, ["[DEMONIO/EFECTO]"], code, names=("c", "d"))
    assert (item.set_code.value, item.language, item.state, item.reason) == (
        without.set_code.value, without.language, without.state, without.reason)
    assert item.language.value == language


def test_a_card_that_was_ready_stays_ready_beside_spanish_words(table):
    session, reader, cards = table
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    reader.lower.append(line("[DEMONIO/EFECTO]", 200, 500))
    item = look(session, cards[10000001], "a", "b")
    assert (item.state, item.set_code.value, item.language.value) == ("ready", "TSTA-EN001", "EN")


@pytest.mark.parametrize("code, spanish", [
    ("TSTA-PT001", "TSTA-SP001"), ("TSTA-EN001", "TSTA-SP001"), ("TST-P103", "TST-S103"), ("TST-103", "TST-103"),
    ("ZZZZ-EN001", "ZZZZ-EN001")])
def test_the_spanish_spelling_of_a_printing(code, spanish):
    spellings = {one: "TSTA-EN001" for one in ("TSTA-EN001", "TSTA-PT001", "TSTA-SP001")}
    spellings.update({one: "TST-103" for one in ("TST-103", "TST-P103", "TST-S103")})
    assert spanish_form(code, spellings) == spanish


def read_once(tmp_path, code, words, sets=("TSTA-EN001", "TSTA-EN007"), scores=None):
    """One picture of the lantern card with this code and perhaps these words on its lower part. The listed codes are
    one digit apart, so that one reading does not make a code certain."""
    reader = ScriptedReader()
    net = edition_net(["other"] * 9)
    if scores:
        class Net(type(net)):
            def explain(self, views, texts, worst=-20.):
                if any("-" in one for one in texts):
                    return {one: scores.get(one, -40.) for one in texts}
                return super().explain(views, texts, worst)
        net = Net({})
    session = ScanSession(CoreCatalog({"en": [record(10000001, A[0], LANTERN, [(one, "Common") for one in sets])]}),
                          reader, str(tmp_path), net)
    reader.show(A[0], LANTERN, code, edition=False)
    reader.lower += [line(text, 200, 500) for text in words]
    session.add_frame(photo(picture_of(10000001, tmp_path)), FrameMeta("s"))
    return session._item(session._table)


@pytest.mark.parametrize("code", ["TSTA-DE001", "TSTA-EN001"])
def test_a_code_of_another_region_read_once_counts_more_than_spanish_words(tmp_path, code):
    without = read_once(tmp_path, code, [])
    item = read_once(tmp_path, code, ["[DEMONIO/EFECTO]"])
    assert without.set_code.state != "certain"
    assert (item.set_code, item.language, item.proposal, item.likely) == (
        without.set_code, without.language, without.proposal, without.likely)


@pytest.mark.parametrize("code, sets", [
    (None, ("TSTA-EN001", "TSTA-EN007")), ("TSTA-SP001", ("TSTA-EN001", "TSTA-EN007")), ("TST-103", ("TST-103", "TST-108"))])
def test_without_another_region_read_the_spanish_words_count(tmp_path, code, sets):
    item = read_once(tmp_path, code, ["[DEMONIO/EFECTO]"], sets)
    assert item.set_code.state != "certain"
    assert (item.language.value, item.language.state) == ("SP", "suggested")


def test_the_proposal_of_a_spanish_card_says_spanish(tmp_path, monkeypatch):
    words = ["[DEMONIO/EFECTO]"]
    assert read_once(tmp_path, "TSTA-SP001", words).proposal.language == "SP"       # the text read is the English one
    # A code the network prefers, of which nothing was read: its region follows the words. When the evidence would let
    # one tap confirm it is not the matter here.
    monkeypatch.setattr(PrintEvidence, "may_propose", lambda self, code: True)
    scores = {"TSTA-EN001": -2., "TSTA-EN007": -6.}
    proposal = read_once(tmp_path, None, [], scores=scores).proposal
    assert (proposal.set_code, proposal.language) == ("TSTA-EN001", "EN")
    proposal = read_once(tmp_path, None, words, scores=scores).proposal
    assert (proposal.set_code, proposal.language) == ("TSTA-SP001", "SP")


def test_the_choices_of_a_spanish_card_begin_with_its_spanish_printing(tmp_path):
    sets = ("TSTA-EN001", "TSTB-SP044")
    assert read_once(tmp_path, None, [], sets).likely[0].set_code == "TSTA-EN001"
    assert read_once(tmp_path, None, ["[DEMONIO/EFECTO]"], sets).likely[0].set_code == "TSTB-SP044"
