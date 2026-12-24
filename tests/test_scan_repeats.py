"""The scanner core and the scan session together: as many lines as cards, whatever the light and the hands do, and however
late and in whatever order the pictures are read. Invented cards."""

from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.services.scan_core import ScanCore
from src.services.scan_session import ScanSession
from src.services.scanner.core.catalog import CoreCatalog
from src.services.scanner.core.session import ScanSession as Core
from tests.test_scanner_core import CLOCK, LANTERN, ScriptedReader, photo, picture_of, record, side_by_side

LANTERN_CARD = (10000001, "Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
HERON = (10000002, "Clockwork Heron", CLOCK, "TSTA-EN002")
MILL = (10000003, "Mill of the Three Winds", "Turn the sails until the grain is flour, then rest beside the river and count every sack twice", "TSTC-EN003")
SMEARED = (None, "Smeared", "nothing that any card says", None)


class Desk:
    """``late``: a picture is read so many seconds after it was taken. ``newest_first``: of those that wait, the newest."""

    def __init__(self, folder, late=0., newest_first=False, before=None):
        self.folder = folder
        self.reader, self.late = ScriptedReader(), late
        english = [record(card_id, name, text, [(code, "Common")]) for card_id, name, text, code in (LANTERN_CARD, HERON, MILL)]
        self.cards = {card.id: picture_of(card.id, folder) for card in english}
        core = Core(CoreCatalog({"en": english}), self.reader, str(folder), new_id=iter(f"item-{n}" for n in range(1, 999)).__next__)
        engine = SimpleNamespace(status="ready", details=lambda: {"status": "ready", "message": None, "reader": "test"}, picture=lambda item_id: SimpleNamespace(jpeg=b""),
                                 stop=lambda: None, catalog_changed=lambda: None, add_frame=self.read, **{name: getattr(core, name) for name in ("forget", "remember", "clear")})
        self.core = core
        self.session = ScanSession(str(folder / "session"), str(folder / "frames"), start_worker=False,
                                   core=ScanCore(SimpleNamespace(_cards_cache={"en": english}), make_engine=lambda *a, **k: engine))
        if newest_first:
            self.session._next = lambda: max((one for one in self.session.state.captures.values() if one.state == "waiting"), key=lambda one: one.order, default=None)
        self.shown, self.taken, self.read_so_far = ({}, [], 0) if before is None else (before.shown, before.taken, before.read_so_far)

    def read(self, image, meta):
        card = self.shown[meta.capture_id]
        self.reader.show(*card[1:3], card[3])
        if card is SMEARED:
            self.reader.whole *= 2
        self.read_so_far += 1
        return self.core.add_frame(image, meta)

    def restart(self):
        """Nothing survives but the files."""
        self.__init__(self.folder, self.late, before=self)

    def take(self, at, placement, card, picture=None, **meta):
        """The page takes a picture; meanwhile the server reads what was due."""
        name = f"c{len(self.taken)}"
        self.shown[name] = card
        if picture is None:
            picture = photo(self.cards[card[0]]) if card[0] else np.full((1920, 1080), 140, np.uint8)
        jpeg = cv2.imencode(".jpg", picture)[1].tobytes()
        assert self.session.submit(name, jpeg, {"placement": placement, "card": True, "at": at, "sequence": len(self.taken), **meta}, "phone")["accepted"]
        self.taken.append(at)
        while self.read_so_far < sum(one <= at - self.late for one in self.taken) and self.session.step():
            pass

    def lay(self, at, placement, card, times=2, **meta):
        for number in range(times):
            self.take(at + number * .8, placement, card, **meta)

    def lines(self):
        while self.session.step():
            pass
        self.session.settle()
        items = sorted((item for item in self.session.state.items.values() if item.state != "removed"), key=lambda item: item.order)
        return [(item.name, item.state, bool(item.seen_again)) for item in items]


LATE = {"at once": 0., "1 s late": 1., "10 s late": 10., "60 s late": 60.}


@pytest.fixture(params=[*LATE, "newest first"])
def desk(tmp_path, request):
    return Desk(tmp_path, LATE.get(request.param, 99.), request.param not in LATE)


@pytest.fixture(params=LATE)
def desk_in_order(tmp_path, request):
    """The first picture of each card is read in the order of laying down, as the server does."""
    return Desk(tmp_path, LATE[request.param])


def names(*cards):
    return [(card[1], "ready") for card in cards]


def test_a_lamp_in_the_hand_and_two_cards_in_view_make_one_line(desk):
    """An old page takes every change of the light for a hand, and the titles of the two cards take turns."""
    both = side_by_side(desk.cards[LANTERN_CARD[0]], desk.cards[HERON[0]])
    for number, title in enumerate((LANTERN_CARD, HERON, LANTERN_CARD, HERON, HERON, LANTERN_CARD, HERON, LANTERN_CARD)):
        desk.lay(3. * number, f"{number}", title, picture=both, covered=.9)
    lines = desk.lines()
    assert [name for name, *_ in lines] == [LANTERN_CARD[1]] and lines[0][2]


def test_ten_times_the_same_card_is_one_line(desk):
    for number in range(10):
        desk.lay(3. * number, f"{number}", LANTERN_CARD, covered=1.)
    assert desk.lines() == [(LANTERN_CARD[1], "ready", True)]


def test_covered_uncovered_and_put_back(desk):
    """Pushed by a hand, taken away so that the one below is seen, and put back; then the next card."""
    for at, placement, card, began in ((0, "1", HERON, None), (5, "2", LANTERN_CARD, "laid"), (10, "3", LANTERN_CARD, None), (15, "4", HERON, None),
                                       (20, "5", LANTERN_CARD, None), (25, "6", MILL, "laid")):
        desk.lay(float(at), placement, card, covered=.9, **({"began": began} if began else {}))
    lines = desk.lines()
    assert [line[:2] for line in lines] == names(HERON, LANTERN_CARD, MILL) and not lines[2][2]


def test_a_second_copy_that_was_clearly_laid_down_counts(desk):
    desk.lay(0., "1", HERON)
    desk.lay(5., "2", LANTERN_CARD, covered=.9, began="laid")
    desk.lay(10., "3", LANTERN_CARD, covered=.9, began="laid")
    assert [line[:2] for line in desk.lines()] == names(HERON, LANTERN_CARD, LANTERN_CARD)


def test_every_card_that_lay_still_keeps_its_line_though_nobody_can_read_it(desk_in_order):
    """The page sends a picture only of what lay still, so nobody can tell a pile that is leafed through from quick laying."""
    desk = desk_in_order
    desk.lay(0., "1", HERON)
    desk.take(5., "2", SMEARED, covered=1.)
    desk.take(5.4, "2b", SMEARED, covered=1.)
    desk.lay(7., "3", LANTERN_CARD, covered=1.)
    desk.take(12., "4", SMEARED, covered=1.)
    desk.lay(15., "5", MILL, covered=1.)
    assert [name for name, *_ in desk.lines()] == [HERON[1], None, None, LANTERN_CARD[1], None, MILL[1]]


@pytest.mark.parametrize("began_again", ["after other cards", "at once"])
def test_another_card_under_a_name_that_was_used_before_has_a_line(desk_in_order, began_again):
    """An old page begins to count from one when it is opened again."""
    desk = desk_in_order
    desk.lay(100., "1.1", LANTERN_CARD, watched=True)
    if began_again == "after other cards":
        desk.lay(105., "1.2", HERON, covered=.9, watched=True)
    desk.take(110., "1.1", MILL, sequence=0, watched=True)
    desk.take(111., "1.1", MILL, sequence=1, watched=True)
    desk.take(115., "1.2", LANTERN_CARD, sequence=2, watched=True, covered=.9)
    expected = [LANTERN_CARD, HERON, MILL] if began_again == "after other cards" else [LANTERN_CARD, MILL]
    assert [line[:2] for line in desk.lines()][:len(expected)] == names(*expected)


@pytest.fixture
def table(tmp_path):
    return Desk(tmp_path)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("how", ["removed", "taken again", "cleared"])
def test_a_name_used_before_brings_another_card_its_line_and_the_same_card_nothing(table, how, restart):
    table.lay(10., "1.1", LANTERN_CARD, watched=True)
    assert table.lines() == [(LANTERN_CARD[1], "ready", False)]
    ids = list(table.session.state.items)
    if how == "cleared":
        table.session.clear()
    else:
        table.session.remove(ids, again=how == "taken again")
    if restart:
        table.lines()
        table.restart()
    table.lay(12., "1.1", LANTERN_CARD, watched=True)            # late pictures of it
    assert table.lines() == []
    table.lay(14., "1.1", HERON, watched=True)
    assert [line[:2] for line in table.lines()] == names(HERON)


@pytest.mark.parametrize("restart", [False, True])
def test_cards_that_were_taken_off_to_be_laid_down_anew_are_no_earlier_copy(table, restart):
    for at, card in enumerate((LANTERN_CARD, HERON, MILL)):
        table.lay(10. * at, f"a.{at}", card, covered=.9, began="laid")
    table.lines()
    table.session.remove(list(table.session.state.items), again=True)
    if restart:
        table.lines()
        table.restart()
    for at, card in enumerate((MILL, LANTERN_CARD, HERON)):
        table.lay(40. + 10. * at, f"b.{at}", card, covered=.9, began="laid")
    assert table.lines() == [(card[1], "ready", False) for card in (MILL, LANTERN_CARD, HERON)]


def test_after_delete_all_and_a_restart_nothing_is_asked_about_the_saved_cards(table):
    table.lay(0., "a.1", LANTERN_CARD)
    table.lay(10., "a.2", HERON, covered=.9, began="laid")
    table.lines()
    with table.session.change(by_person=False) as draft:
        for item in list(draft.state.items.values()):
            draft.change(item, state="saved")
    table.session.delete_all()
    table.lines()
    table.restart()
    table.lay(40., "b.1", HERON, covered=.9)
    table.lay(50., "b.2", LANTERN_CARD, covered=.9, began="laid")
    assert table.lines() == [(card[1], "ready", False) for card in (HERON, LANTERN_CARD)]


def smear(number):
    """Another card each time, and nothing can be read on it."""
    return np.random.default_rng(number).integers(60, 200, (24, 14), np.uint8).repeat(80, 0).repeat(78, 1)[:1920, :1080]


@pytest.mark.parametrize("began", [None, "laid"])
@pytest.mark.parametrize("pace", [.5, 1., 2.])
def test_as_many_lines_as_cards_however_fast_they_are_laid_down(desk_in_order, pace, began):
    """Cards that can be read and cards that cannot, in every order, some of them pushed once more right after."""
    desk, pile = desk_in_order, [HERON, SMEARED, LANTERN_CARD, SMEARED, SMEARED, MILL, HERON, SMEARED, LANTERN_CARD]
    if began is None:                                           # then nobody can know whether a card that comes again is another copy
        pile = pile[:6]
    for number, card in enumerate(pile):
        meta = {"covered": .9, "began": began} if began else {"covered": .9}
        picture = smear(number) if card is SMEARED else None
        desk.take(number * pace, f"{number}", card, picture=picture, **meta)
        if number % 2:
            desk.take((number + .4) * pace, f"{number}, pushed", card, picture=picture, covered=.9, began="moved")
    assert [name for name, *_ in desk.lines()] == [None if card is SMEARED else card[1] for card in pile]


def test_a_card_put_back_on_another_one_is_asked_about_whichever_is_read_first(desk):
    desk.lay(0., "1", HERON)
    desk.lay(10., "2", LANTERN_CARD, covered=.9, began="laid")
    desk.lay(20., "3", HERON, covered=.9, began="laid")
    desk.lay(25., "4", HERON, covered=.9)
    assert [line[:2] for line in desk.lines()] == [(HERON[1], "ready"), (LANTERN_CARD[1], "ready"), (HERON[1], "needs_review")]


def test_a_copy_of_a_saved_card_has_a_line(table):
    table.lay(0., "1", HERON)
    table.lines()
    table.session.mark_saved(list(table.session.state.items), "op", "main.json")
    table.lay(10., "2", HERON, covered=.9)
    assert table.lines() == [(HERON[1], "saved", False), (HERON[1], "needs_review", False)]


def test_a_copy_from_another_set_does_not_answer_for_one_whose_code_was_not_read(desk_in_order):
    """The page is unsure whether it is the same card. The line stays a question, with the code that was read as the suggestion."""
    desk = desk_in_order
    without = (*LANTERN_CARD[:3], None)
    desk.lay(0., "1", without, covered=1.)
    desk.lay(5., "2", LANTERN_CARD, covered=1.)
    assert desk.lines() == [(LANTERN_CARD[1], "needs_review", True)]
    (line,) = desk.session.state.items.values()
    assert line.question == "printing" and line.set_code is None and line.fits().set_code == LANTERN_CARD[3]


def test_a_card_that_was_only_moved_is_filled_in(desk):
    desk.lay(0., "1", (*LANTERN_CARD[:3], None), covered=1.)
    desk.lay(5., "2", LANTERN_CARD, covered=1., began="moved")
    assert [line[:2] for line in desk.lines()] == names(LANTERN_CARD)
