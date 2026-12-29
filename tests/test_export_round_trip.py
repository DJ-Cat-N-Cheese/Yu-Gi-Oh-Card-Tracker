"""Every export of this app is read by Import again, with what the file holds (tester T2, round 2)."""

import json
import re
from pathlib import Path

import pytest
import yaml

from src.api.models import CollectionExport
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.core.utils import generate_variant_id
from src.services.importers.adapters import SHOWN_COLUMNS, STORAGE_COLUMNS
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import imports, read  # noqa: F401 (fixtures)
from src.services.import_drafts.service import CsvInput, DraftChange

PRICE_NOTE = "Prices not imported: this looks like an OpenYuGi export, where the price is the market price."

# What "Export as JSON" and "Export as CSV" of the Cards page write (web/src/areas/cards/exportList.ts).
SHOWN = [
    {"name": "Test Dragon", "card_id": 1001, "set_code": "TDE-EN001", "rarity": "Ultra Rare", "language": "DE", "condition": "Good",
     "first_edition": True, "quantity": 2, "storage": "Box", "position": "P3-S5", "price_today": 9.5, "currency": "EUR"},
    {"name": "Test Dragon", "card_id": 1001, "set_code": "TDE-EN001", "rarity": "Ultra Rare", "language": "EN", "condition": "Near Mint",
     "first_edition": False, "quantity": 1, "storage": None, "position": None, "price_today": None, "currency": None},
]
# A line of an older version ends here; today's has a column for every field as well, empty where there is nothing to say.
# An older version called the price of the day "price" and ended its lines there.
OLD_COLUMNS = ("name", "card_id", "set_code", "rarity", "language", "condition", "first_edition", "quantity", "storage", "position", "price",
               "currency")
OLD = [{"price" if key == "price_today" else key: value for key, value in line.items()} for line in SHOWN]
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
    assert stacks(back) == STACKS and view.draft.price_note is None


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
    assert "price_today" in said and "position" not in said and view.draft.price_note is None


def test_the_apostrophe_of_the_csv_is_taken_off_again(imports):
    lines = [{**SHOWN[0], "storage": "-Box, the first", "position": "=1"}]
    _view, back = bring_in(imports, as_csv(lines), "Main.csv")
    assert stacks(back) == [("Good", "DE", True, 2, "-Box, the first", "=1", None, None)]


def test_the_columns_of_the_cards_page_are_the_ones_the_importer_knows():
    page = (Path(__file__).resolve().parents[1] / "web/src/areas/cards/exportList.ts").read_text(encoding="utf-8")
    columns = re.search(r"const COLUMNS = \[(.*?)\]", page, re.S).group(1)
    assert tuple(re.findall(r'"(\w+)"', columns)) == SHOWN_COLUMNS == tuple(SHOWN[0])
    assert tuple("price" if name == "price_today" else name for name in SHOWN_COLUMNS[:12]) == OLD_COLUMNS  # whoever reads the file by position finds what was there before


@pytest.mark.parametrize("name,write", [("Main.json", json.dumps), ("Main.csv", as_csv)])
def test_a_file_of_an_older_version_is_read_as_before(imports, name, write):
    view, back = bring_in(imports, write(OLD), name)
    assert stacks(back) == STACKS
    assert view.draft.price_note == PRICE_NOTE and view.draft.price_note in view.draft.warnings


@pytest.mark.parametrize("code,found", [("TDE-DE001", "TDE-EN001"), ("TDE-EN091", None)])
def test_a_column_variant_id_alone_does_not_make_a_table_ours(imports, code, found):
    view = read(imports, f"name,set_code,rarity,variant_id,storage_layout,price\nTest Dragon,{code},Ultra Rare,12345,box,3.50\n", "a.csv")
    [plan] = view.plan.rows
    assert (plan.status, plan.row.printing and plan.row.printing.set_code) == (("new", found) if found else ("needs_decision", None))
    assert amounts(view) == [350]


def amounts(view):
    return [plan.row.unit_amount for plan in view.plan.rows if plan.row.kind == "card"]


@pytest.mark.parametrize("kept", [
    ("name", "set_code", "price_today"),
    ("name", "set_code", "quantity", "price_today", "currency"),
    ("price_today", "storage", "set_code", "name"),
    tuple(reversed([name for name in SHOWN_COLUMNS if name not in ("purchase_price", "card_id", "variant_id")])),
])
def test_the_price_of_today_is_never_the_price_paid_however_the_list_was_cut(imports, kept):
    line = {**SHOWN[0], "purchase_price": None}
    view = read(imports, as_csv([{key: line[key] for key in kept} | {"Remark": "x"}]), "Main.csv")
    assert amounts(view) == [None]


@pytest.mark.parametrize("dropped", [(), ("card_id",), ("currency", "first_edition"), ("position", "storage")])
def test_an_older_list_with_a_column_or_two_less_is_still_known(imports, dropped):
    text = as_csv([{key: OLD[0][key] for key in reversed(OLD_COLUMNS) if key not in dropped} | {"Remark": "x"}])
    view = read(imports, text, "Main.csv")
    assert amounts(view) == [None]
    assert view.draft.price_note == PRICE_NOTE
    said = imports.change(view.draft.id, DraftChange(csv=CsvInput(column_map={**view.draft.csv.column_map, "purchase_price": "price"})))
    assert amounts(said) == [950] and said.draft.price_note is None


@pytest.mark.parametrize("header,line", [
    ("name,set_code,quantity,price,currency", "Test Dragon,TDE-EN001,1,9.50,EUR"),
    ("card_id,name,quantity,price,currency", "1001,Test Dragon,1,9.50,EUR"),
    ("name,set_code,first_edition,quantity,price,currency", "Test Dragon,TDE-EN001,false,1,9.50,EUR"),
    ("name,set_code,rarity,condition,language,price", "Test Dragon,TDE-EN001,Ultra Rare,Near Mint,EN,9.50"),
    ("name,set_code,quantity,first_edition,storage,price", "Test Dragon,TDE-EN001,1,false,,9.50"),
])
def test_a_list_of_purchases_from_elsewhere_keeps_its_price(imports, header, line):
    view = read(imports, f"{header}\n{line}\n", "a.csv")
    assert amounts(view) == [950] and view.draft.price_note is None


@pytest.mark.parametrize("header", ["name;set_code;first_edition;purchase_price;currency", "name;set_code;variant_id;purchase_price;currency"])
def test_an_amount_of_a_semicolon_table_that_reads_two_ways_is_not_taken(imports, header):
    view = read(imports, f"{header}\nTest Dragon;TDE-EN001;;1.500;EUR\n", "a.csv")
    assert amounts(view) == [None] and any("1.500" in note for note in view.plan.rows[0].row.notes)


# Codes of a printing that are not the English one of the catalog, one of an own printing and one the catalog no longer has.
CODES = ("TDE-DE001", "TDE-001", "TDE-E001", "TDE-G001", "XXX-DE012", "GONE-DE005", "TDE-EN001")


def lettered():
    cards = [CollectionCard(card_id=1001, name="Test Dragon", variants=[
        CollectionVariant(variant_id=generate_variant_id(1001, code, "Ultra Rare", 1001), set_code=code, rarity="Ultra Rare", image_id=1001,
                          entries=[CollectionEntry(quantity=1, language="DE")]) for code in CODES])]
    return Collection(name="Mine", cards=cards)


def printed(collection):
    return sorted((variant.set_code, variant.variant_id, sum(entry.quantity for entry in variant.entries))
                  for card in collection.cards for variant in card.variants)


@pytest.mark.parametrize("target", ["new", "same"])
@pytest.mark.parametrize("name,write", [("Mine.json", json.dumps), ("Mine.csv", as_csv),
                                        ("Mine.json", None), ("Mine.csv", "without card_id")], ids=["list-json", "csv", "whole", "no-card-id"])
def test_a_code_with_other_letters_comes_back_as_written(imports, name, write, target):
    mine = lettered()
    lines = shown_lines(mine)
    if write is None:
        text = json.dumps(mine.model_dump(mode="json"))
    elif write == "without card_id":
        text = as_csv([{key: value for key, value in line.items() if key != "card_id"} for line in lines])
    else:
        text = write(lines)
    if target == "new":
        _view, back = bring_in(imports, text, name)
    else:
        imports.world.store.save_collection(mine, "back.json")
        view = read(imports, text, name, collection="back.json", mode="replace")
        assert (view.plan.saves.copies, view.plan.saves.removed, view.plan.saves.open_rows) == (0, 0, 0), view.plan.rows
        back = imports.world.store.load_collection("back.json")
    assert printed(back) == printed(mine)


def test_a_list_from_elsewhere_still_finds_the_printing_of_the_catalog(imports):
    view = read(imports, "name,set_code,rarity\nTest Dragon,TDE-DE001,Ultra Rare\n", "a.csv")
    assert [plan.row.printing.set_code for plan in view.plan.rows] == ["TDE-EN001"]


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
                        "variant_id": variant.variant_id, "image_id": variant.image_id, "price_today": 7.0, "currency": "EUR",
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
