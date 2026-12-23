"""What Cardmarket means by its short forms and versions. The cards are invented."""

from src.core.models import ApiCardImage
from src.services.import_drafts.model import Draft
from src.services.import_drafts.reader import read_source
from src.services.importers.resolver import VariantResolver
from src.services.pricing_service import pricing_service
from tests.test_import_drafts import imports, sample, world  # noqa: F401
from tests.test_import_tools_ui_redesign import _StubYgoService

CARDS = [
    sample(1, "Prism Dragon", [("EN001", "Prismatic Secret Rare", 1), ("EN001", "Super Rare", 1)]),
    sample(2, "Plain Dragon", [("EN002", "Secret Rare", 2), ("EN002", "Prismatic Secret Rare", 2)]),
    sample(3, "Silver Dragon", [("EN003", "Platinum Secret Rare", 3), ("EN003", "Prismatic Secret Rare", 3)]),
    sample(4, "Many Dragon", [("EN004", "Ultra Rare", 4)]),
    sample(5, "Two Dragon", [("EN005", "Common", 5), ("EN005", "Rare", 5)]),
]


def rows(*lines, head="", cards=None):
    draft = Draft(id="imp-1", kind="", filename="", size=1, sha256="", created_at="", updated_at="")
    text = head + "Yugioh Singles:\n" + "".join(f"{line} 1,00 EUR\n" for line in lines)
    read_source(draft, text.encode(), VariantResolver(_StubYgoService(cards or CARDS), doubts=dict), kind="cardmarket_order")
    return draft


def test_secret_rares_on_cardmarket():
    prism, plain, silver = rows("1 Prism Dragon 001 EN NM TDE SER", "1 Plain Dragon 002 EN NM TDE SER", "1 Silver Dragon 003 EN NM TDE PSCR").rows
    assert [(row.printing and row.printing.rarity, row.problem) for row in (prism, plain, silver)] == [
        ("Prismatic Secret Rare", ""), ("Secret Rare", ""), ("Platinum Secret Rare", "")]
    other, = rows("1 Many Dragon 004 EN NM TDE SER").rows
    assert other.printing is None and "Secret Rare" in other.problem


def asked(row):
    return [(p.set_code, p.rarity, p.image_id, p.in_catalog) for p in row.alternatives] if row.printing is None else row.printing.set_code


def test_two_versions_and_one_printing_are_asked():
    first, second, alone = rows("1 Many Dragon (V.3 - Ultra Rare) 004 EN NM TDE UR", "1 Many Dragon (V.4 - Ultra Rare) 004 EN NM TDE UR",
                                "1 Two Dragon (V.1 - Common) 005 EN NM TDE C").rows
    assert "V.3 - Ultra Rare, V.4 - Ultra Rare" in first.problem and first.problem == second.problem and asked(first) == [("TDE-EN004", "Ultra Rare", 4, True)]
    assert asked(alone) == "TDE-EN005" and alone.notes == []  # the version only names the rarity, and the catalog knows both
    single, = rows("1 Many Dragon (V.2 - Ultra Rare) 004 EN NM TDE UR").rows
    assert asked(single) == "TDE-EN004" and "V.2 - Ultra Rare" in single.notes[0]


def test_several_artworks_are_asked():
    """The catalog enters the first picture for every printing whose picture it does not know."""
    def many(*images):
        card = sample(9, "Art Dragon", [("EN009", "Rare", image) for image in images])
        card.card_images = [ApiCardImage(id=image, image_url="", image_url_small="") for image in (9, 90, 91)]
        return card

    for hint in ("", " (V.2 - Rare)"):
        row, = rows(f"1 Art Dragon{hint} 009 EN NM TDE R", cards=[many(9)]).rows
        assert asked(row) == [("TDE-EN009", "Rare", 9, True), ("TDE-EN009", "Rare", 90, True), ("TDE-EN009", "Rare", 91, True)]
        assert "3 artworks" in row.problem and len({p.variant_id for p in row.alternatives}) == 3
    assert asked(rows("1 Art Dragon 009 EN NM TDE R", cards=[many(90)]).rows[0]) == "TDE-EN009"  # somebody said which
    assert [code[2] for code in asked(rows("1 Art Dragon 009 EN NM TDE R", cards=[many(9, 90)]).rows[0])] == [9, 90]


def old_set(*printings):
    """An invented early set: ``("001", 1)`` is code TDE-001 of card 1."""
    return [sample(card, f"Old Dragon {card}", [(code, "Rare", card) for code, owner in printings if owner == card]) for card in sorted({c for _, c in printings})]


def test_codes_with_and_without_letters_are_asked():
    """Each case the resolver of the old import knew."""
    known = old_set(("001", 1), ("EN001", 1), ("E001", 1), ("002", 2), ("003", 3), ("E003", 4), ("A005", 5), ("005", 5), ("EN006", 6))
    both, only, other, asian, new = rows(*(f"1 Old Dragon {n} {number} EN NM TDE R" for n, number in ((1, "001"), (2, "002"), (3, "003"), (5, "005"), (6, "006"))), cards=known).rows
    assert {code for code, *_ in asked(both)} == {"TDE-001", "TDE-E001", "TDE-EN001"}
    assert asked(only) == [("TDE-002", "Rare", 2, True), ("TDE-EN002", "Rare", 2, False), ("TDE-E002", "Rare", 2, False)]
    assert {code for code, *_ in asked(other)} == {"TDE-003", "TDE-EN003"}  # TDE-E003 is another card
    assert {code for code, *_ in asked(asian)} == {"TDE-005", "TDE-A005"}
    assert asked(new) == "TDE-EN006"
    # No card of this set has letters: in English there is nothing to ask, in German there is.
    plain = old_set(("001", 1), ("002", 2))
    english, german = rows("1 Old Dragon 1 001 EN NM TDE R", "1 Old Dragon 1 001 DE NM TDE R", cards=plain).rows
    assert asked(english) == "TDE-001" and {code for code, *_ in asked(german)} == {"TDE-001", "TDE-DE001", "TDE-G001"}


def test_a_number_that_belongs_to_another_card_or_rarity_is_asked():
    """German cards of early sets have numbers of their own: the name decides about the card, and the number stays a question."""
    known = old_set(("001", 1), ("002", 2))
    number, rarity, unknown = rows("1 Old Dragon 1 002 DE NM TDE R", "1 Old Dragon 1 001 EN NM TDE UR", "1 Nobody 009 EN NM TDE R", cards=known).rows
    assert number.printing is None and "Old Dragon 1" in number.problem and {p.card_id for p in number.alternatives} == {1, 2}
    assert rarity.printing is None and "Ultra Rare" in rarity.problem and rarity.alternatives
    assert unknown.printing is None and unknown.problem and not unknown.alternatives


def test_the_number_of_articles_is_checked():
    assert rows("2 Many Dragon 004 EN NM TDE UR", head="Contents 2 articles\n").warnings == []
    assert "says 3 articles, but 2 were read" in rows("2 Many Dragon 004 EN NM TDE UR", head="Contents 3 articles\n").warnings[0]


def test_one_answer_counts_for_equal_lines_and_the_price_follows(imports, monkeypatch):  # noqa: F811
    """Two lines with the same question; the third is about another card."""
    from src.api.routes_imports import RowOut
    from src.services.import_drafts.service import PrintingChoice, RowChange

    imports.resolver = VariantResolver(_StubYgoService(old_set(("001", 1), ("EN001", 1), ("002", 2), ("EN002", 2))), doubts=dict)
    text = "Yugioh Singles:\n1 Old Dragon 1 001 EN NM TDE R 1,00 EUR\n1 Old Dragon 1 001 EN EX TDE R 2,00 EUR\n1 Old Dragon 2 002 EN NM TDE R 1,00 EUR\n"
    view, _ = imports.create(text.encode(), "order.txt", kind="cardmarket_order")
    monkeypatch.setattr(pricing_service, "daily_pricing", {"1": {p.variant_id: {"cardmarket": {"2026-11-01": price}}
                                                                for p, price in zip(view.plan.rows[0].row.alternatives, (90.0, 2.5))}})
    first, second, third = [RowOut.of(plan, "EUR") for plan in view.plan.rows]
    assert (first.equal_rows, second.equal_rows, third.equal_rows) == (1, 1, 0)
    assert [one.value for one in first.alternatives] == ["90.00", "2.50"] and [one.value for one in third.alternatives] == [None, None]
    chosen = PrintingChoice(card_id=1, variant_id=first.alternatives[1].variant_id)
    alone = imports.change_rows(view.draft.id, RowChange(printing=chosen), row_ids=[1])
    assert [bool(plan.row.printing) for plan in alone.plan.rows] == [True, False, False]
    imports.change_rows(view.draft.id, RowChange(reset=True), row_ids=[1])
    both = imports.change_rows(view.draft.id, RowChange(printing=chosen, for_equal=True), row_ids=[1])
    assert [plan.row.printing and plan.row.printing.set_code for plan in both.plan.rows] == [first.alternatives[1].set_code] * 2 + [None]


def test_an_ending_of_the_set_names_an_edition_of_its_own():
    known = [*old_set(("001", 1), ("EN001", 1), ("KR002", 2)), sample(3, "Old Dragon 3", [("EN003", "Rare", 3)], prefix="ODD")]
    lines = ("1 Old Dragon 1 001 EN NM TDE-25TH R", "1 Old Dragon 1 001 KO NM TDE-KR R", "1 Old Dragon 2 002 KO NM TDE-KR R", "1 Old Dragon 3 003 EN NM TDE-25TH R")
    anniversary, korean, listed, elsewhere = rows(*lines, cards=known).rows
    assert [code for code, *_ in asked(anniversary)] == ["TDE-EN001", "TDE-001"] and "TDE-25TH: the reprint of 2023" in anniversary.problem
    assert asked(korean) == [("TDE-KR001", "Rare", 1, False)] and korean.language == "KR"
    assert "TDE-KR, and the catalog does not list" in korean.problem and "shows TDE-KR001" in korean.problem
    assert asked(listed) == "TDE-KR002"
    assert elsewhere.printing is None and elsewhere.problem


def test_the_language_of_the_line_settles_which_code():
    """A catalog can have the code of a third language too. It is not meant if the document names another one."""
    known = old_set(("EN001", 1), ("G001", 1), ("G002", 2), ("EN003", 3), ("DE003", 3), ("G003", 3))
    def line(number, language):
        return rows(f"1 Old Dragon {number} 00{number} {language} NM TDE R", cards=known).rows[0]

    assert asked(line(1, "EN")) == asked(line(1, "FR")) == "TDE-EN001"  # the English code stands for French here
    assert {code for code, *_ in asked(line(1, "DE"))} == {"TDE-EN001", "TDE-G001"}  # both can be a German card
    assert {code for code, *_ in asked(line(1, "XX"))} == {"TDE-EN001", "TDE-G001"}  # the language is not clear
    assert asked(line(3, "EN")) == "TDE-EN003"
    assert asked(line(2, "EN")) == "TDE-G002"  # as before: the only code there is
