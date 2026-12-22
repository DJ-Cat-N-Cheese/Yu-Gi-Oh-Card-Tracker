"""Purchases ledger + price history API and Cardmarket purchase import modes (#573, #574)."""

import asyncio
import os
import contextvars
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from nicegui.storage import set_storage_secret

import main
from src.api import common, routes_prices as price_routes, routes_purchases as purchase_routes
from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import ApiCard, Collection
from src.core.persistence import PersistenceManager
from src.services import auth_middleware, operations
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from src.services.cardmarket_parser import parse_order_meta
from src.services.collection_editor import CollectionEditor
from src.services.importers.models import ResolvedImportItem
from src.services.price_history import PriceHistoryStore
from src.services.purchase_import import (
    apply_backfill,
    build_order,
    plan_backfill,
    price_points,
    remove_order_cards,
)
from src.services.purchases_service import DuplicateOrderError, PurchasesService

ORDER_TEXT = """Order #9100001
Seller: FictionalCardShop
Paid on: 03.11.2026
Yugioh Singles:
2 Blue-Eyes White Dragon 001 EN NM LOB UR First Edition 9,95 EUR
1 Dark Magician 006 EN EX SDY UR 1,50 EUR
Article Value: 21,40 EUR
Shipping: 1,40 EUR
Trustee Service: 0,10 EUR
Total: 22,90 EUR
"""


@pytest.fixture
def stores(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    history = PriceHistoryStore(path=str(tmp_path / "prices" / "price_history.json"),
                                legacy_daily_path=str(tmp_path / "none1"), legacy_offers_path=str(tmp_path / "none2"))
    monkeypatch.setattr(price_routes.pricing_service, "history", history)
    purchases = PurchasesService(str(tmp_path / "purchases"))
    monkeypatch.setattr(purchase_routes, "purchases_service", purchases)
    collections_dir = tmp_path / "collections"
    collections_dir.mkdir()
    pm = PersistenceManager(data_dir=str(collections_dir), decks_dir=str(tmp_path / "decks"))
    monkeypatch.setattr(common, "persistence_manager", lambda: pm)
    monkeypatch.setattr(operations, "operations", operations.Operations(str(tmp_path / "operations"), ledger=purchases.ledger, store=pm,
                                                                              changelog=ChangelogManager(str(tmp_path / "changelogs"))))
    yield SimpleNamespace(history=history, purchases=purchases, pm=pm, audit_dir=tmp_path / "audit")
    audit.set_directory(None)


@pytest.fixture
def api(tmp_path, monkeypatch, stores):
    set_storage_secret("test-storage-secret-that-is-at-least-32-characters")
    key_service = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", key_service)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=50))

    async def threaded_io_bound(func, *args, **kwargs):
        # Like src.services.async_utils.io_bound: a worker thread with the caller's context.
        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        return await loop.run_in_executor(None, lambda: ctx.run(func, *args, **kwargs))

    # Patch the routers' helper directly: other tests may leave nicegui.run replaced by a mock.
    monkeypatch.setattr(price_routes, "io_bound", threaded_io_bound)
    monkeypatch.setattr(purchase_routes, "io_bound", threaded_io_bound)
    client = TestClient(main.app, follow_redirects=False)
    keys = {scope: key_service.create_key(f"{scope}-key", scope).key for scope in ("read", "write")}
    yield SimpleNamespace(client=client, keys=keys, **vars(stores))
    client.close()


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def _items():
    return [
        ResolvedImportItem(card_id=89631139, card_name="Blue-Eyes White Dragon", variant_id="v-lob", set_code="LOB-EN001",
                           rarity="Ultra Rare", quantity=2, condition="Near Mint", language="EN", first_edition=True,
                           purchase_price=9.95),
        ResolvedImportItem(card_id=46986414, card_name="Dark Magician", variant_id="v-sdy", set_code="SDY-006",
                           rarity="Ultra Rare", quantity=1, condition="Excellent", language="EN", first_edition=False,
                           purchase_price=1.5),
    ]


def _add(col, item, qty, price=0.0, storage=None):
    CollectionEditor.apply_change(col, ApiCard(id=item.card_id, name=item.card_name, type="", frameType="", desc=""),
                                  item.set_code, item.rarity, item.language, qty, item.condition, item.first_edition,
                                  variant_id=item.variant_id, mode="ADD", purchase_price=price, storage_location=storage)


def test_agent_price_points_via_api_with_scopes_and_validation(api):
    point = {"subject": {"kind": "variant", "card_id": "89631139", "variant_id": "v-lob"}, "source": "agent:scout",
             "currency": "EUR", "price": 12.5, "observed_at": "2026-12-01", "price_type": "low", "condition": "Near Mint"}
    assert api.client.post("/api/v1/prices/points", json=point, headers=auth(api.keys["read"])).status_code == 403
    res = api.client.post("/api/v1/prices/points", json=point, headers=auth(api.keys["write"]))
    assert res.status_code == 201 and res.json()["accepted"] == 1

    bad = api.client.post("/api/v1/prices/points", json={**point, "price": -3}, headers=auth(api.keys["write"]))
    assert bad.status_code == 422 and "positive" in bad.json()["detail"]
    batch = api.client.post("/api/v1/prices/points/batch", headers=auth(api.keys["write"]), json={"points": [
        {**point, "observed_at": "2026-12-02", "price": 13},
        {**point, "currency": "DOGE"},
        {**point, "subject": {"kind": "set", "set_code": "LOB", "product": "booster-box"}, "source": "manual", "price": 950},
    ]})
    assert batch.status_code == 200
    body = batch.json()
    assert body["accepted"] == 2 and [r["index"] for r in body["rejected"]] == [1]

    hist = api.client.get("/api/v1/prices/history", params={"variant_id": "v-lob"}, headers=auth(api.keys["read"]))
    assert hist.status_code == 200
    [series] = hist.json()
    assert series["source"] == "agent:scout" and [p["p"] for p in series["points"]] == [12.5, 13.0]
    latest = api.client.get("/api/v1/prices/latest", params={"set_code": "lob"}, headers=auth(api.keys["read"])).json()
    assert latest[0]["point"]["p"] == 950 and latest[0]["subject"]["product"] == "booster-box"
    assert api.client.get("/api/v1/prices/history", headers=auth(api.keys["read"])).status_code == 400

    entries = audit.query(entity_type="price")["items"]
    assert entries and entries[0]["actor"]["name"] == "write-key"


def test_purchase_crud_duplicate_and_delete_keep_or_remove_cards(api):
    col = Collection(name="Main")
    for item in _items():
        _add(col, item, item.quantity, storage="Box A")
    api.pm.save_collection(col, "main.json")

    data, _ = build_order(parse_order_meta(ORDER_TEXT), [i.model_copy(update={"storage_location": "Box A"}) for i in _items()], "main.json")
    payload = data.model_dump(mode="json")
    w = auth(api.keys["write"])
    bad = {**payload, "items": [{**payload["items"][0], "collection": "nope.json"}]}
    res = api.client.post("/api/v1/purchases", json=bad, headers=w)
    assert res.status_code == 422 and "nope.json" in res.text
    bad = {**payload, "items": [{**payload["items"][0], "language": "XX"}]}
    assert api.client.post("/api/v1/purchases", json=bad, headers=w).status_code == 422
    bad = {**payload, "items": [{**payload["items"][0], "condition": "Mint-ish"}]}
    assert api.client.post("/api/v1/purchases", json=bad, headers=w).status_code == 422
    # Without an explicit claim the API order owns no cards: deleting it with its cards removes none.
    unclaimed = {**payload, "external_order_id": "9100999",
                 "items": [{k: v for k, v in i.items() if k != "added_to_collection"} for i in payload["items"]]}
    loose = api.client.post("/api/v1/purchases", json=unclaimed, headers=w).json()
    assert not any(i["added_to_collection"] for i in loose["items"])
    gone = api.client.delete(f"/api/v1/purchases/{loose['id']}", params={"remove_cards": True}, headers=w).json()
    assert gone["cards_removed"] == {} and gone["price_points_removed"] == 2
    assert api.client.post("/api/v1/purchases", json=payload, headers=auth(api.keys["read"])).status_code == 403
    created = api.client.post("/api/v1/purchases", json=payload, headers={**w, "Idempotency-Key": "once"})
    assert created.status_code == 201
    repeated = api.client.post("/api/v1/purchases", json=payload, headers={**w, "Idempotency-Key": "once"}).json()
    assert repeated["replayed"] and (repeated["id"], repeated["operation_id"]) == (created.json()["id"], created.json()["operation_id"])
    order = created.json()
    assert order["total"] == 22.90 and order["items_total"] == 21.4 and order["item_count"] == 3
    assert api.client.post("/api/v1/purchases", json=payload, headers=w).status_code == 409

    listing = api.client.get("/api/v1/purchases", params={"seller": "fictional"}, headers=auth(api.keys["read"])).json()
    assert len(listing["orders"]) == 1 and listing["summary"]["per_currency"]["EUR"]["total"] == 22.9
    card = api.client.get("/api/v1/purchases/cards/89631139", headers=auth(api.keys["read"])).json()
    assert card["cost_basis"]["EUR"] == {"quantity": 2, "cost": 19.9, "average": 9.95}
    pts = api.history.latest(variant_id="v-lob", source="cardmarket-purchase")
    assert pts[0]["point"]["t"] == "2026-11-03" and pts[0]["first_edition"] is True

    assert api.client.delete(f"/api/v1/purchases/{order['id']}", headers=w).status_code == 422  # must choose
    second = api.client.post("/api/v1/purchases", json=payload, params={"allow_duplicate": True}, headers=w).json()
    kept = api.client.delete(f"/api/v1/purchases/{order['id']}", params={"remove_cards": False}, headers=w).json()
    assert kept["kept_cards"] is True
    assert sum(e.quantity for c in api.pm.load_collection("main.json").cards for v in c.variants for e in v.entries) == 3
    removed = api.client.delete(f"/api/v1/purchases/{second['id']}", params={"remove_cards": True}, headers=w).json()
    assert removed["cards_removed"] == {"main.json": 3}
    # R1-08: deleting an order also removes its purchase price points.
    assert not [p for s in api.history.query(source="cardmarket-purchase") for p in s["points"]
                if (p.get("x") or {}).get("order_id") == second["id"]]
    assert api.pm.load_collection("main.json").cards == []
    assert api.client.get(f"/api/v1/purchases/{second['id']}", headers=w).status_code == 404

    deletes = [e for e in audit.iter_entries() if e["entity_type"] == "purchase" and e["action"] == "delete"]
    assert len(deletes) == 3  # the unclaimed order, then the two below
    ops = {e.get("operation") for e in audit.iter_entries() if e["entity_type"] in ("purchase", "collection")}
    assert {"Delete purchase order, keep cards", "Delete purchase order and its cards"} <= ops


def test_backfill_changes_only_price_and_date(stores):
    col = Collection(name="Main")
    items = _items()
    _add(col, items[0], 3, price=5.0, storage="Box A")
    _add(col, items[0], 1, price=0.0, storage="Binder")
    before = col.model_dump()

    plan = plan_backfill(col, items, "2026-11-03")
    assert [r["matched"] for r in plan.rows] == [True, False]
    assert plan.entries_changed == 2 and plan.skipped == 1
    # D2: the priced stack keeps its price (only its empty date is filled); the unpriced one is filled.
    first, second = plan.rows[0]["entries"]
    assert (first["old_price"], first["new_price"], first["overwrites"]) == (5.0, 5.0, False)
    assert (second["old_price"], second["new_price"], second["overwrites"]) == (None, 9.95, False)
    overwrite_plan = plan_backfill(col, items, "2026-11-03", overwrite=True)
    assert overwrite_plan.rows[0]["entries"][0]["new_price"] == 9.95 and overwrite_plan.rows[0]["entries"][0]["overwrites"]
    assert col.model_dump() == before  # planning never mutates

    assert apply_backfill(col, items, "2026-11-03") == 2
    entries = col.cards[0].variants[0].entries
    assert [e.quantity for e in entries] == [3, 1]
    assert [e.purchase_price for e in entries] == [5.0, 9.95] and {e.purchase_date for e in entries} == {"2026-11-03"}
    assert [e.storage_location for e in entries] == ["Box A", "Binder"]
    assert apply_backfill(col, items, "2026-11-05") == 0  # dates are set now: nothing is empty any more

    data, fp = build_order(parse_order_meta(ORDER_TEXT), items, "main.json", linked=set(plan.matched_items), added=False)
    order = stores.purchases.create_order(data, source="cardmarket-import", import_fingerprint=fp)
    assert [i.collection for i in order.items] == ["main.json", None]
    # The backfilled cards were already owned: deleting the order "with its cards" keeps them.
    assert remove_order_cards(col, order, "main.json") == (0, [])
    assert [e.quantity for e in col.cards[0].variants[0].entries] == [3, 1]
    assert len(price_points(order)) == 2
    with pytest.raises(DuplicateOrderError):
        stores.purchases.create_order(data, import_fingerprint=fp)
    # Without an order id the content fingerprint still detects a re-import.
    no_id = data.model_copy(update={"external_order_id": None})
    stores.purchases.create_order(no_id.model_copy(update={"seller": "Other"}), import_fingerprint="x1")
    with pytest.raises(DuplicateOrderError):
        stores.purchases.create_order(no_id, import_fingerprint=fp)


def test_remove_order_cards_only_takes_what_the_order_added(stores):
    col = Collection(name="Main")
    items = _items()
    _add(col, items[0], 5, storage="Box A")
    data, _ = build_order(parse_order_meta(ORDER_TEXT), [items[0].model_copy(update={"storage_location": "Box A"})], "main.json")
    order = stores.purchases.create_order(data)
    assert remove_order_cards(col, order, "main.json") == (2, [])
    assert col.cards[0].variants[0].entries[0].quantity == 3


def fictional_order_pdf(text: str) -> bytes:
    """A minimal one-page PDF whose text layer holds ``text`` line by line (fictional order)."""
    lines = [l.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for l in text.strip().splitlines()]
    ops = ["BT", "/F1 9 Tf", "11 TL", "40 800 Td"] + [f"({l}) Tj T*" for l in lines] + ["ET"]
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_cardmarket_order_pdf_parses_rows_and_order_data():
    from src.services.cardmarket_parser import CardmarketParser
    from src.services.purchase_import import is_cardmarket_order, order_meta_from_upload

    pdf = fictional_order_pdf(ORDER_TEXT)
    assert is_cardmarket_order(pdf, "order.pdf")
    rows, failed = CardmarketParser.parse_file_with_failures(pdf, "order.pdf")
    assert failed == [] and [(r.quantity, r.name, r.purchase_price) for r in rows] == [
        (2, "Blue-Eyes White Dragon", 9.95), (1, "Dark Magician", 1.5)]
    meta = order_meta_from_upload(pdf, "order.pdf")
    assert (meta.order_id, meta.seller, meta.order_date, meta.shipping, meta.fees, meta.total) == (
        "9100001", "FictionalCardShop", "2026-11-03", 1.4, 0.1, 22.9)


def test_backup_bundle_carries_price_history_and_purchases(tmp_path):
    """#602: price history, the purchases ledger and order attachments travel in a backup
    and come back on restore (none of them sits in an excluded path)."""
    from src.services import backup_service

    data = tmp_path / "data"
    audit.set_directory(str(tmp_path / "audit"))
    try:
        history = PriceHistoryStore(path=str(data / "prices" / "price_history.json"),
                                    legacy_daily_path=str(data / "prices" / "daily_card_pricing.json"),
                                    legacy_offers_path=str(data / "prices" / "cardmarket_offers_pricing.json"))
        history.add_points([{"subject": {"kind": "variant", "card_id": "1", "variant_id": "v"}, "source": "manual",
                             "currency": "EUR", "price": 3.0, "observed_at": "2026-12-01"}])
        purchases = PurchasesService(str(data / "purchases"))
        data_in, _ = build_order(parse_order_meta(ORDER_TEXT), _items(), None)
        order = purchases.create_order(data_in)
        os.makedirs(purchases.attachments_dir, exist_ok=True)
        (data / "purchases" / "attachments" / "order.pdf").write_bytes(b"%PDF-1.4 fictional")
        (data / "purchases" / "purchases.json").write_text('{"schema_version": 1, "orders": {}}')  # from before the ledger
        rels = {"prices/price_history.json", "ledger/journal.jsonl", "purchases/purchases.json", "purchases/attachments/order.pdf"}
        assert not any(backup_service.is_excluded(rel) for rel in rels)

        bundle = tmp_path / "out" / "backup.zip"
        manifest = backup_service.export_bundle(str(bundle), data_dir=str(data), check_overlay=False)
        assert rels <= {item["path"] for item in manifest["files"]}

        restored = tmp_path / "restored" / "data"
        restored.mkdir(parents=True)
        backup_service.restore_bundle(str(bundle), data_dir=str(restored), mode="replace")
        assert PurchasesService(str(restored / "purchases")).get_order(order.id).external_order_id == "9100001"
        again = PriceHistoryStore(path=str(restored / "prices" / "price_history.json"),
                                  legacy_daily_path=str(tmp_path / "n1"), legacy_offers_path=str(tmp_path / "n2"))
        assert again.latest(variant_id="v")[0]["point"]["p"] == 3.0
    finally:
        audit.set_directory(None)
