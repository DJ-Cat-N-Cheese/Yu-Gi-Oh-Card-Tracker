"""A corrected printing keeps its purchases, sales and openings, and everything that waits names it by its right name.
All cards, orders and prices are invented."""

import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import date

import pytest
from fastapi import HTTPException

from src.api import routes_values
from src.core import persistence
from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import ApiCardSet
from src.core.utils import generate_variant_id
from src.services import catalog_repair, printing_moves
from src.services.catalog_repair import CatalogRepair
from src.services.import_drafts.service import DraftChange, ImportDraftService, OptionsInput, OrderInput
from src.services.ledger.service import ConflictError, LedgerService, TransactionInput
from src.services.market_values import CardRef, PriceBook
from src.services.operations import Operations
from src.services.price_collection import PriceArchive
from src.services.price_history import PriceHistoryStore
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput, PurchasesService, order_fingerprint
from src.services.review_queue import ReviewQueueService
from src.services.sealed.openings import Assignment, OpeningService, StartOpening
from src.services.sealed.products import ProductInput, ProductService
from src.services.sealed.yugioh import CardInput
from src.services.sources import SourceStore, write_json
from tests.test_catalog_auto import _codes, _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import run
from tests.test_catalog_repair import _add, _lists, _overlay, _printings, _regions, _stack, _update_only, world  # noqa: F401
from tests.scan_helpers import Scanner
from tests.test_scan_locks import WAIT, together
from tests.test_import_tools_ui_redesign import _StubYgoService
from tests.test_market_values import even
from tests.test_price_series import cardmarket

OLD, DOUBLE, RIGHT = "1" * 32, "2" * 32, generate_variant_id(1, "GAM-DE050", "Super Rare", 1)
WRONG, REAL = ("GAM-G050", "Super Rare"), ("GAM-DE050", "Super Rare")


class Stop(BaseException):
    """The app is killed."""


def start(world):  # noqa: F811
    """As after a start of the app: everything is read from the files."""
    data = world.tmp / "data"
    world.data = data
    world.ledger = LedgerService(str(data / "ledger" / "journal.jsonl"))
    world.operations = Operations(str(data / "operations"), ledger=world.ledger, store=world.persistence,
                                  changelog=ChangelogManager(str(data / "changelogs")))
    world.updates.repair = world.repair = CatalogRepair(world.updates, world.persistence, world.operations, str(data))
    world.service._cards_cache.clear()
    world.repair.operations.recover()
    return world


@pytest.fixture
def shop(world, monkeypatch):  # noqa: F811
    _lists(world, *_regions((50, 51)))
    world.own(_stack(*WRONG, 3, vid=OLD))
    _update_only(world, monkeypatch)
    world.no_stack = set()  # printings that a test buys without a collection having them
    yield start(world)
    names = {name for name in world.persistence.list_collections()}
    bought = {lot.item.info["variant_id"] for lot in world.ledger.book().lots.values() if lot.item.kind == "card" and lot.remaining}
    assert bought - world.no_stack <= {vid for name in names for vid in owned(world, name)}, "a purchase lost its copies"


def card(vid=OLD, code=WRONG[0], rarity=WRONG[1]):
    return CardInput(card_id=1, variant_id=vid, name="First Dragon", set_code=code, rarity=rarity, image_id=1, language="DE",
                     condition="Near Mint", first_edition=True)


def deal(shop, type="buy", quantity=3, amount="12.00", day="2026-11-01", **which):
    return shop.ledger.record(TransactionInput(type=type, date=day, lines=[
        {"item": card(**which).item(), "quantity": quantity, "amount": amount}])).result["id"]


def opened(shop):
    products = ProductService(shop.ledger)
    product = products.create(ProductInput(name="Test Box", type="booster_box", set_codes=["GAM"], packs_per_box=1, cards_per_pack=3,
                                           )).result["id"]
    products.add_stock(product, 1, "2026-11-01", total="12.00", language="DE")
    openings = OpeningService(shop.ledger)
    opening = openings.start(StartOpening(product_id=product, date="2026-11-02")).result["id"]
    openings.assign([Assignment(card=card(), source_ref=f"scan-{n}", opening_id=opening) for n in range(3)])
    return opening


def owned(shop, name="Main.json"):
    return {v.variant_id: (v.set_code, v.rarity, v.total_quantity) for c in shop.persistence.load_collection(name).cards for v in c.variants}


def booked(shop):
    """Copies that are left, per printing as the ledger names it."""
    out = {}
    for lot in shop.ledger.book().lots.values():
        if lot.item.kind == "card" and lot.remaining:
            assert lot.item.key == f"1/{lot.item.info['variant_id']}" and lot.item.label.endswith(lot.item.info["set_code"])
            code, rarity, count = out.get(lot.item.info["variant_id"], (lot.item.info["set_code"], lot.item.info["rarity"], 0))
            out[lot.item.info["variant_id"]] = (code, rarity, count + lot.remaining)
    return out


def money(shop):
    """Everything but the names: amounts, dates, numbers and which copy comes from where."""
    return printing_moves._bare(dict(shop.ledger.journal.records)), shop.ledger.book().balance(), [
        (lot.id, lot.cost, lot.remaining, lot.remaining_cost) for lot in shop.ledger.book().lots.values()]


def book(shop):
    prices = shop.data / "prices"
    return PriceBook(PriceArchive(str(prices)), SourceStore(str(shop.data / "sources")),
                     lambda: PriceHistoryStore(str(prices / "price_history.json"), "none", "none"))


def state(shop, vid, printing, product, image=1):
    key = CardRef(1, *printing, image).key
    book(shop).record_link(key, {"item": f"card:1/{vid}", "cardmarket": product}, "Stated")
    return key


def stated(shop):
    return book(shop).recorded()


def fix(shop):
    done = run(shop.repair.run(["en"]))
    for topic in [g["topic"] for g in shop.repair.status()["groups"]]:
        done = run(shop.repair.answer([{"topic": topic, "decision": "fix"}]))
    return done


def undo(shop):
    return [k for repair in shop.repair.repairs() if not repair["undone"] for k in run(shop.repair.undo(repair["id"]))["kept"]]


@pytest.mark.parametrize("how, why", [("bought", "certain"), ("partly sold", "certain"), ("opened", "certain"),
                                      ("bought", "answered"), ("partly sold", "answered")])
def test_purchases_sales_and_openings_follow_a_corrected_printing(shop, how, why):
    if why == "answered":
        _lists(shop, *_regions((60, 61), ("Gold Rare",)))
        shop.own(_stack("GAM-DE060", "Common", 3, vid=OLD))
        shop.go()
        wrong, real = ("GAM-DE060", "Common"), ("GAM-DE060", "Gold Rare")
    else:
        wrong, real = WRONG, REAL
    which = {"code": wrong[0], "rarity": wrong[1]}
    if how == "opened":
        opening = opened(shop)
    else:
        deal(shop, quantity=4 if how == "partly sold" else 3, **which)
        if how == "partly sold":
            deal(shop, "sell", 1, "5.00", "2026-11-05", **which)
    before, figures = booked(shop), money(shop)
    assert before == owned(shop) == {OLD: (*wrong, 3)}
    fix(shop)
    assert booked(shop) == owned(shop) == {generate_variant_id(1, *real, 1): (*real, 3)} and money(shop) == figures
    if how == "opened":
        assert OpeningService(shop.ledger).view(opening)
    last = shop.repair.operations.list(limit=1)[0]
    assert last["result"]["printings"] == [{"card_id": 1, "from": OLD, "to": generate_variant_id(1, *real, 1)}]
    start(shop)
    assert run(shop.repair.run(["en"]))["corrected"] == 0 and booked(shop) == owned(shop)
    assert undo(shop) == [] and booked(shop) == owned(shop) == before and money(shop) == figures


def test_purchases_of_joined_printings_come_together(shop):
    shop.own(_stack(*REAL, 3, vid=RIGHT), _stack(*REAL, 2, vid=DOUBLE, storage_location=None), _stack(*WRONG, 1, vid=OLD))
    deal(shop, vid=RIGHT, code=REAL[0])
    deal(shop, quantity=2, vid=DOUBLE, code=REAL[0], amount="3.00")
    deal(shop, quantity=1, amount="7.00")
    before, figures = booked(shop), money(shop)
    fix(shop)
    assert booked(shop) == owned(shop) == {RIGHT: (*REAL, 6)} and money(shop) == figures
    assert undo(shop) == [] and booked(shop) == owned(shop) == before


def test_two_collections_with_one_printing_go_and_come_back_together(shop):
    shop.own(_stack(*WRONG, 2, vid=OLD), name="Other.json")
    deal(shop, quantity=5)
    fix(shop)
    assert booked(shop) == {RIGHT: (*REAL, 5)} and set(owned(shop)) == set(owned(shop, "Other.json")) == {RIGHT}
    for operation in shop.operations.list():
        with pytest.raises(ConflictError, match="undo the whole catalog repair"):
            shop.operations.undo(operation["id"])
    collection = shop.persistence.load_collection("Other.json")
    collection.cards[0].variants[0].entries[0].quantity = 1
    shop.persistence.save_collection(collection, "Other.json")
    kept = {k["what"]: k["reason"] for k in undo(shop) if k["what"].endswith(".json")}
    assert "First Dragon (GAM-DE050)" in kept["Other.json"] and "together" in kept["Main.json"]
    assert booked(shop) == {RIGHT: (*REAL, 5)} and set(owned(shop)) == {RIGHT}
    collection.cards[0].variants[0].entries[0].quantity = 2
    shop.persistence.save_collection(shop.persistence.load_collection("Other.json").model_copy(update={"cards": collection.cards}), "Other.json")
    assert undo(shop) == [] and booked(shop) == {OLD: (*WRONG, 5)} and set(owned(shop)) == set(owned(shop, "Other.json")) == {OLD}


def test_a_double_that_another_collection_has_too_is_not_joined_if_it_was_bought(shop):
    shop.own(_stack(*REAL, 3, vid=RIGHT), _stack(*REAL, 2, vid=DOUBLE, storage_location=None))
    shop.own(_stack(*REAL, 1, vid=DOUBLE), name="Other.json")
    deal(shop, vid=DOUBLE, code=REAL[0])
    fix(shop)
    assert set(owned(shop)) == {RIGHT, DOUBLE} and set(booked(shop)) == {DOUBLE}


STEPS = {"note": (Operations, "_write_note"), "ledger": (LedgerService, "_audit"), "before the files": (printing_moves, "files_follow"),
         "price": (PriceHistoryStore, "_write"), "log": (Operations, "_log"), "back": (printing_moves, "files_back"),
         "kept": (printing_moves, "write_json"), "links": (printing_moves, "_edit_links")}


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("which", [1, 2])
def test_a_stop_at_any_step_never_separates_cards_and_purchases(shop, monkeypatch, step, after, which):
    shop.own(_stack(*WRONG, 2, vid=OLD), name="Other.json")
    deal(shop, quantity=5)
    store = PriceHistoryStore(str(shop.data / "prices" / "price_history.json"), "none", "none")
    store.add_points([{"subject": {"kind": "variant", "card_id": 1, "variant_id": OLD}, "source": "manual", "currency": "EUR",
                       "price": 2.5, "observed_at": "2026-11-01"}])
    state(shop, OLD, WRONG, 111)

    def names():
        prices = {s["subject"]["variant_id"] for s in json.loads((shop.data / "prices" / "price_history.json").read_text())["series"].values()}
        links = {link["item"].split("/")[1] for link in stated(shop).values()}
        return set(owned(shop)), set(owned(shop, "Other.json")), set(booked(shop)), prices, links

    def stopped(work):
        owner, name = STEPS[step]
        real, count = getattr(owner, name), []

        def stop(*args, **more):
            count.append(1)
            if len(count) != which:
                return real(*args, **more)
            if after:
                real(*args, **more)
            raise Stop

        with monkeypatch.context() as patch:
            patch.setattr(owner, name, stop)
            if name.startswith("files"):
                patch.setattr(catalog_repair, name, stop)
            try:
                work()
            except Stop:
                pass
        start(shop)

    stopped(lambda: run(shop.repair.run(["en"])))
    assert set(booked(shop)) <= set(owned(shop)) | set(owned(shop, "Other.json"))
    shop.repair.repairs()
    run(shop.repair.run(["en"]))
    assert names() == ({RIGHT},) * 5
    repairs = [r["id"] for r in shop.repair.repairs()]
    for repair in repairs:
        stopped(lambda: run(shop.repair.undo(repair)))
        shop.repair.repairs()  # the next start or look finishes what began
        assert len(set(map(frozenset, names()))) == 1
    undo(shop)
    assert names() == ({OLD},) * 5


def test_the_undo_waits_for_the_drafts_before_it_holds_anything_else(shop, monkeypatch):
    """The other order could wait for ever: who changes a draft holds the drafts and waits for the ledger."""
    deal(shop)
    (shop.data / "imports").mkdir()
    fix(shop)
    held, taken, drafts, ledger = [], [], printing_moves.drafts_lock, shop.ledger.journal.exclusive

    @contextmanager
    def exclusive():
        with ledger():
            held.append(1)
            yield
            held.pop()

    monkeypatch.setattr(catalog_repair, "drafts_lock", lambda folder: taken.append(bool(held)) or drafts(folder))
    monkeypatch.setattr(shop.ledger.journal, "exclusive", exclusive)
    undo(shop)
    assert taken == [False]


def test_a_change_in_the_ledger_keeps_the_whole_repair(shop):
    order = deal(shop)
    fix(shop)
    shop.ledger.update(order, TransactionInput(type="buy", date="2026-11-01", note="later", lines=[
        {"id": "1", "item": card(RIGHT, REAL[0]).item(), "quantity": 3, "amount": "13.00"}]))
    (kept,) = [k for k in undo(shop) if k["what"] == "Main.json"]
    assert "purchase" in kept["reason"] and booked(shop) == owned(shop) == {RIGHT: (*REAL, 3)}


def test_a_ledger_that_cannot_be_read_stops_the_correction_and_the_undo(shop):
    deal(shop)
    journal = shop.data / "ledger" / "journal.jsonl"
    good = journal.read_bytes()
    journal.write_bytes(good.replace(b"12", b"13", 1))
    start(shop)
    with pytest.raises(RuntimeError):
        run(shop.repair.run(["en"]))
    assert owned(shop) == {OLD: (*WRONG, 3)}
    journal.write_bytes(good)
    fix(start(shop))
    good = journal.read_bytes()
    journal.write_bytes(good.replace(b"12", b"13", 1))
    start(shop)
    assert "purchases" in undo(shop)[0]["reason"] and owned(shop) == {RIGHT: (*REAL, 3)}
    journal.write_bytes(good)
    start(shop)
    assert undo(shop) == [] and booked(shop) == owned(shop) == {OLD: (*WRONG, 3)}


def test_a_sale_since_keeps_the_whole_repair(shop):
    deal(shop, quantity=4)
    fix(shop)
    deal(shop, "sell", 1, "5.00", "2026-12-01", vid=RIGHT, code=REAL[0])
    (kept,) = [k for k in undo(shop) if k["what"] == "Main.json"]
    assert "later purchases or sales" in kept["reason"] and booked(shop) == owned(shop) == {RIGHT: (*REAL, 3)}


def test_a_printing_without_copies_is_still_found_by_its_purchase(shop):
    _overlay(shop, 1, variants={DOUBLE: _add("GAM-G051")})
    shop.no_stack = {DOUBLE}
    deal(shop, vid=DOUBLE, code="GAM-G051")
    fix(shop)
    assert _printings(shop)[("GAM-DE051", "Super Rare")] == DOUBLE and DOUBLE in booked(shop)


@pytest.mark.parametrize("undone", [False, True])
def test_an_open_import_is_saved_under_the_right_name(shop, undone):
    run(shop.service.load_card_database("en"))
    cards = [c.model_copy(deep=True) for c in run(shop.service.load_card_database("en"))]
    cards[0].card_sets = [ApiCardSet(set_name="Gamma", set_code=WRONG[0], set_rarity=WRONG[1], image_id=1, variant_id=OLD)]

    def drafts():
        return ImportDraftService(str(shop.data / "imports"), ledger=shop.ledger, store=shop.persistence, catalog=_StubYgoService(cards),
                                  operations=shop.operations, products=ProductService(shop.ledger), duplicate_order=lambda *_: None)

    text = f"Name,Set Code,Rarity,Quantity,Language,Condition\nFirst Dragon,{WRONG[0]},{WRONG[1]},2,DE,Near Mint\n"
    draft = drafts().create(text.encode(), "cards.csv", options=OptionsInput(collection="Main.json", record_purchase=True))[0].draft
    drafts().change(draft.id, DraftChange(order=OrderInput(date="2026-12-01", platform="Fictional", reference="R1", seller="Test")))
    path = shop.data / "imports" / draft.id / "draft.json"
    before = json.loads(path.read_text())
    fix(shop)
    assert OLD not in path.read_text() and path.stat().st_mode & 0o777 == 0o600
    if undone:
        undo(shop)
        assert {**json.loads(path.read_text()), "revision": 0} == {**before, "revision": 0}
        return
    service = drafts()
    view = service.get(draft.id)
    service.commit(draft.id, revision=view.draft.revision, base=view.plan.base, request_id="r1")
    assert {code for code, _, _ in owned(shop).values()} == {REAL[0]} and booked(shop) == {RIGHT: (*REAL, 2)}


def test_scans_that_wait_follow_also_in_an_open_page(shop):
    path = shop.data / "review_queue.json"
    page = ReviewQueueService(str(path))
    row = {"card_id": 1, "name": "First Dragon", "set_code": WRONG[0], "rarity": WRONG[1], "image_id": 1}
    page.enqueue_scan_result({**row, "variant_id": OLD, "candidates": [{**row, "variant_id": OLD, "score": 90}], "ambiguity_flag": True})
    page.save()
    session = shop.data / "scans" / "scans_temp.json"
    session.parent.mkdir()
    session.write_text(json.dumps({"name": "Recent Scans", "cards": [
        {"card_id": 1, "name": "First Dragon", "variants": [{"variant_id": OLD, "set_code": WRONG[0], "rarity": WRONG[1], "entries": []}]}]}))
    before = json.loads(path.read_text())["items"], session.read_text()
    fix(shop)
    for text in (path.read_text(), session.read_text(), page.list_items()[0].model_dump_json()):
        assert OLD not in text and RIGHT in text and WRONG[0] not in text and REAL[0] in text
    page.save()  # the open page writes what it has in memory
    assert OLD not in path.read_text()
    undo(shop)
    assert (json.loads(path.read_text())["items"], json.loads(session.read_text())) == (before[0], json.loads(before[1]))
    assert page.list_items()[0].candidates[0].variant_id == OLD


def test_old_orders_and_prices_follow(shop):
    orders = PurchasesService(str(shop.data / "purchases"))
    item = PurchaseItem(card_id=1, variant_id=OLD, card_name="First Dragon", set_code=WRONG[0], rarity=WRONG[1], quantity=3, unit_price=4.0,
                        condition="Near Mint", language="DE")
    order = orders.create_order(PurchaseOrderInput(order_date="2026-11-01", seller="Test", items=[item]),
                                import_fingerprint=order_fingerprint("other", "Test", "2026-11-01", [item]))
    prices = PriceHistoryStore(str(shop.data / "prices" / "price_history.json"), "none", "none")
    point = {"source": "manual", "currency": "EUR"}
    subject = {"kind": "variant", "card_id": 1}
    prices.add_points([{**point, "subject": {**subject, "variant_id": OLD}, "price": price, "observed_at": day}
                       for price, day in ((2.0, "2026-11-01"), (3.0, "2026-11-02"))])
    prices.add_points([{**point, "subject": {**subject, "variant_id": RIGHT}, "price": 9.0, "observed_at": "2026-11-02"}])
    before = json.loads(json.dumps(prices.series()))
    fix(shop)
    after = orders.list_orders()[0]
    assert orders.cost_basis(1, RIGHT)["EUR"] == {"quantity": 3, "cost": 12.0, "average": 4.0} and not orders.cost_basis(1, OLD)
    now = order_fingerprint("other", "Test", "2026-11-01", after.items)
    assert now != order.import_fingerprint and orders.find_duplicate("other", None, now).id == order.id, "it is recognised when it is imported again"
    (series,) = prices.series().values()
    assert series["subject"]["variant_id"] == RIGHT and sorted((p["t"], p["p"]) for p in series["points"]) == [("2026-11-01", 2.0), ("2026-11-02", 9.0)]
    prices.add_points([{**point, "subject": {**subject, "variant_id": RIGHT}, "price": 5.0, "observed_at": "2026-11-20"}])
    undo(shop)
    assert orders.list_orders()[0] == order
    back = json.loads(json.dumps(prices.series()))
    assert [p["t"] for s in back.values() if s["subject"]["variant_id"] == RIGHT for p in s["points"]] == ["2026-11-02", "2026-11-20"]
    assert [s for s in back.values() if s["subject"]["variant_id"] == OLD] == [s for s in before.values() if s["subject"]["variant_id"] == OLD]


@pytest.mark.parametrize("image", [1, None])
def test_a_stated_product_follows_its_card(shop, image):
    state(shop, OLD, WRONG, 111, image)
    state(shop, DOUBLE, ("GAM-G051", WRONG[1]), 5, image)  # another card's number: not part of the repair
    before = stated(shop)
    fix(shop)
    (link,) = book(shop)._products(CardRef(1, *REAL, 1)).link.products
    assert link == 111 and stated(shop)[CardRef(1, *REAL, image).key]["item"] == f"card:1/{RIGHT}"
    assert book(shop)._products(CardRef(1, *WRONG, 1)) is None and len(stated(shop)) == 2
    undo(shop)
    assert stated(shop) == before


@pytest.mark.parametrize("old_image, new_image", [(1, 1), (None, None), (1, None), (None, 1)])
def test_the_product_stated_for_the_right_name_counts(shop, old_image, new_image):
    old, new = state(shop, OLD, WRONG, 111, old_image), state(shop, RIGHT, REAL, 222, new_image)
    before = stated(shop)
    fix(shop)
    assert book(shop)._products(CardRef(1, *REAL, 1)).link.products == (222,) and old not in stated(shop)
    if old_image == new_image:
        (note,) = shop.tmp.rglob("moved-*.json")
        assert json.loads(note.read_text())["links"][old] == {"link": before[old], "to": None} and set(stated(shop)) == {new}
    undo(shop)
    assert stated(shop) == before


def test_a_product_stated_again_or_taken_back_since_is_kept_by_the_undo(shop):
    old = state(shop, OLD, WRONG, 111)
    fix(shop)
    new = state(shop, RIGHT, REAL, 333)
    undo(shop)
    assert {key: link["cardmarket"] for key, link in stated(shop).items()} == {old: 333}
    book(shop).record_link(old, None, "Taken back")
    assert new != old and stated(shop) == {}


def test_a_product_taken_back_since_does_not_return(shop):
    state(shop, OLD, WRONG, 111)
    fix(shop)
    book(shop).record_link(CardRef(1, *REAL, 1).key, None, "Taken back")
    undo(shop)
    assert stated(shop) == {}


def test_damaged_links_stay_as_they_are_and_stop_nothing(shop):
    state(shop, OLD, WRONG, 111)
    path = shop.data / "prices" / "recorded_links.json"
    path.write_text("{")
    fix(shop)
    assert set(owned(shop)) == {RIGHT} and path.read_text() == "{"


def view(shop):
    shop.service._cards_cache.clear()
    return {(s.set_code, s.set_rarity): s for s in run(shop.service.load_card_database("en"))[0].card_sets}


def edits(shop):
    with open(shop.service.overlay.path, "rb") as handle:
        return handle.read()


def nobody_owns_it(shop):
    shop.own(_stack("GAM-EN001", "Common", 1, vid="9" * 32))


def test_a_stated_product_follows_a_printing_that_nobody_owns(shop):
    """Added by hand or by a scan, and not in a collection any more."""
    nobody_owns_it(shop)
    _overlay(shop, 1, variants={OLD: _add(*WRONG, origin="scan")})
    state(shop, OLD, WRONG, 111)
    links, overlay = stated(shop), edits(shop)
    fix(shop)
    assert WRONG not in view(shop) and REAL in view(shop)
    assert stated(shop) == {CardRef(1, *REAL, 1).key: next(iter(links.values()))}
    assert undo(shop) == [] and stated(shop) == links and edits(shop) == overlay


def test_a_stop_before_the_stated_product_of_an_unowned_printing_followed_is_made_good(shop, monkeypatch):
    nobody_owns_it(shop)
    _overlay(shop, 1, variants={OLD: _add(*WRONG, origin="scan")})
    old = state(shop, OLD, WRONG, 111)

    def stopped(*args, **more):
        raise Stop

    with monkeypatch.context() as patch, pytest.raises(Stop):
        patch.setattr(catalog_repair.CatalogRepair, "_links_follow", stopped)
        fix(shop)
    assert set(stated(shop)) == {old} and REAL in view(shop)
    start(shop).repair.repairs()
    assert set(stated(shop)) == {CardRef(1, *REAL, 1).key}
    assert undo(shop) == [] and set(stated(shop)) == {old}


def test_the_undo_leaves_a_stated_product_with_a_card_that_was_changed_since(shop):
    nobody_owns_it(shop)
    _overlay(shop, 1, variants={OLD: _add(*WRONG, origin="scan")})
    state(shop, OLD, WRONG, 111)
    fix(shop)
    links = stated(shop)
    run(shop.service._record_overlay("en", lambda doc: doc["cards"]["1"].update(fields={"desc": "Mine"})))
    assert undo(shop) and stated(shop) == links and REAL in view(shop)


PAGE = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Gamma/First-Dragon-V2-Super-Rare"
OTHER_PAGE = PAGE.replace("V2", "V1")


@pytest.mark.parametrize("right_first", [True, False])
@pytest.mark.parametrize("is_owned", [True, False])
@pytest.mark.parametrize("there", [None, OTHER_PAGE], ids=["no page", "another page"])
def test_a_typed_page_goes_to_the_right_printing_that_is_there_already(shop, is_owned, right_first, there):
    if not is_owned:
        nobody_owns_it(shop)
    wrong, right = _add(*WRONG, origin="scan"), _add(*REAL)
    wrong["data"]["cardmarket_url"] = PAGE
    if there:
        right["data"]["cardmarket_url"] = there
    ops = [(OLD, wrong), (RIGHT, right)]
    _overlay(shop, 1, variants=dict(reversed(ops) if right_first else ops))
    before = edits(shop)
    fix(shop)
    assert WRONG not in view(shop) and view(shop)[REAL].cardmarket_url == (there or PAGE)
    notes = [line for line in audit.iter_entries() if (line.get("metadata") or {}).get("not_used")]
    assert [(n["metadata"]["kept"], n["metadata"]["not_used"]) for n in notes] == ([(OTHER_PAGE, PAGE)] if there else [])
    assert undo(shop) == [] and edits(shop) == before


@pytest.mark.parametrize("is_owned", [True, False])
def test_a_typed_page_goes_to_the_right_printing_of_the_official_list(shop, is_owned):
    if not is_owned:
        nobody_owns_it(shop)
    path = shop.service._get_db_file("en")
    with open(path, encoding="utf-8") as handle:
        cards = json.load(handle)
    cards[0]["card_sets"].append({**_add(*REAL)["data"], "variant_id": "d" * 32})
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(cards, handle)
    typed = _add(*WRONG, origin="scan")
    typed["data"]["cardmarket_url"] = PAGE
    _overlay(shop, 1, variants={OLD: typed})
    before = edits(shop), view(shop), owned(shop)
    fix(shop)
    assert WRONG not in view(shop) and view(shop)[REAL].cardmarket_url == PAGE
    assert view(shop)[REAL].variant_id == (next(iter(owned(shop))) if is_owned else "d" * 32)  # the id of the copies
    shop.repair.ask_again([])
    fix(shop)
    assert view(shop)[REAL].cardmarket_url == PAGE
    assert undo(shop) == [] and (edits(shop), view(shop), owned(shop)) == before


@pytest.fixture
def versions(shop):
    """A card in two rarities with a product for 2 and one for 50 euro, and a copy of it under a rarity that it does not have."""
    today, code = date.today().isoformat(), "GAM-EN090"
    shop.super, shop.secret, shop.ultra = ((code, f"{name} Rare") for name in ("Super", "Secret", "Ultra"))
    _lists(shop, (code, "EN", [shop.super[1], shop.secret[1]]))
    _overlay(shop, 1, variants={"a" * 32: _add(*shop.super), "b" * 32: _add(*shop.secret), OLD: _add(*shop.ultra, origin="scan")})
    shop.own(_stack(*shop.ultra, 1, vid=OLD, language="EN"))
    names = {1: "First Dragon", 2: "Second Mage"}
    prices = book(shop)
    prices.sources.write("cardmarket_singles", json.dumps({"products": [
        {"idProduct": n, "idExpansion": 5, "name": names[card]} for n, card in ((201, 1), (301, 1), (202, 2))]}).encode())
    prices.sources.write("cardmarket_sealed", json.dumps({"products": [
        {"idProduct": 901, "idExpansion": 5, "name": "Gamma Booster Box", "categoryName": "Display"}]}).encode())
    prices.archive.store(cardmarket(today, {201: even(2.0), 301: even(50.0), 202: even(1.0)}))
    write_json(prices.archive.rates_path, {"usd_per_eur": {today: 1.2}})

    def of(printing):
        prices = book(shop)
        prices.build(run(shop.service.load_card_database("en")), "x")
        (value,) = prices.values([CardRef(1, *printing, 1)])
        return prices.products(CardRef(1, *printing, 1)).link.method, value.price.value

    shop.of = of
    return shop


def test_a_version_kept_under_a_wrong_rarity_proves_nothing_about_the_other_versions(versions):
    """"This is the Ultra Rare" was said about the product for 2 euro. The copy then turns out to be a Secret Rare. Nobody
    said anything about the Super Rare, so it is not proven, least of all with the price of the Secret Rare."""
    shop = versions
    state(shop, OLD, shop.ultra, 201)
    before = stated(shop)
    assert shop.of(shop.super) == ("unconfirmed", 2.0)
    shop.go()
    (group,) = shop.repair.status()["groups"]
    (question,) = group["entries"]
    run(shop.repair.answer([{"topic": group["topic"], "decision": "fix", "ids": [question["id"]],
                              "choice": [option["rarity"] for option in question["options"]].index(shop.secret[1])}]))
    assert {v[:2] for v in owned(shop).values()} == {shop.secret}
    assert shop.of(shop.super) == ("unconfirmed", 2.0) and shop.of(shop.secret) == ("recorded", 2.0)
    kept = CardRef(1, *shop.secret, 1).key
    assert stated(shop)[kept]["moved"]
    state(shop, next(iter(owned(shop))), shop.secret, 301)  # now somebody says it about the Secret Rare
    assert "moved" not in stated(shop)[kept]
    assert shop.of(shop.secret) == ("recorded", 50.0) and shop.of(shop.super) == ("price order", 2.0)
    assert undo(shop) == [] and set(stated(shop)) == set(before)
    (link,) = stated(shop).values()
    assert (link["cardmarket"], link["moved"]) == (301, True)  # and that was not said about the Ultra Rare


def test_a_version_kept_under_a_rarity_that_is_corrected_by_itself_proves_nothing_either(versions):
    shop = versions
    _lists(shop, (shop.super[0], "EN", [shop.secret[1]]))
    fix_of = catalog_repair.catalog_faults.judge

    def sure(lists, card_id, code, rarity, *more):
        found = fix_of(lists, card_id, code, rarity, *more)
        return catalog_repair.Verdict(catalog_repair.FIX, "rarity", (shop.secret,), "every list has this") if (code, rarity) == shop.ultra else found

    state(shop, OLD, shop.ultra, 201)
    before = stated(shop)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(catalog_repair.catalog_faults, "judge", sure)
        shop.go()
    assert not shop.repair.status()["groups"] and {v[:2] for v in owned(shop).values()} == {shop.secret}
    assert shop.of(shop.super) == ("unconfirmed", 2.0) and stated(shop)[CardRef(1, *shop.secret, 1).key]["moved"]
    assert undo(shop) == [] and stated(shop) == before


def answered_as(shop, rarity):
    shop.go()
    (group,) = shop.repair.status()["groups"]
    (question,) = group["entries"]
    run(shop.repair.answer([{"topic": group["topic"], "decision": "fix", "ids": [question["id"]],
                              "choice": [option["rarity"] for option in question["options"]].index(rarity)}]))


@pytest.fixture
def window(versions, monkeypatch):
    """The answers that the window with the versions gets for the Secret Rare."""
    prices, ref = book(versions), CardRef(1, *versions.secret, 1)

    async def resolve(item):
        return ref

    monkeypatch.setattr(routes_values.updates, "price_book", prices, raising=False)
    monkeypatch.setattr(routes_values, "resolve", resolve)
    monkeypatch.setattr(routes_values.common, "ygo_service", versions.service)
    return routes_values


ITEM = "card:1/any"


def test_the_mark_of_a_product_that_came_with_a_correction_survives_forget_undo_and_put(versions, window):
    shop = versions
    state(shop, OLD, shop.ultra, 201)
    first = stated(shop)
    answered_as(shop, shop.secret[1])
    moved = stated(shop)
    shown = run(window.product_link(ITEM)).recorded
    assert shown.moved
    run(window.forget_product_link(ITEM))
    assert stated(shop) == {}
    run(window.restore_product_link(window.ProductLinkBack(item=ITEM, recorded_at=shown.recorded_at)))
    assert stated(shop) == moved and shop.of(shop.super) == ("unconfirmed", 2.0)
    # Whoever only repeats what was stated, as an assistant does, says nothing new; somebody who chose it for this rarity does.
    again = {"item": ITEM, "cardmarket_product": 201, "source": "manual"}
    for forget in (False, True):
        if forget:
            run(window.forget_product_link(ITEM))
        run(window.record_product_link(window.ProductLinkIn(**again)))
        assert next(iter(stated(shop).values()))["moved"] and shop.of(shop.super) == ("unconfirmed", 2.0)
    kept = run(window.record_product_link(window.ProductLinkIn(**again, chosen=True)))
    assert not kept.recorded.moved and "moved" not in next(iter(stated(shop).values()))
    run(window.restore_product_link(window.ProductLinkBack(item=ITEM, recorded_at=shown.recorded_at)))
    assert stated(shop) == moved
    assert undo(shop) == [] and stated(shop) == first


def test_an_undo_of_a_choice_that_nobody_knows_any_more_changes_nothing(versions, window):
    state(versions, "b" * 32, versions.secret, 301)
    before = stated(versions)
    with pytest.raises(HTTPException) as refused:
        run(window.restore_product_link(window.ProductLinkBack(item=ITEM, recorded_at="2020-01-01T00:00:00Z")))
    assert refused.value.status_code == 404 and stated(versions) == before
    run(window.restore_product_link(window.ProductLinkBack(item=ITEM)))  # there was none before
    assert stated(versions) == {}


def test_the_window_shows_the_product_that_counts_if_the_kept_one_yields(versions, window):
    shop = versions
    state(shop, OLD, shop.ultra, 201)
    state(shop, "a" * 32, shop.super, 201)
    answered_as(shop, shop.secret[1])
    assert shop.of(shop.secret) == ("price order", 50.0)
    shown = run(window.product_link(ITEM))
    assert (shown.method, [one.cardmarket_product for one in shown.candidates]) == ("price order", [301])
    assert (shown.recorded.cardmarket, shown.recorded.moved) == (201, True)


@pytest.mark.parametrize("fresh", [None, "after", "between"])
def test_a_correction_its_undo_and_the_same_again_keep_a_stated_product(versions, fresh):
    shop = versions
    state(shop, OLD, shop.ultra, 201)
    first, copies, local = stated(shop), owned(shop), edits(shop)
    answered_as(shop, shop.secret[1])
    if fresh == "after":
        state(shop, next(iter(owned(shop))), shop.secret, 201)
    assert undo(shop) == [] and owned(shop) == copies and edits(shop) == local
    assert set(stated(shop)) == set(first) and (fresh == "after" or stated(shop) == first)
    if fresh == "between":
        state(shop, OLD, shop.ultra, 301)
    second = stated(shop)
    path = shop.repair._path("review.json")
    with open(path, encoding="utf-8") as handle:
        review = json.load(handle)
    write_json(path, {**review, "decided": {k: v for k, v in review["decided"].items() if v.get("decision") != "undone"}})
    answered_as(shop, shop.secret[1])
    (link,) = stated(shop).values()
    assert link["moved"] and shop.of(shop.super)[0] == "unconfirmed"
    assert undo(shop) == [] and stated(shop) == second


def test_the_product_of_the_right_rarity_stays_and_still_proves_the_others(versions):
    shop = versions
    state(shop, OLD, shop.ultra, 201)
    state(shop, "b" * 32, shop.secret, 301)
    before = stated(shop)
    answered_as(shop, shop.secret[1])
    (link,) = stated(shop).values()
    assert link["cardmarket"] == 301 and "moved" not in link and shop.of(shop.super) == ("price order", 2.0)
    assert undo(shop) == [] and stated(shop) == before


@pytest.mark.parametrize("is_owned", [True, False])
@pytest.mark.parametrize("which", ["correction", "undo"])
def test_a_stated_product_is_right_after_a_stop_at_any_write(versions, monkeypatch, which, is_owned):
    shop = versions
    _lists(shop, (shop.super[0], "EN", [shop.secret[1]]))
    if not is_owned:
        nobody_owns_it(shop)
    judge, real = catalog_repair.catalog_faults.judge, os.replace
    monkeypatch.setattr(catalog_repair.catalog_faults, "judge", lambda lists, card_id, code, rarity, *more: catalog_repair.Verdict(
        catalog_repair.FIX, "rarity", (shop.secret,), "sure") if (code, rarity) == shop.ultra else judge(lists, card_id, code, rarity, *more))
    state(shop, OLD, shop.ultra, 201)
    before, copies = stated(shop), owned(shop)
    review = shop.repair._path("review.json")

    def with_a_stop(work, at):
        count = iter(range(1, 1000))

        def replace(*args, **more):
            if next(count) == at:
                raise Stop
            return real(*args, **more)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", replace)
            try:
                work()
            except Stop:
                return True
        return False

    for at in range(1, 100, 4):
        if which == "undo":
            shop.go()
        stopped = with_a_stop(shop.go if which == "correction" else lambda: undo(shop), at)
        start(shop)
        if which == "correction":
            shop.repair.repairs()
            shop.go()
            (link,) = stated(shop).values()
            assert link["moved"] and set(stated(shop)) == {CardRef(1, *shop.secret, 1).key}, at
        assert undo(shop) == [] and stated(shop) == before and owned(shop) == copies, at
        if os.path.exists(review):  # what was taken back is corrected again
            os.remove(review)
        if not stopped:
            break
    assert at > 5 and not stopped


@pytest.mark.parametrize("right", ["added", "listed"])
def test_a_stated_product_does_not_leave_the_right_printing_there_twice(shop, right):
    """Nothing but the product names the wrong one, and that follows by the name of the printing."""
    nobody_owns_it(shop)
    ops = {OLD: _add(*WRONG, origin="scan")}
    if right == "added":
        ops[RIGHT] = _add(*REAL)
    else:
        path = shop.service._get_db_file("en")
        with open(path, encoding="utf-8") as handle:
            cards = json.load(handle)
        cards[0]["card_sets"].append({**_add(*REAL)["data"], "variant_id": "d" * 32})
        write_json(path, cards)
    _overlay(shop, 1, variants=ops)
    state(shop, OLD, WRONG, 111)
    before = stated(shop), edits(shop)

    def rows():
        shop.service._cards_cache.clear()
        return [s.set_code for s in run(shop.service.load_card_database("en"))[0].card_sets if s.set_code in (WRONG[0], REAL[0])]

    fix(shop)
    assert rows() == [REAL[0]] and set(stated(shop)) == {CardRef(1, *REAL, 1).key} and not shop.repair.status()["groups"]
    shop.repair.ask_again([])
    fix(shop)
    assert rows() == [REAL[0]]
    assert undo(shop) == [] and (stated(shop), edits(shop)) == before and sorted(rows()) == sorted([REAL[0], WRONG[0]])


def test_a_question_about_the_language_can_be_answered_while_a_version_is_kept(shop):
    """The kept version names the inner id of the card database, the copies have another one."""
    wrong = ("GAM-EN050", "Super Rare")
    of_catalog = generate_variant_id(1, *wrong, 1)
    shop.own(_stack(*wrong, 2, vid=OLD), _stack(*wrong, 1, vid=OLD, language="EN", storage_location=None))
    _overlay(shop, 1, variants={of_catalog: _add(*wrong)})
    state(shop, of_catalog, wrong, 111)
    before, copies = stated(shop), shop.persistence.load_collection("Main.json").model_dump()
    run(shop.repair.run(["en"]))
    press = [{"topic": g["topic"], "decision": "fix", "choice": 0, "ids": [q["id"] for q in g["entries"]]} for g in shop.repair.status()["groups"]]
    assert press
    done = run(shop.updates.answers.about_repair(press))
    assert done["corrected"] == 1 and not shop.repair.status()["groups"]
    run(shop.repair.run(["en"]))
    assert not shop.repair.status()["groups"] and stated(shop) == before  # a copy with this name is left, and so is the product
    assert undo(shop) == [] and shop.persistence.load_collection("Main.json").model_dump() == copies and stated(shop) == before


def test_a_purchase_of_another_printing_with_the_same_inner_id_keeps_its_name(shop):
    shop.own(_stack("GAM-DE051", "Super Rare", 2, vid=OLD), name="Other.json")
    deal(shop, quantity=3)
    other = deal(shop, quantity=2, code="GAM-DE051", amount="7.00")
    figures = money(shop)
    fix(shop)
    assert booked(shop) == {RIGHT: (*REAL, 3), OLD: ("GAM-DE051", "Super Rare", 2)} == {**owned(shop), **owned(shop, "Other.json")}
    assert shop.ledger.book().lots and money(shop)[1:] == figures[1:] and other
    undo(shop)
    assert owned(shop) == {OLD: (*WRONG, 3)} and money(shop)[1:] == figures[1:]


@pytest.mark.parametrize("named", [REAL, ("GAM-DE050", "Common"), ("GAM-FR050", "Super Rare"), ("gam-g050", "super rare")])
def test_a_purchase_of_the_corrected_stack_follows_whatever_it_calls_it(shop, named):
    deal(shop, quantity=2)
    deal(shop, quantity=1, code=named[0], rarity=named[1])
    before, figures = dict(shop.ledger.journal.records), money(shop)
    fix(shop)
    assert set(booked(shop)) == {RIGHT} and booked(shop) == owned(shop) and money(shop) == figures
    undo(shop)
    assert set(booked(shop)) == {OLD} and {k: {**v, "revision": 0} for k, v in shop.ledger.journal.records.items()} == {
        k: {**v, "revision": 0} for k, v in before.items()}


def test_an_import_after_the_owner_put_the_code_right_in_the_card_database(shop):
    """The card database keeps the inner id, so the purchase has it too, but with the right code."""
    _overlay(shop, 1, variants={OLD: _add(WRONG[0])})
    run(shop.service.load_card_database("en"))
    assert run(shop.service.update_card_variant(1, OLD, *REAL, 1))
    cards = run(shop.service.load_card_database("en"))
    drafts = ImportDraftService(str(shop.data / "imports"), ledger=shop.ledger, store=shop.persistence, catalog=_StubYgoService(cards),
                                operations=shop.operations, products=ProductService(shop.ledger), duplicate_order=lambda *_: None)
    text = f"Name,Set Code,Rarity,Quantity,Language,Condition\nFirst Dragon,{REAL[0]},{REAL[1]},2,DE,Near Mint\n"
    draft = drafts.create(text.encode(), "cards.csv", options=OptionsInput(collection="Main.json", record_purchase=True))[0].draft
    drafts.change(draft.id, DraftChange(order=OrderInput(date="2026-12-01", platform="Fictional", reference="R1", seller="Test")))
    view = drafts.get(draft.id)
    drafts.commit(draft.id, revision=view.draft.revision, base=view.plan.base, request_id="r1")
    assert booked(shop) == {OLD: (*REAL, 2)} and owned(shop)[OLD][2] == 5
    fix(shop)
    assert owned(shop) == {RIGHT: (*REAL, 5)} and booked(shop) == {RIGHT: (*REAL, 2)}


def test_two_corrected_printings_with_one_inner_id_part(shop):
    """Each purchase goes with the collection whose code it names, also if both codes are wrong."""
    shop.own(_stack("GAM-G051", "Super Rare", 2, vid=OLD), name="Other.json")
    deal(shop, quantity=3)
    deal(shop, quantity=2, code="GAM-G051")
    fix(shop)
    assert booked(shop) == {**owned(shop), **owned(shop, "Other.json")} == {
        RIGHT: (*REAL, 3), generate_variant_id(1, "GAM-DE051", "Super Rare", 1): ("GAM-DE051", "Super Rare", 2)}


def test_what_names_the_right_code_always_follows(shop):
    """Also the stack that has the right code already, but shares the inner id."""
    shop.own(_stack(*REAL, 2, vid=OLD), name="Other.json")
    deal(shop, quantity=3)
    other = deal(shop, quantity=2, code=REAL[0], amount="7.00")
    before, figures = booked(shop), money(shop)
    fix(shop)
    assert booked(shop) == {RIGHT: (*REAL, 5)} and owned(shop) == {RIGHT: (*REAL, 3)} and owned(shop, "Other.json") == {RIGHT: (*REAL, 2)}
    assert money(shop) == figures and other
    sold = shop.ledger.record(TransactionInput(type="sell", date="2026-12-01", lines=[{"item": card(RIGHT, REAL[0]).item(), "quantity": 1, "amount": "9.00"}]))
    assert not sold.warnings and booked(shop) == {RIGHT: (*REAL, 4)}
    shop.ledger.undo(sold.operation_id)
    assert undo(shop) == [] and owned(shop, "Other.json") == {OLD: (*REAL, 2)} and owned(shop) == {OLD: (*WRONG, 3)}
    assert money(shop) == figures and set(booked(shop)) == set(before)


def test_a_stop_between_two_collections_with_one_inner_id_is_made_good(shop, monkeypatch):
    shop.own(_stack(*REAL, 2, vid=OLD), name="Other.json")
    deal(shop, quantity=3)
    deal(shop, quantity=2, code=REAL[0])
    real, seen = CatalogRepair._collection, []

    def once(self, filename, *more):
        if seen:
            raise Stop()
        seen.append(filename)
        return real(self, filename, *more)

    monkeypatch.setattr(CatalogRepair, "_collection", once)
    with pytest.raises(Stop):
        fix(shop)
    assert seen == ["Other.json"]
    monkeypatch.setattr(CatalogRepair, "_collection", real)
    start(shop)
    fix(shop)
    assert owned(shop) == {RIGHT: (*REAL, 3)} and owned(shop, "Other.json") == {RIGHT: (*REAL, 2)} and booked(shop) == {RIGHT: (*REAL, 5)}


@pytest.mark.parametrize("why", ["certain", "answered"])
@pytest.mark.parametrize("session", ["open", "only its file"])
def test_scanned_cards_that_wait_follow_a_corrected_printing(shop, monkeypatch, session, why):
    """Also an open session, whose next save would otherwise bring the old names back."""
    wrong, real = WRONG, REAL
    if why == "answered":
        _lists(shop, *_regions((60, 61), ("Gold Rare",)))
        shop.own(_stack("GAM-DE060", "Common", 3, vid=OLD))
        shop.go()
        wrong, real = ("GAM-DE060", "Common"), ("GAM-DE060", "Gold Rare")
    right = generate_variant_id(1, *real, 1)
    scanner = Scanner(shop.data)
    monkeypatch.setattr(persistence, "locks_before_moving", [lambda: scanner.session.lock])  # as scanning.py does
    with scanner.session.change("Scanned") as draft:
        card = draft.add("one", state="ready", card_id=1, name="First Dragon", set_code=wrong[0], rarity=wrong[1], variant_id=OLD)
        other = draft.add("two", state="ready", card_id=1, name="First Dragon", set_code="ABC-EN001", rarity="Rare", variant_id="b" * 32)
    with scanner.session.change("Changed the condition", undo="scan") as draft:
        draft.change(card, condition="Played")

    def check(vid, printing):
        if session == "open":
            with scanner.session.change() as draft:  # any later save
                draft.touched = True
        for _ in range(2):  # the second time after a restart
            now, same = scanner.items()
            assert (now.variant_id, now.set_code, now.rarity, now.condition) == (vid, *printing, "Played") and same == other
            assert scanner.session.state.undo[-1].before["one"].variant_id == vid
            scanner.start()

    if session != "open":
        scanner.start()
    fix(shop)
    check(right, real)
    if session == "open":
        scanner.items()
    undo(shop)
    check(OLD, wrong)
    scanner.session.undo(scope="scan")
    assert (scanner.items()[0].condition, scanner.items()[0].variant_id) == ("Near Mint", OLD)


@pytest.mark.parametrize("session", ["open", "only its file"])
def test_a_card_that_was_seen_again_stays_one_line_when_its_printing_is_corrected(shop, monkeypatch, session):
    """What was read the second time follows too, or the two would seem to be two cards."""
    scanner = Scanner(shop.data)
    monkeypatch.setattr(persistence, "locks_before_moving", [lambda: scanner.session.lock])
    read = dict(state="ready", card_id=1, name="First Dragon", set_code=WRONG[0], rarity=WRONG[1], variant_id=OLD, certain=("printing", "rarity"))
    with scanner.session.change("Scanned") as draft:
        again = draft.add("again", **read)
        draft.see_again(draft.add("one", **read), again)
    if session != "open":
        scanner.start()
    for step, names in ((fix, (*REAL, generate_variant_id(1, *REAL, 1))), (undo, (*WRONG, OLD))):
        step(shop)
        (line,), hidden = scanner.items(), scanner.session.state.hidden["again"]
        assert (line.id, line.state, line.seen_again) == ("one", "ready", ("again",))
        assert {(one.set_code, one.rarity, one.variant_id) for one in (line, hidden)} == {names}


@pytest.mark.parametrize("step", ["correct", "undo"])
def test_a_rename_during_a_catalog_repair(shop, monkeypatch, step):
    """The repair holds the collection when the waiting scans follow it, so it has to have the scan session before."""
    session = Scanner(shop.data).session
    with session.change("Scanned") as draft:
        draft.add("one", state="ready", card_id=1, name="First Dragon", set_code=WRONG[0], rarity=WRONG[1], variant_id=OLD)
    monkeypatch.setattr(persistence, "locks_before_moving", [lambda: session.lock])
    if step == "undo":
        fix(shop)
    follows, name = threading.Event(), "files_follow" if step == "correct" else "files_back"
    real = getattr(catalog_repair, name)

    def slow(*args):
        follows.set()
        time.sleep(0.5)
        return real(*args)

    def rename():
        assert follows.wait(WAIT)
        shop.persistence.rename_collection("Main.json", "Renamed.json")

    monkeypatch.setattr(catalog_repair, name, slow)
    together(lambda: fix(shop) if step == "correct" else undo(shop), rename)
    assert follows.is_set()
    assert session.item("one").set_code == (REAL if step == "correct" else WRONG)[0]


def test_only_names_change_in_a_record():
    move = printing_moves.Move(1, OLD, RIGHT, *REAL, *WRONG)
    record = {"lines": {"1": {"key": f"1/{OLD}", "amount": 5}, "2": {"key": "1", "amount": 6}}, "entered": {"items": [
        {"card_id": 1, "variant_id": OLD, "set_code": WRONG[0], "rarity": WRONG[1], "price": "4.00"},
        {"card_id": 2, "variant_id": OLD, "set_code": WRONG[0]}, {"card_id": 1, "set_code": "GAM-G051", "rarity": "Super Rare"}]}}
    new, places = json.loads(json.dumps(record)), []
    assert printing_moves.Moves([move]).apply(new, places)
    assert new["lines"] == {"1": {"key": f"1/{RIGHT}", "amount": 5}, "2": {"key": "1", "amount": 6}}
    assert new["entered"]["items"] == [{"card_id": 1, "variant_id": RIGHT, "set_code": REAL[0], "rarity": REAL[1], "price": "4.00"},
                                       *record["entered"]["items"][1:]]
    assert printing_moves.put_back(new, json.loads(json.dumps(places))) and new == record
    assert not printing_moves.put_back(new, places)


@pytest.mark.parametrize("bare, message", [(None, "more than the name"), (lambda _: None, "not add up")])
def test_figures_that_would_not_add_up_stop_the_correction(shop, monkeypatch, bare, message):
    """Two guards: the entry itself, and the sums of all entries."""
    deal(shop)
    if bare:
        monkeypatch.setattr(printing_moves, "_bare", bare)
    real = printing_moves.Moves.apply

    def wrong(self, node, *more, **options):
        changed = real(self, node, *more, **options)
        if not more and isinstance(node, dict) and node.get("lines"):
            node["lines"][0]["amount"] = 1
        return changed

    monkeypatch.setattr(printing_moves.Moves, "apply", wrong)
    run(shop.repair.run(["en"]))
    (question,) = shop.repair.status()["groups"][0]["entries"]
    assert question["topic"] == "left" and message in question["reason"] and question["current"]["set_code"] == WRONG[0]
    assert owned(shop) == booked(shop) == {OLD: (*WRONG, 3)}
