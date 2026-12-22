"""A stated rarity is never replaced by another one that merely contains its name. All cards are invented."""

import json

import pytest

from src.core.models import ApiCard, ApiCardSet
from src.services.importers.models import AmbiguousImportItem, ImportRecord, ResolvedImportItem
from src.services.importers.resolver import VariantResolver
from src.services.pricing_service import PricingService
from tests.test_import_tools_ui_redesign import _StubYgoService


def card(number, name, *printings):
    return ApiCard(id=number, name=name, type="Normal Monster", frameType="normal", desc="", card_sets=[
        ApiCardSet(set_name="Test Defenders", set_code=code, set_rarity=rarity, set_price="0", image_id=number,
                   variant_id=f"{code}/{rarity}") for code, rarity in printings])


SERVICE = _StubYgoService([
    card(1001, "Test Dragon", ("TDE-EN001", "Ultra Rare")),
    card(1002, "Test Mage", ("TDE-EN002", "Quarter Century Secret Rare")),
    card(1003, "Test Knight", ("TDE-EN003", "Rare"), ("TDE-EN003", "Ultra Rare")),
    card(1004, "Test Witch", ("TDE-EN004", "Collector's Rare")),
])


def resolve(number, rarity):
    return VariantResolver(SERVICE).resolve_record(ImportRecord(
        set_code=f"TDE-EN{number:03d}", rarity=rarity, quantity=1, source_line="row"))


@pytest.mark.parametrize("number, said", [
    (1, "R"), (1, "Rare"), (1, "Ultra"), (1, "Common"), (2, "ScR"), (2, "Secret Rare"), (3, "Secret Rare")])
def test_another_rarity_is_asked_about(number, said):
    found = resolve(number, said)
    assert isinstance(found, AmbiguousImportItem)
    assert found.candidates and "did not match" in found.reason


@pytest.mark.parametrize("number, said, known", [
    (1, "UR", "Ultra Rare"), (1, "(ultra rare)", "Ultra Rare"), (2, "QCScR", "Quarter Century Secret Rare"),
    (3, "R", "Rare"), (3, "UR", "Ultra Rare"), (4, "Collector\u2019s  Rare", "Collector's Rare")])
def test_the_same_rarity_is_taken(number, said, known):
    found = resolve(number, said)
    assert isinstance(found, ResolvedImportItem) and found.rarity == known


def test_a_price_is_never_written_to_another_rarity(tmp_path):
    prices = PricingService(str(tmp_path / "daily.json"), str(tmp_path / "offers.json"))
    rows = [{"set_code": "TDE-EN001", "rarity": "Rare", "trend": 0.1}, {"set_code": "TDE-EN001", "rarity": "Ultra Rare", "trend": 9.0}]
    done = prices.import_cardmarket_price_guide(json.dumps(rows).encode(), ygo_service=SERVICE, snapshot_date="2026-12-01")
    assert (done["matched"], done["unmatched"]) == (1, 1)


@pytest.mark.parametrize("rarity, variant", [("Rare", None), ("Ultra Rare", "TDE-EN001/Ultra Rare"), ("", "TDE-EN001/Ultra Rare")])
def test_a_saved_price_page_of_another_rarity_has_no_match(rarity, variant):
    page = {"card_info": {"title": "Test Dragon", "number": "TDE-EN001", "printed_in": "Test Defenders", "rarity": rarity}}
    card_id, found, candidates = VariantResolver(SERVICE).resolve_pricing_variant(page)
    assert (card_id, found) == ("1001", variant) and candidates
