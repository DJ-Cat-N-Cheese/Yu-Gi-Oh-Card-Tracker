"""Recognition core on invented cards and drawn pictures."""
import json

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.core.models import ApiCard
from src.services.scanner.core import readers
from src.services.scanner.core.align import CARD_H, CARD_W, Picture, outline_shift
from src.services.scanner.core.catalog import CoreCatalog, code_language, fold
from src.services.scanner.core.light import measure
from src.services.scanner.core.portrait import from_frame
from src.services.scanner.core.rarity import by_likelihood
from src.services.scanner.core.readers import Line, ReaderUnavailable
from src.services.scanner.core.session import FrameMeta, ScanSession
from src.services.scanner.core.small_print import GlyphNet, PrintEvidence, ctc_score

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
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    first = items(session.add_frame(photo(cards[10000001]), FrameMeta("a", placement="1")))[-1]
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    second = items(session.add_frame(photo(cards[10000002]), FrameMeta("b", placement="2", covered=.9)))[-1]
    wrong = session.add_frame(photo(cards[10000002]), FrameMeta("c", placement="1"))
    assert [(e.accepted, e.reason) for e in wrong] == [(False, "late")]
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    late = items(session.add_frame(photo(cards[10000001]), FrameMeta("d", placement="1")))[-1]
    assert (late.id, late.state) == (first.id, "ready")
    reader.show("Clockwork Heron", CLOCK, "TSTA-EN002")
    assert session.add_frame(photo(cards[10000002]), FrameMeta("e", placement="2"))[0].item_id == second.id
    session.forget(first.id)
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    assert not items(session.add_frame(photo(cards[10000001]), FrameMeta("f", placement="1")))


def test_repeating_a_doubtful_reading_never_makes_it_certain(tmp_path):
    where = Picture(photo(picture_of(1, tmp_path))).locate([1], str(tmp_path))
    reader = ScriptedReader()

    class Doubtful:
        def advantage(self, crops, texts, **_):
            return {t: {"TSTA-EN001": -3., "TSTA-EN007": -4.2}.get(t, 0.) for t in texts}

    evidence = PrintEvidence({"TSTA-EN001": "", "TSTA-EN007": ""}, False, Doubtful())
    for _ in range(30):
        evidence.add(np.full((1920, 1080), 90, np.uint8), where.matrix, reader, [1])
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


def test_an_unmoved_and_uncovered_card_is_not_announced_again(table):
    session, reader, cards = table
    ready(session, reader, cards)
    for number, covered in ((2, None), (3, .1)):
        events = session.add_frame(photo(cards[10000001], (4, 3)),
                                   FrameMeta(f"later{number}", placement=str(number), covered=covered))
        assert [e.type for e in events] == ["frame"]


@pytest.mark.parametrize("shift, reason", [((120, 80), "moved"), ((4, 3), "same_place")])
def test_the_same_card_after_a_hand_is_a_question_not_an_entry(table, shift, reason):
    """Also for a copy laid exactly on top: it must not vanish without a trace."""
    session, reader, cards = table
    first = ready(session, reader, cards)
    events = session.add_frame(photo(cards[10000001], shift), FrameMeta("n", placement="2", covered=.8))
    assert [(e.type, e.item_id, e.reason) for e in events] == [
        ("copy_question", first.id, reason), ("frame", first.id, "same_card")]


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
        item = session._placed.shown or items(session.add_frame(blank, FrameMeta("b")))[-1]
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


def test_a_nudge_without_a_hand_over_the_card_is_the_same_card(table):
    session, reader, cards = table
    ready(session, reader, cards)
    events = session.add_frame(photo(cards[10000001], (60, 0)), FrameMeta("n", placement="2", covered=.1))
    assert "copy_question" not in [e.type for e in events] and not items(events)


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


def test_edition_unknown_until_seen_or_clearly_absent(catalog, tmp_path):
    card = picture_of(10000001, tmp_path)
    where = Picture(photo(card)).locate([10000001], str(tmp_path))
    reader = ScriptedReader()
    reader.show("x", "x", "TSTA-EN001", edition=False)

    class Nothing:                                        # a network that sees no edition line
        def advantage(self, crops, texts, **_):
            return {t: 0. if t == "" else -9. for t in texts}

    for passcode, expected in ((None, None), ("10000001", False), ("99999999", None)):
        reader.show("x", "x", "TSTA-EN001", edition=False, passcode=passcode)
        evidence = PrintEvidence({"TSTA-EN001": "TSTA-EN001"}, False, Nothing())
        for _ in range(2):
            evidence.add(photo(card), where.matrix, reader, [10000001])
        assert evidence.first_edition() is expected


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


def test_doctr_is_never_started_unasked(monkeypatch):
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda: None))
    monkeypatch.setattr(readers.DoctrReader, "installed", staticmethod(lambda: True))
    with pytest.raises(ReaderUnavailable):
        readers.create_reader()
    assert readers.create_reader("doctr").name == "doctr"


def test_likely_rarities_come_first_and_two_spellings_are_one():
    assert by_likelihood(["Starlight Rare", "Secret Rare", "Unheard-of Rare", "Ultra Rare"]) == (
        "Ultra Rare", "Secret Rare", "Unheard-of Rare", "Starlight Rare")
    assert by_likelihood(["PLatinum Secret Rare", "Platinum Secret Rare"]) == ("PLatinum Secret Rare",)


def test_a_missing_reader_is_a_clear_message(monkeypatch):
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda: None))
    monkeypatch.setattr(readers.DoctrReader, "installed", staticmethod(lambda: False))
    with pytest.raises(ReaderUnavailable) as error:
        readers.create_reader()
    assert error.value.code == "reader_missing" and "Mac" in str(error.value)


def test_reader_process_that_dies_is_restarted(tmp_path, monkeypatch):
    script = tmp_path / "helper.py"
    script.write_text("import sys\nsys.stdin.readline()\nprint('[[\"TITLE\", 1.0, [0,0,9,0,9,9,0,9], []]]', flush=True)\n")
    import sys
    monkeypatch.setattr(readers.AppleVisionReader, "command", staticmethod(lambda: [sys.executable, str(script)]))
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
