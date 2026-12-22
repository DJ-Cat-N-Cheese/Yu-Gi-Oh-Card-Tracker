"""Interrupts saving and undoing an order at every single step, in real processes. Started by
``test_operations.py``; also by hand: ``python tests/operation_steps.py <empty folder> [kill|full|once] [each so many-th step]``.

This process never opens the data itself. Every try works on a fresh copy of it in a child process
that is killed (``kill -9``), or whose disk is full from that step on (``full``), or for that one step
only (``once``). Then a second child starts like the app after a crash, looks what is there, and
repeats the request.
"""

import builtins
import errno
import json
import os
import shutil
import signal
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.core.audit import audit  # noqa: E402
from src.core.changelog_manager import ChangelogManager  # noqa: E402
from src.core.models import (  # noqa: E402
    ApiCard, ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition,
)
from src.core.persistence import PersistenceManager  # noqa: E402
from src.services import operations as operations_module, purchase_import  # noqa: E402
from src.services.import_drafts.service import ImportDraftService, OptionsInput, RowChange  # noqa: E402
from src.services.ledger.service import LedgerService, TransactionInput  # noqa: E402
from src.services.operations import OperationPending, Operations  # noqa: E402
from src.services.price_history import PriceHistoryStore  # noqa: E402
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput, PurchasesService  # noqa: E402
from src.services.scan_into_opening import OpeningScanner, Place  # noqa: E402
from src.services.sales import ApplyTo, SaleService, StackChoice  # noqa: E402
from src.services.sealed import old_storages, prices, products as products_module  # noqa: E402
from src.services.sealed.openings import Assignment, OpeningService, StartOpening  # noqa: E402
from src.services.sealed.products import FixedCard, ProductInput, ProductService  # noqa: E402
from tests.ledger_helpers import FakePrices, card as scanned  # noqa: E402
from tests.test_import_tools_ui_redesign import _StubYgoService as StubCatalog  # noqa: E402

ORDER = """Order #9200001
Seller: Fictional Cards
Paid on: 03.11.2026
Yugioh Singles:
3 Test Dragon 001 EN NM TDE UR First Edition 3,00 EUR
2 Lonely Knight 004 EN NM TLK R 0,50 EUR
Yugioh Boosters:
2 Test Defenders Booster Box EN TDE sealed 50,00 EUR
Article Value: 110,00 EUR
Shipping: 4,90 EUR
Total: 114,90 EUR
"""


def card(number, name, code, rarity):
    return ApiCard(id=number, name=name, type="Normal Monster", frameType="normal", desc="", card_sets=[
        ApiCardSet(set_name="Test Set", set_code=code, set_rarity=rarity, set_price="0", image_id=number, variant_id=f"v{number}")])


CARDS = [card(1001, "Test Dragon", "TDE-EN001", "Ultra Rare"), card(1004, "Lonely Knight", "TLK-EN004", "Rare")]


class App:
    """What one start of the app has in memory."""

    def __init__(self, data):
        audit.set_directory(os.path.join(data, "audit"))
        audit.recover()
        operations_module.RETRY_SECONDS = 3600.0  # the tests decide when it is tried again
        operations_module.ORPHAN_SECONDS = 0.0
        self.data = data
        self.ledger = LedgerService(os.path.join(data, "ledger", "journal.jsonl"))
        self.store = PersistenceManager(data_dir=os.path.join(data, "collections"), decks_dir=os.path.join(data, "decks"))
        self.changelog = ChangelogManager(os.path.join(data, "changelogs"))
        self.operations = Operations(os.path.join(data, "operations"), ledger=self.ledger, store=self.store, changelog=self.changelog)
        self.points = PriceHistoryStore(*(os.path.join(data, name) for name in ("prices.json", "none1", "none2")))
        self.imports = ImportDraftService(
            os.path.join(data, "imports"), ledger=self.ledger, store=self.store, catalog=StubCatalog(CARDS),
            operations=self.operations, products=ProductService(self.ledger), duplicate_order=lambda platform, ref: None, history=self.points)
        prices.price_adapter = FakePrices()
        self.openings = OpeningService(self.ledger)
        self.scanner = OpeningScanner(self.operations, self.openings)
        self.purchases = PurchasesService(os.path.join(data, "purchases"), self.ledger)
        self.operations.add_store(purchase_import.ORDER_STORE, lambda given: purchase_import._order_follows(self.purchases, self.points, given))
        operations_module.operations = self.operations

    def state(self):
        """Everything that must agree, without ids and times."""
        collection = self.store.load_collection("main.json")
        others = [self.store.load_collection(name) for name in self.store.list_collections() if name != "main.json"]
        book = self.ledger.book()
        return {
            "cards": sorted([c.name, v.set_code, e.storage_location, e.quantity, e.purchase_price,
                             e.market_value or None]  # 0 and none both mean unknown
                            for c in collection.cards for v in c.variants for e in v.entries),
            "elsewhere": sorted([v.set_code, e.storage_location, e.quantity, e.purchase_price] for one in others for c in one.cards
                                for v in c.variants for e in v.entries),
            "points": sum(len(one["points"]) for one in self.points.series().values()),
            "storages": sorted([s.name, s.type] for s in collection.storage_definitions),
            "lots": sorted([lot.item.label, lot.quantity, lot.used, lot.cost, lot.expected] for lot in book.lots.values()),
            "balance": book.balance(),
            "undecided": sum(o.progress.undecided for o in book.openings.values()),
            "drafts": [d.state for d in self.imports.list()],
            "changes": len(self.changelog.load_history("main.json")),
            # Without the extra "undo" note of the changelog, which is written after its marker, not with it.
            "history": {name: sum(e["action"] != "undo" or name == "ledger" for e in audit.query(entity_type=name, limit=500)["items"])
                        for name in ("collection", "ledger")},
        }

    def leftovers(self):
        found = [name for name in os.listdir(os.path.join(self.data, "collections")) if name not in ("main.json", "second.json", ".locks")]
        folder = os.path.join(self.data, "operations")
        return found + [name for name in os.listdir(folder) if name not in ("log.jsonl", ".lock")] if os.path.isdir(folder) else found


def prepare(data):
    app = App(data)
    dragon = CollectionCard(card_id=1001, name="Test Dragon", variants=[CollectionVariant(
        variant_id="v1001", set_code="TDE-EN001", rarity="Ultra Rare", image_id=1001,
        entries=[CollectionEntry(quantity=4, first_edition=True, storage_location="Box", purchase_price=1.0)])])
    app.store.save_collection(Collection(name="Main", cards=[dragon], storage_definitions=[
        StorageDefinition(name="Box"), StorageDefinition(name="Old display", type="Sealed Product")]), "main.json")
    view, _ = app.imports.create(ORDER.encode(), options=OptionsInput(default_storage="New box"))
    draft = view.draft.id
    app.imports.change_rows(draft, RowChange(storage="Box", missing=1, refunded="2.00"), row_ids=[1])
    view = app.imports.change_rows(draft, RowChange(new_product={"name": "Test Defenders Booster Box", "type": "booster_box"}), row_ids=[3])
    assert view.plan.block_reason is None, view.plan.block_reason
    return {"draft": draft, "revision": view.draft.revision, "base": view.plan.base, "state": app.state()}


def save(app, seen, key="save-1"):
    return app.imports.commit(seen["draft"], revision=seen["revision"], base=seen["base"], request_id=key)[1]


def undo(app, key="undo-1"):
    return app.operations.undo(app.operations.list()[-1]["id"], request_id=key)


def open_box(data):
    """A box is open, one card is saved from it, one scan waits to be decided."""
    app = App(data)
    products = ProductService(app.ledger)
    box = products.create(ProductInput(name="Test Defenders Box", type="booster_box", set_codes=["TDE"], packs_per_box=2, cards_per_pack=3)).result["id"]
    products.add_stock(box, 1, "2026-12-01", total="12.00")
    app.openings.scan_into(app.openings.start(StartOpening(product_id=box, date="2026-12-05")).result["id"])
    scan(app, 2, "first")
    app.openings.hold("scan-1")
    with open(app.openings.target.path, encoding="utf-8") as handle:
        chosen = json.load(handle)
    with open(app.openings.target.path, "w", encoding="utf-8") as handle:
        json.dump({**chosen, "used_at": time.time() - 3600}, handle)  # so the next scan always notes that it is still in use
    return app.state()


def open_deck(data):
    """A structure deck is open, one of its cards was scanned."""
    app = App(data)
    products = ProductService(app.ledger)
    deck = products.create(ProductInput(name="Test Deck", type="structure_deck", set_codes=["TSD"], fixed_cards=[
        FixedCard(item=scanned(number, "TSD").item(), quantity=2) for number in (1, 2)])).result["id"]
    products.add_stock(deck, 1, "2026-12-01", total="12.00")
    opening = app.openings.start(StartOpening(product_id=deck, date="2026-12-05")).result["id"]
    app.scanner.record(Assignment(card=scanned(1, "TSD", first_edition=False), source_ref="first", opening_id=opening, pack=0), Place("main.json", "Box"))
    return [opening, app.state()]


def tick(app, opening):
    return app.scanner.tick(opening, None, Place("main.json", "Box"), condition="Near Mint", language="EN", first_edition=False, request_id="k-1")


def undo_tick(app):
    ticked = next(row for row in app.operations.list() if row["name"] == "tick contents")
    return app.operations.undo(ticked["id"], request_id="u-1")


def order_in_two_files(data):
    """An order of the dragon: two copies in Box of main.json, one in second.json, each with a price point."""
    app = App(data)
    app.store.save_collection(Collection(name="Second", cards=[c.model_copy(deep=True) for c in app.store.load_collection("main.json").cards],
                                         storage_definitions=[StorageDefinition(name="Box")]), "second.json")
    item = {"card_id": 1001, "variant_id": "v1001", "card_name": "Test Dragon", "set_code": "TDE-EN001", "rarity": "Ultra Rare", "unit_price": 1.0,
            "condition": "Near Mint", "language": "EN", "first_edition": True, "storage_location": "Box", "added_to_collection": True}
    order = app.purchases.create_order(PurchaseOrderInput(order_date="2026-12-01", items=[
        PurchaseItem(**item, quantity=2, collection="main.json"), PurchaseItem(**item, quantity=1, collection="second.json")]))
    app.points.add_points(purchase_import.price_points(order))
    return [order.id, app.state()]


def delete_order(app, order_id):
    purchase_import.delete_order_with_cards(app.purchases, order_id, remove_cards=True, history=app.points, request_id="d-1")


def scan(app, number=5, ref="scan-1"):
    saved = app.scanner.record(Assignment(card=scanned(number, first_edition=False), source_ref=ref), Place("main.json", "Box"))
    assert saved.operation_id, saved.result
    return saved


def sell(app):
    line = {"item": {"kind": "card", "key": "1001/v1001", "label": "Test Dragon"}, "quantity": 2, "amount": "7.00"}
    SaleService(app.operations).record(TransactionInput(type="sell", date="2026-12-10", lines=[line]), ApplyTo(collection="main.json", entries=[
        StackChoice(line=0, quantity=2, condition="Near Mint", language="EN", first_edition=True, storage="Box")]), request_id="s-1")


def convert_storage(app):
    operations_module.operations, products_module.product_service = app.operations, ProductService(app.ledger)
    old_storages.convert(old_storages.Conversion(collection="main.json", storage="Old display", quantity=1, date="2026-12-10",
                                                 new_product=ProductInput(name="Old display", type="booster_box")), request_id="v-1")


# --------------------------------------------------------------------------- trouble

WATCHED = [(os, name) for name in ("replace", "fsync", "open", "remove", "write", "ftruncate", "truncate", "makedirs", "close")] + [(builtins, "open")]


def trouble(kind, step):
    """Count every call that touches files, and strike at the call with number ``step``."""
    count = [0]

    def wrap(module, name):
        real = getattr(module, name)

        def watched(*args, **kwargs):
            count[0] += 1
            if count[0] == step or (kind == "full" and count[0] > step):
                writes = name in ("write", "fsync", "replace", "makedirs", "truncate") or (
                    name == "open" and (module is os and args[1] & (os.O_WRONLY | os.O_RDWR) or
                                        module is builtins and set((args[1:2] or ("r",))[0]) & set("wa+")))
                if kind == "kill":
                    if name == "write":  # half of it is on disk
                        real(args[0], bytes(args[1])[:len(args[1]) // 2])
                    os.kill(os.getpid(), signal.SIGKILL)
                elif writes and count[0] >= step:
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real(*args, **kwargs)

        setattr(module, name, watched)
        return lambda: setattr(module, name, real)

    back = [wrap(module, name) for module, name in WATCHED]

    def stop():
        for one in back:
            one()
        return count[0]

    return stop


def child(work):
    """Run ``work`` in a process of its own; its answer, or ``None`` if it was killed."""
    reading, writing = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(reading)
        try:
            answer = json.dumps({"ok": work()})
        except BaseException as exc:  # noqa: BLE001
            import traceback
            answer = json.dumps({"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-3000:]})
        os.write(writing, answer.encode())
        os._exit(0)
    os.close(writing)
    data = b""
    while part := os.read(reading, 65536):
        data += part
    os.close(reading)
    os.waitpid(pid, 0)
    return json.loads(data) if data else None


def good(answer):
    if "error" in answer:
        raise SystemExit(answer["trace"])
    return answer["ok"]


def attempt(kind, step, data, action, seen, before, after):
    """One try. Returns (whether trouble came at all, a complaint or None, which state it ended in)."""
    def struck():
        app = App(data)
        stop = trouble(kind, step)
        try:
            action(app, seen)
            answer = "saved"
        except OperationPending:
            answer = "pending"
        except Exception as exc:
            answer = f"refused: {type(exc).__name__}"
        steps = stop()
        there = None
        if kind != "kill":  # the disk has room again, the app runs on
            audit.recover()
            app.operations.recover()
            there = [app.state(), app.leftovers()]
        return [answer, steps, there]

    first = child(struck)
    if first is not None:
        answer, steps, there = good(first)
        if steps < step:
            return False, None, ""
    else:
        answer, there = "killed", None

    def next_start():
        app = App(data)
        app.operations.recover()
        found = [app.state(), app.leftovers()]
        action(app, seen)  # the browser sends the request again
        return [found, app.state(), app.leftovers()]

    found, again, left = good(child(next_start))
    for state, rest in [found] + ([there] if there else []):
        if state not in (before, after):
            return True, f"{answer}: neither before nor after: {state}", ""
        if rest:
            return True, f"{answer}: left behind {rest}", ""
        if (answer == "saved" and state != after) or (answer.startswith("refused") and state != before):
            return True, f"the answer was {answer!r}, but the state is the other one", ""
    if again != after or left:
        return True, f"{answer}: the repeated request did not end in the state after: {again} {left}", ""
    return True, None, "after" if found[0] == after else "before"


def _decided(data, template):
    def size(folder):
        return os.path.getsize(os.path.join(folder, "ledger", "journal.jsonl")) if os.path.exists(
            os.path.join(folder, "ledger", "journal.jsonl")) else 0

    return size(data) > size(template) and open(os.path.join(data, "ledger", "journal.jsonl"), "rb").read().endswith(b"\n")


def main(folder, kinds, stride=1):
    """``stride``: every kill, but only each so many-th full disk."""
    template = os.path.join(folder, "before-save")
    seen = good(child(lambda: prepare(template)))
    start = seen["state"]

    def saved():
        app = App(os.path.join(folder, "before-undo"))
        save(app, seen)
        return app.state()

    shutil.copytree(template, os.path.join(folder, "before-undo"))
    after = good(child(saved))
    assert after != start and after["balance"]["difference"] == 0, after
    # Undoing keeps nothing: all of it is as before the order.
    cases = [("save", "before-save", lambda app, seen: save(app, seen), start, after),
             ("undo", "before-undo", lambda app, seen: undo(app), after, {**start, "history": {"collection": 3, "ledger": 2}})]
    # Interrupted right after it was decided, so that everything is left to do; now that is interrupted too.
    begun, step = os.path.join(folder, "before-recovery"), 0
    while not (step and _decided(begun, template)):
        step += 1
        shutil.rmtree(begun, ignore_errors=True)
        shutil.copytree(template, begun)
        child(lambda: [trouble("kill", step), save(App(begun), seen)] and None)
    cases.append(("recovery", "before-recovery", lambda app, seen: app.operations.recover(), after, after))
    # The same for one card scanned while a box is open.
    scans = {"scan": lambda app, seen: scan(app), "correct scan": lambda app, seen: app.scanner.correct("scan-1", scanned(6), request_id="c-1"),
             "take out scan": lambda app, seen: app.scanner.take_out("scan-1", request_id="t-1"),
             "sell": lambda app, seen: sell(app), "convert": lambda app, seen: convert_storage(app)}
    origin = "before-scan"
    shutil.copytree(template, os.path.join(folder, origin))
    state = good(child(lambda: open_box(os.path.join(folder, origin))))
    for name, action in scans.items():
        def undisturbed(data=os.path.join(folder, f"after-{name}")):
            app = App(data)
            action(app, None)
            return app.state()

        shutil.copytree(os.path.join(folder, origin), os.path.join(folder, f"after-{name}"))
        changed = good(child(undisturbed))
        assert changed["balance"]["difference"] == 0 and changed["undecided"] == 0 and changed != state
        cases.append((name, origin, action, state, changed))
        origin, state = f"after-{name}", changed
    origin = "before-delete"
    shutil.copytree(template, os.path.join(folder, origin))
    order_id, state = good(child(lambda: order_in_two_files(os.path.join(folder, origin))))
    first = state
    for name, action in (("delete order", lambda app, seen: delete_order(app, order_id)), ("undo delete", lambda app, seen: undo(app))):
        def undisturbed(data=os.path.join(folder, f"after-{name}")):
            app = App(data)
            action(app, None)
            return app.state()

        shutil.copytree(os.path.join(folder, origin), os.path.join(folder, f"after-{name}"))
        changed = good(child(undisturbed))
        assert changed["cards"] != state["cards"] and changed["elsewhere"] != state["elsewhere"] and changed["points"] != state["points"]
        cases.append((name, origin, action, state, changed))
        origin, state = f"after-{name}", changed
    assert all(state[name] == first[name] for name in ("cards", "elsewhere", "points", "storages", "lots", "balance", "changes"))
    shutil.copytree(template, os.path.join(folder, "before-tick"))
    opening, state = good(child(lambda: open_deck(os.path.join(folder, "before-tick"))))
    shutil.copytree(os.path.join(folder, "before-tick"), os.path.join(folder, "after-tick"))

    def ticked():
        app = App(os.path.join(folder, "after-tick"))
        tick(app, opening)
        return app.state()

    changed = good(child(ticked))
    assert sum(row[3] for row in changed["cards"]) == sum(row[3] for row in state["cards"]) + 3 and len(changed["lots"]) == len(state["lots"]) + 3
    undone = {**state, "history": {name: count + 1 for name, count in changed["history"].items()}}
    cases += [("tick contents", "before-tick", lambda app, seen: tick(app, opening), state, changed),
              ("undo tick", "after-tick", lambda app, seen: undo_tick(app), changed, undone)]
    complaints, summary = [], []
    for name, origin, action, old, new in cases:
        for kind in kinds:
            step, ends = 0, {"before": 0, "after": 0, "": 0}
            while True:
                step += 1 if kind == "kill" else stride
                data = os.path.join(folder, "try")
                shutil.rmtree(data, ignore_errors=True)
                shutil.copytree(os.path.join(folder, origin), data)
                came, complaint, end = attempt(kind, step, data, action, seen, old, new)
                if not came:
                    break
                ends[end] += 1
                if complaint:
                    complaints.append(f"{name}, {kind} at step {step}: {complaint}")
            summary.append({"case": name, "kind": kind, "steps": step - 1, **{k: v for k, v in ends.items() if k}})
    print(json.dumps({"summary": summary, "complaints": complaints, "after": after}))


if __name__ == "__main__":
    import logging

    logging.disable(logging.CRITICAL)
    began = time.time()
    given = sys.argv[2:]
    pace = int(given.pop()) if given and given[-1].isdigit() else 1
    main(sys.argv[1], given or ["kill", "full", "once"], pace)
    print(f"{time.time() - began:.0f} s", file=sys.stderr)
