"""MCP tools for purchases, sales, opened products and undo, against the real routes. All names and prices are invented."""

from pathlib import Path

import pytest

from src.api import routes_purchases
from src.services.sealed import events, openings, products
from src.services import purchases_service as purchases_module
from src.services import results_service, scan_into_opening
from src.services.ledger import service as ledger_module
from src.services.purchases_service import PurchasesService
from src.services.sealed import openings, products
from tests.ledger_helpers import card, collection_with, world  # noqa: F401
from tests.test_mcp_server import _call, _data, _error, app_env as shared_app_env, run  # noqa: F401


@pytest.fixture
def app_env(tmp_path_factory, monkeypatch):
    """The app in a folder of its own; ``world`` has the other one."""
    yield from shared_app_env.__wrapped__(tmp_path_factory.mktemp("app"), monkeypatch)


@pytest.fixture
def agent(app_env, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ledger_module, "ledger_service", world.ledger)
    monkeypatch.setattr(products, "product_service", world.products)
    monkeypatch.setattr(openings, "opening_service", world.openings)
    monkeypatch.setattr(events, "opening_events", events.OpeningEvents(world.ledger))
    monkeypatch.setattr(purchases_module, "purchases_service", PurchasesService(str(Path(world.path).parent.parent / "purchases"), world.ledger))
    monkeypatch.setattr(routes_purchases, "purchases_service", purchases_module.purchases_service)
    monkeypatch.setattr(results_service, "results_service", results_service.ResultsService(world.ledger, world.store))
    monkeypatch.setattr(scan_into_opening, "opening_scanner", scan_into_opening.OpeningScanner(world.operations, world.openings))
    collection_with(world, {})

    def use(name, scope="write", **args):
        return run(_call(app_env.api(scope), name, args))

    return use


def copies(world):  # noqa: F811
    return sum(e.quantity for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries)


def test_buy_open_correct_sell_and_undo(world, agent):  # noqa: F811
    assert _data(agent("info_whoami"))["features"]["openings"] is True
    product = _data(agent("sealed_create", product={"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 2,
                                                    "cards_per_pack": 2}))["product"]["product"]["id"]
    assert _data(agent("sealed_add_stock", product_id=product, quantity=1, date="2026-12-01", total="8.00", request_id="stock"))["stock"]["sealed"] == 1
    assert _data(agent("sealed_list"))["products"][0]["stock"]["known_cost"] == "8.00"
    opening = _data(agent("opening_start", product_id=product, date="2026-12-02", request_id="open"))["opening"]["id"]
    one = card(1, first_edition=False).model_dump(mode="json")
    first = _data(agent("opening_add_card", card=one, source_ref="r1", collection="main.json", opening_id=opening))
    again = _data(agent("opening_add_card", card=one, source_ref="r1", collection="main.json", opening_id=opening))
    assert again["replayed"] and copies(world) == 1
    pull = first["result"]["pull_id"]
    other = card(2, first_edition=False)
    _data(agent("opening_correct_card", pull_id=pull, changes={"card": other.model_dump(mode="json")}))
    _data(agent("opening_move_cards", cards=[pull], opening_id=opening, pack=2))
    assert [(p["pack"], p["item"]["label"]) for p in _data(agent("opening_get", opening_id=opening))["pulls"]] == [(2, other.item().label)]
    sale = {"type": "sell", "date": "2026-12-03", "lines": [{"item": other.item().model_dump(), "quantity": 1, "amount": "5.00"}],
            "apply_to": {"collection": "main.json"}}
    sold = _data(agent("ledger_record", transaction=sale, request_id="sale-1"))
    assert _data(agent("ledger_record", transaction=sale, request_id="sale-1"))["replayed"] and copies(world) == 0
    assert _data(agent("undo_list"))["operations"][0]["id"] == sold["operation_id"]
    _data(agent("undo_apply", operation_id=sold["operation_id"]))
    assert copies(world) == 1 and _data(agent("ledger_list", type="sell"))["transactions"] == []
    _data(agent("opening_take_out_card", card="r1"))
    assert copies(world) == 0
    assert "not_all_recorded" in _error(agent("opening_finish", opening_id=opening, request_id="end"))
    assert _data(agent("opening_finish", opening_id=opening, request_id="end", options={"packs_left": "not_scanned", "accept_missing_cards": True}))["opening"]["status"] == "finished"
    assert _data(agent("opening_list", status="finished"))["openings"][0]["id"] == opening
    assert _data(agent("ledger_results", group_by="area"))["totals"]


def test_an_order_is_received_corrected_and_removed(world, agent):  # noqa: F811
    line = {"item": card(1).item().model_dump(), "quantity": 2, "amount": "3.00", "expected": 2}
    order = _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": [line]}, request_id="order"))["transaction"]
    got = _data(agent("ledger_receive", transaction_id=order["id"]))["transaction"]
    fixed = {"type": "buy", "date": "2026-12-01", "lines": [{**line, "id": got["lines"][0]["id"], "amount": "4.00", "expected": 0}]}
    stale = agent("ledger_correct", transaction_id=order["id"], transaction=fixed, revision=order["revision"], request_id="stale")
    assert "409" in _error(stale)
    assert _data(agent("ledger_correct", transaction_id=order["id"], transaction=fixed, revision=got["revision"], request_id="fixed"))["transaction"]["total"] == "4.00"
    removed = _data(agent("ledger_remove", transaction_id=order["id"]))
    assert not world.ledger.book().lots and "undo_apply" in removed["undo"]


def test_removing_a_purchase_keeps_its_sealed_products_unless_told_otherwise(world, agent):  # noqa: F811
    product = _data(agent("sealed_create", product={"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 2,
                                                    "cards_per_pack": 2}))["product"]["product"]["id"]
    line = {"item": {"kind": "sealed", "key": product}, "quantity": 2, "amount": "16.00"}

    def buy(request_id):
        return _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": [line]}, request_id=request_id))["transaction"]["id"]

    def on_the_shelf():
        return _data(agent("sealed_list"))["products"][0]["stock"]["sealed"]

    kept = _data(agent("ledger_remove", transaction_id=buy("first")))
    assert kept["kept_sealed"] == 2 and "2 sealed products" in kept["changed"] and on_the_shelf() == 2
    assert _data(agent("sealed_list"))["products"][0]["stock"]["known_cost"] in (None, "0.00")
    gone = _data(agent("ledger_remove", transaction_id=buy("second"), with_cards=True))
    assert not gone.get("kept_sealed") and on_the_shelf() == 2


def test_an_order_with_an_accessory_is_corrected(world, agent):  # noqa: F811
    lines = [{"item": card(1).item().model_dump(), "quantity": 1}, {"item": {"kind": "accessory", "key": "test sleeves"}, "quantity": 2, "amount": "3.00"}]
    order = _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": lines}, request_id="o"))["transaction"]
    fixed = [{**line, "id": old["id"], "amount": amount} for line, old, amount in zip(lines, order["lines"], ("4.00", "3.00"))]
    done = _data(agent("ledger_correct", transaction_id=order["id"], transaction={"type": "buy", "date": "2026-12-01", "lines": fixed},
                       revision=order["revision"], request_id="c"))["transaction"]
    assert done["total"] == "7.00" and done["lines"][1]["item"]["kind"] == "accessory"
    areas = {line["key"]: line["copies_held"] for line in _data(agent("ledger_results", group_by="area"))["lines"]}
    assert areas == {"single": 1, "accessory": 2}


def test_a_card_that_needs_a_decision_is_not_reported_as_saved(world, agent):  # noqa: F811
    world.running_box()
    answer = _data(agent("opening_add_card", card=card(1, prefix="XYZ", first_edition=False).model_dump(mode="json"), source_ref="r1", collection="main.json"))
    assert answer["ok"] is False and copies(world) == 0


def test_a_read_key_reads_only(world, agent):  # noqa: F811
    opening = world.running_box()
    for name, args in (("undo_apply", {"operation_id": "op-0"}), ("opening_cancel", {"opening_id": opening}),
                       ("ledger_remove", {"transaction_id": "tx-0"}), ("sealed_create", {"product": {"name": "A", "type": "tin"}})):
        assert "403" in _error(agent(name, scope="read", **args)), name
    assert _data(agent("opening_list", scope="read"))["openings"][0]["id"] == opening
    _data(agent("opening_cancel", opening_id=opening))
    assert _data(agent("opening_list", scope="read"))["openings"] == []


def test_items_exactly_as_the_tool_describes_them(world, agent):  # noqa: F811
    collection_with(world, {card(1): 2})
    box = world.product()
    lines = [{"item": {"kind": "card", "key": card(1).item().key, "label": "Card"}, "quantity": 2, "amount": "3.50"},
             {"item": {"kind": "sealed", "key": box, "label": "Box"}, "quantity": 1, "amount": "9.00"}]
    _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": lines}, request_id="b"))
    sale = {"type": "sell", "date": "2026-12-02", "lines": [{**lines[0], "quantity": 1}], "apply_to": {"collection": "main.json"}}
    _data(agent("ledger_record", transaction=sale, request_id="s"))
    total = _data(agent("ledger_results"))["totals"]
    assert (total["copies_held"], total["copies_not_in_collection"], total["sold_cost"], total["realized"]) == (2, 0, "1.75", "1.75")
    lines[1]["item"]["key"] = "nope"
    assert "no sealed product nope" in _error(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": lines}, request_id="c"))


def test_what_records_money_needs_an_id_of_its_own(world, agent):  # noqa: F811
    for name, args in (("ledger_record", {"transaction": {"type": "expense", "date": "2026-12-01", "lines": [{"label": "Sleeves", "amount": "1.00"}]}}),
                       ("ledger_correct", {"transaction_id": "t", "transaction": {}, "revision": 1}),
                       ("sealed_add_stock", {"product_id": "p", "quantity": 1, "date": "2026-12-01"}),
                       ("opening_start", {"product_id": "p"}), ("opening_finish", {"opening_id": "o"})):
        assert "request_id" in _error(agent(name, **args)), name
    assert not world.ledger.list()


def test_a_parcel_that_an_assistant_reports_brings_its_cards(world, agent):  # noqa: F811
    """The import said that they wait until then. The repeated request adds them once, and correcting the order keeps the place."""
    into = {"into": "main.json"}
    line = {"item": card(1).item().model_dump(), "quantity": 2, "amount": "0.21", "expected": 2, "link": into}
    order = _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": [line]}, request_id="parcel"))["transaction"]
    kept = {name: value for name, value in line.items() if name != "link"}
    fixed = {"type": "buy", "date": "2026-12-01", "note": "a word", "lines": [{**kept, "id": order["lines"][0]["id"]}]}
    order = _data(agent("ledger_correct", transaction_id=order["id"], transaction=fixed, revision=order["revision"], request_id="word"))["transaction"]
    before = copies(world)
    for _ in range(2):
        got = _data(agent("ledger_receive", transaction_id=order["id"], received_on="2026-12-04", request_id="there"))
        assert got["collection"] == "main.json" and got["transaction"]["lines"][0]["expected"] == 0
        assert copies(world) == before + 2


def test_the_box_of_a_parcel_can_arrive_after_its_cards(world, agent):  # noqa: F811
    box = {"item": {"kind": "sealed", "key": world.product()}, "quantity": 1, "amount": "9.00", "expected": 1}
    cards = {"item": card(1).item().model_dump(), "quantity": 2, "amount": "1.00", "expected": 2, "link": {"into": "main.json"}}
    order = _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": [cards, box]}, request_id="both"))["transaction"]
    first, second = (line["id"] for line in order["lines"])
    before = copies(world)
    _data(agent("ledger_receive", transaction_id=order["id"], lines={first: 2}, received_on="2026-12-04", request_id="cards"))
    assert copies(world) == before + 2
    for _ in range(2):
        rest = _data(agent("ledger_receive", transaction_id=order["id"], received_on="2026-12-05", request_id="box"))
        assert "collection" not in rest and [line["expected"] for line in rest["transaction"]["lines"]] == [0, 0]
        assert copies(world) == before + 2
    assert "nothing of these" in _error(agent("ledger_receive", transaction_id=order["id"], request_id="more")).lower()
    _data(agent("undo_apply", operation_id=rest["operation_id"]))
    lines = _data(agent("ledger_list", type="buy"))["transactions"][0]["lines"]
    assert {line["id"]: line["expected"] for line in lines} == {first: 0, second: 1} and copies(world) == before + 2


@pytest.mark.parametrize("kind", ["buy", "sell", "adjust"])
def test_an_assistant_is_told_about_prices_only_when_removing_an_imported_purchase(agent, kind):
    line = {"item": card(1).item().model_dump(), "quantity": 1, "amount": "1.00", "link": {"import": "d-1"}}
    if kind == "adjust":
        line.update(reason="found")
    tx = _data(agent("ledger_record", transaction={"type": kind, "date": "2026-12-01", "lines": [line]}, request_id="record"))["transaction"]
    for again in [False, True]:
        removed = _data(agent("ledger_remove", transaction_id=tx["id"], request_id="remove"))
        assert bool(removed.get("replayed")) == again
        assert ("prices" in str(removed.get("warnings"))) == (kind == "buy")


def test_an_assistant_deletes_an_imported_order_with_its_cards(world, agent):  # noqa: F811
    line = {"item": card(1).item().model_dump(), "quantity": 2, "amount": "1.00", "expected": 2, "link": {"into": "main.json", "import": "d-1"}}
    order = _data(agent("ledger_record", transaction={"type": "buy", "date": "2026-12-01", "lines": [line]}, request_id="mine"))["transaction"]
    before = copies(world)
    _data(agent("ledger_receive", transaction_id=order["id"], received_on="2026-12-04", request_id="came"))
    gone = _data(agent("ledger_remove", transaction_id=order["id"], with_cards=True, request_id="gone"))
    assert gone["cards_removed"] == {"main.json": 2} and "2 of its cards" in gone["changed"] and copies(world) == before
    _data(agent("undo_apply", operation_id=gone["operation_id"]))
    assert copies(world) == before + 2
