"""What the questions about scanned cards know of a set code and its rarities."""
from types import SimpleNamespace as NS

import pytest

from src.core import limited_editions
from src.services.scanner import finish_evidence, localized


@pytest.mark.parametrize("region,language", [
    ("EN", "EN"), ("DE", "DE"), ("SP", "ES"), ("FR", "FR"), ("IT", "IT"), ("PT", "PT"),
    ("E", "EN"), ("G", "DE"), ("F", "FR"), ("I", "IT"), ("S", "ES"), ("P", "PT"), ("", None)])
def test_the_code_names_the_language(region, language):
    assert localized.language(f"BOX1-{region}123") == language


def test_codes_that_only_exist_as_limited_edition():
    assert limited_editions.is_limited_edition_code("CT13-EN012") and limited_editions.is_limited_edition_code("tlm-ense2")
    assert not limited_editions.is_limited_edition_code("MAMO-EN050") and not limited_editions.is_limited_edition_code(None)


def test_a_finish_hint_counts_only_for_its_own_card_and_code():
    rows = [dict(set_code="SET-EN001", rarity=rarity, variant_id=rarity, image_id=1) for rarity in ("Ultra Rare", "Ultimate Rare")]
    kept = dict(card_id=123, set_code=None, printings=rows,
                surface=dict(suggested=["Ultra Rare", "Secret Rare"], signals=["Warm lettering"], reason="Check."))
    assert finish_evidence.for_code(kept, 123, "SET-EN001")["suggested"] == ["Ultra Rare"]
    for card_id, code in ((123, ""), (124, "SET-EN001"), (123, "SET-DE001")):
        assert finish_evidence.for_code(kept, card_id, code) is None
    for text in ("New", "2"):
        kept["printings"] = [*rows, dict(set_code="SET-EN001", rarity=text, variant_id="v", image_id=1)]
        assert finish_evidence.for_code(kept, 123, "SET-EN001") is None, "one rarity is not known"


def test_a_missing_rarity_is_filled_only_when_the_catalog_has_one_answer():
    def variant(rarity, image=1):
        return NS(set_code="SET-EN001", set_rarity=rarity, image_id=image, variant_id="v")

    kept = dict(card_id=123, printings=[dict(set_code="SET-EN001", rarity="New", variant_id="v", image_id=1)])

    def rarity(*variants):
        return finish_evidence.current_printings(kept, {"en": [NS(id=123, card_sets=variants)]})[0]["rarity"]

    assert rarity(variant("Rare")) == "Rare" and kept["printings"][0]["rarity"] == "New"
    assert rarity(variant("Rare"), variant("Common")) == rarity(variant("Rare", image=2)) == rarity(variant("New")) == "New"
