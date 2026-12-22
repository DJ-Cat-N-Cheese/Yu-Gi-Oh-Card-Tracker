"""Imports ask where the catalog possibly lacks a rarity, and never offer a text that is no rarity. Invented cards."""

import pytest

from src.core.models import ApiCard, ApiCardSet
from src.services.catalog_printings import PrintingStore
from src.services.import_drafts import reader
from src.services.import_drafts.model import Draft
from src.services.importers.models import AmbiguousImportItem, FailedImportRow, ImportRecord, ResolvedImportItem
from src.services.importers.resolver import VariantResolver
from tests.test_import_tools_ui_redesign import _StubYgoService


def card(number, name, *printings):
    return ApiCard(id=number, name=name, type="Normal Monster", frameType="normal", desc="", card_sets=[
        ApiCardSet(set_name="Test Defenders", set_code=code, set_rarity=rarity, set_price="0", image_id=number,
                   variant_id=f"{code}/{rarity}") for code, rarity in printings])


CARDS = [
    card(1001, "Test Dragon", ("TDE-EN001", "Ultra Rare"), ("TDE-EN001", "Secret Rare"), ("TDE-DE001", "Ultra Rare")),
    card(1002, "Test Mage", ("TDE-EN002", "New")),
    card(1003, "Test Knight", ("TDE-EN003", "2"), ("TDE-EN003", "Common")),
    card(1004, "Test Witch", ("TDE-EN004", "Reprint")),
    card(1006, "Test Edition", ("IOC-SE1", "Ultra Rare")),
    card(1007, "Test Tournament", ("TAMA-IN051", "Ultra Rare")),
    card(1005, "Test Golem", ("TDE-EN005", "Rare"), ("TDE-DE005", "Rare")),
]
DOUBTS = {
    "TDE-DE001": {"kind": "incomplete", "card_id": 1001, "missing": ["Secret Rare"]},
    "TDE-EN002": {"kind": "no_rarity", "card_id": 1002, "missing": ["Super Rare"]},
    "TDE-EN004": {"kind": "no_rarity", "card_id": 1004, "missing": []},
}
RESOLVER = VariantResolver(_StubYgoService(CARDS), doubts=lambda: DOUBTS)


def resolve(code, rarity=None, **more):
    return RESOLVER.resolve_record(ImportRecord(set_code=code, rarity=rarity, quantity=1, source_line="row", **more))


def shown(found):
    return [(c.set_code, c.rarity, c.in_catalog) for c in found.candidates]


def test_a_code_in_doubt_is_asked_about_unless_the_document_names_the_rarity():
    found = resolve("TDE-DE001")
    assert isinstance(found, AmbiguousImportItem)
    assert shown(found) == [("TDE-DE001", "Ultra Rare", True), ("TDE-DE001", "Secret Rare", False)]
    assert isinstance(resolve("TDE-DE001", "Ultra Rare"), ResolvedImportItem)
    found = resolve("TDE-DE001", "ScR")
    assert isinstance(found, AmbiguousImportItem) and shown(found)[0] == ("TDE-DE001", "Secret Rare", False)


def test_a_backup_names_its_own_printing():
    found = resolve("TDE-DE001", variant_id="TDE-DE001/Ultra Rare", card_id=1001)
    assert isinstance(found, ResolvedImportItem) and found.rarity == "Ultra Rare"
    found = resolve("TDE-EN002", "New", variant_id="TDE-EN002/New", card_id=1002, allow_unlisted_variant=True)
    assert isinstance(found, ResolvedImportItem) and found.rarity == "New"  # the owner's data stays as it is


def test_no_rarity_is_never_offered():
    assert isinstance(resolve("TDE-EN003"), ResolvedImportItem) and resolve("TDE-EN003").rarity == "Common"
    assert shown(resolve("TDE-EN002")) == [("TDE-EN002", "Super Rare", False)]
    found = resolve("TDE-EN004")
    assert isinstance(found, FailedImportRow) and "not known yet" in found.reason
    assert shown(resolve("TDE-EN004", "UR")) == [("TDE-EN004", "Ultra Rare", False)]  # what the document says
    assert {p.rarity for c in CARDS for p in reader.printings(RESOLVER, c)} == {
        "Ultra Rare", "Secret Rare", "Common", "Super Rare", "Rare"}


@pytest.mark.parametrize("language, code", [("DE", "TDE-DE005"), ("EN", "TDE-EN005"), ("FR", "TDE-EN005")])
def test_the_code_of_the_language_counts(language, code):
    found = RESOLVER.resolve_record(ImportRecord(name="Test Golem", set_prefix="TDE", card_number="005", rarity="Rare",
                                                 language=language, quantity=1, source_line="row"))
    assert isinstance(found, ResolvedImportItem) and found.set_code == code


@pytest.mark.parametrize("language", ["EN", "DE", "ES", None])
@pytest.mark.parametrize("code", ["IOC-SE1", "TAMA-IN051"])
def test_a_code_with_letters_that_are_no_region_is_taken_as_it_is(code, language):
    found = resolve(code, language=language) if language else resolve(code)
    assert isinstance(found, ResolvedImportItem) and found.set_code == code


def test_the_draft_says_what_is_open():
    draft = Draft(id="imp-1", kind="", filename="list.csv")
    reader.read_source(draft, b"name,set_code,quantity\nTest Dragon,TDE-DE001,1\nTest Witch,TDE-EN004,2\n", RESOLVER)
    first, second = draft.rows
    assert first.printing is None and "possibly does not know every rarity of TDE-DE001" in first.problem
    assert [(p.rarity, p.in_catalog) for p in first.alternatives] == [("Ultra Rare", True), ("Secret Rare", False)]
    assert second.printing is None and "not known yet" in second.problem and not second.alternatives


def test_the_list_of_doubts_is_read_again_when_it_changes(tmp_path):
    store = PrintingStore(str(tmp_path))
    assert store.doubts() == {}
    store.save_doubts("en", {"TDE-EN002": DOUBTS["TDE-EN002"]})
    assert store.doubts()["TDE-EN002"]["languages"] == ["en"] and store.doubts() is store.doubts()
    store.save_doubts("en", {})
    assert store.doubts() == {}
