"""What Cardmarket means by its short forms and versions. The cards are invented."""

from src.services.import_drafts.model import Draft
from src.services.import_drafts.reader import read_source
from src.services.importers.resolver import VariantResolver
from tests.test_import_drafts import sample
from tests.test_import_tools_ui_redesign import _StubYgoService

CARDS = [
    sample(1, "Prism Dragon", [("EN001", "Prismatic Secret Rare", 1), ("EN001", "Super Rare", 1)]),
    sample(2, "Plain Dragon", [("EN002", "Secret Rare", 2), ("EN002", "Prismatic Secret Rare", 2)]),
    sample(3, "Silver Dragon", [("EN003", "Platinum Secret Rare", 3), ("EN003", "Prismatic Secret Rare", 3)]),
    sample(4, "Many Dragon", [("EN004", "Ultra Rare", 4)]),
    sample(5, "Two Dragon", [("EN005", "Common", 5), ("EN005", "Rare", 5)]),
]


def rows(*lines, head=""):
    draft = Draft(id="imp-1", kind="", filename="", size=1, sha256="", created_at="", updated_at="")
    text = head + "Yugioh Singles:\n" + "".join(f"{line} 1,00 EUR\n" for line in lines)
    read_source(draft, text.encode(), VariantResolver(_StubYgoService(CARDS), doubts=dict), kind="cardmarket_order")
    return draft


def test_secret_rares_on_cardmarket():
    prism, plain, silver = rows("1 Prism Dragon 001 EN NM TDE SER", "1 Plain Dragon 002 EN NM TDE SER", "1 Silver Dragon 003 EN NM TDE PSCR").rows
    assert [(row.printing and row.printing.rarity, row.problem) for row in (prism, plain, silver)] == [
        ("Prismatic Secret Rare", ""), ("Secret Rare", ""), ("Platinum Secret Rare", "")]
    other, = rows("1 Many Dragon 004 EN NM TDE SER").rows
    assert other.printing is None and "Secret Rare" in other.problem


def test_two_versions_and_one_printing_are_said():
    first, second, alone = rows("1 Many Dragon (V.3 - Ultra Rare) 004 EN NM TDE UR", "1 Many Dragon (V.4 - Ultra Rare) 004 EN NM TDE UR",
                                "1 Two Dragon (V.1 - Common) 005 EN NM TDE C").rows
    assert "V.3 - Ultra Rare, V.4 - Ultra Rare" in first.notes[0] and first.notes == second.notes and alone.notes == []


def test_the_number_of_articles_is_checked():
    assert rows("2 Many Dragon 004 EN NM TDE UR", head="Contents 2 articles\n").warnings == []
    assert "says 3 articles, but 2 were read" in rows("2 Many Dragon 004 EN NM TDE UR", head="Contents 3 articles\n").warnings[0]
