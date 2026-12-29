"""The list of purchases, sales, expenses and losses: ``/api/v1/money``. All orders and prices are invented."""

import asyncio
import json
import os
import threading

import pytest

from src.api import routes_money
from src.api.auth import iter_routes
from src.services import operations, sales
from src.services.ledger.model import Transaction
from src.services.money_entries import Claim, MoneyEntries
from tests.ledger_helpers import card, world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401
from tests.test_scan_into_opening import scan  # noqa: F401
from tests.test_old_orders import move, one, order, save_old, service  # noqa: F401
from tests.web_helpers import WEB, server  # noqa: F401

SCOPES = {
    ("GET", "/api/v1/money/entries"): "read",
    ("GET", "/api/v1/money/entries/{entry_id}"): "read",
    ("PUT", "/api/v1/money/entries/{entry_id}"): "write",
    ("POST", "/api/v1/money/entries/{entry_id}/arrived"): "write",
    ("GET", "/api/v1/money/entries/{entry_id}/documents/{number}"): "read",
    ("GET", "/api/v1/money/sale-options"): "read",
    ("POST", "/api/v1/money/orders/change"): "write",
    ("GET", "/api/v1/money/sellers"): "read",
    ("GET", "/api/v1/money/sellers/{seller_id}"): "read",
    ("POST", "/api/v1/money/sellers/join"): "write",
    ("POST", "/api/v1/money/sellers/apart"): "write",
    ("POST", "/api/v1/money/sellers/{seller_id}/separate"): "write",
}


def listed(api, **params):  # noqa: F811
    return ok(api("GET", "/money/entries", scope="read", **params))


def entry(api, entry_id):  # noqa: F811
    return ok(api("GET", f"/money/entries/{entry_id}", scope="read"))


def record(api, type, *lines, date="2026-11-01", query="", **more):  # noqa: F811
    return ok(api("POST", f"/ledger/transactions{query}", {"type": type, "date": date, "lines": list(lines), **more}), 201)["transaction"]


def line(number, quantity=1, amount=None, **more):
    return {"item": {**card(number).item().model_dump(mode="json"), "facets": {}}, "quantity": quantity, "amount": amount, **more}


def sent(detail, **changes):
    """An entry as the page sends it back."""
    return {"type": detail["type"], "date": detail["date"], "currency": detail["currency"], "fx_rate": detail["fx_rate"], "platform": detail["platform"],
            "reference": detail["reference"], "counterparty": detail["counterparty"], "note": detail["note"], "extras": detail["extras"],
            "received_on": detail["received_on"],
            "lines": [{k: one[k] for k in ("id", "item", "quantity", "amount", "label", "link", "reason")} for one in detail["line_list"]], **changes}


def balanced(api):  # noqa: F811
    assert ok(api("GET", "/ledger/balance", scope="read"))["difference"] == "0.00"


def test_every_route_needs_its_scope(api):  # noqa: F811
    assert {(method, route.path) for route in iter_routes(routes_money.router.routes) for method in route.methods} == set(SCOPES)
    for (method, path), needed in SCOPES.items():
        path = path.removeprefix("/api/v1").replace("{entry_id}", "nothing").replace("{number}", "0")
        assert api(method, path, scope=None).status_code == 401
        if needed == "write":
            assert api(method, path, {}, scope="read").status_code == 403


def test_the_old_orders_are_listed_and_only_real_spending_is_summed(service, api):  # noqa: F811
    for moved in (False, True):
        if moved:
            move(api)
        found = listed(api)
        states = {e["id"]: e["state"] for e in found["entries"]}
        there = "counted" if moved else "not_moved"
        assert states == {"nodate": "no_date", "empty": "no_date", "undone": "undone",
                          **{i: there for i in ("plain", "sealed", "unknown", "free", "dollar", "differs", "noprinting")}}
        assert found["counts"]["not_moved"] == (0 if moved else 7) and found["total"] == 10
        euro, dollar = found["totals"]
        assert (euro["currency"], euro["orders"], euro["bought"]) == ("EUR", 6, "116.45")  # 12.45 + 92 + 5 + 3 + 1.50 + 2.50
        assert (dollar["currency"], dollar["orders"], dollar["bought"]) == ("USD", 1, "6.00")
        # The seller link shows exactly the purchases counted for that seller, including before migration.
        seller, = ok(api("GET", "/money/sellers", scope="read"))["sellers"]
        orders = listed(api, seller=seller["id"])
        assert orders["total"] == seller["orders"] == 7
        assert {e["id"] for e in orders["entries"]} == {key for key, state in states.items() if state == there}
        assert orders["totals"] == found["totals"]
        # An undone import is no spending, also while somebody searches. The older page counted it then.
        searched = listed(api, q="77undone")
        assert [e["id"] for e in searched["entries"]] == ["undone"] and searched["totals"] == []


def test_filters_and_the_sums_that_follow_them(service, api):  # noqa: F811
    move(api)
    record(api, "expense", {"label": "Sleeves", "amount": "12.00"}, platform="Corner Market")
    record(api, "sell", line(1, 1, "5.00"), extras=[{"kind": "fee", "amount": "0.50"}])
    found = listed(api, type="sell")
    assert [t["sold"] for t in found["totals"]] == ["5.00"] and found["totals"][0]["bought"] == "0.00" and found["totals"][0]["sale_costs"] == "0.50"
    assert (found["counts"]["buy"], found["counts"]["expense"], found["counts"]["all"]) == (10, 1, 12)
    assert found["platforms"] == ["cardmarket", "corner market"]
    assert [e["first"]["label"] for e in listed(api, platform="corner market")["entries"]] == ["Sleeves"]
    assert {e["id"] for e in listed(api, q="TDE-EN003")["entries"]} == {"sealed"}  # by set code
    dated = listed(api, **{"from": "2026-10-01", "to": "2026-10-31"})
    assert dated["without_date"] == 1 and "nodate" not in {e["id"] for e in dated["entries"]}
    assert {e["id"] for e in listed(api, only="unknown")["entries"]} == {"unknown", "nodate", "empty", "dollar"}
    assert api("GET", "/money/entries", scope="read", **{"from": "2026-10-02", "to": "2026-10-01"}).status_code == 422
    page = [listed(api, limit=5, offset=start)["entries"] for start in (0, 5, 10)]
    assert [len(p) for p in page] == [5, 5, 2] and len({e["id"] for p in page for e in p}) == 12


def test_openings_are_no_entries(world, service, api):  # noqa: F811
    opened = world.running_box()
    assert opened not in {e["id"] for e in listed(api, limit=1000)["entries"]}
    assert api("GET", f"/money/entries/{opened}", scope="read").status_code == 404


def test_one_order_by_either_id_with_everything_the_old_page_showed(service, api):  # noqa: F811
    before = entry(api, "plain")
    move(api)
    after = entry(api, "plain")
    assert after["id"] == "plain" and entry(api, after["transaction_id"]) == after
    for shown in (before, after):
        assert (shown["counterparty"], shown["reference"], shown["received_on"], shown["postage"], shown["fees"]) == (
            "Fictional Shop", "77plain", "2026-10-06", "1.40", "0.10")
        assert (shown["items"], shown["total"], shown["stated_total"], shown["collections"], shown["documents"]) == (
            "10.95", "12.45", None, ["main.json"], ["a.pdf"])
        assert [(one["quantity"], one["amount"], one["unit_amount"]) for one in shown["line_list"]] == [(3, "1.00", None), (1, "9.95", "9.95")]
    assert sum(float(one["share_of_extras"]) for one in after["line_list"]) == 1.5
    sealed = entry(api, "sealed")["line_list"]
    assert sealed[0]["item"]["kind"] == "sealed" and sealed[0]["label"].startswith("Test Defenders") and sealed[0]["collection"] is None
    unknown = entry(api, "unknown")
    assert (unknown["line_list"][0]["amount"], unknown["without_price"], unknown["total"], unknown["known"]) == (None, 1, "5.00", "2.00")


def test_a_stated_total_stays_until_somebody_changes_it(service, api):  # noqa: F811
    move(api)
    seen = entry(api, "differs")
    assert (seen["total"], seen["known"], seen["stated_total"], seen["stated_difference"]) == ("1.50", "2.00", "1.50", "-0.50")
    done = ok(api("PUT", "/money/entries/differs", sent(seen, note="Table 4"), revision=seen["revision"]))
    assert (done["entry"]["stated_total"], done["entry"]["note"], done["entry"]["total"]) == ("1.50", "Table 4", "1.50")
    gone = ok(api("PUT", "/money/entries/differs", sent(done["entry"], stated_total=None)))["entry"]
    assert (gone["stated_total"], gone["total"]) == (None, "2.00")
    # A total that was only the sum goes with the sum.
    plain = entry(api, "plain")
    plain["line_list"][1]["amount"] = "10.95"
    assert ok(api("PUT", "/money/entries/plain", sent(plain)))["entry"]["total"] == "13.45"
    balanced(api)


def test_correcting_keeps_what_belongs_to_the_order_and_can_be_undone(service, api):  # noqa: F811
    move(api)
    before = entry(api, "plain")
    changed = sent(before, received_on="2026-10-09", counterparty="Other Shop", reference="78")
    changed["lines"][0].update(quantity=2, amount="0.80")
    stale = api("PUT", "/money/entries/plain", changed, revision=before["revision"] + 1)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "revision_changed" and entry(api, "plain") == before
    done = ok(api("PUT", "/money/entries/plain", changed, key="edit-plain", revision=before["revision"]))
    after = done["entry"]
    assert (after["received_on"], after["counterparty"], after["documents"], after["collections"]) == ("2026-10-09", "Other Shop", ["a.pdf"], ["main.json"])
    assert [one["added_to_collection"] for one in after["line_list"]] == [one["added_to_collection"] for one in before["line_list"]]
    ok(api("PUT", "/money/entries/plain", changed, key="edit-plain", revision=before["revision"]))  # sent twice, saved once
    assert entry(api, "plain")["revision"] == after["revision"]
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    back = entry(api, "plain")
    assert {k: v for k, v in back.items() if k != "revision"} == {k: v for k, v in before.items() if k != "revision"}
    taken = api("PUT", "/money/entries/plain", sent(back, reference="77sealed"))
    assert taken.status_code == 409 and taken.json()["detail"]["current"]["existing_id"]
    balanced(api)


def test_an_order_without_a_date_gets_one_and_then_counts(service, api):  # noqa: F811
    for moved in (False, True):  # still in the old file, and as a note of the ledger
        if moved:
            move(api)
        note = entry(api, "nodate")
        assert note["state"] == "no_date" and note["transaction_id"] is None and note["line_list"][0]["id"] == "n1"
        done = ok(api("PUT", "/money/entries/nodate", sent(note, date="2026-10-20")))
        after = done["entry"]
        assert (after["state"], after["id"], after["total"], after["line_list"][0]["collection"]) == ("counted", "nodate", "4.00", "main.json")
        assert after["line_list"][0]["added_to_collection"] == note["line_list"][0]["added_to_collection"]
        ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
        assert entry(api, "nodate") == note
    empty = sent(entry(api, "empty"), lines=[{k: v for k, v in line(3, 1, "7.50").items()}], date="2026-10-20")
    assert ok(api("PUT", "/money/entries/empty", empty))["entry"]["state"] == "counted"
    assert api("PUT", "/money/entries/undone", sent(entry(api, "undone"))).status_code == 409
    balanced(api)


def test_copies_on_their_way_arrive_or_never_come(service, api):  # noqa: F811
    tx = record(api, "buy", line(1, 2, "4.00", expected=2), line(2, 1, "3.00", expected=1), counterparty="Slow Shop")["id"]
    first, second = (one["id"] for one in entry(api, tx)["line_list"])
    assert listed(api)["counts"]["not_received"] == 1 and entry(api, tx)["not_received"] == 3
    done = ok(api("POST", f"/money/entries/{tx}/arrived", {"received_on": "2026-11-05", "lines": {first: 2}}))
    assert (done["entry"]["on_the_way"], done["entry"]["received_on"]) == (1, None)
    lot = {"lot": f"{tx}:{second}", "quantity": 1}
    lost = record(api, "adjust", line(2, 1, None, reason="not_sent", sources=[lot]), date="2026-11-06")["id"]
    seen = entry(api, tx)
    assert (seen["on_the_way"], seen["not_received"], seen["line_list"][1]["never_came"]) == (0, 1, 1)
    assert [e["id"] for e in listed(api, only="not_received")["entries"]] == [tx]
    assert [(use["id"], use["type"], use["reason"]) for use in seen["used_by"]] == [(lost, "adjust", "not_sent")]
    assert MoneyEntries(service).to_claim() == Claim(1, ["Slow Shop"], {"EUR": 300}, 0), "the start page says who owes what"
    refund = sent(entry(api, lost))
    refund["lines"][0]["amount"] = "3.00"
    ok(api("PUT", f"/money/entries/{lost}", refund))
    assert entry(api, tx)["not_received"] == 0 and listed(api)["counts"]["not_received"] == 0
    assert MoneyEntries(service).to_claim().copies == 0
    early = api("POST", f"/money/entries/{tx}/arrived", {"received_on": "2026-10-01"})
    assert early.status_code == 422
    balanced(api)


def test_an_answer_about_an_order_that_changed_since_is_refused(service, api):  # noqa: F811
    """The page showed the first item as on its way; meanwhile it arrived."""
    tx = record(api, "buy", line(1, 2, "4.00", expected=2), line(2, 1, "3.00", expected=1))["id"]
    old = entry(api, tx)
    first, second = (one["id"] for one in old["line_list"])
    arrived = lambda lines, revision: api("POST", f"/money/entries/{tx}/arrived?revision={revision}", {"received_on": "2026-11-05", "lines": lines})  # noqa: E731
    now = ok(arrived({first: 1}, old["revision"]))["entry"]["revision"]
    assert now != old["revision"]

    def lost(item, line_id, revision, reason="not_sent", quantity=1, amount=None):
        sources = [{"lot": f"{tx}:{line_id}", "quantity": quantity}]
        return api("POST", f"/ledger/transactions?revision={revision}", {"type": "adjust", "date": "2026-11-06", "lines": [
            line(item, quantity, amount, reason=reason, sources=sources)]})

    refused = [arrived({first: 1}, old["revision"]), lost(1, first, old["revision"]), lost(1, first, old["revision"], "refund", 0, "2.00")]
    assert [(one.status_code, one.json()["code"]) for one in refused] == [(409, "revision_changed")] * 3
    assert entry(api, tx)["used_by"] == [] and entry(api, tx)["on_the_way"] == 2
    assert lost(2, second, now).status_code == 201
    assert lost(1, first, now, "refund", 0, "2.00").status_code == 201
    assert entry(api, tx)["on_the_way"] == 1
    without = api("POST", f"/ledger/transactions?revision={now}", {"type": "adjust", "date": "2026-11-06", "lines": [line(1, 1, None, reason="lost")]})
    assert without.status_code == 422
    balanced(api)


def test_everything_arrived_keeps_the_day(service, api):  # noqa: F811
    tx = record(api, "buy", line(1, 2, "4.00", expected=2))["id"]
    done = ok(api("POST", f"/money/entries/{tx}/arrived", {"received_on": "2026-11-05"}))
    assert (done["entry"]["received_on"], done["entry"]["id"], done["entry"]["total"]) == ("2026-11-05", tx, "4.00")
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert (entry(api, tx)["received_on"], entry(api, tx)["on_the_way"]) == (None, 2)


def test_a_document_is_found_by_its_order_only(service, api, tmp_path):  # noqa: F811
    move(api)
    os.makedirs(service.attachments_dir)
    kept = os.path.join(service.attachments_dir, "plain-a.pdf")
    path = "/money/entries/plain/documents/0"
    assert api("GET", path, scope="read").status_code == 404  # the order names it, but it is gone
    with open(kept, "wb") as handle:
        handle.write(b"%PDF-1.4 fictional")
    answer = api("GET", path, scope="read")
    assert answer.status_code == 200 and answer.content == b"%PDF-1.4 fictional"
    assert answer.headers["content-type"] == "application/pdf" and answer.headers["content-disposition"].startswith("attachment;")
    assert answer.headers["x-content-type-options"] == "nosniff" and "sandbox" in answer.headers["content-security-policy"]
    for wrong in ("1", "-1", "a.pdf", "..%2Fpurchases.json"):
        assert api("GET", f"/money/entries/plain/documents/{wrong}", scope="read").status_code in (404, 422), wrong
    assert api("GET", "/money/entries/..%2Fplain/documents/0", scope="read").status_code == 404
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(b"%PDF-1.4 secret")
    os.remove(kept)
    os.symlink(secret, kept)
    assert api("GET", path, scope="read").status_code == 404
    os.remove(kept)
    with open(kept, "wb") as handle:
        handle.write(b"<script>")
    assert api("GET", path, scope="read").status_code == 422


def test_an_order_that_names_a_file_elsewhere_gives_nothing_away(service, api, tmp_path):  # noqa: F811
    (tmp_path / "secret.pdf").write_bytes(b"%PDF-1.4 secret")
    save_old(service, [order("evil", one(1, 1, 1.0), attachments=["../../secret.pdf", str(tmp_path / "secret.pdf")])])
    os.makedirs(service.attachments_dir)
    for number in (0, 1):
        assert api("GET", f"/money/entries/evil/documents/{number}", scope="read").status_code == 404


def test_what_a_sale_can_take_and_would_earn(world, service, api):  # noqa: F811
    first = record(api, "buy", line(1, 1, "26.00"), date="2026-02-12", counterparty="Shop A")["id"]
    record(api, "buy", line(1, 2, "63.00"), date="2026-08-25", counterparty="Shop B")
    record(api, "buy", line(1, 1, "1.00", expected=1), date="2026-08-26")
    item = "card:" + card(1).item().key
    ask = {"item": item, "date": "2026-11-21", "amount": "44.00", "costs": "4.00", "collection": "main.json"}
    found = ok(api("GET", "/money/sale-options", scope="read", **ask))
    assert [(c["bought_from"], c["cost"], c["result"], c["available"]) for c in found["choices"]] == [("Shop A", "26.00", "14.00", 1), ("Shop B", "31.50", "8.50", 2)]
    assert found["on_the_way"] == 1 and [(s["storage"], s["quantity"]) for s in found["stacks"]] == [("Box", 3)]
    assert ok(api("GET", "/money/sale-options", scope="read", **{**ask, "quantity": 2}))["choices"][0]["result"] is None  # it has only one
    assert ok(api("GET", "/money/sale-options", scope="read", item=item, date="2026-03-01"))["choices"][0]["result"] is None
    sold = record(api, "sell", line(1, 1, "44.00", sources=[{"lot": found["choices"][0]["lot_id"], "quantity": 1}]), date="2026-11-21",
                  extras=[{"kind": "fee", "amount": "4.00"}])["id"]
    row = next(e for e in listed(api)["entries"] if e["id"] == sold)
    assert (row["total"], row["costs"], row["cost"], row["result"]) == ("44.00", "4.00", "26.00", "14.00")
    assert entry(api, sold)["line_list"][0]["sources"][0]["entry_id"] == first
    assert [c["bought_from"] for c in ok(api("GET", "/money/sale-options", scope="read", **ask))["choices"]] == ["Shop B"]
    assert len(ok(api("GET", "/money/sale-options", scope="read", **{**ask, "without": sold}))["choices"]) == 2


def test_a_sale_that_took_cards_out_says_that_they_stay_out(world, service, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sales, "sale_service", sales.SaleService(world.operations))
    move(api)
    stack = {"line": 0, "quantity": 1, "condition": "Near Mint", "language": "EN", "first_edition": False, "storage": "Box"}
    sold = record(api, "sell", line(1, 1, "2.00"), apply_to={"collection": "main.json", "entries": [stack]})["id"]
    assert "main.json" in entry(api, sold)["taken_from"][0]
    assert "main.json" in ok(api("PUT", f"/money/entries/{sold}", sent(entry(api, sold), note="x")))["warnings"][-1]
    assert "main.json" in ok(api("DELETE", f"/ledger/transactions/{sold}"))["warnings"][-1]


def test_deleting_an_order_whose_copies_were_sold(world, service, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(operations, "operations", world.operations)
    move(api)
    lot = entry(api, "plain")["transaction_id"]
    sold = record(api, "sell", line(1, 2, "5.00"))["id"]
    lost = record(api, "adjust", line(2, 1, None, reason="lost"))["id"]
    before = {i: entry(api, i) for i in ("plain", sold, lost)}
    assert {use["id"] for use in before["plain"]["used_by"]} == {sold, lost}
    refused = api("DELETE", "/purchases/plain", remove_cards=False)
    assert refused.status_code == 409 and entry(api, "plain") == before["plain"]
    done = ok(api("DELETE", "/purchases/plain", remove_cards=False, release_sales=True))
    assert api("GET", "/money/entries/plain", scope="read").status_code == api("GET", f"/money/entries/{lost}", scope="read").status_code == 404
    after = entry(api, sold)
    assert (after["total"], after["cost"], after["result"], after["line_list"][0]["unknown_quantity"]) == ("5.00", None, None, 2)
    balanced(api)
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    for i, was in before.items():
        assert {k: v for k, v in entry(api, i).items() if k != "revision"} == {k: v for k, v in was.items() if k != "revision"}
    assert lot == entry(api, "plain")["transaction_id"]
    balanced(api)


def test_an_opened_product_keeps_its_order(world, service, api):  # noqa: F811
    product = world.product()
    bought = world.stock(product, quantity=2, total="20.00")
    world.start(product)
    assert [use["type"] for use in entry(api, bought)["used_by"]] == ["open"]
    assert api("DELETE", f"/purchases/{bought}", remove_cards=False, release_sales=True).status_code == 409
    assert entry(api, bought)["total"] == "20.00"




def test_a_card_that_arrived_and_was_taken_out_is_named_on_its_order(world, service, api, scan):  # noqa: F811
    bought = record(api, "buy", line(1, 2, "1.00", expected=2), line(2, 1, "3.00"))["id"]
    saved = scan(card(1, first_edition=False, condition="Near Mint"), "a", order_lot_id=f"{bought}:1")
    assert saved.result.status == "from_order" and entry(api, bought)["taken_out"] == 0

    out = ok(api("POST", "/openings/cards/take-out", {"card": "a"}))
    found = entry(api, bought)
    assert (found["taken_out"], found["on_the_way"], [one["taken_out"] for one in found["line_list"]]) == (1, 1, [1, 0])  # it stays received
    assert [one["taken_out"] for one in listed(api)["entries"] if one["transaction_id"] == bought] == [1]

    ok(api("POST", "/undo", {"operation_id": out["operation_id"]}))
    assert entry(api, bought)["taken_out"] == 0
    balanced(api)


@pytest.mark.parametrize("how", ["answer lost", "restart", "same moment"])
@pytest.mark.parametrize("what", ["correct", "arrived"])
def test_the_same_key_changes_an_entry_once(world, service, api, server, what, how):  # noqa: F811
    """Through the whole web server, whose middleware must leave these two routes to the ledger."""
    bought = record(api, "buy", line(1, 3, "9.00", expected=3))
    before = entry(api, bought["id"])
    method, path, body = ("PUT", "", sent(before, note="Table 4")) if what == "correct" else ("POST", "/arrived", {"received_on": "2026-11-03", "lines": {before["line_list"][0]["id"]: 1}})
    client, answers = server.browser(), []

    def send(at=0):
        answers.append(client.request(method, f"/api/v1/money/entries/{bought['id']}{path}", json=body, headers={**WEB, "Idempotency-Key": f"once-{what}"}))

    entries = len(world.ledger.journal.by_request)
    if how == "same moment":
        with client:
            threads = [threading.Thread(target=send) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    else:
        send()
        if how == "restart":
            world.ledger.journal = type(world.ledger.journal)(world.ledger.path)
        send()
    assert [a.status_code for a in answers] == [200] * len(answers), answers[-1].text
    found = [a.json() for a in answers]
    assert all(a.headers["Idempotency-Replayed"] == str(a.json()["replayed"]).lower() for a in answers)
    assert sorted(one.pop("replayed") for one in found) == [False] + [True] * (len(found) - 1)
    assert all(one == found[0] for one in found)
    assert len(world.ledger.journal.by_request) == entries + 1 and not (server.tmp / "idempotency").exists()
    after = entry(api, bought["id"])
    assert after["revision"] == before["revision"] + 1 and after["on_the_way"] == (2 if what == "arrived" else before["on_the_way"])
    balanced(api)


def test_an_order_that_is_only_a_note_is_not_written_over(service, api):  # noqa: F811
    seen = entry(api, "nodate")
    assert seen["transaction_id"] is None and seen["revision"] is not None and entry(api, "nodate")["revision"] == seen["revision"]
    ok(api("PUT", "/money/entries/nodate", sent(seen, date="2026-10-07", note="first"), revision=seen["revision"]))
    second = api("PUT", "/money/entries/nodate", sent(seen, date="2026-10-08", note="second"), revision=seen["revision"])
    assert second.status_code == 409 and second.json()["detail"]["code"] == "revision_changed"
    assert (entry(api, "nodate")["date"], entry(api, "nodate")["note"]) == ("2026-10-07", "first")


def test_nothing_arrives_before_it_was_ordered(service, api):  # noqa: F811
    bought = record(api, "buy", line(1, 1, "3.00"))
    seen = entry(api, bought["id"])
    refused = api("PUT", f"/money/entries/{bought['id']}", sent(seen, received_on="2026-10-31"))
    assert refused.status_code == 422 and "before it was ordered" in str(refused.json()["detail"])
    assert entry(api, bought["id"]) == seen
    assert ok(api("PUT", f"/money/entries/{bought['id']}", sent(seen, received_on="2026-11-01")))["entry"]["received_on"] == "2026-11-01"


def test_a_platform_is_one_however_it_is_written(service, api):  # noqa: F811
    before = listed(api)["platforms"]
    for name in ("Local store", "local-store", "LOCAL_STORE"):
        record(api, "expense", {"label": "Sleeves", "amount": "1.00"}, platform=name)
    assert len(listed(api)["platforms"]) == len(before) + 1
    assert {listed(api, platform=name)["total"] for name in ("Local store", "local-store", "localstore")} == {3}


def test_the_sum_says_what_is_in_no_line(service, api):  # noqa: F811
    move(api)
    euro = listed(api)["totals"][0]
    whole = [e for e in (entry(api, row["id"]) for row in listed(api, limit=1000)["entries"]) if e["state"] == "counted" and e["currency"] == "EUR"]
    assert float(euro["stated_difference"]) == round(sum(float(e["stated_difference"] or 0) for e in whole), 2) != 0


def test_a_card_recorded_by_number_shows_the_name_of_the_catalog(service, api, monkeypatch):  # noqa: F811
    from src.core.models import ApiCard
    from src.services.ygo_api import ygo_service

    bought = record(api, "buy", {**line(1, 1, "3.00"), "item": {"kind": "card", "key": "9001/x", "game": "yugioh", "label": "", "facets": {}}})
    monkeypatch.setattr(ygo_service, "_cards_by_id", {"en": {9001: ApiCard.model_construct(id=9001, name="Crimson Dragon")}})
    assert entry(api, bought["id"])["line_list"][0]["label"] == "Crimson Dragon"
    assert "Crimson Dragon" in {one["label"] for one in ok(api("GET", "/ledger/results?group_by=item"))["lines"]}


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    """A card database on the disk that nobody has opened yet."""
    from src.core.models import ApiCard
    from src.services.ygo_api import ygo_service

    cards = [ApiCard(id=1000 + n, name=f"Azure Knight {n}", type="Normal Monster", frameType="normal", desc="") for n in range(1, 20)]
    file = tmp_path / "card_db.json"
    file.write_text(json.dumps([one.model_dump(mode="json") for one in cards]), encoding="utf-8")
    monkeypatch.setattr(ygo_service, "_get_db_file", lambda language="en": str(file))
    for name in ("_cards_cache", "_cards_by_id"):
        monkeypatch.setattr(ygo_service, name, {})
    return ygo_service


def by_number(number, label):
    return {"item": {"kind": "card", "key": f"{1000 + number}/x{number}", "game": "yugioh", "label": label, "facets": {},
                     "info": {"set_code": f"TS-{number}", "rarity": "Rare"}}, "quantity": 1, "amount": "3.00"}


def numbered(world):
    """An entry from before: written while no catalog was there, so that the number stands for the name everywhere."""
    from src.services.ledger.service import TransactionInput

    return world.ledger.record(TransactionInput(type="buy", date="2026-11-01", counterparty="Old", lines=[
        {**by_number(4, "1004/x4"), "label": "1004"}])).result["id"]


@pytest.mark.parametrize("path", ["/money/entries", "/ledger/results?group_by=item", "/ledger/items/card:1004/x4", "/ledger/transactions",
                                  "/ledger/lots", "/ledger/operations", "/undo?scope=ledger"])
def test_the_first_answer_after_a_start_has_the_names(world, service, api, catalog, path):  # noqa: F811
    old = numbered(world)
    text = api("GET", path, scope="read").text
    assert "Azure Knight 4" in text and '"1004' not in text.replace('"key":"1004', "").replace('card:1004', "") and "1x 1004" not in text
    if path == "/money/entries":
        assert entry(api, old)["line_list"][0]["label"] == "Azure Knight 4 TS-4"


def test_a_new_entry_never_keeps_a_number_as_its_name(world, service, api, catalog):  # noqa: F811
    made = record(api, "buy", {**by_number(5, ""), "label": "1005/x5"})
    [saved] = [tx for tx in world.ledger.records("tx", Transaction).values() if tx.id == made["id"]]
    assert (saved.lines[0].item.label, saved.lines[0].label) == ("Azure Knight 5 TS-5", "")
    assert world.ledger.operations()[0]["summary"] == "Bought 1x Azure Knight 5 TS-5"
    old = numbered(world)
    ok(api("PUT", f"/money/entries/{old}", sent(entry(api, old), note="seen")))
    assert world.ledger.get(old).lines[0].item.label == "Azure Knight 4 TS-4" and world.ledger.get(old).lines[0].label != "1004"


def test_an_interrupted_sale_is_called_by_its_card(world, service, api, catalog, monkeypatch):  # noqa: F811
    note = {"id": "co-1", "at": "2026-11-01T10:00:00Z", "summary": "Sold 1x 1002/v2-0 and 1 more", "collection": "main.json", "problem": "changed"}
    monkeypatch.setattr(operations.operations, "pending", lambda: [])
    assert ok(api("GET", "/operations/pending"))["operations"] == [] and not catalog._cards_cache  # nothing to name, nothing to load
    monkeypatch.setattr(operations.operations, "pending", lambda: [note])
    assert ok(api("GET", "/operations/pending"))["operations"][0]["summary"] == "Sold 1x Azure Knight 2 and 1 more"


@pytest.mark.parametrize("said, shown", [("Bought 2x 1003 TS-3", "Bought 2x Azure Knight 3 TS-3"), ("Undo: Sold 1x 1002/v2-0", "Undo: Sold 1x Azure Knight 2"),
                                         ("Corrected: Bought 3x 7 Colored Fish", "Corrected: Bought 3x 7 Colored Fish"), ("Added product 2026/10 Box", "Added product 2026/10 Box"),
                                         ("Bought 1x 9999/v1", "Bought 1x 9999/v1")])
def test_a_summary_names_its_cards(catalog, said, shown):
    from src.services.sealed.items import named_text

    asyncio.run(catalog.load_card_database())
    assert named_text(said) == shown


def test_without_a_catalog_the_entries_are_there_all_the_same(world, service, api, catalog, monkeypatch):  # noqa: F811
    numbered(world)
    monkeypatch.setattr(catalog, "load_card_database", lambda *_: 1 / 0)
    assert listed(api)["entries"][0]["first"]["label"].startswith("1004")


def test_an_old_order_without_items_is_corrected_without_any(service, api):  # noqa: F811
    seen = entry(api, "empty")
    changed = ok(api("PUT", "/money/entries/empty", sent(seen, counterparty="Corner Shop", note="Paid in cash", received_on="2026-10-09"), revision=seen["revision"]))
    after = entry(api, "empty")
    assert changed["entry"] == after and after["state"] == "no_date" and after["transaction_id"] is None and after["revision"] != seen["revision"]
    assert (after["counterparty"], after["note"], after["received_on"], after["total"]) == ("Corner Shop", "Paid in cash", "2026-10-09", "7.50")
    assert (after["platform"], after["reference"], after["date"]) == (seen["platform"], seen["reference"], seen["date"])
    late = api("PUT", "/money/entries/empty", sent(seen, note="late"), revision=seen["revision"])
    assert late.status_code == 409 and late.json()["detail"]["code"] == "revision_changed"
    costs = ok(api("PUT", "/money/entries/empty", sent(after, extras=[{"kind": "shipping", "amount": "1.20", "note": ""}], stated_total="8.00", platform="eBay")))
    assert (costs["entry"]["postage"], costs["entry"]["total"], costs["entry"]["platform"]) == ("1.20", "8.00", "other") and "eBay" in costs["warnings"][0]
    for discount in ("1.00", "-1.00"):  # the page sends it as what it saves
        refused = api("PUT", "/money/entries/empty", sent(after, extras=[{"kind": "discount", "amount": discount, "note": ""}]))
        assert refused.status_code == 422 and "Add an item" in str(refused.json()["detail"])
    for _ in range(2):
        ok(api("POST", "/ledger/undo", {}))
    assert entry(api, "empty") == seen
    # With an item it counts, as before.
    assert ok(api("PUT", "/money/entries/empty", sent(seen, lines=[line(1, 1, "7.50")])))["entry"]["state"] == "counted"


def test_everything_else_needs_an_item(service, api):  # noqa: F811
    bought = record(api, "buy", line(1, 1, "3.00"))
    for entry_id in (bought["id"], "nodate", "plain"):
        refused = api("PUT", f"/money/entries/{entry_id}", sent(entry(api, entry_id), lines=[], date="2026-11-01", received_on=None))
        assert refused.status_code == 422 and refused.json()["detail"]["message"] == "Enter at least one item", entry_id
    assert api("POST", "/ledger/transactions", {"type": "buy", "date": "2026-11-01", "lines": []}).status_code == 422


def test_entries_follow_every_change_though_unchanged_orders_are_kept(service, api):  # noqa: F811
    """The list keeps what it made of an order until a record of it changes."""
    move(api)
    from src.services.purchase_orders import read
    from src.services.purchases_service import KIND, OrderRecord

    def fresh():
        ledger = service.ledger
        return read(ledger.records(KIND, OrderRecord), ledger.records("tx", Transaction), service._old())

    listed(api)
    kept = service._all(to_look=True)
    assert service._all(to_look=True).shown["plain"] is kept.shown["plain"] is not service._all().shown["plain"]
    seen = entry(api, "plain")
    changed = ok(api("PUT", "/money/entries/plain", sent(seen, note="Table 9"), revision=seen["revision"]))
    assert changed["entry"]["note"] == "Table 9" and service._all(to_look=True) == fresh()
    assert service._all(to_look=True).shown["sealed"] is kept.shown["sealed"]
    ok(api("POST", "/ledger/undo", {}))
    assert entry(api, "plain")["note"] == seen["note"] and service._all(to_look=True) == fresh()
    ok(api("DELETE", "/purchases/plain", remove_cards=False))
    assert "plain" not in service._all(to_look=True).shown and service._all(to_look=True) == fresh()


FEE = {"kind": "shipping", "amount": "1.50"}


def left_out(api, path, body, **params):  # noqa: F811
    refused = api("PUT", path, {key: value for key, value in body.items() if key != "extras"}, **params)
    assert refused.status_code == 422 and "the list extras" in refused.text and "[]" in refused.text, refused.text


@pytest.mark.parametrize("route", ["/ledger/transactions", "/money/entries"])
def test_extras_left_out_of_a_replaced_entry_are_not_dropped(world, service, api, route):  # noqa: F811
    made = record(api, "buy", line(1, 1, "2.00"), extras=[FEE])
    path = f"{route}/{made['id']}"
    body = {"type": "buy", "date": made["date"], "lines": [{**line(1, 1, "2.00"), "id": "1"}]}
    left_out(api, path, body)
    left_out(api, path, body, revision=made["revision"])
    assert entry(api, made["id"])["extras"]
    assert api("PUT", path, body, revision=made["revision"] + 1).status_code == 409
    ok(api("PUT", path, {**body, "extras": []}))
    assert entry(api, made["id"])["extras"] == []
    ok(api("PUT", path, body))  # there is nothing to lose


@pytest.mark.parametrize("moved", [False, True])
def test_the_postage_of_an_old_order_is_not_dropped_with_left_out_extras(service, api, moved):  # noqa: F811
    if moved:
        move(api)
    seen = entry(api, "plain")
    body = sent(seen)
    left_out(api, "/money/entries/plain", body)
    assert entry(api, "plain") == seen


@pytest.mark.parametrize("route", ["/ledger/transactions", "/money/entries"])
def test_a_repeated_correction_gets_its_answer_although_extras_were_added_since(world, service, api, route):  # noqa: F811
    made = record(api, "buy", line(1, 1, "2.00"))
    path = f"{route}/{made['id']}"
    body = {"type": "buy", "date": made["date"], "note": "a word", "lines": [{**line(1, 1, "2.00"), "id": "1"}]}
    first = ok(api("PUT", path, body, key="repeated-correction"))
    ok(api("PUT", path, {**body, "extras": [FEE]}))
    again = ok(api("PUT", path, body, key="repeated-correction"))
    assert again["operation_id"] == first["operation_id"] and entry(api, made["id"])["extras"]
    assert api("PUT", path, body, key="another-correction").status_code == 422
    assert api("PUT", path, {**body, "note": "other"}, key="repeated-correction").status_code == 409
