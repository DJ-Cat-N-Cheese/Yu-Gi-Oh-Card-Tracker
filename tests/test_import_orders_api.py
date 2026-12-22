"""What the older import page promised for orders, against ``POST /imports``. Shop, cards and prices are invented."""

import pytest

from src.services import operations as operations_module
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import change_stack, imports  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401

ORDER = """Order #{number}
Seller: Fictional Cards
Paid on: {day}
Yugioh Singles:
2 Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR
1 Lonely Knight 004 EN NM TLK R 0,70 EUR
Article Value: 6,70 EUR
Shipping: 1,30 EUR
Total: 8,00 EUR
"""


@pytest.fixture(autouse=True)
def no_timer(monkeypatch):
    monkeypatch.setattr(operations_module, "RETRY_SECONDS", 3600.0)


def made(api, number="9200001", day="03.11.2026", **options):  # noqa: F811
    path = f"/imports/{ok(api('POST', '/imports', {'text': ORDER.format(number=number, day=day)}), 201)['id']}"
    return path, ok(api("PATCH", path, {"options": {"collection": "main.json", **options}}))


def saved(api, path, status=200):  # noqa: F811
    draft = ok(api("GET", path))
    answer = api("POST", f"{path}/commit", {"revision": draft["revision"], "base": draft["base"]})
    assert answer.status_code == status, answer.text
    return answer.json()


def stacks(imports):  # noqa: F811
    return {(card.card_id, entry.storage_location): (entry.quantity, entry.purchase_price, entry.purchase_date)
            for card in imports.store.load_collection("main.json").cards for v in card.variants for entry in v.entries}


def purchases(imports):  # noqa: F811
    return [lot for lot in imports.ledger.lots()]


OWNED = {(1001, "Box"): (4, None, None)}
NEW = {(1001, None): (2, 3.0, "2026-11-03"), (1004, None): (1, 0.7, "2026-11-03")}


def test_an_order_is_added_with_price_and_day_and_undone_without_touching_later_cards(imports, api):  # noqa: F811
    path, draft = made(api, record_purchase=True)
    assert draft["block_reason"] is None
    done = saved(api, path)
    assert stacks(imports) == {**OWNED, **NEW} and len(purchases(imports)) == 2
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert stacks(imports) == OWNED and purchases(imports) == []
    # The same cards again, without a purchase. The first undo, sent again, does not take them.
    path, _ = made(api, record_purchase=False)
    saved(api, path)
    before = stacks(imports)
    assert api("POST", "/undo", {"operation_id": done["operation_id"]}).status_code == 409
    assert stacks(imports) == before and before[1004, None][0] == 1


def test_only_empty_prices_and_dates_are_filled_in(imports, api):  # noqa: F811
    path, _ = made(api, record_purchase=False, default_storage="Box")
    saved(api, path)
    change_stack(imports, card=0, purchase_price=25.0, priced_quantity=None, purchase_date="2025-01-05")
    change_stack(imports, card=1, purchase_price=0.0, purchase_date=None)
    path, draft = made(api, mode="prices_only", record_purchase=False, default_storage="Box")
    assert (draft["saves"]["prices"], draft["saves"]["copies"]) == (1, 0)
    saved(api, path)
    assert stacks(imports) == {(1001, "Box"): (6, 25.0, "2025-01-05"), (1004, "Box"): (1, 0.7, "2026-11-03")}

    path, draft = made(api, "9200002", "04.11.2026", mode="prices_only", record_purchase=False, default_storage="Box", overwrite_prices=True)
    assert draft["saves"]["prices"] == 2
    done = saved(api, path)
    assert stacks(imports) == {(1001, "Box"): (6, 3.0, "2026-11-04"), (1004, "Box"): (1, 0.7, "2026-11-04")}
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert stacks(imports)[1001, "Box"] == (6, 25.0, "2025-01-05")


def test_a_missing_day_is_filled_in_beside_a_price_that_is_kept(imports, api):  # noqa: F811
    change_stack(imports, purchase_price=25.0)
    path, _ = made(api, mode="prices_only", record_purchase=False, default_storage="Box")
    row = ok(api("GET", f"{path}/rows"))["rows"][0]
    assert (row["status"], row["reason"]) == ("changes", "Sets the date of 4 copies in Box.")
    saved(api, path)
    assert stacks(imports) == {(1001, "Box"): (4, 25.0, "2026-11-03")}


def test_a_purchase_needs_its_day(imports, api):  # noqa: F811
    path, _ = made(api, record_purchase=True)
    draft = ok(api("PATCH", path, {"order": {"date": None}}))
    assert draft["block_reason"] == "Enter the date of the purchase."
    assert api("POST", f"{path}/commit", {"revision": draft["revision"], "base": draft["base"]}).status_code in (409, 422)
    assert stacks(imports) == OWNED and purchases(imports) == []


def test_a_save_or_an_undo_that_fails_changes_nothing(imports, api, monkeypatch):  # noqa: F811
    path, _ = made(api, record_purchase=True)
    draft = ok(api("GET", path))
    body = {"revision": draft["revision"], "base": draft["base"]}
    real = imports.store._atomic_write_text

    def full(target, *args, **kwargs):
        if "main.json" in str(target):
            raise OSError(28, "No space left on device")
        return real(target, *args, **kwargs)

    monkeypatch.setattr(imports.store, "_atomic_write_text", full)
    assert api("POST", f"{path}/commit", body).status_code >= 500
    assert stacks(imports) == OWNED and purchases(imports) == []
    monkeypatch.setattr(imports.store, "_atomic_write_text", real)
    done = saved(api, path)
    assert stacks(imports) == {**OWNED, **NEW}
    monkeypatch.setattr(imports.store, "_atomic_write_text", full)
    assert api("POST", "/undo", {"operation_id": done["operation_id"]}).status_code >= 500
    assert stacks(imports) == {**OWNED, **NEW} and len(purchases(imports)) == 2
    monkeypatch.setattr(imports.store, "_atomic_write_text", real)
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert stacks(imports) == OWNED and purchases(imports) == []


def test_one_row_is_read_with_its_revision(imports, api):  # noqa: F811
    path, draft = made(api)
    row = ok(api("GET", f"{path}/rows"))["rows"][0]
    assert ok(api("GET", f"{path}/rows/{row['id']}")) == {"revision": draft["revision"], "row": row}
    ok(api("PATCH", f"{path}/rows/{row['id']}", {"quantity": 7}))
    assert ok(api("GET", f"{path}/rows/{row['id']}"))["revision"] == draft["revision"] + 1
    assert api("PATCH", f"{path}/rows/{row['id']}", {"condition": "Good"}, revision=draft["revision"]).status_code == 409
    assert api("GET", f"{path}/rows/999").status_code == 404
