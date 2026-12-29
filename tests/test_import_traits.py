"""Edition, condition and language as lists and tables write them: understood, or said to be unknown."""

import pytest

from src.services.import_drafts import reader
from src.services.importers.models import parse_bool
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import imports, read  # noqa: F401 (fixtures)

FIRST = ["1st Edition", "1st edition", "1ST EDITION", "1st Ed", "1st Ed.", "1st", "First Edition", "first ed", "1. Auflage", "1.Auflage",
         "1 Auflage", "Erstauflage", "Erste Auflage", "1. Edition", "1st-Edition", "1E"]
NOT_FIRST = ["Unlimited", "unlimited edition", "UNL", "Unlimitiert", "not 1st Edition", "non-1st"]


def only(imports, text, filename="", **options):
    view = read(imports, text, filename, **options)
    [plan] = view.plan.rows
    return view, plan.row


@pytest.mark.parametrize("said", FIRST)
def test_every_spelling_of_the_first_edition_in_a_list(imports, said):
    _view, row = only(imports, f"1 Test Dragon [{said}]\n")
    assert (row.first_edition, row.notes, row.condition, row.language) == (True, [], "Near Mint", "EN"), said


@pytest.mark.parametrize("said", NOT_FIRST)
def test_what_says_it_is_not_the_first_edition(imports, said):
    _view, row = only(imports, f"1 Test Dragon [{said}]\n")
    assert (row.first_edition, row.notes) == (False, []), said
    assert parse_bool(said, default=True) is False


@pytest.mark.parametrize("brackets", [
    "[NM, 1st Edition, DE]", "[de; nm; 1ST ED]", "[1st Edition] [German] [Near Mint]", "[German][1. Auflage][NM]",
    "[Deutsch | Near Mint | First Edition]", "[NM 1st Edition DE]", "(TDE) [1st, DE, NM]", "[DE, 1st, NM] (Test Defenders)",
    "(1st Edition) [DE] [NM]",
])
def test_edition_condition_and_language_in_any_order(imports, brackets):
    _view, row = only(imports, f"2x Test Dragon {brackets}\n")
    assert (row.quantity, row.first_edition, row.condition, row.language, row.notes) == (2, True, "Near Mint", "DE", []), brackets
    assert row.printing.set_code.startswith("TDE")


@pytest.mark.parametrize("brackets", ["[DE]", "[German]", "[german]", "[Deutsch]"])
def test_a_language_alone(imports, brackets):
    _view, row = only(imports, f"1 Test Dragon {brackets}\n")
    assert (row.language, row.condition, row.first_edition, row.notes) == ("DE", "Near Mint", False, [])


@pytest.mark.parametrize("filename", ["", "list.txt"])
def test_pasted_and_from_a_text_file_alike(imports, filename):
    view = read(imports, "1 Test Dragon [NM, 1st Edition, DE]\n1 Lonely Knight [LP, Unlimited, EN]\n", filename)
    assert view.draft.kind == "card_list"
    assert [(p.row.condition, p.row.first_edition, p.row.language, p.row.notes) for p in view.plan.rows] == [
        ("Near Mint", True, "DE", []), ("Light Played", False, "EN", [])]


def test_only_what_is_unknown_is_said_and_nothing_is_taken_from_it(imports):
    _view, row = only(imports, "1 Test Dragon [NM, 1st Edition, shiny]\n")
    assert (row.condition, row.first_edition, row.notes) == ("Near Mint", True, ["'shiny' in brackets is not known; nothing is taken from it."])


def test_two_answers_for_one_thing_are_not_chosen_between(imports):
    _view, row = only(imports, "1 Test Dragon [1st Edition] [Unlimited] [DE, FR]\n")
    assert (row.first_edition, row.language) == (False, "EN")
    said = " ".join(row.notes)
    assert "1st Edition" in said and "Unlimited" in said and "DE" in said and "FR" in said


def test_a_set_in_square_brackets_and_a_rarity_stay_what_they_are(imports):
    view = read(imports, "1 Lonely Knight [Test Knights]\n1 Test Dragon [TDE] [Ultra Rare]\n")
    first, second = (plan.row for plan in view.plan.rows)
    assert (first.printing.set_code, first.notes) == ("TLK-EN004", [])
    assert (second.printing.set_code, second.printing.rarity, second.notes) == ("TDE-EN001", "Ultra Rare", [])


def test_limited_on_a_printing_that_is_none_is_said(imports):
    _view, row = only(imports, "1 Test Dragon [Limited Edition]\n")
    assert not row.first_edition and row.notes == ["The file says Limited Edition, but TDE-EN001 is not one; check the printing."]


def test_a_printing_that_is_only_limited_is_never_first_edition(imports, monkeypatch):
    monkeypatch.setattr(reader, "is_limited_edition_code", lambda code: code == "TDE-EN001")
    _view, row = only(imports, "1 Test Dragon [1st Edition]\n")
    assert not row.first_edition and row.notes == ["TDE-EN001 exists as a Limited Edition only, so it is not taken as 1st Edition."]
    _view, row = only(imports, "1 Test Dragon [Limited]\n")
    assert row.notes == []


@pytest.mark.parametrize("column", ["edition", "first_edition", "printing", "1st Edition"])
def test_the_columns_of_a_table(imports, column):
    values = ["1. Auflage", "1st Ed", "First Edition", "true", "Unlimited", "not 1st Edition", "false", "", "Limited", "Glossy"]
    view = read(imports, f"name,set_code,{column}\n" + "".join(f"Test Dragon,TDE-EN001,{v}\n" for v in values), "a.csv")
    rows = [plan.row for plan in view.plan.rows]
    assert [row.first_edition for row in rows] == [True] * 4 + [False] * 6
    assert [row.notes for row in rows[:8]] == [[]] * 8
    assert "Limited Edition" in rows[8].notes[0]
    assert rows[9].notes == ["The edition 'Glossy' is not known; it is not taken as 1st Edition."]


def test_a_condition_column_that_names_the_edition_too(imports):
    view = read(imports, "name,set_code,condition,language\nTest Dragon,TDE-EN001,Near Mint 1st Edition,Deutsch\n"
                         'Test Dragon,TDE-EN001,"LP, 1. Auflage",Japanisch\n', "a.csv")
    first, second = (plan.row for plan in view.plan.rows)
    assert (first.condition, first.first_edition, first.language, first.notes) == ("Near Mint", True, "DE", [])
    assert (second.condition, second.first_edition, second.language, second.notes) == ("Light Played", True, "JP", [])


@pytest.mark.parametrize("yes,no", [("WAHR", "FALSCH"), ("VRAI", "FAUX"), ("Verdadero", "Falso"), ("VERO", "FALSO")])
def test_yes_and_no_as_a_spreadsheet_in_another_language_saves_them(imports, yes, no):
    view = read(imports, f"name,set_code,first_edition\nTest Dragon,TDE-EN001,{yes}\nTest Dragon,TDE-EN001,{no}\n", "a.csv")
    rows = [plan.row for plan in view.plan.rows]
    assert [(row.first_edition, row.notes) for row in rows] == [(True, []), (False, [])]


@pytest.mark.parametrize("said", ["1st signed", "signed 1st", "1st Edition signed"])
def test_the_edition_beside_another_word_is_taken_and_the_word_is_reported(imports, said):
    _view, row = only(imports, f"1 Test Dragon [{said}]\n")
    assert (row.first_edition, row.notes) == (True, ["'signed' in brackets is not known; nothing is taken from it."])


@pytest.mark.parametrize("brackets", ["[N/A]", "[n/a]", "[]", "[ ]", "()", "[-]", "[NM] [N/A]"])
def test_a_bracket_that_says_nothing_needs_nothing(imports, brackets):
    view, row = only(imports, f"1 Test Dragon {brackets}\n")
    assert (row.notes, row.condition, view.plan.rows[0].status) == ([], "Near Mint", "new"), brackets


@pytest.mark.parametrize("brackets,language", [("(NM)", "EN"), ("(NM, DE)", "DE"), ("(DE)", "DE"), ("(LP, EN) [TDE]", "EN")])
def test_short_words_in_round_brackets_that_no_set_has(imports, brackets, language):
    view, row = only(imports, f"1 Test Dragon {brackets}\n")
    assert (row.language, row.notes, view.plan.rows[0].status) == (language, [], "new"), brackets


def test_a_set_code_in_round_brackets_is_still_the_set(imports):
    _view, row = only(imports, "1 Lonely Knight (TLK)\n")
    assert (row.printing.set_code, row.language, row.notes) == ("TLK-EN004", "EN", [])
