"""What the seller changed is said before the order is saved: in the preview of its import. Every order here is invented."""

import pytest

from src.api import common
from src.services.changed_orders import OrderChanges
from src.services.ledger.service import ORDER_CHANGES
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import api, imports, read  # noqa: F401
from tests.test_ledger_api import ok
from tests.test_old_orders import service  # noqa: F401
from tests.test_order_changes import DAY, KNIGHT, ORDER, change, detail, save, stacks


@pytest.fixture
def draft(service, imports, monkeypatch):  # noqa: F811
    monkeypatch.setattr(common, "persistence_manager", lambda: imports.store)
    return read(imports, ORDER, record_purchase=True, collection="main.json", default_storage="New").draft.id


def row(api, draft, number, status=200, **data):  # noqa: F811
    return ok(api("PATCH", f"/imports/{draft}/rows/{number}", data), status)


def rows(api, draft):  # noqa: F811
    return ok(api("GET", f"/imports/{draft}/rows", scope="read"))["rows"]


def amounts(api, draft, *found, status=200):  # noqa: F811
    return ok(api("PATCH", f"/imports/{draft}", {"order": {"amounts": list(found)}}), status)


def commit(api, draft):  # noqa: F811
    seen = ok(api("GET", f"/imports/{draft}", scope="read"))
    assert seen["block_reason"] is None
    ok(api("POST", f"/imports/{draft}/commit", {"revision": seen["revision"], "base": seen["base"]}))
    return ok(api("GET", "/money/entries", scope="read", type="buy"))["entries"][0]["id"]


def test_everything_a_seller_can_write_is_saved_with_the_order(imports, draft, api):  # noqa: F811
    done = row(api, draft, 1, sent="changed", quantity=1, language="DE", note="German instead of English")
    parts = rows(api, draft)
    assert [(one["quantity"], one["language"], one["printing"]["set_code"], one["was"] and one["was"]["language"]) for one in parts] == [
        (1, "EN", "TDE-EN001", None), (1, "DE", "TDE-DE001", "EN"), (2, "EN", "TLK-EN004", None)]
    assert done["draft"]["order"]["adds_up"] is True and done["draft"]["money"]["total"] == "9.75"
    knight = parts[2]["id"]
    row(api, draft, knight, sent="replaced", quantity=1, printing={"card_id": 1002, "variant_id": "v1002-0"}, unit_amount="0.75", note="No Knight left")
    row(api, draft, knight, not_sent=1, refunded="1.05", refunded_on=DAY, note="Not available")
    gift = ok(api("POST", f"/imports/{draft}/rows", {"printing": {"card_id": 1002, "variant_id": "v1002-2"}, "unit_amount": "0", "note": "Gift"}), 201)["row"]
    assert gift["added"] and gift["condition"] == "Near Mint"
    seen = amounts(api, draft, {"kind": "tip", "amount": "1.00", "date": DAY}, {"kind": "refund", "amount": "2.00", "date": "2026-11-20", "note": "Bent"})
    money = seen["money"]
    assert (money["ordered_total"], money["total"], money["refunded"], money["paid"]) == ("9.75", "10.45", "3.05", "7.40")
    assert seen["order"]["adds_up"] is True and seen["warnings"] == []

    entry = detail(api, commit(api, draft))
    assert (entry["original_total"], entry["known"], entry["refunded"]) == ("9.75", "10.45", "3.05")
    assert [(one["kind"], one["quantity"], one["note"]) for line in entry["line_list"] for one in line["changes"]] == [
        ("changed", 1, "German instead of English"), ("replaced", 1, "No Knight left"), ("added", 1, "Gift")]
    assert [(one["reason"], one["date"], one["note"]) for line in entry["line_list"] for one in line["gone"] if one["reason"] == "not_sent"] == [("not_sent", DAY, "Not available")]
    there = stacks(imports)
    assert there["TDE-DE001", "DE", "Near Mint", True, "New"][0] == 1 and KNIGHT not in there
    [seller] = [one for one in ok(api("GET", "/money/sellers", scope="read"))["sellers"] if one["name"] == "Kartenhaus Nord"]
    assert seller["not_received"] == 2
    again = read(imports, ORDER, record_purchase=True, collection="main.json")
    assert again.plan.duplicate_of == entry["id"] and again.plan.block_reason
    ok(api("DELETE", f"/purchases/{entry['id']}", remove_cards=False, release_sales=True))
    assert imports.ledger.records(ORDER_CHANGES, OrderChanges) == {}


def test_a_saved_order_goes_on_from_what_was_said_in_the_preview(imports, draft, api):  # noqa: F811
    row(api, draft, 1, sent="changed", language="DE")
    amounts(api, draft, {"kind": "other", "amount": "-0.50", "note": "Agreed"})
    order = commit(api, draft)
    preview, done = change(api, {"do": "tip", "amount": "1"})
    assert (preview["original_total"], preview["total_before"], preview["total"]) == ("9.75", "9.25", "10.25")
    assert [one["kind"] for line in done["entry"]["line_list"] for one in line["changes"]] == ["changed"] and detail(api, order)["original_total"] == "9.75"


def test_a_line_read_wrongly_is_a_correction_and_one_can_go_back(imports, draft, api):  # noqa: F811
    assert row(api, draft, 1, language="DE")["row"]["was"] is None
    assert row(api, draft, 1, reset=True)["row"]["edited"] == []
    assert row(api, draft, 1, sent="replaced", printing={"card_id": 1002, "variant_id": "v1002-0"})["row"]["was"]["name"] == "Test Dragon"
    back = row(api, draft, 1, reset=True)["row"]
    assert back["was"] is None and back["printing"]["card_id"] == 1001 and back["note"] == ""
    assert row(api, draft, 1, sent="changed", language="EN")["row"]["was"] is None  # nothing is different
    assert imports.ledger.records(ORDER_CHANGES, OrderChanges) == {}


def test_only_what_was_added_can_be_removed(draft, api):  # noqa: F811
    sleeves = ok(api("POST", f"/imports/{draft}/rows", {"kind": "accessory", "name": "Sleeves"}), 201)["row"]
    assert sleeves["added"] and sleeves["unit_amount"] is None
    assert ok(api("DELETE", f"/imports/{draft}/rows/{sleeves['id']}"))["rows"] == 2
    ok(api("DELETE", f"/imports/{draft}/rows/1"), 409)
    dice = ok(api("POST", f"/imports/{draft}/rows", {"kind": "accessory", "name": "Dice", "unit_amount": "3"}), 201)
    assert dice["draft"]["money"]["total"] == "12.75"
    assert row(api, draft, dice["row"]["id"], exclude=True)["draft"]["money"]["total"] == "9.75"
    ok(api("POST", f"/imports/{draft}/rows", {"kind": "card"}), 422)


def test_what_does_not_add_up_waits(draft, api):  # noqa: F811
    row(api, draft, 1, 422, sent="changed", quantity=3, language="DE")
    row(api, draft, 1, 422, sent="changed", reset=True)
    amounts(api, draft, {"kind": "refund", "amount": "-1"}, status=422)
    amounts(api, draft, {"kind": "tip", "amount": "0"}, status=422)
    amounts(api, draft, {"kind": "tip", "amount": "1", "date": "2090-01-01"}, status=422)
    row(api, draft, 1, 422, refunded="1", refunded_on="2090-01-01")
    assert "More money" in amounts(api, draft, {"kind": "refund", "amount": "20"})["block_reason"]
    assert "before the day" in amounts(api, draft, {"kind": "tip", "amount": "1", "date": "2026-11-01"})["block_reason"]
    ok(api("POST", f"/imports/{draft}/rows", {"kind": "accessory", "name": "Sleeves"}), 201)
    assert "missing prices" in amounts(api, draft, {"kind": "refund", "amount": "1"})["block_reason"]


def test_an_order_on_its_way_can_be_changed_too(imports, draft, api):  # noqa: F811
    ok(api("PATCH", f"/imports/{draft}", {"options": {"arrived": False}}))
    row(api, draft, 1, sent="changed", language="DE")
    amounts(api, draft, {"kind": "refund", "amount": "1"})
    entry = detail(api, commit(api, draft))
    assert entry["refunded"] == "1.00" and entry["on_the_way"] == 4 and KNIGHT not in stacks(imports)


def test_another_currency_uses_the_rate_of_each_day(imports, draft, api):  # noqa: F811
    ok(api("PATCH", f"/imports/{draft}", {"order": {"currency": "USD", "fx_rate": "0.5", "fx_source": "typed"}}))
    row(api, draft, 1, sent="changed", language="DE")
    amounts(api, draft, {"kind": "tip", "amount": "1"}, {"kind": "refund", "amount": "2", "date": DAY})
    entry = detail(api, commit(api, draft))
    assert (entry["original_total"], entry["known"], entry["refunded"], entry["total_eur"]) == ("9.75", "10.75", "2.00", "5.38")
    preview, _ = change(api, {"do": "remove", "line": "TLK-EN004", "quantity": 1, "refund": "1"})
    assert (preview["currency"], preview["total"], preview["refunded"]) == ("USD", "10.75", "3.00")
    backs = [one["fx_rate"] for one in ok(api("GET", "/ledger/transactions", scope="read"))["transactions"] if one["type"] == "adjust"]
    assert len(backs) == 2 and None not in backs


@pytest.mark.parametrize("postage, amount, left_out, paid", [("0", {"kind": "tip", "amount": "5"}, 1, "7.10"), ("1.25", {"kind": "tip", "amount": "5"}, 1, "7.41"),
                                                             ("1.25", {"kind": "other", "amount": "-1"}, 2, "6.34")])
def test_a_row_left_out_takes_its_postage_with_it_and_no_tip(imports, draft, api, postage, amount, left_out, paid):  # noqa: F811
    ok(api("PATCH", f"/imports/{draft}", {"order": {"shipping": postage, "fees": "0"}}))
    row(api, draft, left_out, exclude=True)
    money = amounts(api, draft, amount)["money"]
    entry = detail(api, commit(api, draft))
    assert entry["known"] == paid == f"{float(money['total']) - float(money['left_out']):.2f}"
    assert entry["original_total"] == f"{float(paid) - float(amount['amount']):.2f}" and float(entry["postage"]) >= 0 and entry["fees"] == "0.00"


def test_a_changed_order_without_a_number_is_known_again(service, imports, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(common, "persistence_manager", lambda: imports.store)
    text = "\n".join(line for line in ORDER.splitlines() if "9200002" not in line)
    draft = read(imports, text, record_purchase=True, collection="main.json", default_storage="New").draft
    assert draft.order.reference is None
    row(api, draft.id, 1, sent="changed", quantity=1, unit_amount="0.50")
    ok(api("POST", f"/imports/{draft.id}/rows", {"printing": {"card_id": 1002, "variant_id": "v1002-2"}, "unit_amount": "0.25"}), 201)
    order = commit(api, draft.id)
    assert read(imports, text + "\n", record_purchase=True, collection="main.json").plan.duplicate_of == order
