"""Every export of this app is read by Import again, with what the file holds (tester T2, round 2)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from src.api.models import CollectionExport
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services.importers.adapters import SHOWN_COLUMNS, STORAGE_COLUMNS
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import imports, read  # noqa: F401 (fixtures)
from src.services.import_drafts.service import CsvInput, DraftChange

# What "Export as JSON" and "Export as CSV" of the Cards page write (web/src/areas/cards/exportList.ts).
SHOWN = [
    {"name": "Test Dragon", "card_id": 1001, "set_code": "TDE-EN001", "rarity": "Ultra Rare", "language": "DE", "condition": "Good",
     "first_edition": True, "quantity": 2, "storage": "Box", "position": "P3-S5", "price": 9.5, "currency": "EUR"},
    {"name": "Test Dragon", "card_id": 1001, "set_code": "TDE-EN001", "rarity": "Ultra Rare", "language": "EN", "condition": "Near Mint",
     "first_edition": False, "quantity": 1, "storage": None, "position": None, "price": None, "currency": None},
]
# A line of an older version ends here; today's has a column for every field as well, empty where there is nothing to say.
OLD_COLUMNS = tuple(SHOWN[0])
SHOWN = [{**dict.fromkeys(SHOWN_COLUMNS), **line} for line in SHOWN]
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
        text = "'" + value if value and value[0] in "=+-@\t\r" else value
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
    columns = re.search(r"const COLUMNS = \[(.*?)\]", page, re.S).group(1)
    assert tuple(re.findall(r'"(\w+)"', columns)) == SHOWN_COLUMNS == tuple(SHOWN[0])
    assert SHOWN_COLUMNS[:len(OLD_COLUMNS)] == OLD_COLUMNS  # whoever reads the file by position finds what was there before


@pytest.mark.parametrize("name,write", [("Main.json", json.dumps), ("Main.csv", as_csv)])
def test_a_file_of_an_older_version_is_read_as_before(imports, name, write):
    _view, back = bring_in(imports, write([{key: line[key] for key in OLD_COLUMNS} for line in SHOWN]), name)
    assert stacks(back) == STACKS


def test_a_column_removed_added_or_moved_does_not_make_the_price_of_today_the_price_paid(imports):
    lines = [{**SHOWN[0], "purchase_price": None}]
    for dropped in (["card_id"], ["currency"], ["first_edition", "currency", "purchase_price"], ["card_id", "first_edition", "position", "purchase_price"]):
        kept = [key for key in SHOWN_COLUMNS if key not in dropped]
        line = {key: lines[0][key] for key in reversed(kept)} | {"Remark": "x"}
        view = read(imports, as_csv([line]), "Main.csv")
        assert [plan.row.unit_amount for plan in view.plan.rows] == [None], dropped
        assert any("price" in warning and "paid" in warning for warning in view.draft.warnings), (dropped, view.draft.warnings)


@pytest.mark.parametrize("text", [
    "name,set_code,rarity,condition,language,price\nTest Dragon,TDE-EN001,Ultra Rare,Near Mint,EN,9.50\n",
    # A list of the Cards page with almost every column removed.
    "name,set_code,quantity,first_edition,storage,price\nTest Dragon,TDE-EN001,1,false,,9.50\n",
])
def test_the_price_of_a_table_that_only_may_be_ours_is_taken_when_somebody_says_so(imports, text):
    view = read(imports, text, "a.csv")
    assert [plan.row.unit_amount for plan in view.plan.rows] == [None]
    said = imports.change(view.draft.id, DraftChange(csv=CsvInput(column_map={**view.draft.csv.column_map, "purchase_price": "price"})))
    assert [plan.row.unit_amount for plan in said.plan.rows] == [950]


def everything():
    """A collection with every field of a stack and of a storage."""
    entries = [CollectionEntry(quantity=3, condition="Good", language="DE", first_edition=True, storage_location="Binder",
                               storage_position="P3-S5", purchase_price=1.25, priced_quantity=2, market_value=9.5,
                               purchase_date="2026-05-05", scanned_at="2026-05-06T10:00:00+00:00"),
               CollectionEntry(quantity=1, language="EN")]
    own = [CollectionEntry(quantity=1, language="JP", condition="Played", storage_location="Box, the \u201cfirst\u201d")]
    return Collection(name="Mine", storage_definitions=[
        StorageDefinition(name="Binder", type="Binder", description="-Blue, \u201cold\u201d", layout_type="binder", pages=4, rows=3, cols=3,
                          set_code="TDE", image_path="binder.jpg"),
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


# The column of a line of the Cards page that says each field. A field without one is lost, so adding one here is part of adding it.
ENTRY_COLUMNS = {"quantity": "quantity", "condition": "condition", "language": "language", "first_edition": "first_edition",
                 "storage_location": "storage", "storage_position": "position", "purchase_price": "purchase_price",
                 "priced_quantity": "priced_quantity", "market_value": "market_value", "purchase_date": "purchase_date", "scanned_at": "scanned_at"}


def shown_lines(collection):
    """As ``exportLines`` of the Cards page writes them: one for each stack, with the price of today beside what was paid."""
    lines = []
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                held_in = next((one for one in collection.storage_definitions if one.name == entry.storage_location), None)
                line = {"name": card.name, "card_id": card.card_id, "set_code": variant.set_code, "rarity": variant.rarity,
                        "variant_id": variant.variant_id, "image_id": variant.image_id, "price": 7.0, "currency": "EUR",
                        **{column: getattr(entry, field) for field, column in ENTRY_COLUMNS.items()},
                        **{column: getattr(held_in, field) if held_in else None for column, field in STORAGE_COLUMNS.items()}}
                line["market_value"] = line["market_value"] or None
                lines.append({column: line[column] for column in SHOWN_COLUMNS})
    return lines


def test_every_field_of_a_collection_has_a_column():
    assert set(ENTRY_COLUMNS) == set(CollectionEntry.model_fields)
    assert set(STORAGE_COLUMNS.values()) | {"name"} == set(StorageDefinition.model_fields)
    assert set(CollectionVariant.model_fields) == {"variant_id", "set_code", "rarity", "image_id", "entries"}
    mine = everything()
    entries = [entry for card in mine.cards for variant in card.variants for entry in variant.entries]
    for model, found in ((CollectionEntry, entries), (StorageDefinition, mine.storage_definitions)):
        for name, field in model.model_fields.items():  # the round trip proves nothing about a field that is never filled
            assert any(getattr(one, name) != field.get_default(call_default_factory=True) for one in found), name


@pytest.mark.parametrize("target", ["new", "same"])
@pytest.mark.parametrize("name,write", [("Mine.json", json.dumps), ("Mine.csv", lambda lines: as_csv([
    {**line, "storage_dividers": json.dumps(line["storage_dividers"]) if line["storage_dividers"] else None} for line in lines]))])
def test_the_lines_of_the_cards_page_come_back_with_every_field(imports, name, write, target):
    mine = everything()
    text = write(shown_lines(mine))
    if target == "new":
        _view, back = bring_in(imports, text, name)
    else:
        older = everything()  # as it was before the prices, the dates and the pages were entered
        for card in older.cards:
            for variant in card.variants:
                for entry in variant.entries:
                    entry.purchase_price = entry.priced_quantity = entry.purchase_date = entry.scanned_at = None
                    entry.storage_position = entry.storage_position and "P1-S1"
        older.storage_definitions = [StorageDefinition(name=one.name) for one in older.storage_definitions]
        imports.world.store.save_collection(older, "back.json")
        view = read(imports, text, name, collection="back.json", mode="replace")
        assert view.plan.block_reason is None, view.plan.block_reason
        imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)
        back = imports.world.store.load_collection("back.json")
    assert held(back) == held(mine)
