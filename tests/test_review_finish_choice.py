"""``_check_finish_choice``: a row from a scan with a finish is confirmed as one whole, existing printing."""

import pytest

from src.services.review_queue import _check_finish_choice
from src.services.ygo_api import ygo_service
from tests.test_review_catalog import card, printing, scan

ROW = dict(set_code="ABC-EN001", image_id=123, rarity="Rare", variant_id="one")


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    cache = {"en": [card(printing("ABC-EN001"), printing("ABC-EN002", "two"), printing("ABC-EN002", "three"))]}
    monkeypatch.setattr(ygo_service, "_cards_cache", cache)


def choice(code="ABC-EN001", rarity="Rare", image_id=123, variant_id="one"):
    return dict(card_id=123, set_code=code, rarity=rarity, image_id=image_id, variant_id=variant_id)


def with_finish():
    return scan(finish=dict(card_id=123, printings=[ROW]))


def test_the_printing_of_the_finish_is_taken_and_its_code_written_as_printed():
    chosen = choice(code=" abc-en001 ")
    _check_finish_choice(with_finish(), chosen)
    assert chosen["set_code"] == "ABC-EN001"


@pytest.mark.parametrize("wrong", [
    choice(variant_id="two"),  # the art of one and the variant of another
    choice(image_id=999),
    choice(rarity="Secret Rare"),
    choice(rarity="Unknown"),
    choice(image_id=None, variant_id=None),
])
def test_anything_else_for_that_code_is_refused(wrong):
    before = dict(wrong)
    with pytest.raises(ValueError, match="exact rarity and artwork"):
        _check_finish_choice(with_finish(), wrong)
    assert wrong == before


def test_without_a_finish_a_code_with_one_printing_needs_no_variant():
    chosen = choice(image_id=None, variant_id=None)
    _check_finish_choice(scan(), chosen)
    with pytest.raises(ValueError, match="does not match"):
        _check_finish_choice(scan(), choice(variant_id="two"))


def test_without_a_finish_a_code_with_several_printings_needs_the_whole_choice():
    _check_finish_choice(scan(), choice(code="ABC-EN002", variant_id="three"))
    with pytest.raises(ValueError, match="exact rarity and artwork"):
        _check_finish_choice(scan(), choice(code="ABC-EN002", image_id=None, variant_id=None))


def test_a_corrected_foreign_code_is_not_held_to_the_english_comparison_row():
    local = dict(language="DE", physical_code="ABC-EN001", reference_code="ABC-DE001")
    item = scan(finish=dict(card_id=123, printings=[ROW]), localized=local)
    _check_finish_choice(item, choice(rarity="Secret Rare", image_id=None, variant_id=None))
