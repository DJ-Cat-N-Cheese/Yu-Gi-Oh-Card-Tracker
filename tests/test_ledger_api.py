"""HTTP API of the ledger, sealed products and openings, including the news for open pages."""

import json
import re
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

import main
from src.api import routes_imports, routes_ledger, routes_old_orders, routes_openings, routes_results, routes_sealed, routes_undo
from src.api.auth import iter_routes
from src.core import live
from src.services import auth_middleware
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from src.services.ledger import service as ledger_module
from src.services.results_service import ResultsService
from src.services.sealed import events, openings, prices, products
from src.web import opening_news
from tests.ledger_helpers import card, thing, world  # noqa: F401

LEDGER_SCOPE_TABLE = {
    ("GET", "/api/v1/ledger/transactions"): "read",
    ("POST", "/api/v1/ledger/transactions"): "write",
    ("GET", "/api/v1/ledger/transactions/{transaction_id}"): "read",
    ("PUT", "/api/v1/ledger/transactions/{transaction_id}"): "write",
    ("DELETE", "/api/v1/ledger/transactions/{transaction_id}"): "write",
    ("POST", "/api/v1/ledger/transactions/{transaction_id}/receive"): "write",
    ("GET", "/api/v1/ledger/lots"): "read",
    ("GET", "/api/v1/ledger/balance"): "read",
    ("GET", "/api/v1/ledger/status"): "read",
    ("GET", "/api/v1/ledger/results"): "read",
    ("GET", "/api/v1/ledger/items/{ref:path}"): "read",
    ("POST", "/api/v1/ledger/opening-amount"): "write",
    ("GET", "/api/v1/ledger/old-orders"): "read",
    ("POST", "/api/v1/ledger/old-orders/move"): "write",
    ("GET", "/api/v1/ledger/repair"): "admin",
    ("POST", "/api/v1/ledger/missing/accept"): "admin",
    ("POST", "/api/v1/ledger/repair"): "admin",
    ("GET", "/api/v1/ledger/operations"): "read",
    ("POST", "/api/v1/ledger/undo"): "write",
    ("GET", "/api/v1/undo"): "read",
    ("POST", "/api/v1/undo"): "write",
    ("GET", "/api/v1/operations/pending"): "read",
    ("POST", "/api/v1/operations/{operation_id}/resolve"): "write",
    ("POST", "/api/v1/imports/{import_id}/commit"): "write",
    ("POST", "/api/v1/imports/{import_id}/dates"): "write",
    ("POST", "/api/v1/imports/orders"): "write",
    ("GET", "/api/v1/imports/{import_id}/removals"): "read",
    ("GET", "/api/v1/imports/{import_id}/open-rows"): "read",
    ("GET", "/api/v1/imports"): "read",
    ("POST", "/api/v1/imports"): "write",
    ("GET", "/api/v1/imports/{import_id}"): "read",
    ("PATCH", "/api/v1/imports/{import_id}"): "write",
    ("DELETE", "/api/v1/imports/{import_id}"): "write",
    ("GET", "/api/v1/imports/{import_id}/rows"): "read",
    ("GET", "/api/v1/imports/{import_id}/rows/{row_id}"): "read",
    ("PATCH", "/api/v1/imports/{import_id}/rows/{row_id}"): "write",
    ("POST", "/api/v1/imports/{import_id}/rows/batch"): "write",
    ("POST", "/api/v1/imports/{import_id}/rows"): "write",
    ("DELETE", "/api/v1/imports/{import_id}/rows/{row_id}"): "write",
    ("GET", "/api/v1/imports/{import_id}/rows/{row_id}/printings"): "read",
    ("GET", "/api/v1/catalog/products"): "read",
    ("GET", "/api/v1/sealed/products"): "read",
    ("POST", "/api/v1/sealed/products"): "write",
    ("GET", "/api/v1/sealed/products/{product_id}"): "read",
    ("PUT", "/api/v1/sealed/products/{product_id}"): "write",
    ("PATCH", "/api/v1/sealed/products/{product_id}"): "write",
    ("DELETE", "/api/v1/sealed/products/{product_id}"): "write",
    ("GET", "/api/v1/sealed/products/{product_id}/image"): "read",
    ("POST", "/api/v1/sealed/products/{product_id}/image"): "write",
    ("DELETE", "/api/v1/sealed/products/{product_id}/image"): "write",
    ("POST", "/api/v1/sealed/products/{product_id}/stock"): "write",
    ("POST", "/api/v1/sealed/products/{product_id}/unpack"): "write",
    ("GET", "/api/v1/sealed/products/{product_id}/contents-proposal"): "read",
    ("GET", "/api/v1/sealed/old-storages"): "read",
    ("POST", "/api/v1/sealed/old-storages/convert"): "write",
    ("POST", "/api/v1/sealed/old-storages/keep"): "write",
    ("GET", "/api/v1/openings"): "read",
    ("POST", "/api/v1/openings"): "write",
    ("POST", "/api/v1/openings/suggest"): "write",
    ("GET", "/api/v1/openings/scan-target"): "read",
    ("PUT", "/api/v1/openings/scan-target"): "write",
    ("POST", "/api/v1/openings/assign"): "write",
    ("POST", "/api/v1/openings/cards/scan"): "write",
    ("POST", "/api/v1/openings/cards/hold"): "write",
    ("POST", "/api/v1/openings/cards/drop"): "write",
    ("POST", "/api/v1/openings/cards/take-out"): "write",
    ("POST", "/api/v1/openings/cards/move"): "write",
    ("POST", "/api/v1/openings/cards/release"): "write",
    ("PATCH", "/api/v1/openings/cards/{pull_id}"): "write",
    ("GET", "/api/v1/openings/events/latest"): "read",
    ("GET", "/api/v1/openings/{opening_id}"): "read",
    ("PATCH", "/api/v1/openings/{opening_id}"): "write",
    ("DELETE", "/api/v1/openings/{opening_id}"): "write",
    ("PUT", "/api/v1/openings/{opening_id}/packs/{pack}"): "write",
    ("POST", "/api/v1/openings/{opening_id}/packs/take-out"): "write",
    ("POST", "/api/v1/openings/{opening_id}/packs/put-back"): "write",
    ("POST", "/api/v1/openings/{opening_id}/prices"): "write",
    ("POST", "/api/v1/openings/{opening_id}/contents"): "write",
    ("POST", "/api/v1/openings/{opening_id}/finish"): "write",
    ("POST", "/api/v1/openings/{opening_id}/reopen"): "write",
}


@pytest.fixture
def api(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ledger_module, "ledger_service", world.ledger)
    monkeypatch.setattr(products, "product_service", world.products)
    monkeypatch.setattr(openings, "opening_service", world.openings)
    monkeypatch.setattr(events, "opening_events", events.OpeningEvents(world.ledger))
    keys = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=500))
    secrets = {scope: keys.create_key(scope, scope).key for scope in ("read", "write", "admin")}
    client = TestClient(main.app, follow_redirects=False)

    def send(method, path, body=None, scope="write", key=None, **params):
        headers = {"Authorization": f"Bearer {secrets[scope]}"} if scope else {}
        if key:
            headers["Idempotency-Key"] = key
        if body is not None:
            headers["Content-Type"] = "application/json"
        answer = client.request(method, f"/api/v1{path}", content=None if body is None else json.dumps(body), headers=headers,
                                params=params or None)
        if key and answer.is_success and "replayed" in answer.json():  # the header says the same, for every route
            assert answer.headers["Idempotency-Replayed"] == str(answer.json()["replayed"]).lower(), (method, path)
        return answer

    yield send
    client.close()


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def dump(one):
    return one.model_dump(mode="json")


def test_every_route_is_listed_and_enforces_its_scope(api):
    present = {(method, route.path) for module in (routes_imports, routes_ledger, routes_old_orders, routes_openings, routes_results, routes_sealed, routes_undo)
               for route in iter_routes(module.router.routes) for method in route.methods}
    assert present == set(LEDGER_SCOPE_TABLE)
    for (method, path), needed in LEDGER_SCOPE_TABLE.items():
        path = re.sub(r"\{pack\}", "1", path.removeprefix("/api/v1"))
        path = re.sub(r"\{[\w:]+\}", "nothing", path)
        assert api(method, path, scope=None).status_code == 401, path
        if needed != "read":
            assert api(method, path, {}, scope="read").status_code == 403, path
        if needed == "admin":
            assert api(method, path, {}, scope="write").status_code == 403, path


def test_a_box_from_purchase_to_settlement(api):
    made = ok(api("POST", "/sealed/products", {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"]}), 201)
    product_id = made["product"]["product"]["id"]
    assert made["product"]["missing"] == ["packs_per_box", "cards_per_pack"]
    stock = ok(api("POST", f"/sealed/products/{product_id}/stock",
                   {"quantity": 1, "date": "2026-12-01", "total": "9.00", "language": "EN"}), 201)
    assert stock["product"]["stock"]["known_cost"] == "9.00"

    refused = api("POST", "/openings", {"product_id": product_id, "date": "2026-12-05"})
    assert refused.status_code == 422 and refused.json()["detail"]["fields"] == ["packs_per_box", "cards_per_pack"]
    opened = ok(api("POST", "/openings", {"product_id": product_id, "date": "2026-12-05", "packs": 2,
                                          "cards_per_pack": 2}), 201)["opening"]
    assert opened["packs"] == {"total": 2, "taken_out": 0, "done": 0, "unopened": 2, "current": 1, "cards_per_pack": 2, "started": [],
                               "closed_worth": {"amount": None, "currency": "EUR", "price_date": None, "confidence": "none", "by_share": False}}

    cards = [{"card": dump(card(n)), "source_ref": f"s{n}"} for n in (1, 2, 3)]
    preview = ok(api("POST", "/openings/suggest", {"cards": cards}))["suggestions"]
    assert [(s["decision"], s["pack"]) for s in preview] == [("auto", 1), ("auto", 1), ("auto", 2)]
    result = ok(api("POST", "/openings/assign", {"cards": cards}, key="k1"))
    assert [r["status"] for r in result["results"]] == ["assigned"] * 3
    assert result["openings"][0]["cards"] == {"recorded": 3, "expected": 4, "left": 1, "not_recorded": 1, "undecided": 0}
    assert ok(api("POST", "/openings/assign", {"cards": cards}, key="k1"))["replayed"]
    assert api("POST", "/openings/assign", {"cards": cards[:1]}, key="k1").status_code == 409

    detail = ok(api("GET", f"/openings/{opened['id']}", scope="read"))
    assert [p["cost"] for p in detail["pulls"]] == ["2.25"] * 3 and detail["cost"]["provisional"]
    assert detail["pulls"][0]["value"]["confidence"] == "none" and detail["pulls"][0]["assigned_by"] == "auto"

    early = api("POST", f"/openings/{opened['id']}/finish", {})
    assert early.status_code == 409 and early.json()["detail"] == {
        "code": "not_all_recorded", "message": "Not recorded yet: 1 card from recorded packs", "packs": 0, "cards": 1, "undecided": 0}
    done = ok(api("POST", f"/openings/{opened['id']}/finish", {"accept_missing_cards": True}))["opening"]
    assert (done["status"], done["cost"]["recorded_cards"], done["cost"]["not_recorded_cards"]) == ("finished", "6.75", "2.25")
    assert ok(api("GET", "/ledger/balance", scope="read"))["difference"] == "0.00"
    released = ok(api("POST", "/openings/cards/release", {"cards": ["s1", "s2"]}))
    assert len(released["pull_ids"]) == 2 and released["openings"][0]["cards"]["recorded"] == 1
    undone = ok(api("POST", "/ledger/undo", {"operation_id": released["operation_id"]}))
    assert undone["undone_operation_id"] == released["operation_id"]
    assert ok(api("DELETE", f"/openings/{opened['id']}"))["id"] == opened["id"]
    assert api("GET", f"/openings/{opened['id']}").status_code == 404


def test_orders_packs_and_the_chosen_box_over_http(api):
    product_id = ok(api("POST", "/sealed/products", {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"],
                                                     "packs_per_box": 3, "cards_per_pack": 2}), 201)["product"]["product"]["id"]
    ok(api("POST", f"/sealed/products/{product_id}/stock", {"quantity": 2, "date": "2026-12-01", "total": "18.00"}), 201)
    one = {"card": dump(card(1)), "source_ref": "s1"}
    [asked] = ok(api("POST", "/openings/suggest", {"cards": [one]}))["suggestions"]
    assert asked["decision"] == "none" and asked["closed_products"][0]["product_id"] == product_id
    opening = ok(api("POST", "/openings", {"product_id": product_id, "date": "2026-12-05"}), 201)["opening"]["id"]
    bought = ok(api("POST", "/ledger/transactions", {"type": "buy", "date": "2026-12-06", "counterparty": "Shop", "lines": [
        {"item": dump(card(1).item()), "quantity": 2, "amount": "1.00", "expected": 2}]}), 201)["transaction"]
    [asked] = ok(api("POST", "/openings/suggest", {"cards": [one]}))["suggestions"]
    assert (asked["decision"], asked["preselected"], asked["orders"][0]["copies"]) == ("choose", "order", 2)

    assert ok(api("PUT", "/openings/scan-target", {"opening_id": opening}))["opening_id"] == opening
    preview = ok(api("POST", "/openings/suggest", {"cards": [one]}))
    assert preview["scanning_into"] == opening and preview["suggestions"][0]["decision"] == "auto"
    assert ok(api("POST", "/openings/assign", {"cards": [one]}))["results"][0]["status"] == "assigned"
    lot = asked["orders"][0]["lot_id"]
    ok(api("POST", "/openings/cards/release", {"cards": ["s1"], "order_lot_id": lot}))
    [lot] = ok(api("GET", "/ledger/lots", scope="read", kind="card"))["lots"]
    assert (lot["expected"], lot["estimated"]) == (1, False)
    received = ok(api("POST", f"/ledger/transactions/{bought['id']}/receive", {}))
    assert received["transaction"]["lines"][0]["expected"] == 0

    ok(api("POST", "/openings/assign", {"cards": [{**one, "source_ref": "s2", "value": "2.00"},
                                                  {"card": dump(card(2)), "source_ref": "s3"}]}))
    named = ok(api("PATCH", f"/openings/{opening}", {"name": "Box 2"}))["opening"]
    assert named["name"] == "Box 2" and [p["estimated"] for p in named["pulls"]] == [False, True]
    assert named["cost"]["estimated_value"] == "2.00" and named["cost"]["shared_by"] == "value"
    assert named["result"] == {"currency": "EUR", "pulled_value": "2.00", "opened_packs_cost": "3.00", "difference": "-1.00",
                               "to_cover": "7.00", "uncertain_cards": 1}
    out = ok(api("POST", f"/openings/{opening}/packs/take-out", {"packs": 1}))["opening"]
    assert (out["packs"]["taken_out"], out["packs"]["total"], out["cost"]["taken_packs"]) == (1, 2, "3.00")
    assert len(out["taken_packs"]) == 1 and len(out["pulls"]) == 2
    back = ok(api("POST", f"/openings/{opening}/packs/put-back", {"packs": 1}))["opening"]
    assert back["packs"]["taken_out"] == 0
    assert ok(api("POST", f"/openings/{opening}/prices", {}))["operation_id"] is None
    done = ok(api("POST", f"/openings/{opening}/finish", {"packs_left": "keep_sealed"}))["opening"]
    assert done["packs"]["taken_out"] == 2 and done["cost"]["not_recorded_cards"] == "0.00"
    assert ok(api("GET", "/openings/scan-target", scope="read"))["opening_id"] is None
    assert api("POST", f"/openings/{opening}/prices", {}).status_code == 409


def test_transactions_and_errors_over_http(api):
    item = {"kind": "card", "key": "1/a", "label": "Thing"}
    body = {"type": "buy", "date": "2026-12-01", "platform": "shop", "reference": "7",
            "lines": [{"item": item, "quantity": 3, "unit_amount": "1.10"}],
            "extras": [{"kind": "shipping", "amount": "0.90"}]}
    made = ok(api("POST", "/ledger/transactions", body), 201)["transaction"]
    assert made["total"] == "4.20" and made["lines"][0]["lot_id"] == f"{made['id']}:1"
    again = api("POST", "/ledger/transactions", body)
    assert again.status_code == 409 and again.json()["detail"]["existing_id"] == made["id"]
    [lot] = ok(api("GET", "/ledger/lots", scope="read", kind="card"))["lots"]
    assert (lot["cost"], lot["remaining"], lot["cost_status"]) == ("4.20", 3, "known")
    sold = ok(api("POST", "/ledger/transactions", {"type": "sell", "date": "2026-12-02", "lines": [
        {"item": item, "quantity": 4, "amount": "9.00"}]}), 201)
    assert sold["transaction"]["lines"][0]["unknown_quantity"] == 1 and sold["warnings"]
    blocked = api("DELETE", f"/ledger/transactions/{made['id']}")
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "does_not_add_up"
    body["lines"][0].update(id="1", unit_amount="0.001")
    assert api("PUT", f"/ledger/transactions/{made['id']}", body).status_code == 422
    body["lines"][0]["unit_amount"] = "2.00"
    assert ok(api("PUT", f"/ledger/transactions/{made['id']}", body, revision=1))["transaction"]["total"] == "6.90"
    assert api("PUT", f"/ledger/transactions/{made['id']}", body, revision=1).status_code == 409
    assert len(ok(api("GET", "/ledger/operations", scope="read"))["operations"]) == 3


def test_open_pages_hear_of_every_change_of_an_opening(api, world):  # noqa: F811
    opening = world.running_box(packs=2, cards=2)
    heard = []
    receiver = lambda topic, kind, data: topic == "openings" and heard.append((kind, data))  # noqa: E731
    live.connect(receiver)
    opening_news.start()
    sent = lambda: opening_news._sender.submit(lambda: None).result()  # noqa: E731  (one thread: all before it are done)
    try:
        # Another device assigns, a third moves the card out again, then somebody undoes that. A message shows the
        # opening at the time of sending, so each one is sent before the next change.
        world.assign(card(1), card(2))
        sent()
        world.openings.release(["scan-1"])
        sent()
        world.ledger.undo()
        api("POST", "/openings/assign", {"cards": [{"card": dump(card(1, "XYZ")), "source_ref": "odd"}]})
        ok(api("PUT", "/openings/scan-target", {"opening_id": opening}))
    finally:
        opening_news.stop()  # sends what is waiting
        live.disconnect(receiver)
    assert [kind for kind, _ in heard] == ["opening.changed"] * 3 + ["cards.unassigned", "scan_target.changed"]
    assigned, released, undone, odd, target = [data for _, data in heard]
    assert [p["source_ref"] for p in assigned["assigned"]] == ["scan-1", "scan-2"]
    assert assigned["assigned"][0]["cost"] == "3.00"
    assert [p["source_ref"] for p in released["released"]] == ["scan-1"]
    assert undone["operation"]["undoes"] and [p["source_ref"] for p in undone["assigned"]] == ["scan-1"]
    assert assigned["seq"] < released["seq"] < undone["seq"] and odd["seq"] is None
    assert odd["unassigned"][0]["status"] == "ordinary" and target["scanning_into"] == opening
    assert ok(api("GET", "/openings/events/latest", scope="read"))["seq"] == undone["seq"]
    world.openings.release(["scan-1"])
    assert len(heard) == 5  # stopped
    assert world.view(opening).result.progress.recorded == 1


def test_contents_proposal_is_only_a_proposal(api, world, monkeypatch):  # noqa: F811
    from src.api import common
    from src.core.models import ApiCard, ApiCardSet

    found = [ApiCard(id=5, name="Test Knight", type="", frameType="", desc="", card_sets=[
        ApiCardSet(variant_id="v5", set_name="Test Deck", set_code="TSD-EN005", set_rarity="Common"),
        ApiCardSet(variant_id="v6", set_name="Other", set_code="OTH-EN005", set_rarity="Common")])]

    async def cards(_code, language="en"):
        return found

    monkeypatch.setattr(common.ygo_service, "get_set_cards", cards)
    product_id = world.product(name="Deck", type="structure_deck", sets=("TSD",), packs=None, cards=None)
    body = ok(api("GET", f"/sealed/products/{product_id}/contents-proposal", scope="read"))
    assert body["listed"] == 1 and body["cards"][0]["item"]["key"] == "5/v5"
    assert world.products.get(product_id).fixed_cards == []


def test_the_schema_describes_all_answers():
    from fastapi.openapi.utils import get_openapi

    routes = [r for m in (routes_ledger, routes_openings, routes_sealed) for r in m.router.routes]
    schema = get_openapi(title="t", version="1", routes=routes)
    names = set(schema["components"]["schemas"])
    assert {"OpeningDetail", "SuggestionOut", "OpeningEventOut", "TransactionOut", "ProductOut"} <= names


def test_a_ledger_that_could_not_even_be_locked_says_that_nothing_was_saved(api, world, monkeypatch):  # noqa: F811
    from src.services.ledger import journal

    @contextmanager
    def full(_path):
        raise OSError(28, "No space left on device")
        yield

    sale = {"type": "buy", "date": "2026-12-01", "lines": [{"item": dump(thing("a")), "quantity": 1, "amount": "1.00"}]}
    monkeypatch.setattr(journal, "process_lock", full)
    refused = api("POST", "/ledger/transactions", sale)
    assert refused.status_code == 503 and refused.headers["X-OpenYuGi-Nothing-Saved"] == "true"
    monkeypatch.undo()


def test_a_damaged_ledger_answers_clearly_and_can_be_repaired_over_http(api, world):  # noqa: F811
    for key in "abc":
        ok(api("POST", "/ledger/transactions", {"type": "buy", "date": "2026-12-01", "lines": [
            {"item": dump(thing(f"1/{key}")), "quantity": 1, "amount": "1.00"}]}), 201)
    assert ok(api("GET", "/ledger/status", scope="read")) == {
        "state": "ok", "entries": 3, "line": None, "reason": "", "missing": [], "missing_token": None}
    with open(world.path, "rb") as handle:
        first, _, third = handle.read().splitlines()
    with open(world.path, "wb") as handle:
        handle.write(first + b"\n" + third + b"\n")

    refused = api("GET", "/ledger/transactions", scope="read")
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "ledger_damaged"
    assert refused.json()["detail"]["line"] == 2
    part = api("GET", "/ledger/transactions", scope="read", allow_incomplete=True)
    assert len(ok(part)["transactions"]) == 1 and part.headers["X-Ledger-Incomplete"] == "line 2"
    assert api("GET", "/ledger/transactions", scope="read").status_code == 503
    assert ok(api("GET", "/ledger/status", scope="read"))["state"] == "damaged"

    shown = ok(api("GET", "/ledger/repair", scope="admin"))
    assert (shown["can_save"], shown["needs_acceptance"], shown["balance"]["acquired"]) == (True, False, "3.00")
    assert api("POST", "/ledger/repair", {"token": "old"}, scope="admin").status_code == 409
    assert ok(api("POST", "/ledger/repair", {"token": shown["token"]}, scope="admin"))["entries"] == 3
    assert ok(api("GET", "/ledger/transactions", scope="read"))["transactions"][2]["date"] == "2026-12-01"


def test_wrong_amounts_and_broken_characters_get_a_clear_answer(api, world):  # noqa: F811
    def buy(**row):
        return {"type": "buy", "date": "2026-12-01", "lines": [{"item": dump(thing("1/a")), "quantity": 1, **row}]}

    for amount in ("1e999999999", "1e200000", "1.000", "1,50", "9" * 5000):
        answer = api("POST", "/ledger/transactions", buy(amount=amount))
        assert answer.status_code == 422 and len(answer.text) < 400, amount
    assert api("POST", "/ledger/transactions", buy(amount=True)).status_code == 422
    assert api("POST", "/ledger/transactions", {**buy(amount="1"), "note": "\ud800"}).status_code == 422
    assert api("POST", "/ledger/transactions", {**buy(amount="1"), "fx_rate": "1e999999999", "currency": "USD"}).status_code == 422
    assert api("POST", "/ledger/transactions", buy(amount="1", link={"note": "\ud800"})).status_code == 422
    assert world.ledger.list() == []


def test_waiting_extras_are_visible_over_http(api):
    made = ok(api("POST", "/ledger/transactions", {"type": "buy", "date": "2026-12-01", "lines": [
        {"item": dump(thing("1/a")), "quantity": 1}, {"item": dump(thing("1/b")), "quantity": 1, "amount": "2.00"}],
        "extras": [{"kind": "discount", "amount": "5.00"}]}), 201)
    order = made["transaction"]
    assert (order["extras"][0]["amount"], order["extras_not_spread"], order["lines_without_price"]) == ("-5.00", True, 1)
    assert made["warnings"] and order["total"] is None
    found = ok(api("GET", "/ledger/balance", scope="read"))
    assert (found["not_spread"], found["discounts_waiting"], found["acquired"], found["difference"]) == ("0.00", "-5.00", "2.00", "0.00")


def _buy_over_http(api, *keys):
    for key in keys:
        ok(api("POST", "/ledger/transactions", {"type": "buy", "date": "2026-12-01", "lines": [
            {"item": dump(thing(f"1/{key}")), "quantity": 1, "amount": "1.00"}]}), 201)


def _write(world, *lines):
    with open(world.path, "wb") as handle:
        handle.write(b"".join(line + b"\n" for line in lines))


def test_missing_entries_are_shown_brought_back_or_accepted_over_http(api, world):  # noqa: F811
    _buy_over_http(api, *"abc")
    with open(world.path, "rb") as handle:
        first = handle.read().splitlines()[0]
    _write(world, first)
    status = ok(api("GET", "/ledger/status", scope="read"))
    assert (status["state"], status["entries"], [m["seq"] for m in status["missing"]]) == ("missing_entries", 1, [2, 3])
    shown = ok(api("GET", "/ledger/repair", scope="admin", include_later=True))
    saved = ok(api("POST", "/ledger/repair", {"token": shown["token"], "include_later": True}, scope="admin"))
    assert (saved["state"], saved["entries"]) == ("ok", 3)
    _write(world, first)
    status = ok(api("GET", "/ledger/status", scope="read"))
    assert api("POST", "/ledger/missing/accept", {"token": "another"}, scope="admin").status_code == 409
    assert ok(api("POST", "/ledger/missing/accept", {"token": status["missing_token"]}, scope="admin"))["state"] == "ok"


def test_a_place_with_several_candidates_is_decided_by_the_owner_over_http(api, world):  # noqa: F811
    _buy_over_http(api, *"abc")
    with open(world.path, "rb") as handle:
        lines = handle.read().splitlines()
    _write(world, *lines[:2])
    _buy_over_http(api, "x")
    _write(world, *lines[:2], b"unreadable")
    shown = ok(api("GET", "/ledger/repair", scope="admin"))
    [row] = shown["changed"]
    assert (row["status"], shown["needs_acceptance"], len(row["candidates"])) == ("lost", True, 2)
    choose = f"3:{row['candidates'][1]['operation_id']}"
    chosen = ok(api("GET", "/ledger/repair", scope="admin", choose=choose))
    assert [c["status"] for c in chosen["changed"]] == ["unproven"]
    ok(api("POST", "/ledger/repair", {"token": chosen["token"], "choose": [choose], "accept_lost": True}, scope="admin"))
    assert len(ok(api("GET", "/ledger/transactions", scope="read"))["transactions"]) == 3
    assert api("GET", "/ledger/repair", scope="admin", choose="nonsense").status_code == 422


def test_a_repeated_request_gets_its_first_answer_even_if_the_entry_is_gone(api):
    order = {"type": "buy", "date": "2026-12-01", "lines": [{"item": dump(thing("1/a")), "quantity": 1, "amount": "1.00"}]}
    first = ok(api("POST", "/ledger/transactions", order, key="order"), 201)
    ok(api("DELETE", f"/ledger/transactions/{first['transaction']['id']}"))
    again = ok(api("POST", "/ledger/transactions", order, key="order"), 201)
    assert again == {**first, "replayed": True}
    assert ok(api("GET", "/ledger/transactions", scope="read"))["transactions"] == []

    product = {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 2, "cards_per_pack": 2}
    made = ok(api("POST", "/sealed/products", product, key="product"), 201)
    product_id = made["product"]["product"]["id"]
    stock = ok(api("POST", f"/sealed/products/{product_id}/stock", {"quantity": 1, "date": "2026-12-01", "total": "9.00"}), 201)
    opening = {"product_id": product_id, "date": "2026-12-05"}
    opened = ok(api("POST", "/openings", opening, key="open"), 201)
    cards = {"cards": [{"card": dump(card(1)), "source_ref": "s1"}]}
    placed = ok(api("POST", "/openings/assign", cards, key="cards"))
    ok(api("DELETE", f"/openings/{opened['opening']['id']}"))
    assert ok(api("POST", "/openings", opening, key="open"), 201) == {**opened, "replayed": True}
    repeated = ok(api("POST", "/openings/assign", cards, key="cards"))
    assert repeated["replayed"] and repeated["results"] == placed["results"]
    ok(api("DELETE", f"/ledger/transactions/{stock['transaction_id']}"))
    ok(api("DELETE", f"/sealed/products/{product_id}"))
    assert ok(api("POST", "/sealed/products", product, key="product"), 201)["product"]["product"]["id"] == product_id


def test_dates_in_filters_are_checked(api):
    assert api("GET", "/ledger/transactions", scope="read", since="banana").status_code == 422
    assert ok(api("GET", "/ledger/transactions", scope="read", since="2026-12-01", until="2026-12-31"))["transactions"] == []


def test_a_restore_preview_counts_the_ledger(world):
    from src.services.backup_service import entity_counts

    world.product()
    assert entity_counts({"ledger/journal.jsonl": world.path})["ledger_operations"] == 1


def test_a_product_changed_elsewhere_is_not_overwritten(api):
    start = {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 24}
    made = ok(api("POST", "/sealed/products", start), 201)["product"]
    url = f"/sealed/products/{made['product']['id']}"
    seen = made["revision"]
    theirs = ok(api("PUT", f"{url}?revision={seen}", {**start, "packs_per_box": 36}))["product"]
    assert theirs["revision"] != seen and ok(api("GET", url, scope="read"))["revision"] == theirs["revision"]
    refused = api("PUT", f"{url}?revision={seen}", {**start, "note": "mine"}, key="mine")
    body = refused.json()
    assert refused.status_code == 409 and body["code"] == "revision_changed"
    assert (body["current"]["revision"], body["current"]["product"]["packs_per_box"]) == (theirs["revision"], 36)
    assert (body["current"]["seen"]["revision"], body["current"]["seen"]["product"]["packs_per_box"]) == (seen, 24)
    assert ok(api("GET", url, scope="read"))["product"]["note"] == ""
    # The same change on two devices is no conflict, and a repeat after a lost answer gets the first one.
    assert ok(api("PUT", f"{url}?revision={seen}", {**start, "packs_per_box": 36}))["operation_id"] is None
    saved = ok(api("PUT", f"{url}?revision={theirs['revision']}", {**start, "note": "mine"}, key="mine2"))
    again = ok(api("PUT", f"{url}?revision={theirs['revision']}", {**start, "note": "mine"}, key="mine2"))
    assert again["replayed"] and again["operation_id"] == saved["operation_id"]
    # Unknown revision: refused too, and it says that it does not know what was seen.
    assert api("PUT", f"{url}?revision=other", start).json()["current"]["seen"] is None
    # Without a revision as before.
    assert ok(api("PUT", url, {**start, "note": "old client"}))["product"]["product"]["note"] == "old client"


def test_closed_packs_that_are_kept_keep_their_value(api, world):  # noqa: F811
    product = {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 4, "cards_per_pack": 1}
    product_id = ok(api("POST", "/sealed/products", product), 201)["product"]["product"]["id"]
    prices.price_adapter.cents[product_id] = 9600
    ok(api("POST", f"/sealed/products/{product_id}/stock", {"quantity": 1, "date": "2026-12-01", "total": "8.00"}), 201)
    opening = ok(api("POST", "/openings", {"product_id": product_id}), 201)["opening"]
    assert opening["packs"]["closed_worth"]["amount"] == "96.00" and opening["packs"]["closed_worth"]["by_share"]
    ok(api("POST", f"/openings/{opening['id']}/finish", {"packs": {"kept": 3, "sold": 1}, "sold_for": "20"}))

    def pack():
        return next(row for row in ok(api("GET", "/sealed/products", scope="read"))["products"] if row["product"]["type"] == "booster_pack")

    assert (pack()["price"]["amount"], pack()["price"]["confidence"]) == ("24.00", "low"), pack()
    assert ResultsService(world.ledger, world.store).results().totals.money["held_value"] == 7200
    prices.price_adapter.cents[pack()["product"]["id"]] = 3000  # a price of its own counts first
    assert pack()["price"]["amount"] == "30.00"


def test_finishing_with_a_number_for_each_reason(api):
    product = {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 4, "cards_per_pack": 1}
    product_id = ok(api("POST", "/sealed/products", product), 201)["product"]["product"]["id"]
    ok(api("POST", f"/sealed/products/{product_id}/stock", {"quantity": 1, "date": "2026-12-01", "total": "8.00"}), 201)
    opening = ok(api("POST", "/openings", {"product_id": product_id}), 201)["opening"]
    worth = opening["packs"]["closed_worth"]
    assert worth["amount"] is None and worth["by_share"] is False
    url = f"/openings/{opening['id']}/finish"
    assert api("POST", url, {"packs": {"kept": 3}}).status_code == 409
    assert api("POST", url, {"packs": {"kept": 4}, "packs_left": "sold"}).status_code == 422
    done = ok(api("POST", url, {"packs": {"kept": 1, "sold": 1, "given_away": 1, "lost": 1}, "sold_for": "5"}))["opening"]
    assert (done["status"], done["packs"]["taken_out"], done["packs"]["closed_worth"]) == ("finished", 4, None)


@pytest.mark.parametrize("name", ["set_codes", "fixed_cards"])
def test_a_left_out_list_of_a_product_is_not_emptied(api, name):  # noqa: F811
    product = {"name": "Tin", "type": "tin", "set_codes": ["TDE"], "fixed_cards": [{"item": {"kind": "card", "key": card(1).item().key}}]}
    made = ok(api("POST", "/sealed/products", product), 201)["product"]["product"]
    path = f"/sealed/products/{made['id']}"
    less = {key: value for key, value in product.items() if key != name}
    refused = api("PUT", path, less)
    assert refused.status_code == 422 and f"the list {name}" in refused.text, refused.text
    assert ok(api("GET", path, scope="read"))["product"][name] == made[name]
    ok(api("PUT", path, {**product, name: []}))
    ok(api("PUT", path, less))  # it holds nothing: nothing to lose
