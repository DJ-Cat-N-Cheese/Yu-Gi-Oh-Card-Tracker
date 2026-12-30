"""Import drafts: every line of a document is shown, corrected and counted before anything is saved.

All shops, orders and prices are invented.
"""

import base64
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.api import common, routes_imports
from src.api.models import CollectionExport
from src.core import live, persistence
from src.core.models import ApiCard, ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services.import_drafts import pdf, pdf_child, reader
from src.services.import_drafts import service as drafts
from src.services.import_drafts.reader import UnreadableSource
from src.services.import_drafts.service import DraftChange, ImportDraftService, OptionsInput, RowChange, RowFilter
from src.services.importers.resolver import VariantResolver
from src.services.ledger.service import ConflictError, NotFoundError
from src.services.price_history import PriceHistoryStore
from src.services.results_service import ResultsService
from src.services.sealed.products import ProductInput
from tests.ledger_helpers import tx, world  # noqa: F401
from tests.test_import_tools_ui_redesign import _StubYgoService
from tests.test_ledger_api import api  # noqa: F401

ORDER = """Order #9200001
Seller: Fictional Cards
Paid on: 03.11.2026
Yugioh Singles:
2 Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR
1 Test Mage (V.2 - Common) 002 DE EX TDE C small dent 0,10 EUR
1 Unknown Thing 999 EN NM XYZ C 1,00 EUR
Yugioh Boosters:
3 Test Defenders Booster Box EN TDE sealed 50,00 EUR
Sleeves:
1 50 Test Sleeves EN TSLV new 2,00 EUR
Article Value: 159,10 EUR
Shipping: 4,90 EUR
Total: 164,00 EUR
"""


def sample(number, name, printings, prefix="TDE", set_name="Test Defenders"):
    return ApiCard(id=number, name=name, type="Normal Monster", frameType="normal", desc="", card_sets=[
        ApiCardSet(set_name=set_name, set_code=f"{prefix}-{code}", set_rarity=rarity, set_price="0",
                   image_id=image, variant_id=f"v{number}-{index}") for index, (code, rarity, image) in enumerate(printings)])


CARDS = [
    sample(1001, "Test Dragon", [("EN001", "Ultra Rare", 1001)]),
    sample(1002, "Test Mage", [("EN002", "Common", 1002), ("EN002", "Common", 1003), ("EN002", "Ultra Rare", 1002)]),
    sample(1004, "Lonely Knight", [("EN004", "Rare", 1004)], prefix="TLK", set_name="Test Knights"),
]


def make_pdf(lines, pages=1):
    """A small valid PDF with one text line per entry."""
    def escape(text):
        return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")

    stream = ("BT /F1 8 Tf 20 800 Td 12 TL " + " T* ".join(f"({escape(x)}) Tj" for x in lines) + " ET").encode("cp1252")
    kids = " ".join(f"{4 + i} 0 R" for i in range(pages))
    page = f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 850]/Contents {4 + pages} 0 R/Resources<</Font<</F1 3 0 R>>>>>>"
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", f"<</Type/Pages/Kids[{kids}]/Count {pages}>>".encode(),
               b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>", *[page.encode()] * pages,
               b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream)]
    out, places = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        places.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % p for p in places)
    return out + b"xref\n0 %d\n0000000000 65535 f \n%strailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (
        len(places) + 1, table, len(places) + 1, len(out))


def no_history(folder):
    """A price history of its own, empty at first."""
    return PriceHistoryStore(*(str(folder / name) for name in ("prices.json", "none1", "none2")))


@pytest.fixture
def imports(world, tmp_path, monkeypatch):  # noqa: F811
    store = world.store
    dragon = CollectionCard(card_id=1001, name="Test Dragon", variants=[CollectionVariant(
        variant_id="v1001-0", set_code="TDE-EN001", rarity="Ultra Rare", image_id=1001,
        entries=[CollectionEntry(quantity=4, first_edition=True, storage_location="Box")])])
    store.save_collection(Collection(name="Main", cards=[dragon], storage_definitions=[StorageDefinition(name="Box")]), "main.json")
    older = {}
    service = ImportDraftService(str(tmp_path / "imports"), ledger=world.ledger, store=store, catalog=_StubYgoService(CARDS),
                                 operations=world.operations, products=world.products,
                                 duplicate_order=lambda platform, ref: older.get((platform, ref)), history=no_history(tmp_path))
    service.older, service.world = older, world
    monkeypatch.setattr(drafts, "import_draft_service", service)

    async def loaded():
        return CARDS

    monkeypatch.setattr(common, "card_database", loaded)
    return service


def read(service, text, filename="", **options):
    content = text if isinstance(text, bytes) else text.encode("utf-8")
    return service.create(content, filename, options=OptionsInput(**options) if options else None)[0]


def fix(service, view, row, **change):
    return service.change_rows(view.draft.id, RowChange(**change), row_ids=[row])


def files(folder):
    return {p: open(os.path.join(r, p), "rb").read() for r, _, names in os.walk(folder) for p in names}


# --------------------------------------------------------------------------- one order, three ways in


@pytest.mark.parametrize("source", ["text", "pdf"])
def test_an_order_shows_every_article_and_adds_up(imports, source):
    before = files(imports.store.data_dir), len(imports.ledger.journal.operations)
    view = read(imports, ORDER) if source == "text" else read(imports, make_pdf(ORDER.splitlines()), "order.pdf")
    draft, plan = view.draft, view.plan
    assert (draft.kind, draft.order.reference, draft.order.seller, draft.order.date) == (
        "cardmarket_order", "9200001", "Fictional Cards", "2026-11-03")
    assert [(p.row.kind, p.status, p.row.quantity) for p in plan.rows] == [
        ("card", "new", 2), ("card", "needs_decision", 1), ("card", "needs_decision", 1), ("sealed", "needs_decision", 3),
        ("accessory", "new", 1)]
    assert "V.2 - Common" in plan.rows[1].reason and [p.image_id for p in plan.rows[1].row.alternatives] == [1002, 1003]
    assert (plan.money.articles, plan.money.total, plan.money.adds_up, plan.money.difference) == (15910, 16400, True, 0)
    assert sum(p.extras for p in plan.rows) == 490
    assert (plan.saves.copies, plan.saves.open_rows, plan.saves.accessories, plan.saves.purchase) == (2, 3, 1, True)
    assert before == (files(imports.store.data_dir), len(imports.ledger.journal.operations))  # nothing else was saved


def test_deciding_the_open_rows_changes_the_number_to_save(imports):
    view = read(imports, ORDER)
    view = fix(imports, view, 2, printing={"card_id": 1002, "variant_id": "v1002-1"})
    view = fix(imports, view, 3, exclude=True)
    view = fix(imports, view, 4, new_product={"name": "Test Defenders Booster Box", "type": "booster_box", "set_codes": ["TDE"]})
    saves = view.plan.saves
    assert (saves.copies, saves.cards, saves.sealed, saves.accessories, saves.new_products, saves.open_rows) == (6, 3, 3, 1, 1, 0)
    assert (view.plan.copies_before, view.plan.copies_after, view.plan.block_reason) == (4, 7, None)
    assert view.plan.money.left_out > 100 and view.plan.money.adds_up is True  # still checked against the document


def test_a_known_product_is_found_by_its_name_only(imports):
    known = imports.world.product("Test Defenders Booster Box")
    other = imports.world.product("Test Defenders Booster Box Reprint")
    row = read(imports, ORDER).plan.rows[3]
    assert (row.status, row.product.id, [p.id for p in row.products]) == ("new", known, [known, other])
    row = read(imports, ORDER.replace("Defenders Booster Box EN", "Defenders Box EN")).plan.rows[3]
    assert row.status == "needs_decision" and {p.id for p in row.products} == {known, other}


def test_copies_that_did_not_arrive_count_one_by_one_and_the_refund_is_the_owners(imports):
    view = fix(imports, read(imports, ORDER), 1, missing=1)
    row = view.plan.rows[0]
    assert (row.row.arrived, row.refund_share, row.row.refunded) == (1, 300, None)  # only suggested
    assert (view.plan.saves.copies, view.plan.money.not_received, view.plan.money.refunded) == (1, 300, 0)
    view = fix(imports, view, 1, refunded="2.50")
    assert (view.plan.money.refunded, view.plan.rows[0].refund_share) == (250, 300)
    with pytest.raises(ValueError, match="only 2 were bought"):
        fix(imports, view, 1, not_sent=2)
    with pytest.raises(ValueError, match="higher than what was paid"):
        fix(imports, view, 1, refunded="60")
    view = fix(imports, view, 1, missing=0, cancelled=2)
    assert view.plan.rows[0].status == "skipped" and view.plan.saves.copies == 0
    view = fix(imports, view, 1, reset=True)
    assert view.draft.rows[0].original == {} and (view.draft.rows[0].refunded, view.plan.saves.copies) == (None, 2)


def test_an_order_on_its_way_adds_nothing_to_the_collection(imports):
    imports.world.product("Test Defenders Booster Box")
    view = read(imports, ORDER, arrived=False)
    saves = view.plan.saves
    assert (saves.copies, saves.expected, saves.new_storages) == (0, 5, 0)
    assert view.plan.copies_before == view.plan.copies_after == 4
    assert "On its way: 2 copies expected." in view.plan.rows[0].reason
    view = imports.change(view.draft.id, DraftChange(options=OptionsInput(record_purchase=False)))
    assert "only be recorded as a purchase" in view.plan.block_reason and view.plan.rows[4].status == "skipped"


def test_sealed_copies_on_their_way_are_not_counted_as_stock(imports):
    known = imports.world.product("Test Defenders Booster Box")
    item = imports.world.products.get(known).item("EN")
    imports.ledger.record(tx("buy", {"item": item, "quantity": 5, "amount": "10.00", "expected": 4}))
    row = read(imports, ORDER).plan.rows[3]
    assert (row.before, row.after) == (1, 4)


def test_an_order_recorded_before_is_recognised(imports):
    imports.older[("cardmarket", "9200001")] = "older-order"
    view = read(imports, ORDER)
    assert view.plan.duplicate_of == "older-order" and "already recorded" in view.plan.block_reason
    imports.older.clear()
    line = {"item": imports.world.products.get(imports.world.product()).item(), "quantity": 1, "amount": "1.00"}
    bought = imports.ledger.record(tx("buy", line, platform="Cardmarket", reference="9200001")).result["id"]
    assert imports.get(view.draft.id).plan.duplicate_of == bought


def test_lines_that_cannot_be_read_stay_visible_and_can_be_decided(imports):
    text = ORDER.replace("Sleeves:", "1 Broken line without a price\nComics:\n1 Test Comic 2,00 EUR\nSleeves:")
    view = read(imports, text + "Thanks for buying\n")
    unread = [p for p in view.plan.rows if p.status == "unread"]
    assert [p.row.source_text for p in unread] == ["1 Broken line without a price", "1 Test Comic 2,00 EUR"]
    assert view.draft.ignored_lines == ["Comics:", "Thanks for buying"] and view.plan.money.adds_up is False
    view = fix(imports, view, unread[1].row.id, kind="accessory", name="Test Comic", quantity=1, unit_amount="2.00")
    view = fix(imports, view, unread[0].row.id, printing={"card_id": 1004, "variant_id": "v1004-0"}, quantity=1)
    row = view.draft.rows[unread[0].row.id - 1]
    assert (row.kind, row.name, row.language, row.condition) == ("card", "Lonely Knight", "EN", "Near Mint")


def test_prices_for_the_whole_line_are_noticed(imports):
    view = read(imports, ORDER.replace("3,00 EUR", "6,00 EUR").replace("50,00 EUR", "150,00 EUR"))
    assert view.draft.rows[0].unit_amount == 300 and view.plan.money.adds_up is True
    assert "whole line" in view.plan.warnings[0]


def test_a_price_in_another_currency_is_not_taken_over(imports):
    view = read(imports, ORDER.replace("1,00 EUR", "1,00 USD"))
    assert view.draft.rows[2].unit_amount is None and "not in EUR" in view.draft.rows[2].notes[0]
    assert view.plan.money.adds_up is False and all(p.extras is None for p in view.plan.rows)


# --------------------------------------------------------------------------- never a wrong card without a word


@pytest.mark.parametrize("line, reason", [
    ("1 Lonely Knight 004 EN NM ABC R 1,00 EUR", "says set ABC"),
    ("1 Lonely Knight 077 EN NM TLK R 1,00 EUR", "says number 077"),
    ("1 Test Mage 002 EN NM TDE SCR 1,00 EUR", "rarity 'Secret Rare' is not known"),
])
def test_a_match_that_contradicts_the_document_is_only_offered(imports, line, reason):
    row = read(imports, f"Yugioh Singles:\n{line}\n").plan.rows[0]
    assert row.status == "needs_decision" and reason in row.reason and row.row.alternatives and row.row.printing is None


def test_name_and_number_of_different_cards(imports):
    row = read(imports, "name,card_id\nTest Dragon,1004\n").plan.rows[0]
    assert "name says Test Dragon, the number says Lonely Knight" in row.reason


@pytest.mark.parametrize("line, said", [
    ("1 Test Dragon 001 EN NM TDE R 1,00 EUR", "Rare"),  # only Ultra Rare is known: "Rare" is part of it
    ("1 Lonely Knight 004 EN NM TLK UR 1,00 EUR", "Ultra Rare"),
])
def test_another_rarity_is_only_offered(imports, line, said):
    row = read(imports, f"Yugioh Singles:\n{line}\n").plan.rows[0]
    assert (row.status, row.row.printing) == ("needs_decision", None) and row.row.alternatives
    assert f"rarity '{said}'" in row.reason and "not known for this card number" in row.reason


def test_similar_rarities_in_a_csv_file(imports):
    cards = [*CARDS, sample(1005, "Test Spirit", [("EN005", "Quarter Century Secret Rare", 1005)]),
             sample(1006, "Test Twin", [("EN006", "Ultra Rare", 1006), ("EN006", "Super Rare", 1006), ("EN006", "Common", 1006)]),
             sample(1007, "Test Collector", [("EN007", "Collector's Rare", 1007), ("EN007", "Rare", 1007)])]
    imports.resolver = VariantResolver(_StubYgoService(cards))
    text = ("name,set_code,rarity\nTest Spirit,TDE-EN005,Secret Rare\nTest Dragon,TDE-EN001,Rare\nTest Twin,TDE-EN006,Rare\n"
            "Test Spirit,TDE-EN005,QCSCR\nTest Dragon,TDE-EN001,UR\nTest Collector,TDE-EN007,Collector's Rare\nTest Collector,TDE-EN007,rare\n")
    rows = read(imports, text, "a.csv").plan.rows
    assert [p.status for p in rows] == ["needs_decision"] * 3 + ["new"] * 4, [p.reason for p in rows]
    assert [p.row.printing.rarity for p in rows[3:]] == ["Quarter Century Secret Rare", "Ultra Rare", "Collector's Rare", "Rare"]
    assert {a.rarity for a in rows[2].row.alternatives} == {"Ultra Rare", "Super Rare", "Common"}  # none is hidden


# --------------------------------------------------------------------------- the head of an order


@pytest.mark.parametrize("old, new, warning, blocked", [
    ("Shipping: 4,90 EUR", "Shipping: 1.000 EUR", "Shipping: The price '1.000 EUR' can be read in two ways", "Enter the shipping"),
    ("Shipping: 4,90 EUR", "Shipping: 5,00 USD", "Shipping: The price '5,00 USD' is not in EUR", "Enter the shipping"),
    ("Shipping: 4,90 EUR", "Shipping: 1.000", "can be read in two ways", "Enter the shipping"),
    ("Shipping: 4,90 EUR", "Shipping: 4,90 EUR\nTrustee Service: 1.500 EUR", "Fees: The price '1.500 EUR'", "Enter the fees"),
    ("Paid on: 03.11.2026", "Paid on: 03/11/2026", "Date of the order: The date '03/11/2026' can be read in two ways", "Enter the date"),
    ("Paid on: 03.11.2026", "Paid on: 31.13.2026", "The date '31.13.2026' could not be read", "Enter the date"),
])
def test_what_is_not_certain_in_the_head_stays_open(imports, old, new, warning, blocked):
    only = "\n".join(l for l in ORDER.splitlines() if not l.startswith(("1 Test Mage", "1 Unknown", "3 Test Def")))
    view = read(imports, only.replace(old, new))
    assert warning in " ".join(view.plan.warnings) and view.plan.block_reason.startswith(blocked)
    fixed = imports.change(view.draft.id, DraftChange(order={"shipping": "4.90", "fees": "0", "date": "2026-11-03"}))
    assert fixed.plan.block_reason is None and fixed.draft.order.shipping == 490


def test_the_day_of_payment_is_not_the_day_it_was_unpaid(imports):
    order = read(imports, ORDER.replace("Paid on: 03.11.2026", "Unpaid: 01.11.2026 10:00\nPaid: 05.11.2026 11:00")).draft.order
    assert order.date == "2026-11-05"
    assert read(imports, ORDER.replace("Paid on: 03.11.2026", "Paid on: 2026-11-03")).draft.order.date == "2026-11-03"


def test_an_order_in_another_currency(imports):
    order = read(imports, ORDER.replace("EUR", "GBP")).draft.order
    assert (order.currency, order.shipping, order.stated_total, order.unclear) == ("GBP", 490, 16400, [])


def test_articles_are_not_joined_and_large_prices_not_cut(imports):
    text = "Yugioh Singles:\n1 Test Dragon\n2 Test Mage\n002 EN NM TDE UR 3,00 EUR\n"
    rows = read(imports, text).plan.rows
    assert [(p.row.source_text, p.status) for p in rows] == [("1 Test Dragon", "unread"), ("2 Test Mage 002 EN NM TDE UR 3,00 EUR", "new")]
    view = read(imports, "Yugioh Boosters:\n1 Test Box EN TDE 1 000,00 EUR\nArticle Value: 1 000,00 EUR\nShipping: 0,00 EUR\nTotal: 1 000,00 EUR\n")
    row = view.plan.rows[0].row
    assert row.unit_amount is None and "1 000,00 EUR" in row.notes[0] and view.plan.money.adds_up is False
    assert view.draft.order.stated_articles == 100000


def test_every_line_that_is_no_article_is_listed(imports):
    view = read(imports, "Hello\nYour shop\n" + ORDER + "Contact:\nWrite to us\n")
    assert view.draft.ignored_lines == ["Hello", "Your shop", "Contact:", "Write to us"]


# --------------------------------------------------------------------------- CSV


CSV = """Card,Printed,Finish,Copies,Cond,Lang,Paid,Where,Bought
Test Dragon,TDE-EN001,Ultra Rare,2,NM,EN,"1.234,50 €",Box,03.11.2026
Test Dragon,TDE-EN001,Ultra Rare,1,Shiny,Klingon,1.000 €,Shelf,03/11/2026
Test Mage,TDE-EN002,Ultra Rare,none,NM,EN,2 €,,
Test, Mage,TDE-EN002,Ultra Rare,1,NM,EN,2 €,,
,,,,,,,,
"""
COLUMNS = {"name": "Card", "set_code": "Printed", "rarity": "Finish", "quantity": "Copies", "condition": "Cond", "language": "Lang",
           "purchase_price": "Paid", "storage_location": "Where", "purchase_date": "Bought"}


def test_a_csv_file_with_unknown_columns(imports):
    view = read(imports, CSV, "cards.csv")
    assert (view.draft.state, view.plan.rows, view.draft.csv.total_rows) == ("needs_columns", [], 5)
    assert "not used: Card, Printed, Finish" in view.draft.warnings[0]
    assert view.draft.csv.sample_rows[0]["Paid"] == "1.234,50 €" and "column" in view.plan.block_reason
    view = imports.change(view.draft.id, DraftChange(csv={"column_map": COLUMNS}))
    good, doubtful, count, shifted = view.plan.rows
    assert (good.row.unit_amount, good.row.purchase_date, good.before, good.after, good.row.notes) == (123450, "2026-11-03", 0, 2, [])
    assert doubtful.row.unit_amount is None and doubtful.row.purchase_date is None and doubtful.storage == "Shelf"
    assert view.draft.warnings == []
    assert [re.search(r"condition|language|two ways", n).group() for n in doubtful.row.notes] == [
        "language", "condition", "two ways", "two ways"]
    assert count.status == shifted.status == "unread" and "10 values" in shifted.reason and "'none'" in count.reason
    assert shifted.row.source_text.startswith("Test, Mage")
    assert (view.plan.saves.copies, view.plan.new_storages, view.plan.saves.purchase) == (3, ["Shelf"], False)


def test_reading_the_columns_again_does_not_silently_drop_corrections(imports):
    view = read(imports, CSV, "cards.csv")
    view = imports.change(view.draft.id, DraftChange(csv={"column_map": COLUMNS}))
    view = fix(imports, view, 1, quantity=9)
    with pytest.raises(ConflictError, match="corrected"):
        imports.change(view.draft.id, DraftChange(csv={"column_map": COLUMNS}))
    view = imports.change(view.draft.id, DraftChange(csv={"column_map": {**COLUMNS, "purchase_price": ""}, "discard_corrections": True}))
    assert view.draft.rows[0].quantity == 2 and view.draft.rows[0].unit_amount is None


def test_a_market_price_is_not_what_was_paid(imports):
    view = read(imports, "Quantity,Product Name,Number,Set Code,TCG Market Price\n1,Test Dragon,TDE-EN001,TDE,$4.50\n", "tcg.csv")
    row = view.draft.rows[0]
    assert (view.draft.order.currency, row.unit_amount, row.market_amount) == ("USD", None, 450)


def test_doubled_and_empty_headers_and_other_encodings(imports):
    text = "name;;name;quantity\nTest Dragon;x;y;2\n"
    for content in (text.encode("cp1252"), text.encode("utf-16"), b"\xef\xbb\xbf" + text.encode()):
        view = read(imports, content, "a.csv")
        assert view.draft.csv.headers == ["name", "Column 2", "name (2)", "quantity"] and view.plan.saves.copies == 2


@pytest.mark.parametrize("text, cents", [
    ("1.234,56", 123456), ("1,234.56", 123456), ("0,5", 50), ("7", 700), ("€ 2.50", 250), ("1.234.567", 123456700), ("1.000", None),
    ("1,2,3", None), ("-3.00", None), ("1.005,001", None), ("free", None), ("1.2345", None), ("12.34,56", None), ("5 GBP", None)])
def test_prices_are_read_or_left_open(text, cents):
    value, note = reader.read_price(text, "EUR")
    assert value == cents and bool(note) == (cents is None)


# --------------------------------------------------------------------------- what to do with the rows


def mode_view(imports, mode, line="Test Dragon,TDE-EN001,{n},1st,Box,2.00", n=3, **options):
    text = "name,set_code,quantity,first_edition,storage,price\n" + line.format(n=n) + "\n"
    return read(imports, text, "a.csv", mode=mode, **options)


def test_replace_subtract_and_prices(imports):
    saves = mode_view(imports, "replace", n=3).plan.saves
    assert (saves.copies, saves.removed) == (0, 1)
    saves = mode_view(imports, "replace", "Lonely Knight,TLK-EN004,{n},,Box,1").plan.saves
    assert (saves.copies, saves.removed) == (3, 4)
    view = mode_view(imports, "subtract", n=3)
    assert (view.plan.saves.removed, view.plan.copies_after) == (3, 1)
    view = mode_view(imports, "subtract", n=5)
    assert view.plan.rows[0].status == "needs_decision" and "nothing to save" in view.plan.block_reason
    view = mode_view(imports, "prices_only", n=1)
    assert (view.plan.saves.prices, view.plan.saves.copies, view.plan.rows[0].reason) == (1, 0, "Sets the price of 4 copies in Box.")


def change_stack(imports, card=0, entry=0, **values):
    collection = imports.store.load_collection("main.json")
    for name, value in values.items():
        setattr(collection.cards[card].variants[0].entries[entry], name, value)
    imports.store.save_collection(collection, "main.json")


def test_the_result_changes_with_every_stack_that_saving_touches(imports):
    collection = imports.store.load_collection("main.json")
    collection.cards[0].variants[0].entries.append(CollectionEntry(quantity=2, condition="Good", purchase_price=1.0))
    imports.store.save_collection(collection, "main.json")
    seen = mode_view(imports, "replace", n=3)
    change_stack(imports, entry=1, condition="Played")  # the same number of copies, but others
    now = imports.get(seen.draft.id).plan
    assert (now.copies_before, now.saves) == (seen.plan.copies_before, seen.plan.saves) and now.base != seen.plan.base

    change_stack(imports, purchase_price=5.0)
    seen = mode_view(imports, "prices_only", n=1, overwrite_prices=True)
    change_stack(imports, purchase_price=777.0)
    assert imports.get(seen.draft.id).plan.base != seen.plan.base


def test_the_result_changes_with_the_contents_of_a_product(imports):
    product = imports.world.product("Test Defenders Booster Box", packs=3)
    seen = read(imports, ORDER)
    imports.world.products.update(product, ProductInput(name="Test Defenders Booster Box", type="booster_box", set_codes=["TDE"], packs_per_box=4))
    assert imports.get(seen.draft.id).plan.base != seen.plan.base


def test_one_stack_has_one_result(imports):
    change_stack(imports, purchase_price=2.0)
    line = "Test Dragon,TDE-EN001,2,1st,Box,{}"
    view = mode_view(imports, "replace", f"{line.format(2)}\n{line.format(2)}")
    assert [(p.status, p.before, p.after, p.reason) for p in view.plan.rows] == [("skipped", 4, 4, "Stays as it is. 2 rows together.")] * 2
    view = fix(imports, view, 1, exclude=True)
    assert view.plan.rows[0].reason == "Left out by you; 2 copies in Box will be removed."
    assert (view.plan.rows[1].reason, view.plan.saves.removed) == ("4 becomes 2 in Box.", 2)
    view = fix(imports, view, 2, exclude=True)
    assert [p.reason for p in view.plan.rows] == ["Left out by you; 4 copies in Box will be removed."] * 2 and view.plan.saves.removed == 4

    change_stack(imports, purchase_price=None)
    view = mode_view(imports, "prices_only", f"{line.format(2)}\n{line.format(9)}")
    assert [p.status for p in view.plan.rows] == ["needs_decision"] * 2 and "different prices" in view.plan.rows[0].reason
    view = fix(imports, view, 2, exclude=True)
    assert (view.plan.rows[0].status, view.plan.saves.prices, view.plan.saves.open_rows) == ("changes", 1, 0)


def test_an_order_waits_for_every_open_row(imports):
    view = read(imports, ORDER)
    assert view.plan.block_reason == "Decide the 3 open rows first: match them or leave them out."
    view = imports.change_rows(view.draft.id, RowChange(exclude=True), wanted=RowFilter(status=["needs_decision"]))
    assert (view.plan.block_reason, view.plan.saves.left_out, view.plan.saves.open_rows) == (None, 3, 0)
    assert [p.row.id for p in imports.rows(view.draft.id, RowFilter(left_out=True)).rows] == [2, 3, 4]


def test_replacing_waits_for_open_rows(imports):
    view = mode_view(imports, "replace", "Test Mage,TDE-EN002,{n},,Box,1")
    assert view.plan.rows[0].status == "needs_decision" and "Decide the open rows first" in view.plan.block_reason


@pytest.mark.parametrize("policy, storage, status, new", [
    ("create", "Shelf", "new", ["Shelf"]), ("unassigned", None, "new", []), ("map", "Box", "adds_to_existing", []),
    ("stop", None, "needs_decision", [])])
def test_storages_that_do_not_exist(imports, policy, storage, status, new):
    view = mode_view(imports, "add", "Test Dragon,TDE-EN001,{n},1st,Shelf,1", missing_storages=policy, storage_map={"Shelf": "Box"})
    row = view.plan.rows[0]
    assert (row.storage, row.status, view.plan.new_storages) == (storage, status, new)
    assert ("do not exist" in (view.plan.block_reason or "")) == (policy == "stop")


def test_one_storage_is_created_and_another_one_mapped(imports):
    lines = "Test Dragon,TDE-EN001,{n},1st,Shelf,1\nTest Dragon,TDE-EN001,{n},1st,Drawer,1"
    view = mode_view(imports, "add", lines, missing_storages="map", storage_map={"Shelf": "Box", "Drawer": "Drawer"})
    assert [p.storage for p in view.plan.rows] == ["Box", "Drawer"] and view.plan.new_storages == ["Drawer"]


def test_rows_for_the_same_stack_count_on_from_each_other(imports):
    line = "Test Dragon,TDE-EN001,{n},1st,Box,2.00"
    view = mode_view(imports, "add", f"{line}\n{line}", n=2)
    assert [(p.before, p.after) for p in view.plan.rows] == [(4, 6), (6, 8)] and view.plan.copies_after == 8


def test_other_pages_hear_that_an_import_was_saved_and_undone(imports):
    news = []
    live.connect(tell := lambda topic, type, data: news.append(data.get("areas")))
    try:
        view = mode_view(imports, "add", "Test Dragon,TDE-EN001,{n},1st,Box,1")
        done = imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)[1]
        assert news.count(["imports"]) == 1
        imports.operations.undo(done.operation_id)
        assert news.count(["imports"]) == 2 and imports.get(view.draft.id).draft.state == "ready"
    finally:
        live.disconnect(tell)


# --------------------------------------------------------------------------- the draft itself


def test_revision_repeats_and_deletion(imports):
    first, again = imports.create(ORDER.encode(), request_id="k1")
    assert not again and imports.create(ORDER.encode(), request_id="k1")[1] is True
    with pytest.raises(ConflictError, match="already used"):
        imports.create(b"1 Test Dragon", request_id="k1")
    draft_id = first.draft.id
    one = imports.change_rows(draft_id, RowChange(quantity=5), row_ids=[1], revision=1, request_id="k2")
    two = imports.change_rows(draft_id, RowChange(quantity=5), row_ids=[1], revision=1, request_id="k2")
    assert one.draft.revision == two.draft.revision == 2 and first.draft.rows[0].quantity == 2
    with pytest.raises(ConflictError, match="now revision 2"):
        imports.change_rows(draft_id, RowChange(quantity=6), row_ids=[1], revision=1)
    assert fix(imports, two, 1, quantity=5).draft.revision == 2  # nothing changed
    assert fix(imports, two, 1, quantity=2).draft.rows[0].original == {}  # back to the document
    fresh = ImportDraftService(imports.directory, ledger=imports.ledger, store=imports.store, catalog=_StubYgoService(CARDS),
                               operations=imports.world.operations, products=imports.world.products)
    assert fresh.get(draft_id).draft == imports.get(draft_id).draft and fresh.list()[0].total_rows == 5
    if os.name == "posix":
        folder = os.path.join(imports.directory, draft_id)
        assert {oct(os.stat(os.path.join(folder, n)).st_mode & 0o777) for n in os.listdir(folder)} == {"0o600"}
    imports.delete(draft_id)
    with pytest.raises(NotFoundError):
        imports.get(draft_id)
    for bad in ("../collections", "imp-1"):
        with pytest.raises(NotFoundError):
            imports.delete(bad)


def test_the_result_is_named_and_changes_with_the_collection(imports):
    view = mode_view(imports, "add")
    assert imports.get(view.draft.id).plan.base == view.plan.base
    collection = imports.store.load_collection("main.json")
    collection.cards[0].variants[0].entries[0].quantity = 7
    imports.store.save_collection(collection, "main.json")
    now = imports.get(view.draft.id).plan
    assert now.base != view.plan.base and (now.rows[0].before, now.rows[0].after) == (7, 10)
    os.remove(os.path.join(imports.store.data_dir, "main.json"))
    assert "does not exist any more" in imports.get(view.draft.id).plan.block_reason


def test_one_correction_for_many_rows_is_all_or_nothing(imports):
    view = read(imports, ORDER)
    with pytest.raises(NotFoundError):
        imports.change_rows(view.draft.id, RowChange(condition="Good"), row_ids=[1, 99])
    assert imports.get(view.draft.id).draft.rows[0].condition == "Near Mint"
    view = imports.change_rows(view.draft.id, RowChange(condition="Good"), wanted=RowFilter(kind=["card"]))
    assert [r.condition for r in view.draft.rows] == ["Good", "Good", "Good", None, None]


def test_the_currency_can_be_corrected(imports):
    view = imports.change(read(imports, ORDER).draft.id, DraftChange(order={"currency": "USD", "fx_rate": "0.9"}))
    assert (view.draft.order.currency, view.draft.rows[0].unit_amount, view.plan.money.adds_up) == ("USD", 300, True)
    with pytest.raises(ValueError, match="JPY"):
        imports.change(view.draft.id, DraftChange(order={"currency": "JPY"}))


def test_a_rate_belongs_to_its_currency(imports):
    draft_id = read(imports, ORDER).draft.id
    imports.change(draft_id, DraftChange(order={"currency": "USD", "fx_rate": "0.9"}))
    assert imports.change(draft_id, DraftChange(order={"seller": "Other"})).draft.order.fx_rate == "0.9"
    assert imports.change(draft_id, DraftChange(order={"currency": "GBP"})).draft.order.fx_rate is None
    assert imports.change(draft_id, DraftChange(order={"currency": "USD", "fx_rate": "0.8"})).draft.order.fx_rate == "0.8"


def test_backup_files_keep_storages(imports):
    cards = [{"card_id": 1004, "name": "Lonely Knight", "variants": [{"set_code": "TLK-EN004", "rarity": "Rare", "entries": [
        {"quantity": 2, "purchase_price": 3.3333, "market_value": 0, "storage_location": "Shelf"}]}]}]
    data = {"name": "Old", "cards": cards, "storage_definitions": [{"name": "Shelf"}, {"name": "Box"}]}
    view = read(imports, json.dumps(data), "old.json", missing_storages="stop")
    assert [(p.row.kind, p.status) for p in view.plan.rows] == [("storage", "new"), ("storage", "skipped"), ("card", "new")]
    row = view.draft.rows[2]
    assert (row.unit_amount, row.unit_exact, row.market_amount, row.notes) == (333, 3.3333, None, [])
    assert view.plan.new_storages == ["Shelf"] and view.plan.block_reason is None


def test_what_the_export_route_gives_comes_back_with_every_field(imports):
    """``GET /collections/{f}/export`` puts the collection under ``collection``."""
    entry = CollectionEntry(quantity=2, condition="Good", language="DE", first_edition=True, storage_location="Box",
                            storage_position="P3-S5", purchase_price=1.25, purchase_date="2026-05-05", market_value=9.5)
    source = Collection(name="Mine", storage_definitions=[StorageDefinition(name="Box")], cards=[CollectionCard(
        card_id=1001, name="Test Dragon", variants=[CollectionVariant(variant_id="v1001-0", set_code="TDE-EN001",
                                                                      rarity="Ultra Rare", image_id=1001, entries=[entry])])])
    export = CollectionExport(exported_at="2026-12-29T00:00:00Z", filename="mine.json", collection=source)
    imports.world.store.save_collection(Collection(name="Back"), "back.json")
    view = read(imports, json.dumps(export.model_dump(mode="json")), "Mine.export.json", collection="back.json")
    assert view.draft.kind == "collection_backup" and view.plan.block_reason is None
    imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    back = imports.world.store.load_collection("back.json")
    assert [e.model_dump() for e in back.cards[0].variants[0].entries] == [entry.model_dump()]
    assert [one.name for one in back.storage_definitions] == ["Box"]


# --------------------------------------------------------------------------- hostile and broken files


@pytest.mark.parametrize("content, filename, message", [
    (b"%PDF-1.4 broken", "a.pdf", "damaged"), (b"", "a.csv", "nothing to import"), (b"{", "a.json", "not a valid JSON"),
    (b"[" * 100_000, "a.json", "form that was expected"), (b"a: &x [1]\nb: *x\n", "a.yaml", "references"),
    (b'name\n"' + b"x" * 200_000 + b'"\n', "a.csv", "form that was expected")])
def test_unusable_files_get_a_clear_answer(imports, content, filename, message):
    with pytest.raises(reader.UnreadableSource, match=message):
        read(imports, content, filename)
    assert imports.list() == []


def test_a_pdf_with_too_many_pages_or_too_much_text(imports, monkeypatch):
    with pytest.raises(reader.UnreadableSource, match="201 pages; at most 200"):
        read(imports, make_pdf(["x"], pages=201), "a.pdf")
    monkeypatch.setattr(pdf, "MAX_CHARS", 1000)
    with pytest.raises(reader.UnreadableSource, match="more than 1000 characters"):
        read(imports, make_pdf(["x" * 90] * 50), "a.pdf")


def test_a_pdf_page_without_text_is_mentioned(imports):
    content = make_pdf(ORDER.splitlines(), pages=2)
    second = content.rindex(b"/Contents 6 0 R")
    view = read(imports, content[:second] + b"/Contentz 6 0 R" + content[second + 15:], "a.pdf")
    assert "on page 2;" in view.plan.warnings[0] and len(view.plan.rows) == 5


def test_a_pdf_that_takes_too_long_or_too_much_memory_is_stopped(imports, monkeypatch):
    monkeypatch.setattr(pdf, "MAX_SECONDS", 0.01)
    with pytest.raises(reader.UnreadableSource, match="was stopped"):
        read(imports, make_pdf(["x"]), "a.pdf")
    monkeypatch.setattr(pdf, "MAX_SECONDS", 30)
    if sys.platform == "darwin":  # elsewhere the address space limit may stop Python before it can say so
        monkeypatch.setattr(pdf, "MAX_MEMORY", 5 * 1024 * 1024)
        with pytest.raises(reader.UnreadableSource, match="memory; it was stopped"):
            read(imports, make_pdf(["x"]), "a.pdf")


def test_the_memory_of_the_pdf_reader_is_its_own():
    status = "Name:\tpython\nVmPeak:\t  900000 kB\nVmHWM:\t   30000 kB\nVmRSS:\t   20000 kB\nThreads:\t2\n"
    assert pdf_child.own_memory(status) == 30000 * 1024
    assert pdf_child.own_memory(status.replace("VmHWM", "Other")) == 20000 * 1024
    assert pdf_child.own_memory("Name:\tpython\n") is None


def test_without_a_status_file_only_what_is_added_counts(monkeypatch):
    sizes = iter([600_000, 600_000, 640_000])  # the app that started it had 600 MB
    monkeypatch.setitem(sys.modules, "resource", SimpleNamespace(
        RUSAGE_SELF=0, getrusage=lambda _: SimpleNamespace(ru_maxrss=next(sizes))))
    monkeypatch.setattr(pdf_child, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(pdf_child, "open", lambda *_, **__: (_ for _ in ()).throw(OSError()), raising=False)
    used = pdf_child._memory_meter()
    assert [used(), used()] == [0, 40_000 * 1024]


def test_a_pdf_is_read_while_the_app_itself_is_large(tmp_path):
    """Linux tells a new program the highest memory use of the one that started it."""
    script = tmp_path / "large_app.py"
    script.write_text("import sys\nfrom src.services.import_drafts import pdf\n"
                      "memory = bytearray(pdf.MAX_MEMORY + 100 * 1024 * 1024)\n"
                      "memory[::4096] = b'x' * len(memory[::4096])\n"
                      "print(pdf.pdf_text(sys.stdin.buffer.read())[0])\n")
    root = Path(pdf.__file__).parents[3]
    done = subprocess.run([sys.executable, str(script)], input=make_pdf(["Azure Dragon"]), capture_output=True, cwd=tmp_path,
                          env={**os.environ, "PYTHONPATH": str(root)}, timeout=120)
    assert done.returncode == 0, done.stderr.decode()[-500:]
    assert "Azure Dragon" in done.stdout.decode()


def test_the_pdf_reader_ends_by_itself(tmp_path):
    """Its own limit counts when the app that would stop it is gone."""
    limits = [str(pdf.MAX_PAGES), str(pdf.MAX_CHARS), str(pdf.MAX_MEMORY), "1", "1"]
    child = subprocess.Popen([sys.executable, "-I", pdf._CHILD, *limits], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        assert child.wait(timeout=60) in pdf._EXIT_TIME  # it still waits for its input
    finally:
        child.kill()
        child.stdin.close()


@pytest.mark.skipif(os.name != "posix", reason="uses a shell script in place of the packaged app")
def test_the_packaged_app_reads_a_pdf_by_starting_itself(imports, tmp_path, monkeypatch):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app, log = tmp_path / "OpenYuGi", tmp_path / "imported"
    app.write_text(f'#!/bin/sh\nexec "{sys.executable}" -X importtime "{root}/main.py" "$@" 2>"{log}"\n')
    app.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app))
    assert len(read(imports, make_pdf(ORDER.splitlines()), "a.pdf").plan.rows) == 5
    assert "pypdf" in log.read_text() and "nicegui" not in log.read_text()  # handled before the app itself is loaded


def test_half_characters_in_a_pdf_can_be_stored(imports, monkeypatch):
    answer = json.dumps({"text": ORDER.replace("Fictional", "Fic\ud800tional"), "empty": []}).encode()
    monkeypatch.setattr(pdf.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=answer))
    view = read(imports, b"%PDF-", "a.pdf")
    assert view.draft.order.seller == "Fic\ufffdtional Cards" and imports.list()[0].id == view.draft.id


def test_a_draft_that_cannot_be_saved_leaves_nothing_behind(imports, monkeypatch):
    def full(draft):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(imports, "_save", full)
    with pytest.raises(OSError):
        read(imports, ORDER)
    assert [n for n in os.listdir(imports.directory) if n.startswith("imp-")] == []
    left = os.path.join(imports.directory, "imp-0123456789ab")
    os.makedirs(left)
    open(os.path.join(left, "source.bin"), "wb").close()
    fresh = ImportDraftService(imports.directory, ledger=imports.ledger, store=imports.store, catalog=_StubYgoService(CARDS),
                               operations=imports.world.operations, products=imports.world.products)
    kept = read(fresh, ORDER).draft.id  # from a run that was stopped: removed at the first use
    assert [n for n in os.listdir(imports.directory) if n.startswith("imp-")] == [kept]


def test_too_many_rows_are_refused_before_matching(imports, monkeypatch):
    monkeypatch.setattr(reader, "MAX_ROWS", 3)
    monkeypatch.setattr(reader, "_match", lambda *a: pytest.fail("rows were matched first"))
    for text, name in (("name,quantity\n" + "Test Dragon,1\n" * 4, "a.csv"), ("1 Test Dragon\n" * 4, ""), (ORDER, "")):
        with pytest.raises(reader.UnreadableSource, match="more than 3 rows"):
            read(imports, text, name)


def test_absurd_quantities_are_asked_about(imports):
    row = read(imports, "name,quantity\nTest Dragon,999999999999\n", "a.csv").plan.rows[0]
    assert row.status == "needs_decision" and "999999999999" in row.row.notes[0]


def test_two_changes_at_once_do_not_overwrite_each_other(imports):
    view = read(imports, ORDER)
    threads = [threading.Thread(target=fix, args=(imports, view, 1 + n % 5), kwargs={"storage": f"S{n}"}) for n in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    now = imports.get(view.draft.id)
    assert now.draft.revision == 11 and all(row.storage for row in now.draft.rows)


# --------------------------------------------------------------------------- HTTP


def test_http_file_to_corrected_draft(imports, api):  # noqa: F811
    content = make_pdf(ORDER.splitlines())
    body = {"filename": "order.pdf", "content_base64": base64.b64encode(content).decode()}
    made = api("POST", "/imports", body, key="up-1")
    assert made.status_code == 201, made.text
    draft = made.json()
    assert draft["source"] == {"kind": "cardmarket_order", "filename": "order.pdf", "size": len(content)}
    assert (draft["saves"]["copies"], draft["order"]["adds_up"], draft["money"]["total"]) == (2, True, "164.00")
    assert api("POST", "/imports", body, key="up-1").json() == {**draft, "replayed": True}
    path = f"/imports/{draft['id']}"
    page = api("GET", f"{path}/rows", scope="read", q="test", status="needs_decision", limit=1, sort="name").json()
    assert (page["total"], len(page["rows"]), page["facets"]["kind"]) == (2, 1, {"card": 2, "sealed": 1, "accessory": 1})
    row = api("GET", f"{path}/rows", scope="read", kind="sealed").json()["rows"][0]
    assert row["proposed_product"]["name"] == "Test Defenders Booster Box" and row["not_received"]["suggested_refund"] is None
    changed = api("PATCH", f"{path}/rows/{row['id']}", {"new_product": row["proposed_product"], "missing": 1}, revision=1).json()
    assert changed["draft"]["saves"]["copies"] == 4 and changed["row"]["not_received"]["suggested_refund"] == "50.00"
    assert sorted(changed["row"]["edited"]) == ["missing", "new_product"]
    stale = api("PATCH", f"{path}/rows/1", {"quantity": 1}, revision=1)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "revision_changed"  # the page goes by it, never by the words
    batch = api("POST", f"{path}/rows/batch", {"filter": {"status": ["needs_decision"]}, "change": {"exclude": True}}).json()
    assert batch["counts"]["needs_decision"] == 0 and batch["block_reason"] is None
    assert len(api("GET", f"{path}/rows/2/printings", scope="read").json()["printings"]) == 3
    assert api("PATCH", path, {"options": {"collection": "nope.json"}}).status_code == 404
    assert [d["rows"] for d in api("GET", "/imports", scope="read").json()["imports"]] == [5]
    assert api("DELETE", path).status_code == 204 and api("GET", path).status_code == 404


def test_http_size_limit_is_checked_before_decoding(imports, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drafts, "MAX_BYTES", 3000)
    decoded = []
    monkeypatch.setattr(routes_imports, "base64", SimpleNamespace(b64decode=lambda *a, **k: decoded.append(a)))
    answer = api("POST", "/imports", {"filename": "a.pdf", "content_base64": "A" * 4001})
    assert (answer.status_code, answer.json()["detail"]["code"], answer.json()["detail"]["limit_bytes"]) == (413, "too_large", 3000)
    assert decoded == []
    monkeypatch.setattr(routes_imports, "MAX_BODY", 5000)
    assert api("POST", "/imports", {"text": "x" * 6000}).status_code == 413


def test_http_wrong_requests(imports, api):  # noqa: F811
    for body, code in (({}, "invalid"), ({"text": "a", "content_base64": "YQ=="}, "invalid"), ({"content_base64": "YQ=="}, "invalid"),
                       ({"filename": "a.pdf", "content_base64": "%%%"}, "invalid"), ({"text": " "}, "unreadable_source")):
        answer = api("POST", "/imports", body)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (422, code), body
    draft = api("POST", "/imports", {"text": "1 Test Dragon \ud800", "filename": ""})
    assert draft.status_code == 201
    row = f"/imports/{draft.json()['id']}/rows/1"
    for wrong in ("1.000", True, "\ud800"):
        assert api("PATCH", row, {"unit_amount": wrong}).status_code == 422


def test_an_imported_order_with_an_accessory_can_be_corrected(imports, api):  # noqa: F811
    view = read(imports, ORDER)
    view = fix(imports, view, 2, printing={"card_id": 1002, "variant_id": "v1002-1"})
    view = fix(imports, view, 3, exclude=True)
    view = fix(imports, view, 4, exclude=True)
    imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    [entry] = imports.ledger.list()
    names = ("id", "item", "quantity", "amount")
    read_back = api("GET", f"/ledger/transactions/{entry.id}").json()
    read_back = read_back.get("transaction", read_back)
    lines = [{name: line[name] for name in names} for line in read_back["lines"]]
    [sleeves] = [line for line in lines if line["item"]["kind"] == "accessory"]
    sleeves["amount"] = "2.50"
    lines.append({"item": {"kind": "accessory", "key": "new", "label": "Test Binder"}, "quantity": 1, "amount": "1.00"})
    body = {"type": "buy", "date": read_back["date"], "lines": lines, "extras": read_back["extras"]}
    answer = api("PUT", f"/ledger/transactions/{entry.id}", body)
    assert answer.status_code == 200, answer.text
    kept = {line["item"]["key"]: line["amount"] for line in answer.json()["transaction"]["lines"] if line["item"]["kind"] == "accessory"}
    assert kept == {sleeves["item"]["key"]: "2.50", "test binder": "1.00"}


def test_the_cost_of_an_import_belongs_to_the_file_it_went_into(imports):
    view = read(imports, ORDER)
    view = fix(imports, view, 2, printing={"card_id": 1002, "variant_id": "v1002-1"})
    view = fix(imports, view, 3, exclude=True)
    view = fix(imports, view, 4, exclude=True)
    imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    results = ResultsService(imports.ledger, imports.store)
    places = results._places()
    cards = [lot for lot in imports.ledger.book().lots.values() if lot.item.kind == "card"]
    assert len(cards) == 2 and all(places[lot.id] == [("main.json", lot.quantity)] for lot in cards)
    os.rename(os.path.join(imports.store.data_dir, "main.json"), os.path.join(imports.store.data_dir, "renamed.json"))
    changelog = imports.world.operations.changelog  # it moves with the file, see rename_collection()
    os.rename(changelog._get_filepath("main.json"), changelog._get_filepath("renamed.json"))
    places = results._places()
    assert all(places[lot.id] == [("renamed.json", lot.quantity)] for lot in cards)


def test_the_kind_can_be_said_when_it_is_not_recognized(imports):
    table = "name;set code;quantity\nTest Dragon;TDE-EN001;2\n"
    assert read(imports, table, "cards.txt").draft.kind == "card_list"
    view, _ = imports.create(table.encode(), "cards.txt", kind="csv")
    assert view.draft.kind == "csv" and [row.quantity for row in view.draft.rows] == [2]
    again = imports.change(view.draft.id, DraftChange(csv={"column_map": view.draft.csv.column_map, "separator": ";"}))
    assert again.draft.kind == "csv" and len(again.draft.rows) == 1  # still a table

    backup = json.dumps({"name": "Main", "cards": [{"card_id": 1001, "name": "Test Dragon", "variants": []}],
                         "storage_definitions": [{"name": "Box"}]}).encode()
    assert imports.create(backup, "backup.txt", kind="collection_backup")[0].draft.kind == "collection_backup"
    with pytest.raises(UnreadableSource, match="not a scan session"):
        imports.create(backup, "backup.json", kind="scan_export")
    with pytest.raises(UnreadableSource, match="only be read as a Cardmarket order"):
        imports.create(make_pdf(["Test"]), "order.pdf", kind="csv")


def test_the_same_key_with_another_kind_is_another_request(imports):
    imports.create(b"1 Test Dragon", "", request_id="kind-1")
    with pytest.raises(ConflictError):
        imports.create(b"1 Test Dragon", "", kind="card_list", request_id="kind-1")


def test_a_german_row_stays_german_when_its_printing_is_corrected(imports):
    """Line 2 of the order: 1 Test Mage 002 DE EX."""
    draft = read(imports, make_pdf(ORDER.splitlines()), "order.pdf")
    row = next(r for r in imports._load(draft.draft.id).rows if r.name.startswith("Test Mage"))
    assert (row.language, row.condition, row.first_edition) == ("DE", "Excellent", False)
    fix(imports, draft, row.id, printing={"card_id": 1002, "variant_id": "v1002-2"})
    now = next(r for r in imports._load(draft.draft.id).rows if r.id == row.id)
    assert now.printing.rarity == "Ultra Rare" and (now.language, now.condition, now.first_edition, now.storage) == ("DE", "Excellent", False, row.storage)


def test_the_only_collection_is_taken_unless_the_page_wants_to_ask(imports):
    """`null` by name: the collection that was open is gone, and the page shows another one in its place."""
    text = "name,set_code,quantity\nTest Dragon,TDE-EN001,1"
    assert read(imports, text).draft.options.collection == "main.json"
    asked = read(imports, text + "\n", collection=None)
    assert asked.draft.options.collection is None and asked.plan.block_reason == "Choose the collection."


def test_an_import_that_is_not_saved_goes_to_its_collection_under_the_new_name(imports, monkeypatch):
    store = imports.world.store
    store.rename_listeners.append(imports.renamed)
    monkeypatch.setattr(persistence, "locks_before_moving", [imports.follows_names])
    store.save_collection(Collection(name="Other"), "other.json")
    text = "Name,Set Code,Rarity,Quantity\nTest Dragon,TDE-EN001,Ultra Rare,1\n"
    mine, other, saved = (read(imports, text, f"{n}.csv", collection=name) for n, name in enumerate(("main.json", "other.json", "main.json")))
    imports.commit(saved.draft.id, revision=saved.draft.revision, base=saved.plan.base)
    store.rename_collection("main.json", "new.json")
    now = imports.get(mine.draft.id)
    assert now.draft.options.collection == "new.json" and now.draft.revision == mine.draft.revision + 1
    assert imports.get(other.draft.id).draft == other.draft
    imports.commit(now.draft.id, revision=now.draft.revision, base=now.plan.base)
    assert store.list_collections() == ["new.json", "other.json"]


def test_the_letters_of_a_font_are_read_once_for_all_pages():
    import pypdf

    from pypdf.generic import DictionaryObject, IndirectObject, NameObject

    from src.services.import_drafts import pdf_child

    read, calls = pypdf._cmap._parse_to_unicode, []
    pypdf._cmap._parse_to_unicode = lambda font: calls.append(font) or ({"a": "b"}, [1])
    try:
        pdf_child._read_fonts_once(pypdf)
        fonts = [DictionaryObject({NameObject("/ToUnicode"): IndirectObject(number, 0, None)}) for number in (7, 7, 8)]
        first, again, _ = (pypdf._cmap._parse_to_unicode(font) for font in fonts)
        assert first == again == ({"a": "b"}, [1]) and first[0] is not again[0] and len(calls) == 2
    finally:
        pypdf._cmap._parse_to_unicode = read


def test_an_import_adds_no_remark_about_the_language_of_a_code(imports):
    """Sellers name one code for every language."""
    view = fix(imports, read(imports, ORDER), 1, language="FR")
    plan = view.plan.rows[0]
    code = plan.row.printing.set_code
    assert "-EN" in code and "code of another language" not in (plan.reason or "")


def test_codes_say_what_the_page_must_know_without_reading_the_sentences(imports, api):  # noqa: F811
    """The page compared English words; a better sentence would have put a question twice or a row in the wrong list."""
    body = {"filename": "order.txt", "content_base64": base64.b64encode(ORDER.encode()).decode()}
    draft = api("POST", "/imports", body, key="codes-1").json()
    path = f"/imports/{draft['id']}"
    assert draft["block_code"] is None

    def rows():
        return api("GET", f"{path}/rows", scope="read").json()["rows"]

    several = read(imports, "name,set code,rarity\nTest Mage,TDE-EN002,Common\n", "s.csv").draft.id
    [row] = api("GET", f"/imports/{several}/rows", scope="read").json()["rows"]
    assert row["reason_code"] == "printings_fit", row["reason"]
    first = next(row for row in rows() if row["status"] == "new")
    changed = api("PATCH", f"{path}/rows/{first['id']}", {"exclude": True}).json()
    assert (changed["row"]["reason_code"], changed["row"]["price_unclear"]) == ("left_out", False)
    unclear = ORDER.replace("EUR", "GBP").encode()
    other = api("POST", "/imports", {"filename": "other.txt", "content_base64": base64.b64encode(unclear).decode()}, key="codes-2").json()
    assert other["block_code"] == "rate", other["block_reason"]
    imports.store.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1002, name="Test Mage", variants=[CollectionVariant(
        variant_id="1002-0", set_code="TDE-EN002", rarity="Common", entries=[CollectionEntry(quantity=2)])])]), "codes.json")
    gone = read(imports, "name,set code,rarity\nTest Mage,TDE-EN002,Common\n", "r.csv", collection="codes.json", mode="replace").draft.id
    api("PATCH", f"/imports/{gone}/rows/1", {"exclude": True})
    [row] = api("GET", f"/imports/{gone}/rows", scope="read").json()["rows"]
    assert "will be removed" in row["reason"] and row["reason_code"] == "left_out_removes", row
    doubtful = read(imports, "name,set code,rarity,quantity,price\nTest Dragon,TDE-EN001,Ultra Rare,1,1.500\n", "p.csv").draft.id
    [row] = api("GET", f"/imports/{doubtful}/rows", scope="read").json()["rows"]
    assert row["price_unclear"], row


def test_too_few_to_take_away_says_in_which_storages_the_others_are(imports):
    view = mode_view(imports, "subtract", "Test Dragon,TDE-EN001,{n},1st,,", n=2)
    reason = view.plan.rows[0].reason
    assert view.plan.rows[0].status == "needs_decision"
    assert reason == "Only 0 copies without a storage, not 2. In storages: 4 copies in Box."
    reason = mode_view(imports, "subtract", n=5).plan.rows[0].reason
    assert reason == "Only 4 copies in Box, not 5."


def test_a_list_says_what_it_assumed_and_knows_a_set_by_its_name(imports):
    view = read(imports, "1 Test Dragon [Mintish]\n1 Lonely Knight (Test Knights)\n1 Test Mage (Test Defenders) [LP]\n")
    first, second, third = (plan.row for plan in view.plan.rows)
    assert (first.condition, first.notes) == ("Near Mint", ["The condition 'Mintish' is not known; Near Mint is assumed."])
    assert (second.printing.set_code, second.notes) == ("TLK-EN004", [])
    # Test Mage has three printings in that set: it is asked which, among those alone.
    assert {p.set_code.split("-")[0] for p in third.alternatives} == {"TDE"} and third.condition == "Light Played"


def test_a_broken_pdf_is_said_without_the_name_of_an_error(imports):
    with pytest.raises(ValueError) as refused:
        read(imports, b"%PDF-1.4 broken", "a.pdf")
    assert str(refused.value).endswith("this PDF is damaged or not a PDF")


def dragons(imports):
    return sorted((e.language, e.quantity, e.purchase_price)
                  for c in imports.store.load_collection("main.json").cards for v in c.variants for e in v.entries)


@pytest.mark.parametrize("first", [True, False], ids=["small first", "small last"])
@pytest.mark.parametrize("n, left", [(3, [("EN", 1, 5.0), ("en", 2, 1.0)]), (5, [("en", 1, 1.0)])], ids=["enough", "not enough"])
def test_subtract_takes_the_spelling_of_the_row_first(imports, first, n, left):
    collection = imports.store.load_collection("main.json")
    entries = collection.cards[0].variants[0].entries
    entries[0].purchase_price = 5.0
    entries.insert(0 if first else 1, entries[0].model_copy(update={"language": "en", "quantity": 2, "purchase_price": 1.0}))
    imports.store.save_collection(collection, "main.json")
    before = dragons(imports)
    view = mode_view(imports, "subtract", n=n)
    done = imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)[1]
    assert dragons(imports) == left
    imports.operations.undo(done.operation_id)
    assert dragons(imports) == before
