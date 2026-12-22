"""Orders live in the ledger only; those of the old list move there once. Every order here is invented."""

import json
import os
import random
import threading
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from src.api import common, routes_purchases
from src.core.models import CollectionCard, CollectionEntry, CollectionVariant
from src.services import backup_service
from src.services import operations as operations_module
from src.services import purchases_service as purchases_module
from src.services import results_service as results_module
from src.services.ledger.model import Transaction
from src.services.ledger.service import TransactionInput
from src.services.operations import Parts
from src.services.price_history import PriceHistoryStore
from src.services.purchase_import import delete_order_with_cards
from src.services.purchases_service import DuplicateOrderError, PurchaseItem, PurchaseOrder, PurchaseOrderInput, PurchasesService
from src.services.results_service import ResultsService
from src.services.sales import ApplyTo, SaleService
from src.services.stack_history import certain_copies
from src.services.undo_service import UndoService
from tests.ledger_helpers import card, collection_with, correct_catalog, world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401


def one(number, quantity=1, price=0.0, **more):
    c = card(number)
    return {"card_id": c.card_id, "variant_id": c.variant_id, "card_name": c.name, "set_code": c.set_code, "rarity": c.rarity, "quantity": quantity,
            "unit_price": price, "condition": "Near Mint", "language": "EN", "first_edition": False, "collection": "main.json",
            "storage_location": "Box", "source_line": f"{quantity}x {c.name}", **more}


def order(id, *items, **more):
    fields = {"platform": "cardmarket", "external_order_id": f"77{id}", "seller": "Fictional Shop", "order_date": "2026-10-03",
              "source": "cardmarket-import", "created_at": "2026-10-04T10:00:00+00:00", "updated_at": "2026-10-04T10:00:00+00:00", "id": id, **more}
    return PurchaseOrder(**fields, items=[PurchaseItem(**item) for item in items])


SEALED = {"kind": "sealed", "product_name": "Test Defenders Booster Box", "quantity": 2, "unit_price": 45.0, "language": "EN"}
ORDERS = [
    order("plain", one(1, 3, 0.3333), one(2, 1, 9.95), shipping=1.4, fees=0.1, total=12.45, received_date="2026-10-06", attachments=["plain-a.pdf"]),
    order("sealed", SEALED, one(3, 1, 2.0), total=None),
    order("unknown", one(4, 2, 0.0), one(5, 1, 1.0), shipping=1.0, total=5.0),
    order("free", one(6, 1, 0.0), one(7, 1, 3.0), total=3.0),
    order("nodate", one(8, 1, 4.0), order_date=None, total=4.0),
    order("empty", total=7.5),
    order("undone", one(9, 2, 1.0, added_to_collection=False), status="undone", total=2.0),
    order("dollar", one(10, 1, 6.0), currency="USD"),
    order("differs", one(11, 1, 2.0), total=1.5),
    order("noprinting", one(12, 1, 2.5, variant_id=None)),
]


def save_old(service, orders):
    os.makedirs(service.directory, exist_ok=True)
    with open(service.path, "w", encoding="utf-8") as handle:
        json.dump({"schema_version": 1, "orders": {o.id: o.model_dump(mode="json") for o in orders}}, handle)


@pytest.fixture
def service(world, tmp_path, monkeypatch):  # noqa: F811
    service = PurchasesService(str(tmp_path / "purchases"), world.ledger)
    service.products = world.products
    monkeypatch.setattr(purchases_module, "purchases_service", service)
    monkeypatch.setattr(routes_purchases, "purchases_service", service)
    monkeypatch.setattr(common, "persistence_manager", lambda: world.store)
    monkeypatch.setattr(routes_purchases.pricing_service, "history", PriceHistoryStore(
        path=str(tmp_path / "prices" / "history.json"), legacy_daily_path=str(tmp_path / "none1"), legacy_offers_path=str(tmp_path / "none2")))
    monkeypatch.setattr(results_module, "results_service", ResultsService(world.ledger, world.store))
    collection_with(world, {card(n): 3 for n in (1, 2, 3, 4, 5, 6, 7, 10)})  # not 11: sold long ago
    edit(world, lambda entries: [setattr(e, "storage_location", "Box") for e in entries])
    save_old(service, ORDERS)
    return service


def edit(world, change, number=None, **more):  # noqa: F811
    """``change(entries)`` of one card, or of every card, as the owner does it in the collection."""
    def work(collection):
        for c in collection.cards:
            for v in c.variants:
                if number in (None, c.card_id - 1000):
                    change(v.entries)
        return True

    world.store.update_collection("main.json", work)


def look(api):  # noqa: F811
    return ok(api("GET", "/ledger/old-orders", scope="read"))


def move(api, status=201, key=None, token=None):  # noqa: F811
    return ok(api("POST", "/ledger/old-orders/move", {"token": token or look(api)["token"]}, key=key), status)


def same(service, before):
    after = shown(service)
    assert after.keys() == before.keys()
    for i in before:
        assert {k: v for k, v in after[i].items() if v != before[i][k]} == {}, (i, before[i])


def shown(service):
    return {o.id: o.public() for o in service.list_orders()}


def test_the_dry_run_names_everything_and_changes_nothing(world, service, api, tmp_path):  # noqa: F811
    before = open(service.path, "rb").read()
    found = look(api)
    rows = {r["order_id"]: r for r in found["orders"]}
    assert {i: r["action"] for i, r in rows.items()} == {
        "plain": "move", "sealed": "move", "unknown": "move", "free": "move", "dollar": "move", "differs": "move", "noprinting": "move",
        "nodate": "note", "empty": "note", "undone": "note"}
    assert {i for i, r in rows.items() if r["difference"] != "0.00"} == {"unknown", "nodate", "empty", "differs"}
    assert (rows["unknown"]["old_total"], rows["unknown"]["new_total"], rows["unknown"]["copies_without_price"]) == ("5.00", "2.00", 2)
    assert (rows["free"]["copies_without_price"], rows["differs"]["difference"], rows["undone"]["old_total"]) == (0, "0.50", "0.00")
    assert {r["order_id"] for r in found["unclear"]} == {"unknown", "nodate", "empty", "dollar", "differs", "noprinting"}
    assert "no date" in rows["nodate"]["reasons"][0] and "no items" in rows["empty"]["reasons"][0]
    assert found["totals"] == [{"currency": "EUR", "old_total": "127.95", "new_total": "113.95", "difference": "-14.00"},
                               {"currency": "USD", "old_total": "6.00", "new_total": "6.00", "difference": "0.00"}]
    assert found["new_products"] == ["Test Defenders Booster Box"]
    assert [(n["item"].split("/")[0], n["copies"]) for n in found["not_in_collection"]] == [("card:1011", 1)]
    assert not world.ledger.operations() and open(service.path, "rb").read() == before
    assert "10 older orders" in " ".join(ok(api("GET", "/ledger/results", scope="read"))["notes"])


def test_moving_keeps_the_form_and_the_file_and_can_be_undone_and_repeated(world, service, api):  # noqa: F811
    file, before, summary = open(service.path, "rb").read(), shown(service), service.spend_summary()
    done = move(api, key="k")
    assert (done["orders"], done["notes"], done["copies"], done["warnings"]) == (7, 3, 15, [])
    same(service, before)
    assert service.spend_summary() == summary  # /purchases answers as it did
    assert service.waiting() == 0 and open(service.path, "rb").read() == file
    [copy] = Path(service.directory).glob("purchases-before-ledger-*.json")
    assert copy.read_bytes() == file

    lots = {lot.item.key.split("/")[0]: lot for lot in world.ledger.book().lots.values()}
    assert (lots["1001"].cost, lots["1004"].cost, lots["1006"].cost, lots["1010"].cost) == (114, None, 0, None)  # 1.00 and its share of 1.50
    assert "1008" not in lots and "1009" not in lots

    again = move(api)
    assert (again["operation_id"], again["orders"]) == (None, 0) and look(api)["already_moved"] == 10
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert not world.ledger.book().lots and shown(service) == before and service.waiting() == 10
    assert move(api)["orders"] == 7 and shown(service) == before and len(world.ledger.book().lots) == len(lots)


def test_the_same_request_twice_and_an_old_preview(world, service, api):  # noqa: F811
    token = look(api)["token"]
    first, second = move(api, key="k", token=token), move(api, key="k", token=token)
    assert second["replayed"] and second["operation_id"] == first["operation_id"] and second["orders"] == 7
    ok(api("POST", "/undo", {"operation_id": first["operation_id"]}))
    save_old(service, ORDERS + [order("late", one(1, 1, 1.0))])
    assert api("POST", "/ledger/old-orders/move", {"token": token}).status_code == 409
    assert not world.ledger.book().lots


def test_undo_is_refused_once_a_copy_was_sold(world, service, api):  # noqa: F811
    done = move(api)
    world.ledger.record(TransactionInput(type="sell", date="2026-11-01", lines=[{"item": card(1).item(), "quantity": 1, "amount": "3.00"}]))
    assert api("POST", "/undo", {"operation_id": done["operation_id"]}).status_code == 409
    refused = api("DELETE", "/purchases/plain", remove_cards=True)
    assert refused.status_code == 409, refused.text
    assert sum(v.total_quantity for c in world.store.load_collection("main.json").cards for v in c.variants if c.card_id == 1001) == 3
    assert "plain" in shown(service)


def test_what_the_ledger_has_already_is_not_doubled(world, service, api):  # noqa: F811
    tx = world.ledger.record(TransactionInput(type="buy", date="2026-10-03", platform="cardmarket", reference="77plain", lines=[
        {"item": card(1).item(), "quantity": 3, "amount": "1.00"}])).result["id"]
    save_old(service, [ORDERS[0], ORDERS[0].model_copy(update={"id": "twin"})])
    found = look(api)
    assert [r["action"] for r in found["orders"]] == ["linked", "there"] and len(found["unclear"]) == 2
    assert move(api)["copies"] == 0
    assert [lot.quantity for lot in world.ledger.book().lots.values()] == [3]
    [only] = service.list_orders()
    assert only.attachments == ["plain-a.pdf"] and service.get_order("twin").id == only.id == service.get_order(tx).id


def test_the_same_number_twice_in_the_old_list_is_said(world, service, api):  # noqa: F811
    save_old(service, [ORDERS[0], ORDERS[0].model_copy(update={"id": "twin"})])
    assert all("more than once" in r["reasons"][0] for r in look(api)["orders"])


def test_changing_or_deleting_an_order_before_the_move(world, service, api):  # noqa: F811
    data = PurchaseOrderInput(**{k: v for k, v in ORDERS[4].model_dump().items() if k in PurchaseOrderInput.model_fields})
    service.update_order("nodate", data.model_copy(update={"order_date": "2026-10-09"}))
    service.delete_order("differs")
    assert [lot.item.key.split("/")[0] for lot in world.ledger.book().lots.values()] == ["1008"]
    assert "differs" not in shown(service) and look(api)["already_moved"] == 2
    move(api)
    assert "differs" not in shown(service) and len(shown(service)) == 9
    with pytest.raises(KeyError):
        service.get_order("differs")
    with pytest.raises(DuplicateOrderError):
        service.create_order(data)


def test_a_ledger_purchase_in_the_old_form_survives_being_sent_back(world, service, api):  # noqa: F811
    product = world.product(name="Renamed Box")
    tx = world.ledger.record(TransactionInput(type="buy", date="2026-10-03", platform="Card Fair", counterparty="Fictional Shop", note="hall 3", lines=[
        {"item": card(1).item(), "quantity": 3, "amount": "10.00"}, {"item": card(2).item(), "quantity": 1},
        {"item": world.products.get(product).item("EN"), "quantity": 1, "amount": "50.00"}],
        extras=[{"kind": "shipping", "amount": "2.00"}, {"kind": "other", "amount": "1.00"}, {"kind": "discount", "amount": "4.00"}])).result["id"]
    seen = service.get_order(tx)
    assert (seen.platform, seen.shipping, seen.public()["total"], seen.items[0].unit_price) == ("other", 3.0, 59.0, 3.3333)
    before = world.ledger.records("tx", Transaction)[tx]
    ok(api("PUT", f"/purchases/{tx}", {**{k: v for k, v in seen.public().items() if k in PurchaseOrderInput.model_fields}, "notes": "hall 4"}))
    after = world.ledger.records("tx", Transaction)[tx]
    assert after.note == "hall 4" and after.lines == before.lines and after.platform == "card fair"
    assert sorted((e.kind, e.amount) for e in after.extras) == sorted((e.kind, e.amount) for e in before.extras)
    assert service.get_order(tx).public()["total"] == 59.0


def test_deleting_removes_the_cards_and_undone_orders_own_none(world, service, api):  # noqa: F811
    move(api)
    names = {c.card_id: v for c in world.store.load_collection("main.json").cards for v in c.variants}
    result = delete_order_with_cards(service, "plain", remove_cards=True, history=routes_purchases.pricing_service.history)
    left = {c.card_id: v.total_quantity for c in world.store.load_collection("main.json").cards for v in c.variants}
    assert names[1001].total_quantity == 3 and 1001 not in left and left[1002] == 2 and result["cards_removed"] == {"main.json": 4}
    assert "plain" not in shown(service)
    service.mark_undone("free")
    assert service.get_order("free").status == "undone"
    assert not [l for l in world.ledger.book().lots.values() if l.item.key.startswith(("1001/", "1006/", "1007/"))]


def test_a_broken_old_file_is_said_and_never_touched(world, service, api):  # noqa: F811
    open(service.path, "w").write("{broken")
    assert api("GET", "/ledger/old-orders").status_code == 422
    assert "could not be read" in " ".join(ok(api("GET", "/ledger/results"))["notes"])
    assert open(service.path).read() == "{broken"


@pytest.mark.parametrize("seed", range(12))
def test_invented_orders_of_any_kind_stay_the_same_and_add_up(world, service, api, seed):  # noqa: F811
    dice = random.Random(seed)
    orders = []
    for n in range(40):
        currency = dice.choice(["EUR", "EUR", "USD", "JPY"])
        yen = 100 if currency == "JPY" else 1  # there is no fraction of a yen
        items = [one(dice.randrange(1, 15), dice.choice([1, 2, 3, 7, 120]), dice.choice([0.0, 0.02, 0.3333, 1.99, 12.5] if yen == 1 else [0.0, 30.0, 180.0]), first_edition=dice.choice([None, True, False]))
                 if dice.random() < 0.85 else {**SEALED, "product_name": dice.choice(["Tin A", "Deck B"]), "unit_price": dice.choice([0.0, 19.99 if yen == 1 else 2000.0])}
                 for _ in range(dice.randrange(0, 5))]
        orders.append(order(f"o{n}", *items, currency=currency, shipping=round(dice.choice([0, 1.15]) * yen, 2), fees=round(dice.choice([0, 0.35]) * yen, 2),
                            order_date=dice.choice([None, "2026-01-05", "2026-06-05", "2026-06-05"]), status=dice.choice(["active"] * 5 + ["undone"]),
                            total=dice.choice([None, None, 0.0, 25.0]), external_order_id=dice.choice([None, f"n{n}", "n1"])))
    save_old(service, orders)
    before, plan = shown(service), look(api)
    done = move(api)
    same(service, before)
    assert done["copies"] == sum(l.quantity for l in world.ledger.book().lots.values()) == sum(
        i.quantity for o in orders if o.status == "active" and o.order_date for i in o.items)
    for row in plan["orders"]:
        assert row["reasons"] or row["difference"] in ("0.00", "0")
    lots = {l.id: (l.quantity, l.cost) for l in world.ledger.book().lots.values()}
    for i in dice.sample(sorted(i for i, o in before.items() if o["status"] == "active"), 10):  # sent back as it was: no money changes
        fields = {k: v for k, v in before[i].items() if k in PurchaseOrderInput.model_fields}
        service.update_order(i, PurchaseOrderInput(**{**fields, "external_order_id": f"new-{i}"}))
        assert {l.id: (l.quantity, l.cost) for l in world.ledger.book().lots.values()} == lots


# --------------------------------------------------------------------------- deleting an order with its cards


@pytest.fixture
def bought(world, service, api):  # noqa: F811
    """Two copies of card 20 owned long before in Binder; an order of two more, put into Box."""
    c = card(20)
    old = CollectionEntry(quantity=2, storage_location="Binder", condition="Near Mint", language="EN", first_edition=False, purchase_price=50.0)

    def add(collection):
        collection.cards.append(CollectionCard(card_id=c.card_id, name=c.name, variants=[CollectionVariant(
            variant_id=c.variant_id, set_code=c.set_code, rarity=c.rarity, entries=[old, old.model_copy(update={"storage_location": "Box", "purchase_price": 1.0})])]))
        return True

    world.store.update_collection("main.json", add)
    made = ok(api("POST", "/purchases", {"order_date": "2026-10-03", "items": [one(20, 2, 1.0, added_to_collection=True)]}, key="o"), 201)

    def delete():
        gone = ok(api("DELETE", f"/purchases/{made['id']}", remove_cards=True))
        left = {e.storage_location: e.quantity for x in world.store.load_collection("main.json").cards if x.card_id == 1020 for v in x.variants for e in v.entries}
        return left, sum(gone["cards_removed"].values()), gone["warnings"]

    return delete


def test_only_the_copies_of_the_order_leave(bought):
    assert bought() == ({"Binder": 2}, 2, [])


def test_copies_removed_by_hand_are_not_replaced_by_older_ones(world, bought):  # noqa: F811
    edit(world, lambda entries: entries.pop(), 20)
    left, removed, warnings = bought()
    assert (left, removed) == ({"Binder": 2}, 0) and "2 of 2 copies" in warnings[0]


def test_copies_that_came_to_the_place_later_stay(world, bought):  # noqa: F811
    edit(world, lambda entries: entries.pop(), 20)
    edit(world, lambda entries: entries.append(entries[0].model_copy(update={"storage_location": "Box", "quantity": 5})), 20)
    assert bought()[:2] == ({"Binder": 2, "Box": 5}, 0)


def test_copies_are_found_where_recorded_moves_led(world, bought):  # noqa: F811
    edit(world, lambda entries: setattr(entries[1], "storage_location", "Drawer"), 20)

    def split(entries):
        entries[1].quantity = 1
        entries.append(entries[1].model_copy(update={"storage_location": "Shelf"}))

    edit(world, split, 20)
    assert bought() == ({"Binder": 2}, 2, [])


def test_after_mixing_with_older_copies_only_what_is_certain_leaves(world, bought):  # noqa: F811
    def together(entries):
        entries[0].quantity = 4
        entries.pop()

    edit(world, together, 20)  # 2 old and 2 of the order in Binder
    edit(world, lambda entries: setattr(entries[0], "quantity", 3), 20)  # one leaves, nobody says which
    left, removed, warnings = bought()
    assert (left, removed) == ({"Binder": 2}, 1) and "1 of 2 copies" in warnings[0]


def test_a_sale_from_a_mixed_stack_leaves_only_what_is_certain(world, bought):  # noqa: F811
    def together(entries):
        entries[0].quantity = 4
        entries.pop()

    edit(world, together, 20)
    world.ledger.record(TransactionInput(type="buy", date="2026-09-01", lines=[{"item": card(20).item(), "quantity": 2, "amount": "100.00"}]))
    SaleService(world.operations).record(  # the oldest purchase is sold first
        TransactionInput(type="sell", date="2026-11-01", lines=[{"item": card(20).item(), "quantity": 1, "amount": "60.00"}]), ApplyTo(collection="main.json"))
    left, removed, warnings = bought()  # the sale took one of four equal copies: which one, nobody can say
    assert (left, removed) == ({"Binder": 2}, 1) and "1 of 2 copies" in warnings[0]


def test_a_repeated_order_is_recorded_once(world, service, api):  # noqa: F811
    body = {"order_date": "2026-10-03", "items": [one(1, 1, 1.0)]}
    first = ok(api("POST", "/purchases", body, key="k"), 201)
    service.delete_order(first["id"])
    again = ok(api("POST", "/purchases", body, key="k"), 201)
    assert again["replayed"] and again["id"] == first["id"] and not world.ledger.book().lots
    assert api("POST", "/purchases", {**body, "seller": "Another"}, key="k").status_code == 409


@pytest.mark.parametrize("seed", range(30))
def test_never_more_than_the_copies_of_the_order(seed):
    """Every copy has a name here, so it is known which are the order's. Random moves and removals; none but those may count."""
    dice = random.Random(seed)
    places = ["A", "B", "C"]
    copies = [("old", dice.choice(places)) for _ in range(dice.randrange(5))] + [("order", "A") for _ in range(dice.randrange(1, 5))]

    def rows():
        count = Counter(place for _, place in copies)
        return {"cards": {p: {"card_id": 1, "variant_id": "v", "condition": "NM", "language": "EN", "first_edition": False, "storage_location": p,
                              "storage_position": None, "quantity": n} for p, n in count.items()}}

    start, changes = {("NM", "EN", False, "A", None): sum(who == "order" for who, _ in copies)}, []
    for _ in range(8):
        before = rows()
        step = dice.choice(["move", "move", "remove", "add", "all"])
        source, target = dice.sample(places, 2)
        here = [c for c in copies if c[1] == source]
        for c in here if step == "all" else dice.sample(here, dice.randrange(len(here) + 1)) if step != "add" else ():
            copies.remove(c)
            if step != "remove":
                copies.append((c[0], target))
        if step == "add":
            copies.append(("old", source))
        changes.append({"before": before, "after": rows()})
        found = certain_copies(start, (1, "v"), changes, set())
        for (_, _, _, place, _), count in found.items():
            assert count <= sum(c == ("order", place) for c in copies)


# --------------------------------------------------------------------------- one undo for all of it


def everything(world, service):  # noqa: F811
    """All that belongs to an order, in every store."""
    stacks = {}
    for name in world.store.list_collections():
        for c in world.store.load_collection(name).cards:
            for v in c.variants:
                for e in v.entries:
                    row = {**e.model_dump(mode="json"), "market_value": e.market_value or None, "card": c.name, "code": v.set_code, "rarity": v.rarity, "variant": v.variant_id}
                    stacks[f"{name} {v.variant_id} {e.storage_location} {e.condition} {e.language} {e.first_edition}"] = row
    history = routes_purchases.pricing_service.history
    return {"stacks": stacks, "orders": shown(service), "lots": sorted((l.id, l.item.key, l.quantity, l.cost) for l in world.ledger.book().lots.values()),
            "points": sorted(json.dumps([key, p], sort_keys=True) for key, one in history.series().items() for p in one["points"])}


@pytest.fixture
def two_files(world, service, api, monkeypatch):  # noqa: F811
    """An order whose cards lie in two collections, with everything a copy can have; ``(order id, delete, undo)``."""
    monkeypatch.setattr(operations_module, "RETRY_SECONDS", 3600.0)
    c, d = card(20), card(21, rarity="Rare")
    collection_with(world, {d: 1}, "second.json")
    details = {"condition": "Excellent", "language": "DE", "first_edition": True, "purchase_date": "2026-10-03", "purchase_price": 3.33, "storage_location": "Shelf"}

    def fill(collection):
        collection.cards = [x for x in collection.cards if x.card_id != d.card_id]
        for one_card, quantity in ((c, 2), (d, 1)):
            collection.cards.append(CollectionCard(card_id=one_card.card_id, name=one_card.name, variants=[CollectionVariant(
                variant_id=one_card.variant_id, set_code=one_card.set_code, rarity=one_card.rarity, entries=[CollectionEntry(quantity=quantity, **details)])]))
        return True

    for name in ("main.json", "second.json"):
        world.store.update_collection(name, fill)
    where = {"condition": "Excellent", "language": "DE", "first_edition": True, "storage_location": "Shelf", "added_to_collection": True}
    items = [one(20, 2, 3.33, **where), {**one(20, 2, 3.33, **where), "collection": "second.json"},
             {**one(21, 1, 3.33, **where), "variant_id": d.variant_id, "rarity": "Rare", "collection": "second.json"}]
    made = ok(api("POST", "/purchases", {"order_date": "2026-10-03", "platform": "cardmarket", "external_order_id": "7001", "seller": "Fictional Shop",
                                         "shipping": 1.5, "items": items}, key="o"), 201)

    def delete(key=None):
        return ok(api("DELETE", f"/purchases/{made['id']}", key=key, remove_cards=True))

    return made["id"], delete, lambda operation: api("POST", "/undo", {"operation_id": operation})


def test_one_undo_brings_all_of_an_order_back(world, service, api, two_files):  # noqa: F811
    order_id, delete, undo = two_files
    before = everything(world, service)
    gone = delete()
    after = everything(world, service)
    assert gone["cards_removed"] == {"main.json": 2, "second.json": 3} and gone["price_points_removed"] == len(before["points"]) == 3
    assert not after["points"] and order_id not in after["orders"] and not [k for k in after["stacks"] if "Shelf" in k and "vTDE20" in k]
    for file in ("main.json", "second.json"):  # both collections offer the undo
        assert ok(api("GET", f"/undo?scope=collection:{file}"))["operations"][0]["id"] == gone["operation_id"]
    done = ok(undo(gone["operation_id"]))
    assert done["warnings"] == [] and everything(world, service) == before
    again = delete()  # what was undone does not count as a removal by hand
    assert again["cards_removed"] == gone["cards_removed"] and everything(world, service) == after
    UndoService.undo_last(world.store, world.operations.changelog, "second.json")  # from the page of the other collection
    assert everything(world, service) == before
    assert undo(again["operation_id"]).status_code == 409


def test_keeping_the_cards_has_one_undo_too(world, service, api, two_files):  # noqa: F811
    order_id, _, undo = two_files
    before = everything(world, service)
    gone = ok(api("DELETE", f"/purchases/{order_id}", remove_cards=False))
    assert everything(world, service)["stacks"] == before["stacks"] and not everything(world, service)["points"]
    ok(undo(gone["operation_id"]))
    assert everything(world, service) == before


@pytest.mark.parametrize("file", ["main.json", "second.json"])
def test_undo_after_another_change(world, service, api, two_files, file):  # noqa: F811
    _, delete, undo = two_files
    before = everything(world, service)
    gone = delete()

    def other(collection):  # another card: harmless
        collection.cards.append(CollectionCard(card_id=1050, name="Other", variants=[CollectionVariant(
            variant_id="o", set_code="TDE-EN050", rarity="Common", entries=[CollectionEntry(quantity=1)])]))
        return True

    world.store.update_collection(file, other)

    def same(collection):  # a copy in the very place of the order's
        collection.cards.append(CollectionCard(card_id=1020, name="Test Card 20", variants=[CollectionVariant(
            variant_id=card(20).variant_id, set_code=card(20).set_code, rarity="Common", entries=[
                CollectionEntry(quantity=1, condition="Excellent", language="DE", first_edition=True, storage_location="Shelf")])]))
        return Parts({}, "Added one copy")

    later = world.operations.run("add", same, collection=file)
    now = everything(world, service)
    refused = undo(gone["operation_id"])
    assert refused.status_code == 409 and "Added one copy" in refused.text and "everything stays as it is now" in refused.text
    assert everything(world, service) == now, "all of it or nothing"
    ok(undo(later.operation_id))
    ok(undo(gone["operation_id"]))
    found = everything(world, service)
    assert {k: v for k, v in found["stacks"].items() if v["card"] != "Other"} == before["stacks"] and len(found["stacks"]) == len(before["stacks"]) + 1
    assert {k: v for k, v in found.items() if k != "stacks"} == {k: v for k, v in before.items() if k != "stacks"}


def test_every_line_of_an_order_keeps_its_price(world, service, api):  # noqa: F811
    lines = [one(20, 1, 3.0), one(20, 2, 4.0)]
    ok(api("POST", "/purchases", {"order_date": "2026-10-03", "platform": "cardmarket", "external_order_id": "7002", "seller": "Fictional Shop", "items": lines}), 201)
    points = [p for series in routes_purchases.pricing_service.history.series().values() for p in series["points"]]
    assert sorted((p["p"], p["x"]["quantity"]) for p in points) == [(3.0, 1), (4.0, 2)]


def test_what_was_recorded_since_stays_and_is_said(world, service, api, two_files):  # noqa: F811
    order_id, delete, undo = two_files
    order = next(o for o in ok(api("GET", "/purchases"))["orders"] if o["id"] == order_id)
    gone = delete()
    fields = {k: v for k, v in order.items() if k in PurchaseOrderInput.model_fields}
    fields["items"] = [{**item, "unit_price": 4.44} for item in fields["items"][:1]]
    twin = ok(api("POST", "/purchases", fields), 201)
    warnings = ok(undo(gone["operation_id"]))["warnings"]
    assert len(warnings) == 1 and "there twice now" in warnings[0]
    points = [p for one in routes_purchases.pricing_service.history.series().values() for p in one["points"]]
    assert sorted(p["x"]["order_id"] for p in points) == sorted([twin["id"], *[order_id] * 3])  # nobody's price is lost


def test_the_same_key_deletes_once(world, service, api, two_files):  # noqa: F811
    order_id, delete, _ = two_files
    first, again = delete("k"), delete("k")
    assert again == {**first, "replayed": True} and len(world.operations.list()) == 1
    assert api("DELETE", f"/purchases/{order_id}", key="other", remove_cards=True).status_code == 404
    assert api("DELETE", f"/purchases/{order_id}", key="k", remove_cards=False).status_code == 409


def test_a_second_file_that_cannot_be_written_follows_later(world, service, api, two_files, monkeypatch):  # noqa: F811
    _, delete, undo = two_files
    before, save = everything(world, service), world.store.save_collection

    def full(collection, filename, **more):
        if filename == "second.json":
            raise OSError(28, "No space left on device")
        return save(collection, filename, **more)

    monkeypatch.setattr(world.store, "save_collection", full)
    gone = delete()
    assert any("second.json: could not be written yet" in w for w in gone["warnings"]) and world.operations.pending()
    monkeypatch.setattr(world.store, "save_collection", save)
    assert world.operations.recover() == 0
    assert not [k for k in everything(world, service)["stacks"] if "vTDE20" in k]
    ok(undo(gone["operation_id"]))
    assert everything(world, service) == before
    # If the first file cannot be written, nothing is deleted.
    monkeypatch.setattr(world.store, "save_collection", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    order_id = two_files[0]
    assert api("DELETE", f"/purchases/{order_id}", remove_cards=True).status_code == 507
    assert everything(world, service) == before


def test_prices_that_could_not_be_written_are_not_taken_for_written(world, service, api, two_files, monkeypatch):  # noqa: F811
    order_id, history = two_files[0], routes_purchases.pricing_service.history
    points = history.order_points(order_id)
    with monkeypatch.context() as broken:
        broken.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        for change in (lambda: history.remove_order_points(order_id), lambda: history.restore_points([{**p, "point": {**p["point"], "t": "2026-01-01"}} for p in points], summary="")):
            with pytest.raises(OSError):
                change()
            assert history.order_points(order_id) == points
    assert history.remove_order_points(order_id) == len(points) == 3


# --------------------------------------------------------------------------- findings of the third review


def dry_and_move(api):  # noqa: F811
    found = look(api)
    ok(api("POST", "/ledger/old-orders/move", {"token": found["token"]}), 201)
    return found


def bought_here(world, *lines, **more):  # noqa: F811
    fields = {"type": "buy", "date": "2026-10-03", "platform": "cardmarket", "counterparty": "Fictional Shop", **more}
    return world.ledger.record(TransactionInput(**fields, lines=[{"item": i, "quantity": n, "amount": a} for i, n, a in lines])).result["id"]


@pytest.mark.parametrize("change", ["cards gone", "product", "purchase"])
def test_the_token_covers_all_that_was_shown(world, service, api, change):  # noqa: F811
    save_old(service, [ORDERS[0], ORDERS[1]])
    found = look(api)
    if change == "cards gone":
        edit(world, lambda entries: entries.clear(), 1)
    elif change == "product":
        world.product(name="Test Defenders Booster Box")
    else:
        bought_here(world, (card(1).item(), 3, "1.00"))
    assert api("POST", "/ledger/old-orders/move", {"token": found["token"]}).status_code == 409
    assert look(api)["token"] != found["token"] and not [o for o in world.ledger.list() if o.id == "plain"]


def test_each_purchase_of_the_ledger_counts_once_and_in_its_currency(world, service, api):  # noqa: F811
    bought_here(world, (card(1).item(), 3, "12.45"), reference="100")
    bought_here(world, (card(2).item(), 1, "1.00"), reference="200", currency="USD", fx_rate="0.9")
    twice = {"external_order_id": "100", "total": None}
    save_old(service, [order("a", one(1, 3, 4.15), **twice), order("b", one(1, 3, 4.15), **twice), order("c", one(2, 1, 1.0), external_order_id="200")])
    found = dry_and_move(api)
    assert {t["currency"]: (t["old_total"], t["new_total"], t["difference"]) for t in found["totals"]} == {
        "EUR": ("25.90", "12.45", "-13.45"), "USD": ("0.00", "1.00", "1.00")}
    rows = {o["order_id"]: o for o in found["orders"]}
    assert [rows[i]["new_total"] for i in "ab"] == ["12.45", "0.00"] and "counted once" in " ".join(rows["b"]["reasons"])
    assert (rows["c"]["new_currency"], rows["c"]["new_total"], rows["c"]["difference"]) == ("USD", "1.00", None)
    assert "in USD, the old list in EUR" in " ".join(rows["c"]["reasons"])


def test_a_linked_order_keeps_its_details(world, service, api):  # noqa: F811
    there = bought_here(world, (card(1).item(), 3, "3.00"), (card(2).item(), 1, "5.00"), reference="100", note="from the ledger")
    save_old(service, [order("a", one(1, 3, 1.0), one(2, 1, 4.0), external_order_id="100", notes="hall 4", received_date="2026-10-08")])
    [row] = dry_and_move(api)["orders"]
    assert row["action"] == "linked" and not [r for r in row["reasons"] if "differ:" in r or "articles" in r]
    seen = service.get_order("a")
    assert (seen.notes, seen.received_date) == ("from the ledger\nhall 4", "2026-10-08")
    assert [(i.collection, i.added_to_collection, i.storage_location, i.unit_price) for i in seen.items] == [
        ("main.json", True, "Box", 1.0), ("main.json", True, "Box", 5.0)]  # the price of the ledger counts
    assert seen.public()["total"] == 8.0 and world.ledger.records("tx", Transaction)[there].lines[1].amount == 500
    gone = ok(api("DELETE", "/purchases/a", remove_cards=True))
    assert gone["cards_removed"] == {"main.json": 4} and gone["warnings"] == []


def test_what_differs_in_a_linked_order_is_named(world, service, api):  # noqa: F811
    bought_here(world, (card(1).item(), 2, "3.00"), reference="100", date="2026-10-01")
    save_old(service, [order("a", one(1, 3, 1.0), external_order_id="100")])
    [row] = dry_and_move(api)["orders"]
    assert row["action"] == "linked" and any("date differs" in r for r in row["reasons"]) and any("articles differ" in r for r in row["reasons"])
    assert [(i.quantity, i.added_to_collection) for i in service.get_order("a").items] == [(2, False)]


@pytest.mark.parametrize("ledger, seller, action", [
    ({"platform": "Shop A", "counterparty": ""}, "Shop B", "move"), ({"platform": "other", "counterparty": "Shop A"}, "Shop B", "move"),
    ({"platform": "other", "counterparty": "Shop A"}, None, "move"), ({"platform": "other", "counterparty": "shop  a"}, "Shop A", "linked"),
    ({"platform": "Shop A", "counterparty": ""}, "Shop A", "linked"), ({"platform": "other", "counterparty": ""}, None, "linked")])
def test_two_other_shops_are_never_one(world, service, api, ledger, seller, action):  # noqa: F811
    bought_here(world, (card(2).item(), 1, "5.00"), reference="100", **ledger)
    save_old(service, [order("a", one(2, 1, 5.0), platform="other", seller=seller, external_order_id="100"),
                       order("z", one(3, 1, 1.0), platform="other", seller="Shop Z", external_order_id="100")])
    rows = {o["order_id"]: o for o in dry_and_move(api)["orders"]}
    assert (rows["a"]["action"], rows["z"]["action"]) == (action, "move")
    assert action == "linked" or any("another shop" in r for r in rows["a"]["reasons"])
    assert not any("more than once" in r for r in rows["z"]["reasons"])


def test_a_collection_that_cannot_be_read_stops_the_dry_run(world, service, api):  # noqa: F811
    found = look(api)
    path = os.path.join(world.store.data_dir, "main.json")
    good = open(path).read()
    open(path, "w").write("{broken")
    for refused in (api("GET", "/ledger/old-orders"), api("POST", "/ledger/old-orders/move", {"token": found["token"]})):
        assert refused.status_code == 409 and "main.json cannot be read" in refused.text
    open(path, "w").write(good)
    assert look(api)["token"] == found["token"]


def test_a_sale_from_before_the_move_is_named(world, service, api):  # noqa: F811
    world.ledger.record(TransactionInput(type="sell", date="2026-11-01", lines=[{"item": card(3).item(), "quantity": 1, "amount": "9.00"}]))
    rows = {o["order_id"]: o for o in look(api)["orders"]}
    assert any(r.startswith("1 sold copy") for r in rows["sealed"]["reasons"]) and not rows["plain"]["reasons"]


def test_copies_that_took_the_place_of_moved_ones_are_not_told_apart(world, service, api):  # noqa: F811
    """Two old copies in Box; the order is recorded; the old ones move away; only then the bought ones are put there. All within a second."""
    def binder(entries):
        entries[0].storage_location = "Binder"

    def arrive(entries):
        entries.append(entries[0].model_copy(update={"storage_location": "Box"}))

    edit(world, lambda entries: setattr(entries[0], "quantity", 2), 1)
    made = ok(api("POST", "/purchases", {"order_date": "2026-10-03", "items": [one(1, 2, 1.0, added_to_collection=True)]}), 201)
    edit(world, binder, 1)
    edit(world, arrive, 1)
    gone = ok(api("DELETE", f"/purchases/{made['id']}", remove_cards=True))
    assert gone["cards_removed"] == {"main.json": 0} and "2 of 2 copies" in gone["warnings"][0]


def test_changes_of_the_same_second_before_the_order_do_not_count(world, service, api):  # noqa: F811
    edit(world, lambda entries: setattr(entries[0], "storage_location", "Binder"), 1)  # three old copies leave Box
    edit(world, lambda entries: entries.append(entries[0].model_copy(update={"storage_location": "Box", "quantity": 2})), 1)
    made = ok(api("POST", "/purchases", {"order_date": "2026-10-03", "items": [one(1, 2, 1.0, added_to_collection=True)]}), 201)
    assert ok(api("DELETE", f"/purchases/{made['id']}", remove_cards=True))["cards_removed"] == {"main.json": 2}
    assert [(e["storage_location"], e["quantity"]) for e in everything(world, service)["stacks"].values() if e["variant"] == card(1).variant_id] == [("Binder", 3)]


def test_two_orders_in_one_stack_are_deleted_one_after_the_other(world, service, api):  # noqa: F811
    edit(world, lambda entries: setattr(entries[0], "quantity", 4), 1)
    made = [ok(api("POST", "/purchases", {"order_date": day, "items": [one(1, 2, 1.0, added_to_collection=True)]}), 201)["id"]
            for day in ("2026-10-03", "2026-10-04")]
    for each in made:
        gone = ok(api("DELETE", f"/purchases/{each}", remove_cards=True))
        assert (gone["cards_removed"], gone["warnings"]) == ({"main.json": 2}, [])


def test_a_repeated_order_is_answered_also_without_its_collection(world, service, api):  # noqa: F811
    body = {"order_date": "2026-10-03", "items": [one(1, 1, 1.0)]}
    first = ok(api("POST", "/purchases", body, key="k"), 201)
    os.remove(os.path.join(world.store.data_dir, "main.json"))
    again = ok(api("POST", "/purchases", body, key="k"), 201)
    assert again["replayed"] and again["id"] == first["id"]
    assert api("POST", "/purchases", {**body, "seller": "Another"}, key="k").status_code == 409
    assert api("POST", "/purchases", body, key="new").status_code == 422


def test_other_costs_do_not_stay_if_less_shipping_is_sent_back(world, service, api):  # noqa: F811
    tx = bought_here(world, (card(1).item(), 1, "1.00"), extras=[{"kind": "shipping", "amount": "2.00"}, {"kind": "other", "amount": "4.00"}])
    seen = service.get_order(tx)
    assert seen.shipping == 6.0
    service.update_order(tx, PurchaseOrderInput(**{**{k: getattr(seen, k) for k in PurchaseOrderInput.model_fields}, "shipping": 3.0, "total": None}))
    assert [(e.kind, e.amount) for e in world.ledger.records("tx", Transaction)[tx].extras] == [("shipping", 300)]


def _rows(**stacks):
    return {"cards": {p: {"card_id": 1, "variant_id": "v", "condition": "NM", "language": "EN", "first_edition": False, "storage_location": p,
                          "storage_position": None, "quantity": n} for p, n in stacks.items()}}


def _at(place):
    return ("NM", "EN", False, place, None)


def test_copies_from_two_stacks_that_meet_in_one_are_not_told_apart():
    change = {"before": _rows(A=2, B=2), "after": _rows(C=4)}
    assert certain_copies({_at("A"): 2}, (1, "v"), [change], set()) == {}


def test_a_change_that_named_its_own_copy_took_no_other():
    change = {"before": _rows(A=3), "after": _rows(A=2), "correlation_id": "scan"}
    assert certain_copies({_at("A"): 2}, (1, "v"), [change], {"scan"}) == {_at("A"): 2}
    assert certain_copies({_at("A"): 2}, (1, "v"), [change], set()) == {_at("A"): 1}


def test_an_order_is_deleted_with_its_cards_after_the_catalog_was_corrected(world, service, api, two_files):  # noqa: F811
    order_id, delete, undo = two_files
    correct_catalog(world, card(20), "TDE-DE020")
    correct_catalog(world, card(21, rarity="Rare"), "TDE-DE021", "second.json")
    items = service.get_order(order_id).items
    assert {i.set_code for i in items} == {"TDE-DE020", "TDE-DE021"} and all(i.added_to_collection for i in items)
    # The other collection still has the printing under its old name: its copies are not found, and that is said.
    before = everything(world, service)
    gone = delete()
    assert gone["cards_removed"] == {"main.json": 2, "second.json": 1} and "2 of 2 copies" in " ".join(gone["warnings"])
    ok(undo(gone["operation_id"]))
    assert everything(world, service) == before


def test_a_backup_has_a_change_of_several_files_completely_or_not_at_all(world, service, api, two_files, tmp_path, monkeypatch):  # noqa: F811
    order_id, delete, _ = two_files
    copy, threads, seen = backup_service.shutil.copy2, [], []

    def meanwhile(source, target):
        if not threads:  # the first file is being copied: an order leaves now
            threads.append(threading.Thread(target=lambda: seen.append(delete())))
            threads[0].start()
            threads[0].join(0.3)
        assert not seen, "nothing is saved while the backup copies"
        return copy(source, target)

    monkeypatch.setattr(backup_service.shutil, "copy2", meanwhile)
    monkeypatch.setattr(routes_purchases.pricing_service.history, "path", str(tmp_path / "prices" / "price_history.json"))
    before = {f: (tmp_path / f).read_bytes() for f in ("collections/main.json", "collections/second.json", "ledger/journal.jsonl")}
    backup_service.export_bundle(str(tmp_path / "out" / "b.zip"), str(tmp_path), check_overlay=False)
    threads[0].join()
    assert seen[0]["cards_removed"] == {"main.json": 2, "second.json": 3} and order_id not in shown(service)
    with zipfile.ZipFile(tmp_path / "out" / "b.zip") as bundle:
        assert {f: bundle.read(f"data/{f}") for f in before} == before


@pytest.mark.parametrize("renamed", ["main.json", "second.json", "both"])
def test_undo_finds_each_file_of_an_order_under_its_new_name(world, service, api, two_files, renamed):  # noqa: F811
    _, delete, undo = two_files
    before = everything(world, service)["stacks"]
    gone = delete()
    for name in ("main.json", "second.json") if renamed == "both" else (renamed,):
        _rename(world, name, f"new {name}")
    ok(undo(gone["operation_id"]))
    after = {(k.replace("new ", "", 1) if k.startswith("new ") else k): v for k, v in everything(world, service)["stacks"].items()}
    assert after == before


@pytest.mark.parametrize("deleted", ["main.json", "second.json"])
def test_undo_never_puts_cards_into_the_file_of_another_part(world, service, api, two_files, deleted):  # noqa: F811
    _, delete, undo = two_files
    gone = delete()
    world.store.delete_collection(deleted)
    now = everything(world, service)
    refused = undo(gone["operation_id"])
    assert refused.status_code == 409 and f"{deleted} does not exist any more" in refused.text
    assert everything(world, service) == now


@pytest.mark.parametrize("change", ["rename", "delete"])
def test_two_files_with_the_same_part_of_an_order_are_told_apart(world, service, api, two_files, change):  # noqa: F811
    _, _, undo = two_files
    items = [{**one(1, 1, 1.0, added_to_collection=True, storage_location="Same"), "collection": name} for name in ("main.json", "second.json")]
    for name in ("main.json", "second.json"):
        world.store.update_collection(name, lambda c: c.cards.append(CollectionCard(card_id=1060, name="Same", variants=[CollectionVariant(
            variant_id="same", set_code="TDE-EN060", rarity="Common", entries=[CollectionEntry(quantity=1, storage_location="Same")])])) or True)
    for item in items:
        item.update(card_id=1060, variant_id="same", set_code="TDE-EN060", card_name="Same")
    made = ok(api("POST", "/purchases", {"order_date": "2026-10-04", "items": items}), 201)
    gone = ok(api("DELETE", f"/purchases/{made['id']}", remove_cards=True))
    assert gone["cards_removed"] == {"main.json": 1, "second.json": 1}
    if change == "rename":
        _rename(world, "second.json", "new.json")
        ok(undo(gone["operation_id"]))
        assert sorted(k.split()[0] for k in everything(world, service)["stacks"] if " same " in k) == ["main.json", "new.json"]
    else:
        world.store.delete_collection("second.json")
        assert undo(gone["operation_id"]).status_code == 409
        assert not [k for k in everything(world, service)["stacks"] if " same " in k]


def test_undo_names_a_file_that_cannot_be_read(world, service, api, two_files):  # noqa: F811
    _, delete, undo = two_files
    before = everything(world, service)
    gone = delete()
    path = Path(world.store.data_dir) / "second.json"
    good = path.read_text()
    path.write_text("{broken")
    refused = undo(gone["operation_id"])
    assert refused.status_code == 409 and "second.json cannot be read" in refused.text and "backup" in refused.text
    path.write_text(good)
    ok(undo(gone["operation_id"]))
    assert everything(world, service) == before


def _rename(world, old, new):  # noqa: F811
    """As in the app, where the changelog moves too."""
    world.store.rename_collection(old, new)
    log = world.operations.changelog._get_filepath
    if os.path.exists(log(old)):
        os.replace(log(old), log(new))
