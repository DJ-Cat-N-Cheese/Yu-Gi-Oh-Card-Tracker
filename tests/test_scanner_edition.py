"""What counts as the line of a first edition, of another one, or as neither."""
import pytest

from src.services.scanner.core.edition import says_first, says_limited, says_other


@pytest.mark.parametrize("text", [
    "1st Edition", "1ST EDITION", "1stEdition", "Ist Edition", "lst Edition", "1st Editlon", "1st Editon", "1sf Edition", "1st. Edition",
    "1° Edition", "8963139 1st Edition", "1. Auflage", "1.Auflage", "1 Auflage", "1 Auflagc", "1. Aufiage", "1re Édition", "1re Edition",
    "1ère édition", "1er Edition", "1ª Edizione", "1a Edizione", "1ª Edlzione", "1ª Edición", "1a Edicion", "1ª Edição", "1a Edicao", "1ªEdição"])
def test_a_first_edition_in_every_language_with_small_mistakes(text):
    assert says_first(text) and not says_other(text) and not says_limited(text)


@pytest.mark.parametrize("text", [
    "Limited Edition", "LIMITED EDITION", "Limlted Editlon", "LIMITED EDITON", "Unlimited Edition", "Limitierte Auflage", "Llmitierte Auflagc",
    "Édition Limitée", "Edition Limitee", "Edizione Limitata", "Edición Limitada", "Edição Limitada", "Duel Terminal", "Duel Termlnal Edition"])
def test_another_edition_in_every_language_with_small_mistakes(text):
    assert says_limited(text) and says_other(text) and not says_first(text)


@pytest.mark.parametrize("text", [
    "", "1", "I", "1st", "1.", "Edition", "EDITION", "Auflage", "Edizione", "1 Edition", "1 EDITION", "1. Edition", "I Edition", "|EDITION 1",
    "l Auflage", "ed Edition", "te Auflage", "Lre Auflage", "8963139 1 Edition", "2nd Edition", "2. Auflage", "21. Auflage", "11st Edition",
    "1st Expedition", "[Fiend/Effect]", "Limited"])
def test_less_than_the_line_is_neither(text):
    assert not says_first(text) and not says_limited(text)
