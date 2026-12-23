"""Prices, days and slots of an import: none disappears, none is invented, and no copy is paid for twice. All data is invented."""

import json
import os
from datetime import date

import pytest

from src.core.models import Collection, CollectionEntry, StorageDefinition
from src.services.import_drafts.service import DraftChange, RowFilter
from src.services.ledger.service import ConflictError
from src.services.market_values import CardRef, PriceBook
from src.services.price_collection import PriceArchive
from src.services import purchase_import
from src.services.purchase_import import delete_order_with_cards
from src.services.purchases_service import PurchasesService
from src.services.results_service import ResultsService
from src.services.sources import SourceStore
from tests.ledger_helpers import tx, world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401
from tests.test_import_drafts import ORDER, change_stack, fix, imports, read  # noqa: F401

SMALL_ORDER = """Order #9200001
Seller: Fictional Cards
Paid on: 03.11.2026
Yugioh Singles:
{n} Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR
Shipping: 1,00 EUR
"""
HEAD = "name,set_code,quantity,edition,storage,price\n"


def change(service, view, **parts):
    return service.change(view.draft.id, DraftChange(**parts))


def save(service, view, **more):
    view = service.get(view.draft.id)
    return service.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base, **more)[1]


def there(service, name="main.json"):
    return [entry for card in service.store.load_collection(name).cards for variant in card.variants for entry in variant.entries]


def with_entries(service, *entries, name="main.json"):
    collection = service.store.load_collection("main.json")
    collection.cards[0].variants[0].entries = [CollectionEntry(first_edition=True, **entry) for entry in entries]
    collection.storage_definitions = [StorageDefinition(name="Box"), StorageDefinition(name="Binder", rows=3, cols=3)]
    service.store.save_collection(collection, name)


def exported(service, name="main.json"):
    return json.dumps(service.store.load_collection(name).model_dump(mode="json"))


# --------------------------------------------------------------------------- currencies


def test_each_price_keeps_the_currency_it_names(imports):
    view = read(imports, HEAD + 'Test Dragon,TDE-EN001,1,1st,Box,"1,50"\nTest Dragon,TDE-EN001,1,1st,,$3.00\nLonely Knight,TLK-EN004,1,,,"2,50 €"\n')
    prices = [(row.unit_amount, row.unit_currency or view.draft.order.currency) for row in view.draft.rows]
    assert prices == [(150, "EUR"), (300, "USD"), (250, "EUR")]
    # The first one names no currency while another one names a foreign one: a person says it, nothing is saved before.
    assert view.plan.block_reason == "Say in which currency the prices without a sign are."
    view = change(imports, view, order={"currency": "EUR"})
    assert view.plan.saves.lost_prices == {"USD": 1} and view.plan.block_reason.startswith("1 price is in USD. Enter the rate")
    with pytest.raises(ConflictError):
        save(imports, view)
    save(imports, change(imports, view, order={"rates": {"USD": "0.9"}}))
    assert {(e.storage_location, e.purchase_price) for e in there(imports)} == {("Box", 1.5), (None, 2.7), (None, 2.5)}


def test_prices_without_a_sign_become_what_a_person_says(imports):
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,,1.50\nLonely Knight,TLK-EN004,1,,,€2.50\nLonely Knight,TLK-EN004,1,,Box,$3.00\n")
    view = change(imports, view, order={"currency": "USD", "rates": {"USD": "0.5"}})
    save(imports, view)
    assert sorted(e.purchase_price for e in there(imports) if e.purchase_price) == [0.75, 1.5, 2.5]


def test_a_missing_rate_is_asked_for_also_in_a_table_and_in_an_order(imports):
    shop = "Product Name,Set Name,Number,Rarity,Add to Quantity,Price\nLonely Knight,Test Knights,TLK-EN004,Rare,1,1.20\n"
    view = read(imports, shop)
    assert view.draft.csv.preset == "tcgplayer" and view.plan.saves.lost_prices == {"USD": 1}
    assert "1 price is in USD" in view.plan.block_reason
    view = change(imports, view, options={"without_prices": True})  # said by a person
    assert view.plan.block_reason is None and view.plan.saves.lost_prices == {"USD": 1}
    order = read(imports, SMALL_ORDER.format(n=1).replace("EUR", "USD"))
    assert "1 price is in USD" in order.plan.block_reason
    assert change(imports, order, order={"fx_rate": "0.9"}).plan.block_reason is None


def test_a_rate_that_was_entered_is_not_forgotten(imports):
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,Box,1.50\n")
    view = change(imports, view, order={"currency": "USD", "fx_rate": "0.5"})
    view = change(imports, view, order={"currency": "GBP"})
    assert view.draft.order.fx_rate is None and view.draft.order.rates == {"USD": "0.5"}
    view = change(imports, view, order={"currency": "USD"})
    assert view.draft.order.fx_rate == "0.5"


def test_leaving_prices_empty_is_said_about_one_currency(imports):
    view = change(imports, read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,Box,1.50\n"), order={"currency": "USD"})
    view = change(imports, view, options={"without_prices": True})
    assert view.plan.block_reason is None
    view = change(imports, view, order={"currency": "GBP"})
    assert not view.draft.options.without_prices and view.plan.block_reason


def test_a_purchase_has_one_currency(imports):
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,,€1.50\nLonely Knight,TLK-EN004,1,,,$2.50\n")
    view = change(imports, view, options={"record_purchase": True}, order={"date": "2026-11-03", "rates": {"USD": "0.9", "EUR": "1"}})
    assert "a purchase has one" in view.plan.block_reason and view.plan.money.other_currency_rows == 1


# --------------------------------------------------------------------------- only prices and dates


def test_prices_reach_the_copies_in_every_storage(imports):
    with_entries(imports, {"quantity": 2, "storage_location": "Binder"}, {"quantity": 1, "storage_location": "Box"}, {"quantity": 1})
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,,2.00\n", mode="prices_only")
    assert (view.plan.rows[0].reason, view.plan.saves.prices) == ("Sets the price of 4 copies.", 3)
    save(imports, view)
    assert [e.purchase_price for e in there(imports)] == [2.0, 2.0, 2.0]
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,Box,5.00\n", mode="prices_only", overwrite_prices=True)
    save(imports, view)
    assert [(e.storage_location, e.purchase_price) for e in there(imports)] == [("Binder", 2.0), ("Box", 5.0), (None, 2.0)]


def totals(imports):
    whole = ResultsService(imports.ledger, imports.store).results().totals
    return whole.copies.get("copies_held", 0), whole.money["held_cost"] or 0


@pytest.mark.parametrize("deleted", [False, True])
def test_a_collection_made_or_deleted_at_the_same_moment_does_not_stop_the_save(imports, monkeypatch, deleted):
    """It was named as one that cannot be read, so the plan was another one for a moment and the save was refused."""
    with_entries(imports, {"quantity": 2, "storage_location": "Binder"})
    view = read(imports, SMALL_ORDER.format(n=2), mode="prices_only")
    if deleted:
        imports.store.save_collection(Collection(name="Other"), "Other.json")
    real, seen = ResultsService._read, []

    def slow(self, name, mark):
        found = real(self, name, mark)
        if not seen:
            seen.append(name)
            if deleted:
                os.remove(os.path.join(self.store.data_dir, "Other.json"))
            else:
                imports.store.save_collection(Collection(name="Other"), "Other.json")
        return found

    monkeypatch.setattr(ResultsService, "_read", slow)
    imports._owned_copies = ResultsService(imports.ledger, imports.store).owned_copies  # has read nothing yet
    save(imports, view)
    assert seen and there(imports)[0].purchase_price is not None


def test_a_collection_renamed_while_the_others_are_read_is_counted(imports, monkeypatch):
    with_entries(imports, {"quantity": 2, "storage_location": "Binder"})
    results, real, seen = ResultsService(imports.ledger, imports.store), ResultsService._read, []
    (file,) = imports.store.list_collections()

    def slow(self, name, mark):
        if not seen:
            seen.append(name)
            os.rename(os.path.join(self.store.data_dir, name), os.path.join(self.store.data_dir, "Renamed.json"))
        return real(self, name, mark)

    monkeypatch.setattr(ResultsService, "_read", slow)
    assert sum(copies for _, copies in results.owned_copies()) == 2 and seen == [file]


def test_an_order_pays_for_the_copies_that_are_there(imports):
    with_entries(imports, {"quantity": 1, "storage_location": "Binder"}, {"quantity": 3, "storage_location": "Box"})
    held, cost = totals(imports)
    before = there(imports)
    view = read(imports, SMALL_ORDER.format(n=2), mode="prices_only")
    assert view.draft.options.record_purchase and view.plan.block_reason is None
    assert (view.plan.rows[0].reason, view.plan.saves.copies) == (
        "Sets the price of 2 copies and the date of 1 copy. The others get no date: equal copies in one place share one.", 0)
    done = save(imports, view)
    assert [(e.quantity, e.purchase_price, e.priced_quantity, e.purchase_date) for e in there(imports)] == [
        (1, 3.0, None, "2026-11-03"), (3, 3.0, 1, None)]
    assert (held, cost) == (4, 0) and totals(imports) == (4, 700)  # the same copies; two at 3.00 with 1.00 postage
    # A second import of the same order is refused.
    again = read(imports, SMALL_ORDER.format(n=2), mode="prices_only")
    assert "already" in again.plan.rows[0].reason or "already recorded" in again.plan.block_reason
    imports.world.operations.undo(done.operation_id)
    assert values(there(imports)) == values(before) and totals(imports) == (4, 0) and not list(imports.ledger.lots())


def test_an_order_of_one_copy_dates_no_other(imports):
    """Seven copies with prices by hand and no dates: which one was bought is not known, so none gets the day."""
    stacks = [dict(quantity=n, storage_location=name, purchase_price=2.0) for n, name in ((3, "Box"), (2, "Binder"), (2, None))]
    with_entries(imports, *stacks)
    view = read(imports, SMALL_ORDER.format(n=1), mode="prices_only")
    assert view.plan.rows[0].reason == "A price is recorded already and is kept. No date: equal copies in one place share one."
    save(imports, view)
    assert [e.purchase_date for e in there(imports)] == [None] * 3
    with_entries(imports, *[{**one, "purchase_price": None} for one in stacks])
    save(imports, read(imports, SMALL_ORDER.format(n=1).replace("9200001", "9200002"), mode="prices_only"))
    assert [(e.purchase_date, e.priced_quantity) for e in there(imports)] == [(None, 1), (None, None), (None, None)]


def test_an_order_of_all_copies_dates_all(imports):
    with_entries(imports, *(dict(quantity=n, storage_location=name, purchase_price=2.0) for n, name in ((3, "Box"), (2, "Binder"), (2, None))))
    view = read(imports, SMALL_ORDER.format(n=7), mode="prices_only")
    assert view.plan.rows[0].reason == "Sets the date of 7 copies."
    save(imports, view)
    assert {e.purchase_date for e in there(imports)} == {"2026-11-03"}


def test_two_lines_say_what_each_of_them_set(imports):
    with_entries(imports, {"quantity": 2, "storage_location": "Box"})
    lines = "\n".join(f"{n} Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR" for n in (1, 2))
    view = read(imports, SMALL_ORDER.replace("{n} Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR", lines), mode="prices_only")
    first, second = (row.reason for row in view.plan.rows[:2])
    assert "price of 1 copy" in first and "price of 1 copy" in second or "price and date of 1 copy" in second, (first, second)


def test_no_copy_is_paid_for_twice(imports):
    dragon = {"kind": "card", "game": "yugioh", "key": "1001/v1001-0", "label": "Test Dragon"}
    imports.ledger.record(tx("adjust", {"item": dragon, "quantity": 3, "reason": "opening_balance", "amount": "9.00"}))
    view = read(imports, SMALL_ORDER.format(n=2), mode="prices_only")
    assert view.plan.rows[0].status == "needs_decision" and "recorded already" in view.plan.rows[0].reason and view.plan.block_reason
    assert read(imports, SMALL_ORDER.format(n=1).replace("9200001", "9200002"), mode="prices_only").plan.block_reason is None  # one of four is free


def test_an_order_of_more_copies_than_there_are_says_so(imports):
    view = read(imports, SMALL_ORDER.format(n=5), mode="prices_only")
    assert view.plan.rows[0].reason == "4 of 5 copies found. Sets the price and date of 4 copies in Box."
    save(imports, view)
    [lot] = imports.ledger.lots()
    assert lot.quantity == 5 and sum(e.quantity for e in there(imports)) == 4


def test_a_new_price_for_the_whole_stack_is_said_before_saving(imports):
    with_entries(imports, {"quantity": 3, "storage_location": "Box", "purchase_price": 1.0}, {"quantity": 1}, {"quantity": 2, "storage_location": "Binder", "purchase_price": 3.0})
    view = read(imports, SMALL_ORDER.format(n=1), mode="prices_only")
    assert view.plan.saves.new_prices == 1  # only the copy without a price
    view = change(imports, view, options={"overwrite_prices": True})
    assert view.plan.saves.new_prices == 1  # a purchase of one copy changes no more than one
    view = change(imports, view, options={"record_purchase": False})
    assert view.plan.saves.new_prices == 4  # the two at 3.00 cost that already
    save(imports, view)
    assert [e.purchase_price for e in there(imports)] == [3.0, 3.0, 3.0]


# --------------------------------------------------------------------------- the price history


def paid(service):
    return sorted((s["source"], s["price_type"], p["t"], p["p"], p["x"]["quantity"]) for s in service._history().series().values()
                  if s["price_type"] == "purchase" for p in s["points"])


@pytest.mark.parametrize("mode", ["add", "prices_only"])
def test_what_was_paid_is_in_the_price_history_and_is_no_market_price(imports, mode):
    history, item = imports._history(), CardRef(1001, "TDE-EN001", "Ultra Rare", 1001, "v1001-0")
    history.add_points([{"subject": {"kind": "variant", "card_id": 1001, "variant_id": "v1001-0"}, "source": "manual", "price_type": "market",
                         "currency": "EUR", "price": 8, "observed_at": "2026-11-01"}])
    market = PriceBook(PriceArchive(imports.directory + "-archive"), SourceStore(imports.directory + "-sources"), lambda: history,
                          today=lambda: date(2026, 11, 20), sealed_number=lambda name: 0)

    def worth():
        return market.values([item])[0].raw, history.market_view(), history.card_market_view(), [e.market_value or None for e in there(imports)][:1]

    before = worth()
    assert before[0] == 8
    done = save(imports, read(imports, SMALL_ORDER.format(n=2), mode=mode))
    assert paid(imports) == [("cardmarket-purchase", "purchase", "2026-11-03", 3.0, 2)]
    assert worth() == before
    [purchase] = imports.ledger.list()
    assert [one["point"]["x"]["order_id"] for one in history.order_points(purchase.id)] == [purchase.id]
    imports.world.operations.undo(done.operation_id)
    assert paid(imports) == [] and worth() == before


def test_two_purchases_of_one_day_are_two_prices(imports):
    def bought(number, price, **options):
        return save(imports, read(imports, SMALL_ORDER.format(n=1).replace("9200001", number).replace("3,00", price), **options)).operation_id

    first, second = bought("9200001", "3,00"), bought("9200002", "5,00")
    assert [p[3] for p in paid(imports)] == [3.0, 5.0]
    imports.world.operations.undo(second)
    assert [p[3] for p in paid(imports)] == [3.0]
    second = bought("9200003", "6,00", default_storage="Box")  # another stack, so either can be undone first
    imports.world.operations.undo(first)
    assert [p[3] for p in paid(imports)] == [6.0]
    imports.world.operations.undo(second)
    assert paid(imports) == []


def test_two_lines_of_one_order_are_two_prices(imports):
    lines = "1 Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR\n1 Test Dragon 001 EN NM TDE UR First Edition 4,00 EUR"
    done = save(imports, read(imports, SMALL_ORDER.replace("{n} Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR", lines)))
    assert [p[3] for p in paid(imports)] == [3.0, 4.0]
    imports.world.operations.undo(done.operation_id)
    assert paid(imports) == []


def test_a_damaged_price_history_does_not_stop_the_import(imports):
    view = read(imports, SMALL_ORDER.format(n=1))
    with open(imports._history().path, "w") as file:
        file.write("{damaged")
    done = save(imports, view)
    assert sum(e.quantity for e in there(imports)) == 5 and len(imports.ledger.list()) == 1
    assert any("price history" in text for text in done.result["warnings"])


def test_deleting_the_purchase_alone_takes_its_prices_along(imports, tmp_path, monkeypatch):
    save(imports, read(imports, SMALL_ORDER.format(n=1)))
    [purchase] = imports.ledger.list()
    monkeypatch.setattr(purchase_import.operations, "operations", imports.world.operations)
    delete_order_with_cards(PurchasesService(str(tmp_path / "purchases"), imports.ledger), purchase.id, remove_cards=False, history=imports._history())
    assert paid(imports) == [] and sum(e.quantity for e in there(imports)) == 5


def test_deleting_the_second_purchase_leaves_the_price_of_the_first(imports, tmp_path, monkeypatch):
    save(imports, read(imports, SMALL_ORDER.format(n=1)))
    save(imports, read(imports, SMALL_ORDER.format(n=1).replace("9200001", "9200002").replace("3,00", "5,00")))
    second = next(one for one in imports.ledger.list() if one.reference == "9200002")
    monkeypatch.setattr(purchase_import.operations, "operations", imports.world.operations)
    delete_order_with_cards(PurchasesService(str(tmp_path / "purchases"), imports.ledger), second.id, remove_cards=False, history=imports._history())
    assert [p[3] for p in paid(imports)] == [3.0]


def test_a_table_without_a_purchase_leaves_the_price_history_alone(imports):
    save(imports, read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,,2.00\n"))
    assert paid(imports) == []


def test_storages_the_file_does_not_name_are_counted_and_stay(imports):
    with_entries(imports, {"quantity": 2, "storage_location": "Binder"}, {"quantity": 1, "storage_location": "Box"})
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,Box,2.00\n", mode="replace")
    assert view.plan.saves.kept_storages == 1
    save(imports, view)
    assert [s.name for s in imports.store.load_collection("main.json").storage_definitions] == ["Box", "Binder"]
    assert [e.storage_location for e in there(imports)] == ["Box"]


# --------------------------------------------------------------------------- a backup is complete


STACKS = [
    dict(quantity=3, storage_location="Binder", storage_position="P1-S2", purchase_price=3.3333333333, priced_quantity=1, market_value=70.0,
         purchase_date="2020-05-05", scanned_at="2026-01-02T03:04:05Z"),
    dict(quantity=1, storage_location="Binder", storage_position="P9-S9", purchase_price=55.0, purchase_date="2021-01-01", market_value=None),
    dict(quantity=2, condition="Good", market_value=1.25)]


def values(entries):
    return sorted((json.dumps({**e.model_dump(mode="json"), "market_value": e.market_value or None}, sort_keys=True) for e in entries))


@pytest.mark.parametrize("start", [
    [], [dict(quantity=3, storage_location="Binder", purchase_price=1.0, purchase_date="2026-01-01")],
    [dict(one, purchase_price=1.0, priced_quantity=None, purchase_date="2026-01-01", market_value=2.0) for one in STACKS],
    [dict(quantity=9, storage_location="Box", purchase_price=4.0), *STACKS]])
def test_a_backup_brings_back_exactly_what_is_in_it(imports, start):
    with_entries(imports, *STACKS)
    wanted, backup = values(there(imports)), exported(imports)
    if start:
        with_entries(imports, *start)
    else:
        imports.store.save_collection(Collection(name="Main"), "main.json")
    before = values(there(imports))
    view = read(imports, backup, "backup.json", mode="replace")
    assert view.plan.block_reason is None
    done = save(imports, view)
    assert values(there(imports)) == wanted
    assert read(imports, backup, "backup.json", mode="replace").plan.block_reason == "There is nothing to save."
    imports.world.operations.undo(done.operation_id)
    assert values(there(imports)) == before


def test_a_backup_added_to_an_empty_collection_keeps_unpriced_copies_unpriced(imports):
    with_entries(imports, *STACKS)
    wanted, backup = values(there(imports)), exported(imports)
    imports.store.save_collection(Collection(name="Main"), "main.json")
    save(imports, read(imports, backup, "backup.json"))
    assert values(there(imports)) == wanted


def test_values_that_differ_are_shown(imports):
    with_entries(imports, STACKS[1])
    backup = exported(imports)
    change_stack(imports, purchase_price=1.0)
    view = read(imports, backup, "backup.json", mode="replace")
    card = view.plan.rows[-1]
    assert (card.status, card.reason, view.plan.saves.prices, view.plan.saves.removed) == ("changes", "Price as in the file.", 1, 0)


def test_a_table_replaces_only_what_it_knows(imports):
    with_entries(imports, dict(quantity=3, storage_location="Box", storage_position="A1", purchase_price=2.0, market_value=9.0, purchase_date="2024-01-01"))
    save(imports, read(imports, "name,set_code,quantity,edition,storage\nTest Dragon,TDE-EN001,2,1st,Box\n", mode="replace"))
    [entry] = there(imports)
    assert (entry.quantity, entry.purchase_price, entry.market_value, entry.purchase_date, entry.storage_position) == (2, 2.0, 9.0, "2024-01-01", "A1")
    # A price that can be read in two ways does not take the known one away.
    save(imports, read(imports, HEAD + "Test Dragon,TDE-EN001,3,1st,Box,1.500\n", mode="replace"))
    assert (there(imports)[0].quantity, there(imports)[0].purchase_price, there(imports)[0].priced_quantity) == (3, 2.0, 2)


def test_a_price_that_only_one_of_two_rows_has_is_not_called_unsaid(imports):
    with_entries(imports, dict(quantity=3, storage_location="Box", purchase_price=5.1))
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,2,1st,Box,3.00\nTest Dragon,TDE-EN001,1,1st,Box,\n", mode="replace")
    assert {row.reason for row in view.plan.rows} == {"Not every row has a price, so the old one is kept. 2 rows together."}


def test_an_empty_field_of_a_table_keeps_what_is_there_and_says_so(imports):
    with_entries(imports, dict(quantity=3, storage_location="Box", purchase_price=2.0, purchase_date="2024-01-01"))
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,3,1st,Box,\n", mode="replace")
    assert view.plan.rows[0].reason == "Price not said, so kept."
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,4,1st,Box,\n", mode="replace")
    assert view.plan.rows[0].reason == "3 becomes 4 in Box. Price not said, so kept."
    save(imports, view)
    assert (there(imports)[0].quantity, there(imports)[0].purchase_price, there(imports)[0].purchase_date) == (4, 2.0, "2024-01-01")
    # Only the program's own backup says "none" with an empty field.
    data = json.loads(exported(imports))
    data["cards"][0]["variants"][0]["entries"][0]["purchase_price"] = None
    save(imports, read(imports, json.dumps(data), "backup.json", mode="replace"))
    assert there(imports)[0].purchase_price is None


def test_a_new_number_does_not_hide_a_new_price(imports):
    with_entries(imports, dict(quantity=5, storage_location="Box", purchase_price=2.0))
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,3,1st,Box,4.00\n", mode="replace")
    assert (view.plan.rows[0].reason, view.plan.saves.prices) == ("5 becomes 3 in Box. Price as in the file.", 1)
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,3,1st,Box,2.00\n", mode="replace")
    assert (view.plan.rows[0].reason, view.plan.saves.prices) == ("5 becomes 3 in Box.", 0)


def test_copies_with_a_price_can_be_a_column(imports):
    imports.store.save_collection(Collection(name="Main"), "main.json")
    view = read(imports, "name,set_code,quantity,price,priced_quantity\nLonely Knight,TLK-EN004,3,10.00,1\n")
    save(imports, view)
    [entry] = there(imports)
    assert (entry.quantity, entry.purchase_price, entry.priced_quantity) == (3, 10.0, 1)


# --------------------------------------------------------------------------- smaller things


def test_open_rows_as_a_file_can_be_imported_again(imports):
    text = HEAD + 'Test Dragon,TDE-EN001,1,1st,Box,"1,50"\n"Nobody, the First",ZZZ-EN999,2,,,"2,50"\nLonely Knight,TLK-EN004,x,,,"3,50"\n'
    view = read(imports, text, "cards.csv")
    name, open_text = imports.open_rows(view.draft.id)
    assert name == "cards-open.csv" and open_text.splitlines()[0] == "name,set_code,quantity,edition,storage,price,Line,What is open"
    again = read(imports, open_text.replace("Nobody, the First", "Lonely Knight").replace("ZZZ-EN999", "TLK-EN004").replace(",x,", ",4,"), name)
    assert [(p.status, p.row.quantity, p.row.unit_amount) for p in again.plan.rows] == [("new", 2, 250), ("adds_to_existing", 4, 350)]
    view = read(imports, "3 Nobody Knows\n1 Lonely Knight\n", "list.txt")
    name, open_text = imports.open_rows(view.draft.id)
    assert [row.source_text for row in read(imports, open_text, name).draft.rows] == [p.row.source_text for p in view.plan.rows if p.status in ("needs_decision", "unread")]


def test_the_same_file_again_is_named_while_it_is_saved(imports):
    text = HEAD + "Lonely Knight,TLK-EN004,1,,Box,1.00\n"
    first = read(imports, text)
    assert first.earlier is None
    done = save(imports, first)
    second = read(imports, text)
    assert (second.earlier.id, bool(second.earlier.operation_id)) == (first.draft.id, True)
    imports.world.operations.undo(done.operation_id)
    assert not imports.get(second.draft.id).earlier.operation_id


def test_a_list_made_meanwhile_does_not_lose_a_new_import(imports):
    view = read(imports, HEAD + "Test Dragon,TDE-EN001,1,1st,Box,1.50\n")
    imports._heads = {}  # what another request leaves behind that began its list before this import was there
    assert [head.id for head in imports.list()] == [view.draft.id] and imports.get(view.draft.id).earlier is None


def test_what_was_entered_is_no_open_question_any_more(imports):
    view = read(imports, "name,set_code,quantity,price,date\nLonely Knight,TLK-EN004,,1.500,03/11/2026\n")
    assert len(view.draft.rows[0].notes) == 3 and "1 is assumed" in view.draft.rows[0].notes[-1]
    view = fix(imports, view, 1, unit_amount="1.50", purchase_date="2026-11-03")
    [plan] = imports.rows(view.draft.id, RowFilter(noted=True)).rows
    from src.services.import_drafts.service import open_notes

    assert open_notes(plan.row) == ["The number of copies is empty; 1 is assumed."] and plan.row.purchase_date == "2026-11-03"


def test_a_spreadsheet_is_named(imports):
    from src.services.import_drafts.service import UnreadableSource

    for content, name in ((b"PK\x03\x04rest", "cards.xlsx"), (b"PK\x03\x04rest", ""), (b"\xd0\xcf\x11\xe0rest", "old.xls")):
        with pytest.raises(UnreadableSource, match="save it as CSV"):
            read(imports, content, name)


def test_over_http(imports, api):  # noqa: F811
    text = HEAD + "Test Dragon,TDE-EN001,1,1st,Box,1.50\nLonely Knight,TLK-EN004,1,,,$2.50\nNobody,ZZZ-EN999,2,,,$1.00\n"
    path = f"/imports/{ok(api('POST', '/imports', {'text': text, 'filename': 'cards.csv', 'options': {'collection': 'main.json'}}), 201)['id']}"
    draft = ok(api("PATCH", path, {"order": {"currency": "EUR"}}))
    assert draft["saves"]["lost_prices"] == {"USD": 1} and draft["order"]["unclear"] == [] and draft["earlier"] is None
    assert [(r["unit_amount"], r["currency"]) for r in ok(api("GET", f"{path}/rows"))["rows"]] == [("1.50", "EUR"), ("2.50", "USD"), ("1.00", "USD")]
    draft = ok(api("PATCH", path, {"order": {"rates": {"USD": "0.92"}}}))
    assert (draft["order"]["rates"], draft["block_reason"]) == ({"USD": "0.92"}, None)
    file = ok(api("GET", f"{path}/open-rows"))
    assert file["filename"] == "cards-open.csv" and "Nobody" in file["text"]
