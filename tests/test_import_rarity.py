"""A stated rarity is never replaced by another one that merely contains its name. All cards are invented."""

import json

import pytest

from src.core.models import ApiCard, ApiCardSet
from src.services.importers.models import AmbiguousImportItem, ImportRecord, ResolvedImportItem
from src.services.importers.resolver import VariantResolver
from src.services.pricing_service import PricingService
from src.services.pricing_sync_helper import PricingSyncHelper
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
    card(1005, "Test Golem", ("TDE-EN005", "Common"), ("TDE-EN005", "Ultra Parallel Rare")),
    card(1006, "Test Raven", ("TDE-EN006", "Short Print"), ("TDE-EN006", "Super Parallel Rare")),
    card(1007, "Test Wolf", ("TDE-EN007", "Common"), ("TDE-EN007", "Short Print"), ("TDE-EN008", "Short Print")),
    card(1009, "Test Hydra", ("TDE-EN009", "Prismatic Ultimate Rare"), ("TDE-EN009", "Ultra Rare (Pharaoh's Rare)")),
])


def resolve(number, rarity):
    return VariantResolver(SERVICE).resolve_record(ImportRecord(
        set_code=f"TDE-EN{number:03d}", rarity=rarity, quantity=1, source_line="row"))


@pytest.mark.parametrize("number, said", [
    (1, "R"), (1, "Rare"), (1, "Common"), (2, "ScR"), (2, "Secret Rare"), (2, "Secret"), (3, "Secret Rare"),
    (5, "Ultra"), (5, "UR"), (5, "Parallel"), (6, "Super"), (7, "Common / Short Print"),
    (9, "Ultra"), (9, "Ultimate"), (9, "Prismatic"), (9, "Pharaoh's Rare"), (9, "Ultra Rare")])
def test_another_rarity_is_asked_about(number, said):
    found = resolve(number, said)
    assert isinstance(found, AmbiguousImportItem)
    assert found.candidates and "did not match" in found.reason


@pytest.mark.parametrize("number, said, known", [
    (1, "UR", "Ultra Rare"), (1, "(ultra rare)", "Ultra Rare"), (2, "QCScR", "Quarter Century Secret Rare"),
    (1, "Ultra", "Ultra Rare"), (2, "quarter century secret", "Quarter Century Secret Rare"), (3, "Ultra", "Ultra Rare"),
    (5, "Common / Short Print", "Common"), (6, "Common/Short Print", "Short Print"), (5, "Ultra Parallel", "Ultra Parallel Rare"),
    (6, "SP", "Short Print"), (6, "SPR", "Super Parallel Rare"),
    (3, "R", "Rare"), (3, "UR", "Ultra Rare"), (4, "Collector\u2019s  Rare", "Collector's Rare")])
def test_the_same_rarity_is_taken(number, said, known):
    found = resolve(number, said)
    assert isinstance(found, ResolvedImportItem) and found.rarity == known


def test_a_price_is_never_written_to_another_rarity(tmp_path):
    prices = PricingService(str(tmp_path / "daily.json"), str(tmp_path / "offers.json"))
    rows = [{"set_code": "TDE-EN001", "rarity": "Rare", "trend": 0.1}, {"set_code": "TDE-EN001", "rarity": "Ultra Rare", "trend": 9.0}]
    done = prices.import_cardmarket_price_guide(json.dumps(rows).encode(), ygo_service=SERVICE, snapshot_date="2026-12-01")
    assert (done["matched"], done["unmatched"]) == (1, 1)
    assert [(r["row"], r["set_code"], r["rarity"]) for r in done["unmatched_rows"]] == [(1, "TDE-EN001", "Rare")]
    assert "did not match" in done["unmatched_rows"][0]["reason"]
    shown = PricingSyncHelper.import_local_file(prices, json.dumps(rows).encode(), "guide.json", SERVICE, snapshot_date="2026-12-01")
    assert shown.ok and "Left out: TDE-EN001 Rare." in shown.message


def test_two_artworks_of_the_rarity_are_asked_about():
    twice = card(1010, "Test Phoenix", ("TDE-EN010", "Ultra Rare"), ("TDE-EN010", "Ultra Rare"))
    twice.card_sets[1].image_id, twice.card_sets[1].variant_id = 1011, "other artwork"
    record = ImportRecord(set_code="TDE-EN010", rarity="Ultra", quantity=1, source_line="row")
    found = VariantResolver(_StubYgoService([twice])).resolve_record(record)
    assert isinstance(found, AmbiguousImportItem) and len(found.candidates) == 2


@pytest.mark.parametrize("number, variant", [("TDE-EN007", None), ("TDE-EN008", "TDE-EN008/Short Print")])
def test_a_price_page_for_common_or_short_print(number, variant):
    page = {"card_info": {"title": "Test Wolf", "number": number, "printed_in": "Test Defenders", "rarity": "Common / Short Print"}}
    assert VariantResolver(SERVICE).resolve_pricing_variant(page)[:2] == ("1007", variant)


@pytest.mark.parametrize("rarity, variant", [("Rare", None), ("Ultra Rare", "TDE-EN001/Ultra Rare"), ("", "TDE-EN001/Ultra Rare")])
def test_a_saved_price_page_of_another_rarity_has_no_match(rarity, variant):
    page = {"card_info": {"title": "Test Dragon", "number": "TDE-EN001", "printed_in": "Test Defenders", "rarity": rarity}}
    card_id, found, candidates = VariantResolver(SERVICE).resolve_pricing_variant(page)
    assert (card_id, found) == ("1001", variant) and candidates
