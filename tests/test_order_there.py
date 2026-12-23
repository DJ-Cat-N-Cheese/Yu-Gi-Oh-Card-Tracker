"""An order whose cards are in the collection already, wholly or partly. Every order here is invented."""

import pytest

from src.services.import_drafts.service import DraftChange, OptionsInput, RowChange
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import api, imports, read  # noqa: F401
from tests.test_ledger_api import ok
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant

ORDER = """Order #9200009
Seller: Kartenhaus Nord
Paid on: 03.11.2026
Yugioh Singles:
2 Test Dragon 001 EN NM TDE UR 3,20 EUR
2 Lonely Knight 004 EN NM TLK R 1,00 EUR
Article Value: 8,40 EUR
Shipping: 1,00 EUR
Total: 9,40 EUR
"""


@pytest.fixture
def there(imports):  # noqa: F811
    """Both dragons in Binder A, one knight of two in a box, nobody said what they cost."""
    def card(number, name, variant, code, rarity, copies, storage):
        return CollectionCard(card_id=number, name=name, variants=[CollectionVariant(variant_id=variant, set_code=code, rarity=rarity, image_id=number, entries=[
            CollectionEntry(quantity=copies, storage_location=storage)])])
    imports.store.save_collection(Collection(name="Main", cards=[
        card(1001, "Test Dragon", "v1001-0", "TDE-EN001", "Ultra Rare", 2, "Binder A"), card(1004, "Lonely Knight", "v1004-0", "TLK-EN004", "Rare", 1, "Box")]), "main.json")

    def stacks():
        return {(v.set_code, e.storage_location): (e.quantity, e.purchase_price, e.priced_quantity, e.purchase_date)
                for c in imports.store.load_collection("main.json").cards for v in c.variants for e in v.entries}
    return stacks


def commit(service, view):
    return service.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)[1]


def test_what_is_there_is_shown_and_never_chosen_silently(imports, there):  # noqa: F811
    view = read(imports, ORDER, record_purchase=True, collection="main.json")
    dragon, knight = view.plan.rows
    assert view.draft.options.mode == "add" and (view.plan.present.copies, view.plan.present.found, view.plan.present.unpriced) == (4, 3, 3)
    assert (dragon.found, dragon.places, knight.found, knight.places) == (2, [("Binder A", 2)], 1, [("Box", 1)])
    assert (dragon.added, knight.added, view.plan.saves.cards) == (2, 2, 4)


def test_cards_that_are_there_get_their_price_and_what_is_not_found_can_be_added(imports, there):  # noqa: F811
    view = read(imports, ORDER, record_purchase=True, collection="main.json", mode="prices_only", default_storage="New")
    before = there()
    assert (view.plan.saves.cards, view.plan.saves.prices, view.plan.saves.new_prices) == (0, 2, 3)
    knight = view.plan.rows[1]
    assert (knight.there, knight.found, knight.added) == (2, 1, 0) and knight.reason.startswith("1 of 2 copies found.")
    view = imports.change_rows(view.draft.id, RowChange(there=1), row_ids=[knight.row.id])
    assert (view.plan.saves.cards, view.plan.rows[1].added, view.plan.copies_after, view.plan.new_storages) == (1, 1, 4, ["New"])
    done = commit(imports, view)
    assert there() == {("TDE-EN001", "Binder A"): (2, 3.2, None, "2026-11-03"), ("TLK-EN004", "Box"): (1, 1.0, None, "2026-11-03"), ("TLK-EN004", "New"): (1, 1.0, None, "2026-11-03")}
    [tx] = imports.ledger.list(type="buy") if hasattr(imports.ledger, "list") else [imports.ledger.get(done.result["transaction_id"])]
    assert [line.quantity for line in tx.lines] == [2, 2]
    imports.operations.undo(done.operation_id)
    assert there() == before


def test_one_line_of_a_new_order_can_be_there_already(imports, there):  # noqa: F811
    view = read(imports, ORDER, record_purchase=True, collection="main.json", default_storage="New")
    view = imports.change_rows(view.draft.id, RowChange(there=2), row_ids=[view.plan.rows[0].row.id])
    assert (view.plan.saves.cards, view.plan.saves.prices) == (2, 1)
    commit(imports, view)
    assert there() == {("TDE-EN001", "Binder A"): (2, 3.2, None, "2026-11-03"), ("TLK-EN004", "Box"): (1, None, None, None), ("TLK-EN004", "New"): (2, 1.0, None, "2026-11-03")}


def test_added_copies_in_the_stack_that_gets_its_price(imports, there):  # noqa: F811
    view = read(imports, ORDER, record_purchase=True, collection="main.json", mode="prices_only", default_storage="Box")
    commit(imports, imports.change_rows(view.draft.id, RowChange(there=1), row_ids=[view.plan.rows[1].row.id]))
    assert there()["TLK-EN004", "Box"] == (2, 1.0, None, "2026-11-03")


def test_missing_copies_a_refund_and_the_way_fit_with_it(imports, there):  # noqa: F811
    view = read(imports, ORDER, record_purchase=True, collection="main.json", mode="prices_only")
    knight = view.plan.rows[1].row.id
    view = imports.change_rows(view.draft.id, RowChange(not_sent=1, refunded="1.00"), row_ids=[knight])
    row = view.plan.rows[1]
    assert (row.found, row.there, row.added) == (1, 1, 0) and view.plan.block_reason is None
    assert (view.plan.money.not_received, view.plan.money.refunded) == (0, 100)  # it came back, so nobody owes it any more
    owed = imports.change_rows(view.draft.id, RowChange(refunded=None), row_ids=[knight])
    assert (owed.plan.money.not_received, owed.plan.money.refunded) == (100, 0)
    waits = imports.change(view.draft.id, DraftChange(options=OptionsInput(arrived=False)))
    assert waits.plan.block_reason == "Only copies that have arrived can get their price."
    none = imports.change_rows(view.draft.id, RowChange(not_sent=2, refunded="2.00"), row_ids=[knight])
    assert none.plan.rows[1].status == "skipped" and none.plan.rows[1].found == 0
    view = imports.change(view.draft.id, DraftChange(options=OptionsInput(arrived=True)))
    commit(imports, view)
    assert there()["TLK-EN004", "Box"] == (1, None, None, None) and there()["TDE-EN001", "Binder A"][1] == 3.2


def test_two_lines_do_not_name_the_same_copy_twice(imports, there):  # noqa: F811
    view = read(imports, ORDER.replace("2 Lonely Knight 004 EN NM TLK R 1,00", "1 Test Dragon 001 EN NM TDE UR 2,00"), record_purchase=True, collection="main.json")
    assert [p.found for p in view.plan.rows] == [2, 0]


def test_a_copy_in_another_condition_is_not_taken_for_it_but_said(imports, there):  # noqa: F811
    view = read(imports, ORDER.replace("001 EN NM", "001 EN EX"), record_purchase=True, collection="main.json", mode="prices_only")
    assert (view.plan.rows[0].found, view.plan.rows[0].similar) == (0, 2)


def test_the_api_says_it_per_line(imports, there, api):  # noqa: F811
    view = read(imports, ORDER, record_purchase=True, collection="main.json", mode="prices_only")
    shown = ok(api("GET", f"/imports/{view.draft.id}", scope="read"))
    assert shown["present"] == {"copies": 4, "found": 3, "unpriced": 3, "rows": 2}
    row = ok(api("GET", f"/imports/{view.draft.id}/rows", scope="read"))["rows"][1]
    assert {name: row[name] for name in ("there", "found", "unpriced", "places", "added_copies")} == {
        "there": None, "found": 1, "unpriced": 1, "places": [{"storage": "Box", "copies": 1}], "added_copies": 0}
