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
from src.services import operations as operations_module  # noqa: E402
from src.services.import_drafts.service import ImportDraftService, OptionsInput, RowChange  # noqa: E402
from src.services.ledger.service import LedgerService  # noqa: E402
from src.services.operations import OperationPending, Operations  # noqa: E402
from src.services.sealed.products import ProductService  # noqa: E402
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
        self.imports = ImportDraftService(
            os.path.join(data, "imports"), ledger=self.ledger, store=self.store, catalog=StubCatalog(CARDS),
            operations=self.operations, products=ProductService(self.ledger), duplicate_order=lambda platform, ref: None)

    def state(self):
        """Everything that must agree, without ids and times."""
        collection = self.store.load_collection("main.json")
        book = self.ledger.book()
        return {
            "cards": sorted([c.name, v.set_code, e.storage_location, e.quantity, e.purchase_price,
                             e.market_value or None]  # 0 and none both mean unknown
                            for c in collection.cards for v in c.variants for e in v.entries),
            "storages": sorted(s.name for s in collection.storage_definitions),
            "lots": sorted([lot.item.label, lot.quantity, lot.used, lot.cost, lot.expected] for lot in book.lots.values()),
            "balance": book.balance(),
            "drafts": [d.state for d in self.imports.list()],
            "changes": len(self.changelog.load_history("main.json")),
            # Without the extra "undo" note of the changelog, which is written after its marker, not with it.
            "history": {name: sum(e["action"] != "undo" or name == "ledger" for e in audit.query(entity_type=name, limit=500)["items"])
                        for name in ("collection", "ledger")},
        }

    def leftovers(self):
        found = [name for name in os.listdir(os.path.join(self.data, "collections")) if name not in ("main.json", ".locks")]
        folder = os.path.join(self.data, "operations")
        return found + [name for name in os.listdir(folder) if name not in ("log.jsonl", ".lock")] if os.path.isdir(folder) else found


def prepare(data):
    app = App(data)
    dragon = CollectionCard(card_id=1001, name="Test Dragon", variants=[CollectionVariant(
        variant_id="v1001", set_code="TDE-EN001", rarity="Ultra Rare", image_id=1001,
        entries=[CollectionEntry(quantity=4, first_edition=True, storage_location="Box", purchase_price=1.0)])])
    app.store.save_collection(Collection(name="Main", cards=[dragon], storage_definitions=[StorageDefinition(name="Box")]), "main.json")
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
