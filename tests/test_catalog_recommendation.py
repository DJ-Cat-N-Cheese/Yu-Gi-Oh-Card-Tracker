"""Catalog proposals are display state. Acceptance still needs the operator."""
from types import SimpleNamespace as NS

import pytest

from src.services.review_catalog import recommended_edition, recommended_index, review_printings
from src.services.review_queue import ReviewItem


def printing(code, rarity="Rare", art=123, variant="one"):
    return NS(set_code=code, set_rarity=rarity, set_name="Sample Set", image_id=art, variant_id=variant)


def catalog(*sets, images=(123,)):
    return {"en": [NS(id=123, name="Test", card_sets=sets, card_images=[NS(id=i) for i in images])]}


def scan(**evidence):
    return ReviewItem(card_id=123, name="Test", language="Unknown", raw_metadata={"hybrid": evidence})


def test_catalog_display_fields_for_saved_rows_do_not_modify_the_resolution_tuple():
    saved = dict(set_code="ABC-EN001", rarity="Rare", image_id=None, variant_id="saved")
    item = scan(finish=dict(card_id=123, printings=[saved]))
    before = item.model_dump()
    row, = review_printings(item, catalog(printing("ABC-EN001")))
    assert row["display_image_id"] == 123 and row["set_name"] == "Sample Set"
    assert row["image_id"] is None and row["variant_id"] == "saved"
    row, = review_printings(item, catalog(printing("ABC-EN001"), images=(123, 456)))
    assert row["display_image_id"] is None
    assert item.model_dump() == before


@pytest.mark.parametrize("conflict", [True, False])
def test_one_exact_code_from_conflicting_or_missing_raw_evidence(conflict):
    item = scan(codes=["ABC-EN001", "ABC-ENO01"], conflict=conflict)
    rows = review_printings(item, catalog(printing("ABC-EN001"), printing("ALT-EN002")))
    assert recommended_index(item, rows) == 0
    assert rows[0]["display_image_id"] == 123
    assert item.set_code is None and item.status == "pending" and not item.candidates


def test_bad_raw_code_keeps_title_alternatives_and_only_ranks_supported_guess():
    cache = catalog(printing("ABC-EN001"), printing("XYZ-EN019"))
    item = scan(codes=["XYZ-ENO19"])
    rows = review_printings(item, cache)
    assert len(rows) == 2
    assert recommended_index(item, rows) == 1
    assert recommended_index(item, rows[::-1]) == 0
    assert recommended_index(scan(codes=["BAD-EN001"]), rows[:1]) is None
    item.set_code = "BAD-EN001"
    assert review_printings(item, cache) == []


def test_title_only_preselects_unique_catalog_row_but_never_breaks_variant_ties():
    item = scan()
    item.raw_metadata["title_only"] = True
    rows = review_printings(item, catalog(printing("ABC-EN001"), printing("ABC-EN001", art=456, variant="two")))
    assert recommended_index(item, []) is None
    assert recommended_index(item, rows[:1]) == 0
    assert recommended_index(item, rows) is None
    assert rows[1]["display_image_id"] == 456


def test_only_finish_from_same_card_and_code_can_rank_variants():
    item = scan(finish=dict(card_id=123, set_code="ABC-EN001", suggested=["Ultra Rare"]))
    rows = review_printings(item, catalog(printing("ABC-EN001"), printing("ABC-EN001", "Ultra Rare")))
    assert rows[recommended_index(item, rows)]["rarity"] == "Ultra Rare"
    item.raw_metadata["hybrid"]["finish"]["set_code"] = "XYZ-EN005"
    assert recommended_index(item, rows) is None


def test_edition_defaults_and_other_printings_are_not_edition_evidence():
    item = scan()
    item.set_code = "ABC-EN001"
    row, = review_printings(item, catalog(printing("ABC-EN001")))
    assert recommended_edition(item, row) is None
    item.field_confidences["edition"] = .98
    assert recommended_edition(item, row) == "Unlimited"
    item.first_edition = True
    assert recommended_edition(item, row) is None
    item.edition = "1st Edition"
    assert recommended_edition(item, row) == "1st Edition"
    assert recommended_edition(item, dict(row, card_id=777)) is None
    assert recommended_edition(item, dict(row, set_code="ABC-EN002")) is None


def test_malformed_prefix_or_incompatible_language_does_not_preselect():
    cache = catalog(printing("ABC0-EN012"))
    for codes in (["ABCO-EN012"], ["ABC0-DE012"], ["ABC0-EN012", "ABC0-DE012"]):
        item = scan(codes=codes)
        rows = review_printings(item, cache)
        assert recommended_index(item, rows) is None
    item = scan()
    item.language = "DE"
    assert recommended_index(item, review_printings(item, cache)) is None
