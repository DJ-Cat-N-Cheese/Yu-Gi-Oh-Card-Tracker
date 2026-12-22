"""What a card says about itself besides title and text: kind, type line, ATK, DEF, Link Rating, pieces of its codes."""
import pytest

pytest.importorskip("cv2")

from src.core.models import ApiCard
from src.services.scanner.core import engine
from src.services.scanner.core.catalog import CoreCatalog, NameMatch
from src.services.scanner.core.facts import facts_of, read_facts
from src.services.scanner.core.session import FrameMeta, ScanSession
from tests.test_scanner_core import ScriptedReader, items, line, photo, picture_of


def card(number, name, kind="Effect Monster", text="", codes=(), **facts):
    return ApiCard(id=number, name=name, type=kind, frameType="effect", desc=text,
                   card_images=[dict(id=number, image_url="", image_url_small="")],
                   card_sets=[dict(set_name="Invented", set_code=code, set_rarity="Common", set_rarity_code="",
                                   set_price="0", variant_id=code, image_id=number) for code in codes], **facts)


HERON = card(20000001, "Clockwork Heron", codes=["TSTA-EN011"], race="Machine", atk=1900, level=4, attribute="WIND", **{"def": 1400})
OTTER = card(20000002, "Brass Otter", codes=["TSTB-EN012"], race="Machine", atk=1900, level=4, **{"def": 2250})
WITCH = card(20000003, "Moor Witch", codes=["TSTB-EN013"], race="Spellcaster", atk=0, **{"def": -1})
BRIDGE = card(20000004, "Tin Bridge", "Link Monster", codes=["TSTC-EN014"], race="Machine", atk=1900, linkval=2)
LAMP = card(20000005, "Harbour Lamp", "Spell Card", codes=["TSTC-EN015"], race="Normal")
NET = card(20000006, "Torn Net", "Trap Card", race="Continuous")
CARDS = [HERON, OTTER, WITCH, BRIDGE, LAMP, NET]


@pytest.fixture
def catalog():
    return CoreCatalog({"en": CARDS})


@pytest.mark.parametrize("lines, attack, defense, link", [
    (["ATK/1900 DEF/1400"], "1900", "1400", ""), (["ATK11900 DEF11400"], "1900", "1400", ""),     # a slash read as 1
    (["ATK1I 900 DEFI1 400"], "1900", "1400", ""), (["ATK/ O DEF/ ?"], "0", "?", ""),
    (["ATK/1900 LINK-2"], "1900", None, "2"), (["ATKI", "DEFI"], None, None, ""),                 # nothing but the slash
    (["it gains 200 ATK until the End Phase"], None, None, ""),
])
def test_the_values_are_read_with_their_usual_misreadings(lines, attack, defense, link):
    read = read_facts(lines)
    assert (attack in read.attack) if attack else not read.attack
    assert (defense in read.defense) if defense else not read.defense
    assert read.link == link


@pytest.mark.parametrize("text, race, kinds", [
    ("[MACHINE/EFFECT]", "Machine", ()), ("[DRACHE/FusioN/EFFEKT]", "Dragon", ("FUSION",)), ("[BEASTI", "Beast", ()),
    ("[UNTERWELTLER/LINK/EFFEKT]", "Fiend", ("LINK",)), ("[SEA SERPENT / EFFECT]", "Sea Serpent", ()),
    ("[GUERRIER/XYZ/EFFET]", "Warrior", ("XYZ",)), ("IFIEND/EFFECtJ", "Fiend", ()), ("Moor Witch", "", ()),
])
def test_the_type_line_is_read_in_every_language(text, race, kinds):
    read = read_facts([text])
    assert (read.race, read.kinds) == (race, frozenset(kinds))


@pytest.mark.parametrize("text, kind", [("[SPELL CARD]", "spell"), ("ISPELL CARDO", "spell"), ("[ZAUBERKARTE]", "spell"),
                                        ("ITRAP CARD®", "trap"), ("[FALLENKARTE", "trap")])
def test_a_spell_or_trap_takes_no_values_from_the_card_beside_it(text, kind):
    read = read_facts(["[MACHINE/EFFECT]", text, "ATK/1900 DEF/1400"])
    assert (read.kind, read.race, read.attack) == (kind, "", ())


def best(catalog, *lines):
    scores = catalog._facts.score(lines)
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    return [catalog._cards[i].name for i in order], {catalog._cards[i].name: float(scores[i]) for i in order}


def test_every_fact_raises_or_lowers_a_card(catalog):
    order, scores = best(catalog, "[MACHINE/EFFECT]", "ATK/1900 DEF/1400")
    assert order[0] == "Clockwork Heron" and scores["Clockwork Heron"] > scores["Brass Otter"] + 5
    assert scores["Moor Witch"] < 0 and scores["Harbour Lamp"] < 0
    assert best(catalog, "ATK/1900 LINK-2")[0][0] == "Tin Bridge"
    assert best(catalog, "ATK/0 DEF/?")[0][0] == "Moor Witch"


def test_one_misread_character_does_not_rule_a_card_out(catalog):
    order, scores = best(catalog, "[MACHINE/EFFECT]", "ATK/1900 DEF/1480")
    assert order[0] == "Clockwork Heron" and scores["Clockwork Heron"] > 5


def test_what_the_catalogue_does_not_know_is_no_contradiction():
    catalog = CoreCatalog({"en": [card(20000007, "Blank Slate"), HERON, WITCH]})
    scores = best(catalog, "[MACHINE/EFFECT]", "ATK/1900 DEF/1400")[1]
    assert scores["Moor Witch"] < 0 < scores["Blank Slate"] < scores["Clockwork Heron"]


@pytest.mark.parametrize("text, expected", [
    ("TSTB-ENO12", {"Brass Otter", "Moor Witch"}), ("-EN012", {"Brass Otter"}), ("TSTB-", {"Brass Otter", "Moor Witch"}),
    ("0000002 1st Edition", {"Brass Otter"}), ("ZZZZ-", set()), ("00002", set()),
])
def test_a_piece_of_a_code_speaks_for_the_cards_that_have_it(catalog, text, expected):
    scores = best(catalog, text)[1]
    assert {name for name, score in scores.items() if score > 0} == expected and min(scores.values()) == 0


def test_the_whole_code_speaks_louder_than_its_pieces(catalog):
    scores = best(catalog, "TSTB-EN012")[1]
    assert scores["Brass Otter"] > 2 * scores["Moor Witch"] > 0


def test_of_two_cards_with_the_same_text_the_one_with_the_right_values_comes_first():
    text = "Every brass animal of the harbour may move twice while the lighthouse burns"
    catalog = CoreCatalog({"en": [one.model_copy(update={"desc": text}) for one in (OTTER, HERON)] + [WITCH]})
    names = lambda *lines: [match.card.name for match in catalog.identify([text, *lines])]
    assert names() == ["Brass Otter", "Clockwork Heron"]
    assert names("ATK/1900 DEF/1400") == ["Clockwork Heron", "Brass Otter"]


@pytest.fixture
def table(catalog, tmp_path):
    reader = ScriptedReader()
    return ScanSession(catalog, reader, str(tmp_path)), reader, {i: picture_of(i, tmp_path) for i in (20000001, 20000002)}


def test_a_card_without_a_readable_title_is_named_by_its_facts_and_its_artwork(table):
    session, reader, cards = table
    reader.whole = [line("~~##", 200, 100), line("[MACHINE/EFFECT]", 200, 1100), line("ATK/1900 DEF/1400", 600, 1300)]
    (item,) = items(session.add_frame(photo(cards[20000001]), FrameMeta("a", placement="1")))
    assert item.name == "Clockwork Heron" and "unconfirmed" not in item.open


def test_facts_alone_name_no_card(table, tmp_path):
    session, reader, _ = table
    reader.whole = [line("~~##", 200, 100), line("[MACHINE/EFFECT]", 200, 1100), line("ATK/1900 DEF/1400", 600, 1300)]
    assert not any(item.name for item in items(session.add_frame(photo(picture_of(7, tmp_path)), FrameMeta("a", placement="1"))))


class Fits:
    """A picture in which each artwork fits with so many points."""

    def __init__(self, **points):
        self.points = points

    def locate(self, images, directory, passes=(False, True)):
        names = {20000001: "heron", 20000002: "otter", 20000003: "witch"}
        found = max((self.points.get(names.get(image), 0) for image in images), default=0)
        return type("Where", (), {"inliers": found, "image_id": images[0]})() if found else None


@pytest.mark.parametrize("points, name", [
    ({"heron": 33, "otter": 199}, "Brass Otter"),       # the first name fits a little: a family shares parts of its artwork
    ({"heron": 33, "otter": 40}, None), ({"heron": 33}, "Clockwork Heron"), ({"heron": 80, "otter": 199}, "Clockwork Heron"),
])
def test_a_weak_artwork_of_an_uncertain_name_is_compared_with_the_others(table, points, name):
    session = table[0]
    by_name = {one.name: one for one in session.catalog.by_name.values()}
    matches = [NameMatch(by_name["Clockwork Heron"], .8, 0., False, "EN"), NameMatch(by_name["Brass Otter"], 0., .4, False, "EN")]
    match, _ = session._name(Fits(**points), [], matches)
    assert (match.card.name if match else None) == name


TEXT = "Wind this clockwork heron twice, then banish any rusted spring found beneath the northern observatory"


@pytest.mark.parametrize("values, confirmed", [("ATK/1900 DEF/1400", True), ("ATK/300 DEF/2100", False), ("", False)])
def test_title_text_and_values_confirm_a_card_whose_artwork_is_hidden(tmp_path, values, confirmed):
    heron = HERON.model_copy(update={"desc": TEXT})
    reader = ScriptedReader()
    session = ScanSession(CoreCatalog({"en": [heron, OTTER]}), reader, str(tmp_path))      # no picture of it here
    reader.whole = [line("Clockwork Heron", 200, 100), line("[MACHINE/EFFECT]" if values else "", 200, 1100),
                    line(TEXT, 200, 1200), line(values, 600, 1300)]
    (item,) = items(session.add_frame(photo(picture_of(8, tmp_path)), FrameMeta("a", placement="1")))
    assert item.name == "Clockwork Heron" and ("unconfirmed" not in item.open) == confirmed


def test_the_engine_gets_the_facts_too():
    sent = engine.slim({"en": CARDS})["en"]
    assert [facts_of(one) for one in sent] == [facts_of(one) for one in CARDS]
    assert facts_of(sent[0]).attack == 1900 and facts_of(sent[3]).link == 2
