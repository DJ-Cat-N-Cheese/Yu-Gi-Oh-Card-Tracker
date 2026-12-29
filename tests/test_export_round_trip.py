"""Every export of this app is read by Import again, with what the file holds (tester T2, round 2)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from src.api.models import CollectionExport
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services.importers.adapters import SHOWN_COLUMNS
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import imports, read  # noqa: F401 (fixtures)

# What "Export as JSON" and "Export as CSV" of the Cards page write (web/src/areas/cards/exportList.ts).
SHOWN = [
    {"name": "Test Dragon", "card_id": 1001, "set_code": "TDE-EN001", "rarity": "Ultra Rare", "language": "DE", "condition": "Good",
     "first_edition": True, "quantity": 2, "storage": "Box", "position": "P3-S5", "price": 9.5, "currency": "EUR"},
    {"name": "Test Dragon", "card_id": 1001, "set_code": "TDE-EN001", "rarity": "Ultra Rare", "language": "EN", "condition": "Near Mint",
     "first_edition": False, "quantity": 1, "storage": None, "position": None, "price": None, "currency": None},
]
HELD = ("condition", "language", "first_edition", "quantity", "storage_location", "storage_position", "purchase_price", "market_value")
STACKS = sorted([("Good", "DE", True, 2, "Box", "P3-S5", None, None), ("Near Mint", "EN", False, 1, None, None, None, None)], key=str)


def bring_in(imports, text, filename, **how):
    imports.world.store.save_collection(Collection(name="Back"), "back.json")
    view = read(imports, text, filename, collection="back.json")
    assert view.plan.block_reason is None, view.plan.block_reason
    imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base, **how)
    return view, imports.world.store.load_collection("back.json")


def stacks(collection):
    found = [e.model_dump() for card in collection.cards for variant in card.variants for e in variant.entries]
    return sorted((tuple(e[name] or None if name == "market_value" else e[name] for name in HELD) for e in found), key=str)


def test_the_json_of_the_cards_page_keeps_storage_and_slot(imports):
    view, back = bring_in(imports, json.dumps(SHOWN), "Main.json")
    assert stacks(back) == STACKS
    assert any("price" in warning and "not" in warning for warning in view.draft.warnings), view.draft.warnings


def scanned(**more):
    """One card of ``GET /scan/session/export``."""
    return {"id": "s1", "state": "ready", "card_id": 1001, "name": "Test Dragon", "set_code": "TDE-EN001", "rarity": "Ultra Rare",
            "variant_id": "v1001-0", "image_id": 1001, "language": "DE", "first_edition": True, "condition": "Good", "storage": "Box",
            "position": "P3-S5", "quantity": 1, "open": [], "question": None, **more}


def test_the_file_of_a_scan_session_is_read_and_open_questions_are_not_guessed(imports):
    open_one = scanned(id="s2", state="needs_review", open=["rarity"], question="rarity", quantity=3, language="FR")
    session = {"exported_at": "2026-12-29T10:00:00Z", "items": [scanned(), scanned(id="s1b"), open_one]}
    view, back = bring_in(imports, json.dumps(session), "scans-2026-12-29.json", unresolved="keep")
    assert view.draft.kind == "scan_export"
    assert stacks(back) == [("Good", "DE", True, 2, "Box", "P3-S5", None, None)]
    [left] = [row for row in view.draft.rows if row.kind == "unread"]
    assert "rarity" in left.problem and "Test Dragon" in left.problem


def test_a_scan_session_with_only_open_questions_is_listed_not_refused(imports):
    session = {"exported_at": "2026-12-29T10:00:00Z", "items": [scanned(state="needs_review", open=["card"], card_id=None, name=None)]}
    view = read(imports, json.dumps(session), "scans-2026-12-29.json")
    assert [row.kind for row in view.draft.rows] == ["unread"]


def as_csv(lines):
    """As ``asCsv`` of the Cards page: a text that begins like a formula gets an apostrophe."""
    def cell(value):
        if not isinstance(value, str):
            return "" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
        text = "'" + value if value[:1] in "=+-@\t\r" else value
        return '"' + text.replace('"', '""') + '"' if any(c in text for c in ',"\r\n') else text

    return "\ufeff" + "\r\n".join([",".join(lines[0]), *(",".join(cell(line[name]) for name in lines[0]) for line in lines)]) + "\r\n"


def test_the_csv_of_the_cards_page_keeps_storage_and_slot_and_pays_nothing(imports):
    view, back = bring_in(imports, as_csv(SHOWN), "Main.csv")
    assert stacks(back) == STACKS
    said = " ".join(view.draft.warnings)
    assert "currency" in said and "not what you paid" in said and "position" not in said


def test_the_apostrophe_of_the_csv_is_taken_off_again(imports):
    lines = [{**SHOWN[0], "storage": "-Box, the first", "position": "=1"}]
    _view, back = bring_in(imports, as_csv(lines), "Main.csv")
    assert stacks(back) == [("Good", "DE", True, 2, "-Box, the first", "=1", None, None)]


def test_the_columns_of_the_cards_page_are_the_ones_the_importer_knows():
    page = (Path(__file__).resolve().parents[1] / "web/src/areas/cards/exportList.ts").read_text(encoding="utf-8")
    columns = re.search(r"const COLUMNS = \[(.*?)\]", page).group(1)
    assert tuple(re.findall(r'"(\w+)"', columns)) == SHOWN_COLUMNS == tuple(SHOWN[0])


def everything():
    """A collection with every field of a stack and of a storage."""
    entries = [CollectionEntry(quantity=3, condition="Good", language="DE", first_edition=True, storage_location="Binder",
                               storage_position="P3-S5", purchase_price=1.25, priced_quantity=2, market_value=9.5,
                               purchase_date="2026-05-05", scanned_at="2026-05-06T10:00:00+00:00"),
               CollectionEntry(quantity=1, language="EN")]
    own = [CollectionEntry(quantity=1, language="JP", condition="Played", storage_location="Box, the \u201cfirst\u201d")]
    return Collection(name="Mine", storage_definitions=[
        StorageDefinition(name="Binder", type="Binder", description="Blue", layout_type="binder", pages=4, rows=3, cols=3),
        StorageDefinition(name="Box, the \u201cfirst\u201d", layout_type="box", dividers=["Traps", "Spells"])],
        cards=[CollectionCard(card_id=1001, name="Test Dragon", variants=[
            CollectionVariant(variant_id="v1001-0", set_code="TDE-EN001", rarity="Ultra Rare", image_id=1001, entries=entries)]),
            CollectionCard(card_id=1004, name="Lonely Knight", variants=[
                CollectionVariant(variant_id="own-1", set_code="XXX-EN777", rarity="Common", image_id=1004, entries=own)])])


def held(collection):
    """Every field. A variant the catalog does not know gets an id of its own, so ids are compared for the others only."""
    found = [(card.card_id, variant.set_code, variant.rarity, variant.image_id, entry.model_dump())
             for card in collection.cards for variant in card.variants for entry in variant.entries]
    return (sorted(found, key=str), sorted((one.model_dump() for one in collection.storage_definitions), key=str))


WHOLE = {
    "window": ("Mine.json", lambda c: json.dumps(c.model_dump(mode="json"))),  # GET /collections/{file}, what the window saves
    "api": ("Mine.export.json", lambda c: json.dumps(CollectionExport(
        exported_at="2026-12-29T00:00:00Z", filename="Mine.json", collection=c).model_dump(mode="json"))),
    "yaml": ("Mine.yaml", lambda c: yaml.safe_dump(c.model_dump(mode="json"), allow_unicode=True)),  # a collection file of that kind
}


@pytest.mark.parametrize("form", WHOLE)
def test_a_whole_collection_comes_back_with_every_field(imports, form):
    filename, write = WHOLE[form]
    _view, back = bring_in(imports, write(everything()), filename)
    assert held(back) == held(everything())
