"""End to end: the Import page controller commits a Cardmarket purchase in both modes (#573/#574 R1-01).

Drives ``UnifiedImportController`` through ``commit_import`` (New cards), Undo
Import, and ``commit_backfill`` with a real ImportSession, real persistence in a
temporary directory, the real audit log and real purchase/price stores. Only the
NiceGUI ``ui``/``run`` objects are replaced, so a missing name in either commit
path (the R1-01 crash) fails here.
"""

from __future__ import annotations

import asyncio
import contextvars
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import Collection, StorageDefinition
from src.core.persistence import PersistenceManager
from src.services import async_utils, operations
from src.services.cardmarket_parser import parse_order_meta
from src.services.import_session import ImportSession
from src.services.price_history import PriceHistoryStore
from src.services.purchase_import import delete_order_with_cards
from src.services.purchases_service import PurchasesService
from src.services.review_queue import ReviewQueueService
from tests.test_import_tools_ui_redesign import _StubYgoService, _sample_cards

ORDER_TEXT = """Order #9200001
Seller: FictionalCardShop
Paid on: 03.11.2026
Article Value: 31,40 EUR
Shipping: 1,40 EUR
Total: 32,80 EUR
"""

CSV = (
    "Name,Set Code,Rarity,Quantity,Condition,Language,First Edition,Purchase Price\n"
    "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1,Near Mint,EN,1st Edition,30.00\n"
    "Dark Magician,LOB-EN005,Ultra Rare,2,Near Mint,EN,Unlimited,0.70\n"
).encode("utf-8")


async def _threaded(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(None, lambda: ctx.run(func, *args, **kwargs))


@pytest.fixture
def env(tmp_path, monkeypatch):
    import src.ui.import_tools as import_tools
    import src.ui.save_conflict as save_conflict

    audit.set_directory(str(tmp_path / "audit"))
    (tmp_path / "collections").mkdir()
    pm = PersistenceManager(data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks"))
    pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Box", type="Box")]),
                       "main.json")
    history = PriceHistoryStore(path=str(tmp_path / "price_history.json"),
                                legacy_daily_path=str(tmp_path / "x1"), legacy_offers_path=str(tmp_path / "x2"))
    purchases = PurchasesService(str(tmp_path / "purchases"))
    monkeypatch.setattr(operations, "operations", operations.Operations(str(tmp_path / "operations"), ledger=purchases.ledger, store=pm,
                                                                              changelog=ChangelogManager(str(tmp_path / "changelogs"))))
    fake_run = SimpleNamespace(io_bound=_threaded)
    for module, name, value in (
        (import_tools, "persistence", pm), (save_conflict, "persistence", pm),
        (import_tools, "purchases_service", purchases), (import_tools, "pricing_service", SimpleNamespace(history=history)),
        (import_tools, "ui", MagicMock()), (save_conflict, "ui", MagicMock()), (import_tools, "run", fake_run),
        (async_utils, "run", fake_run), (import_tools, "changelog_manager", ChangelogManager(str(tmp_path / "changelogs"))),
    ):
        monkeypatch.setattr(module, name, value)

    controller = import_tools.UnifiedImportController(
        review_queue=ReviewQueueService(storage_path=str(tmp_path / "rq.json")))
    controller.session = ImportSession(_StubYgoService(_sample_cards()),
                                       review_queue=ReviewQueueService(storage_path=str(tmp_path / "rq2.json")))
    controller.selected_collection = "main.json"
    yield SimpleNamespace(controller=controller, pm=pm, history=history, purchases=purchases, tmp=tmp_path)
    audit.set_directory(None)


async def _stage(env):
    c = env.controller
    target = await _threaded(env.pm.load_collection, "main.json")
    c.target_collection_obj = target
    c.session.stage_input(CSV, filename="order.csv", target_collection=target)
    c.order_meta = parse_order_meta(ORDER_TEXT)
    c.last_uploaded_filename = "order.csv"


def _entries(pm):
    col = pm.load_collection("main.json")
    return {(card.card_id, e.condition): e for card in col.cards for v in card.variants for e in v.entries}


def _operations():
    return {e.get("operation") for e in audit.query(limit=500)["items"]}


def test_new_cards_commit_then_undo_then_delete_never_removes_cards(env):
    async def flow():
        c = env.controller
        await _stage(env)
        c.purchase_mode = "new_cards"
        c.import_mode = "ADD"
        await c.commit_import()
        entries = _entries(env.pm)
        assert entries[(89631139, "Near Mint")].quantity == 1
        assert entries[(46986414, "Near Mint")].quantity == 2
        # New cards get the order date as purchase date and the paid price.
        assert entries[(89631139, "Near Mint")].purchase_date == "2026-11-03"
        assert entries[(89631139, "Near Mint")].purchase_price == 30.0
        order = c.last_order
        assert order is not None and order.external_order_id == "9200001" and order.status == "active"
        assert all(i.added_to_collection for i in order.items)
        assert env.history.query(card_id="89631139", source="cardmarket-purchase")
        assert "Cardmarket purchase import" in _operations()

        # D3: Undo Import marks the order undone, audited, and removes its purchase points.
        await c.undo_last_import()
        assert _entries(env.pm) == {}
        undone = env.purchases.get_order(order.id)
        assert undone.status == "undone" and not any(i.added_to_collection for i in undone.items)
        assert not env.history.query(card_id="89631139", source="cardmarket-purchase")
        assert env.purchases.find_duplicate("cardmarket", "9200001", "nope") is None

        # Cards added again by hand afterwards must survive deleting the undone order with remove_cards.
        await _stage(env)
        c.order_meta = None  # a plain import, no order
        await c.commit_import()
        before = {k: e.quantity for k, e in _entries(env.pm).items()}
        result = delete_order_with_cards(env.purchases, order.id, remove_cards=True, history=env.history)
        assert sum(result["cards_removed"].values()) == 0
        assert {k: e.quantity for k, e in _entries(env.pm).items()} == before

    asyncio.run(flow())


def test_backfill_commit_fills_only_empty_fields_by_default(env):
    async def flow():
        c = env.controller
        # Own the cards already: Blue-Eyes priced, Dark Magician unpriced.
        await _stage(env)
        c.order_meta = None
        await c.commit_import()
        col = env.pm.load_collection("main.json")
        for card in col.cards:
            for v in card.variants:
                for e in v.entries:
                    if card.card_id == 89631139:
                        e.purchase_price, e.purchase_date = 25.0, "2025-01-05"
                    else:
                        e.purchase_price, e.purchase_date = 0.0, None
        env.pm.save_collection(col, "main.json")
        quantities = {k: e.quantity for k, e in _entries(env.pm).items()}

        c.session = ImportSession(_StubYgoService(_sample_cards()),
                                  review_queue=ReviewQueueService(storage_path=str(env.tmp / "rq3.json")))
        await _stage(env)
        await c.set_purchase_mode("backfill")
        rows = [ch for r in c.backfill_plan.rows for ch in r["entries"]]
        assert sorted((ch["overwrites"], ch["changes"]) for ch in rows) == [(False, False), (False, True)]
        await c.commit_backfill()

        entries = _entries(env.pm)
        assert {k: e.quantity for k, e in entries.items()} == quantities  # never touches quantities
        assert (entries[(89631139, "Near Mint")].purchase_price, entries[(89631139, "Near Mint")].purchase_date) == (
            25.0, "2025-01-05")  # priced stack kept
        assert (entries[(46986414, "Near Mint")].purchase_price, entries[(46986414, "Near Mint")].purchase_date) == (
            0.7, "2026-11-03")  # unpriced stack filled
        order = c.last_order
        assert order is not None and not any(i.added_to_collection for i in order.items)
        # Price points are always recorded, also for the stack that kept its own price.
        assert env.history.query(card_id="89631139", source="cardmarket-purchase")
        assert "Cardmarket purchase backfill" in _operations()

        # Overwrite opt-in on a second (different) order replaces existing values, old -> new in the plan.
        c.session = ImportSession(_StubYgoService(_sample_cards()),
                                  review_queue=ReviewQueueService(storage_path=str(env.tmp / "rq4.json")))
        await _stage(env)
        c.order_meta = parse_order_meta(ORDER_TEXT.replace("9200001", "9200002").replace("03.11.2026", "04.11.2026"))
        c.purchase_mode = "backfill"
        await c.set_backfill_overwrite(True)
        assert any(ch["overwrites"] for r in c.backfill_plan.rows for ch in r["entries"])
        await c.commit_backfill()
        assert _entries(env.pm)[(89631139, "Near Mint")].purchase_price == 30.0
        assert _entries(env.pm)[(89631139, "Near Mint")].purchase_date == "2026-11-04"

    asyncio.run(flow())


def test_backfill_needs_an_order_date(env):
    async def flow():
        c = env.controller
        await _stage(env)
        c.order_meta.order_date = None
        await c.set_purchase_mode("backfill")
        await c.commit_backfill()
        assert c.last_order is None

    asyncio.run(flow())


def test_order_is_recorded_or_undone_only_after_a_successful_save(env, monkeypatch):
    """#604 rule: a failed save records no order (New cards) and leaves the order active (Undo Import)."""
    import src.ui.import_tools as import_tools

    real_save = import_tools.save_collection_from_ui

    async def failing_save(collection, filename, **kwargs):
        raise ValueError("disk full (test)")

    async def flow():
        c = env.controller
        await _stage(env)
        monkeypatch.setattr(import_tools, "save_collection_from_ui", failing_save)
        await c.commit_import()
        assert c.last_order is None and env.purchases.list_orders() == []
        assert _entries(env.pm) == {} and not c.session.can_undo()
        assert c.session.get_committable_items()  # items are back in staging

        monkeypatch.setattr(import_tools, "save_collection_from_ui", real_save)
        await c.commit_import()
        order = c.last_order
        assert order is not None and _entries(env.pm)

        monkeypatch.setattr(import_tools, "save_collection_from_ui", failing_save)
        await c.undo_last_import()
        assert env.purchases.get_order(order.id).status == "active" and c.session.can_undo()
        assert _entries(env.pm)  # cards still there

        monkeypatch.setattr(import_tools, "save_collection_from_ui", real_save)
        await c.undo_last_import()
        assert env.purchases.get_order(order.id).status == "undone" and _entries(env.pm) == {}

    asyncio.run(flow())
