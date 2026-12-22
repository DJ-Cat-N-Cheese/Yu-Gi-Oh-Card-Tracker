"""A corrected printing keeps its purchases, sales and openings, and everything that waits names it by its right name.
All cards, orders and prices are invented."""

import json
from contextlib import contextmanager

import pytest

from src.core.changelog_manager import ChangelogManager
from src.core.models import ApiCardSet
from src.core.utils import generate_variant_id
from src.services import catalog_repair, printing_moves
from src.services.catalog_repair import CatalogRepair
from src.services.import_drafts.service import DraftChange, ImportDraftService, OptionsInput, OrderInput
from src.services.ledger.service import ConflictError, LedgerService, TransactionInput
from src.services.operations import Operations
from src.services.price_history import PriceHistoryStore
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput, PurchasesService, order_fingerprint
from src.services.review_queue import ReviewQueueService
from src.services.sealed.openings import Assignment, OpeningService, StartOpening
from src.services.sealed.products import ProductInput, ProductService
from src.services.sealed.yugioh import CardInput
from tests.test_catalog_auto import _codes, _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import run
from tests.test_catalog_repair import _add, _lists, _overlay, _printings, _regions, _stack, _update_only, world  # noqa: F401
from tests.test_import_tools_ui_redesign import _StubYgoService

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
    return start(world)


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
        _lists(shop, *_regions((60, 61), ("Short Print",)))
        shop.own(_stack("GAM-DE060", "Common", 3, vid=OLD))
        shop.go()
        wrong, real = ("GAM-DE060", "Common"), ("GAM-DE060", "Short Print")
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
         "price": (PriceHistoryStore, "_write"), "log": (Operations, "_log"), "back": (printing_moves, "files_back")}


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("which", [1, 2])
def test_a_stop_at_any_step_never_separates_cards_and_purchases(shop, monkeypatch, step, after, which):
    shop.own(_stack(*WRONG, 2, vid=OLD), name="Other.json")
    deal(shop, quantity=5)
    store = PriceHistoryStore(str(shop.data / "prices" / "price_history.json"), "none", "none")
    store.add_points([{"subject": {"kind": "variant", "card_id": 1, "variant_id": OLD}, "source": "manual", "currency": "EUR",
                       "price": 2.5, "observed_at": "2026-11-01"}])

    def names():
        prices = {s["subject"]["variant_id"] for s in json.loads((shop.data / "prices" / "price_history.json").read_text())["series"].values()}
        return set(owned(shop)), set(owned(shop, "Other.json")), set(booked(shop)), prices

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
            if owner is printing_moves:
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
    assert names() == ({RIGHT},) * 4
    repairs = [r["id"] for r in shop.repair.repairs()]
    for repair in repairs:
        stopped(lambda: run(shop.repair.undo(repair)))
        shop.repair.repairs()  # the next start or look finishes what began
        assert len(set(map(frozenset, names()))) == 1
    undo(shop)
    assert names() == ({OLD},) * 4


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


def test_figures_that_would_not_add_up_stop_the_correction(shop, monkeypatch):
    deal(shop)
    real = printing_moves.Moves.apply

    def wrong(self, node, *more, **options):
        changed = real(self, node, *more, **options)
        if not more and isinstance(node, dict) and node.get("lines"):
            node["lines"][0]["amount"] = 1
        return changed

    monkeypatch.setattr(printing_moves.Moves, "apply", wrong)
    with pytest.raises(RuntimeError, match="more than the name"):
        run(shop.repair.run(["en"]))
    assert owned(shop) == booked(shop) == {OLD: (*WRONG, 3)}
