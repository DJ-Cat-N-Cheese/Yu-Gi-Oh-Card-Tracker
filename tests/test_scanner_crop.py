"""Old saved scans: the printing of a finished picture whose card is known."""
from dataclasses import replace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.services.scanner.core.crop import match_crop
from test_scanner_core import CLOCK, LANTERN, SeesText, catalog, line, table  # noqa: F401


class CropReader:
    """The whole crop is 600 x 875; the straightened lower card is 1072 x 484."""
    name = "scripted"

    def __init__(self):
        self.whole, self.lower = [], []

    def read(self, gray):
        return list(self.whole if gray.shape[0] == 875 else self.lower)

    def close(self):
        pass


@pytest.fixture
def old(table):  # noqa: F811
    session, _, cards = table
    session.reader = reader = CropReader()

    def show(name, text, code=None, edition=True):
        session.net = SeesText({code: 0.} if code else {}, lambda text: -9.)
        reader.whole = [line(name, 50, 40), line(text, 50, 660)]
        if code:
            reader.whole.append(line(code, 400, 620))
        reader.lower = ([line(code, 760, 40)] if code else []) + ([line("1st Edition", 200, 420)] if edition else [])
    crops = {card_id: cv2.resize(card, (600, 875), interpolation=cv2.INTER_CUBIC) for card_id, card in cards.items()}
    return session, show, crops


def test_a_clear_scan_is_certain(old):
    session, show, crops = old
    show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    match = match_crop(session, crops[10000001], 10000001)
    assert (match.state, match.reasons, match.variant_id) == ("certain", (), "TSTA-EN001-Super Rare")
    assert (match.language, match.first_edition, match.image_id, match.suggestions) == ("EN", True, 10000001, ())


def test_owning_a_printing_orders_the_suggestions_but_proves_nothing(old):
    session, show, crops = old
    show("Lantern Keeper Ondra", LANTERN)
    match = match_crop(session, crops[10000001], 10000001, owned=["TSTB-EN044-Common"])
    assert (match.state, match.variant_id, match.set_code) == ("open", None, None) and "set_code" in match.reasons
    assert [(s.set_code, s.owned) for s in match.suggestions] == [("TSTB-EN044", True), ("TSTA-EN001", False)]


def test_what_the_user_owns_stands_before_a_language_nobody_read(old):
    session, show, crops = old
    card = session.catalog.by_id[10000001]
    german = replace(card.printings["TSTB-EN044"][0], code="TSTB-DE044", variant_id="mine")
    card.printings = {**card.printings, "TSTB-DE044": [german]}
    card._spellings = None
    for text, first in (("smeared", "TSTB-DE044"), (LANTERN, "TSTA-EN001")):
        show("Lantern Keeper Ondra", text)
        assert match_crop(session, crops[10000001], 10000001, owned=["mine"]).suggestions[0].set_code == first


def test_only_the_rarity_open(old):
    session, show, crops = old
    show("Clockwork Heron", CLOCK, "TSTA-EN002")
    match = match_crop(session, crops[10000002], 10000002, owned=["TSTA-EN002-Secret Rare"])
    assert (match.state, match.reasons, match.set_code) == ("open", ("rarity",), "TSTA-EN002")
    assert [s.rarity for s in match.suggestions] == ["Secret Rare", "Ultra Rare"]


def test_a_missing_edition_line_is_never_proven_by_one_picture(old):
    session, show, crops = old
    show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001", edition=False)
    match = match_crop(session, crops[10000001], 10000001)
    assert (match.state, match.reasons, match.first_edition) == ("open", ("edition",), None)


def test_a_file_name_that_says_another_card_is_reported_not_assigned(old):
    session, show, crops = old
    show("Clockwork Heron", CLOCK, "TSTA-EN002")
    match = match_crop(session, crops[10000002], 10000001)
    assert (match.state, match.other_name, match.variant_id, match.suggestions) == (
        "other_card", "Clockwork Heron", None, ())


def test_an_unreadable_scan_stays_open_with_the_printings_of_its_card(old):
    session, show, crops = old
    show("smeared", "nothing")
    match = match_crop(session, np.full((875, 600, 3), 128, np.uint8), 10000001)
    assert match.state == "open" and match.image_id is None
    assert {s.set_code for s in match.suggestions} == {"TSTA-EN001", "TSTB-EN044"}


def test_the_card_on_the_table_is_not_touched(old):
    session, show, crops = old
    show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    match_crop(session, crops[10000001], 10000001)
    assert session._table is None and not session._known and not session._answered
    assert session.changes()[1] == {}


def test_unknown_cards_and_unusable_pictures_are_errors(old):
    session, _, crops = old
    with pytest.raises(ValueError):
        match_crop(session, crops[10000001], 999)
    with pytest.raises(ValueError):
        match_crop(session, np.zeros((20, 20), np.uint8), 10000001)
