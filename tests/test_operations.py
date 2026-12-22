"""Saving an import changes collection, ledger and draft together, or nothing. All shops, cards and prices are invented."""

import json
import multiprocessing
import os
import random
import subprocess
import sys
import threading
import time

import pytest

from src.core import live
from src.core.actor_context import Actor, acting_as
from src.core.models import CollectionEntry, StorageDefinition
from src.services import operations as operations_module
from src.services.import_drafts.service import DraftChange, OptionsInput, RowChange
from src.services.ledger.service import ConflictError
from src.services.operations import OperationPending, Parts
from src.services.undo_service import UndoError, UndoService
from src.services.sealed.products import SealedProduct
from tests.ledger_helpers import tx, world  # noqa: F401
from tests.test_import_drafts import ORDER, imports, read  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401

BOX = {"name": "Test Defenders Booster Box", "type": "booster_box"}


@pytest.fixture(autouse=True)
def no_timer(monkeypatch):
    monkeypatch.setattr(operations_module, "RETRY_SECONDS", 3600.0)


def ready_order(service):
    """The sample order with every row decided."""
    draft = read(service, ORDER, default_storage="New box").draft.id
    service.change_rows(draft, RowChange(exclude=True), row_ids=[3])
    service.change_rows(draft, RowChange(printing={"card_id": 1002, "variant_id": "v1002-0"}), row_ids=[2])
    view = service.change_rows(draft, RowChange(new_product=BOX), row_ids=[4])
    assert view.plan.block_reason is None and view.plan.saves.open_rows == 0
    return view


def edit(service, change):
    """Someone changes the collection directly."""
    def work(collection):
        change(collection)
        return True
    service.store.update_collection("main.json", work)


def save(service, view, key=None, **more):
    return service.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base, request_id=key, **more)


def stacks(service):
    collection = service.store.load_collection("main.json")
    return {(v.variant_id, e.storage_location, e.condition, e.language, e.first_edition): (e.quantity, e.purchase_price)
            for c in collection.cards for v in c.variants for e in v.entries}


def everything(service):
    return (stacks(service), sorted((lot.item.label, lot.on_hand, lot.cost) for lot in service.ledger.lots()),
            sorted(p.name for p in service.ledger.records("product", SealedProduct).values()), len(service.world.operations.changelog.load_history("main.json")))


def test_every_step_can_be_interrupted(tmp_path):
    """See operation_steps.py: killed at each step of saving, undoing and recovering, and a full disk or one failing write
    at every third one. Started by hand it does them all."""
    if not hasattr(os, "fork"):
        pytest.skip("needs fork")
    script = os.path.join(os.path.dirname(__file__), "operation_steps.py")
    ran = subprocess.run([sys.executable, script, str(tmp_path), "3"], capture_output=True, text=True, timeout=900)
    assert ran.returncode == 0, ran.stderr[-3000:]
    found = json.loads(ran.stdout)
    assert found["complaints"] == []
    assert len(found["summary"]) == 36
    for one in found["summary"]:
        assert one["steps"] > 40 and one["after"] > 0, "it did interrupt something"
        assert one["before"] > 0 or one["case"] == "recovery", "some of it before the decision"


def test_an_order_is_saved_as_shown_and_undone_at_once(imports):
    view = ready_order(imports)
    before = everything(imports)
    after, done = save(imports, view)
    assert not done.replayed and after.draft.state == "committed" and after.draft.operation_id == done.operation_id
    assert stacks(imports) == {("v1001-0", "Box", "Near Mint", "EN", True): (4, None), ("v1001-0", "New box", "Near Mint", "EN", True): (2, 3.0),
                               ("v1002-0", "New box", "Excellent", "DE", False): (1, 0.1)}
    costs = [(lot.item.kind, lot.on_hand, lot.cost) for lot in imports.ledger.lots()]
    shown = [(p.row.kind, p.row.arrived, p.cost) for p in view.plan.rows if not p.row.excluded]
    assert sorted(costs) == sorted(shown), "the costs of the preview are those of the ledger"
    assert view.plan.copies_after == sum(count for count, _ in stacks(imports).values())
    assert {p.status for p in after.plan.rows} == {"saved", "skipped"}
    assert after.plan.copies_before == after.plan.copies_after == 7, "saved copies are not counted twice"

    imports.world.operations.undo(done.operation_id)
    assert everything(imports) == before
    assert "New box" not in [s.name for s in imports.store.load_collection("main.json").storage_definitions]
    again = imports.get(view.draft.id)
    assert again.draft.state == "ready" and again.plan.saves == view.plan.saves
    save(imports, again)  # it can be saved once more
    assert len(stacks(imports)) == 3


def test_what_was_shown_or_nothing(imports):
    view = ready_order(imports)
    before = everything(imports)
    with pytest.raises(ConflictError, match="revision"):
        imports.commit(view.draft.id, revision=view.draft.revision - 1, base=view.plan.base)

    def move(place):
        def change(collection):
            collection.cards[0].variants[0].entries[0].storage_location = place
        edit(imports, change)

    move("New box")
    with pytest.raises(ConflictError, match="look at it again"):
        save(imports, view)
    move("Box")
    with pytest.raises(ConflictError, match="open rows first"):
        save(imports, read(imports, ORDER), unresolved="keep")
    assert everything(imports) == before and imports.world.operations.pending() == []


def test_two_tabs_save_it_once(imports):
    view = ready_order(imports)
    results, gate = [], threading.Barrier(6)

    def tab(key):
        gate.wait()
        try:
            results.append(save(imports, view, key)[1])
        except Exception as exc:  # noqa: BLE001
            results.append(exc)

    threads = [threading.Thread(target=tab, args=(key,)) for key in ("a", "a", "b", "b", None, None)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    saved = [r for r in results if not isinstance(r, Exception)]
    assert all(isinstance(r, ConflictError) for r in results if isinstance(r, Exception)), results
    assert len(results) == 6 and len({r.operation_id for r in saved}) == 1 and sum(not r.replayed for r in saved) == 1
    assert stacks(imports)["v1001-0", "New box", "Near Mint", "EN", True][0] == 2 and len(imports.ledger.lots()) == 4


def test_the_same_request_again(imports):
    view = ready_order(imports)
    first = save(imports, view, "key-1")[1]
    second = save(imports, view, "key-1")[1]
    assert second.replayed and (second.operation_id, second.result) == (first.operation_id, first.result)
    with pytest.raises(ConflictError, match="something else"):
        imports.commit(view.draft.id, revision=view.draft.revision + 1, base=view.plan.base, request_id="key-1")
    with pytest.raises(ConflictError, match="already saved"):
        save(imports, view, "key-2")
    combined = imports.world.operations
    undone = combined.undo(first.operation_id, request_id="key-3")
    assert combined.undo(first.operation_id, request_id="key-3").operation_id == undone.operation_id
    with pytest.raises(ConflictError, match="already undone"):
        combined.undo(first.operation_id, request_id="key-4")


def test_the_same_thing_is_done_once_until_it_is_undone(world):  # noqa: F811
    first = world.operations.run("test", lambda _: Parts(), subject="import:x#1")
    with pytest.raises(ConflictError, match="already saved"):
        world.operations.run("test", lambda _: Parts(), subject="import:x#1", request_id="another")
    world.operations.undo(first.operation_id)
    world.operations.run("test", lambda _: Parts(), subject="import:x#1")


def test_a_repeat_counts_with_its_sender_and_never_brings_back_what_was_undone(world):  # noqa: F811
    first = world.operations.run("test", lambda _: Parts(), request_id="key-1")
    assert world.operations.run("test", lambda _: Parts(), request_id="key-1").replayed
    with acting_as(Actor("api_key", "agent", "k1")):
        other = world.operations.run("test", lambda _: Parts(), request_id="key-1")
        assert not other.replayed and other.operation_id != first.operation_id
        world.operations.undo(first.operation_id)
        assert world.operations.run("test", lambda _: Parts(), request_id="key-1").operation_id == other.operation_id
    with pytest.raises(ConflictError, match="undone since then"):
        world.operations.run("test", lambda _: Parts(), request_id="key-1")


def test_stopping_waits_for_the_try_that_is_running_and_starts_no_other(world, monkeypatch):  # noqa: F811
    service, inside, go_on, ended = world.operations, threading.Event(), threading.Event(), []

    def slow() -> list:
        inside.set()
        go_on.wait(5)
        ended.append(True)
        service._retry_later()  # still open: normally tried again
        return []

    os.makedirs(service.directory, exist_ok=True)
    monkeypatch.setattr(service, "_recover", slow)
    monkeypatch.setattr("src.services.operations.RETRY_SECONDS", 0.0)
    service._retry_later()
    assert inside.wait(5)
    threading.Timer(0.1, go_on.set).start()
    service.stop()
    assert ended == [True] and service._retry is None


@pytest.mark.parametrize("seed", range(25))
def test_the_ledger_gets_the_costs_of_the_preview_also_with_rows_left_out(imports, seed):
    pick = random.Random(seed)
    # The first case: 1.89 shared again over three of the four rows gives other cents than the shares over all four.
    prices = [pick.randint(1, 400) for _ in range(6)] if seed else [125, 13, 314, 229]
    lines = [f"{pick.randint(1, 3) if seed else 1} {name} EN NM {code} First Edition {cents // 100},{cents % 100:02} EUR"
             for cents, (name, code) in zip(prices, [("Test Dragon 001", "TDE UR"), ("Lonely Knight 004", "TLK R")] * 3)]
    view = read(imports, "Order #9200077\nSeller: Fictional Cards\nPaid on: 03.11.2026\nYugioh Singles:\n" + "\n".join(lines) + "\n")
    imports.change(view.draft.id, DraftChange(order={
        "shipping": f"{pick.randint(1, 999) / 100:.2f}" if seed else "1.89", "fees": f"{pick.randint(0, 99) / 100:.2f}" if seed else "0"}))
    view = imports.change_rows(view.draft.id, RowChange(exclude=True), row_ids=pick.sample(range(1, 7), pick.randint(1, 4)) if seed else [3])
    assert view.plan.block_reason is None, view.plan.block_reason
    save(imports, view)
    shown = [p.cost for p in view.plan.rows if not p.row.excluded]
    assert [lot.cost for lot in sorted(imports.ledger.lots(), key=lambda lot: lot.order)] == shown
    assert sum(shown) + view.plan.money.left_out == view.plan.money.total


def _other_process(data, seen, key, gate, answers):
    from tests import operation_steps
    app = operation_steps.App(data)
    gate.wait()
    try:
        done = operation_steps.save(app, seen, key)
        answers.put(("saved", done.operation_id, done.replayed))
    except ConflictError as exc:
        answers.put(("refused", str(exc), False))


def _look(data):
    from tests.operation_steps import App
    app = App(data)
    return app.state(), app.leftovers()


@pytest.mark.parametrize("keys", [("a", "a", "a"), ("a", "b", "c")])
def test_several_processes_save_it_once(tmp_path, keys):
    from tests.operation_steps import prepare
    data = str(tmp_path / "data")
    context = multiprocessing.get_context("spawn")
    with context.Pool(1) as pool:
        seen = pool.apply(prepare, (data,))
    gate, answers = context.Barrier(3), context.Queue()
    others = [context.Process(target=_other_process, args=(data, seen, key, gate, answers)) for key in keys]
    [p.start() for p in others]
    found = [answers.get(timeout=60) for _ in others]
    [p.join() for p in others]
    assert sum(f[0] == "saved" and not f[2] for f in found) == 1, found
    assert [f[0] for f in found].count("saved") == (3 if keys[0] == keys[1] else 1)
    with context.Pool(1) as pool:
        state, left = pool.apply(_look, (data,))
    assert [row[3] for row in state["cards"]] == [2, 6] and len(state["lots"]) == 3 and state["drafts"] == ["committed"] and left == []


@pytest.mark.parametrize("way", ["collection", "ledger", "operation", "part"])
def test_every_undo_takes_back_all_of_it(imports, api, way):  # noqa: F811
    view = ready_order(imports)
    before = everything(imports)
    done = save(imports, view)[1]
    heard = []
    receiver = lambda topic, kind, data: heard.append((topic, kind))  # noqa: E731
    live.connect(receiver)
    if way == "part":  # the change of the collection by its own number: never alone
        [change] = imports.world.operations.changelog.load_history("main.json")
        UndoService.undo_change(imports.store, imports.world.operations.changelog, "main.json", change["id"])
    elif way == "collection":
        assert UndoService.undo_last(imports.store, imports.world.operations.changelog, "main.json") is not None
    elif way == "ledger":
        listed = ok(api("GET", "/undo?scope=ledger"))["operations"]
        assert [(o["id"], o["affects"]) for o in listed] == [(done.operation_id, ["collection", "ledger", "import"])]
        assert ok(api("POST", "/ledger/undo", {}))["undone_operation_id"] == done.operation_id
    else:
        assert ok(api("POST", "/undo", {"scope": "collection:main.json"}))["undone_operation_id"] == done.operation_id
    live.disconnect(receiver)
    assert heard == [("collection:main.json", "changed"), ("changes", "changed")]  # open pages see the undo, also those of imports
    assert everything(imports) == before and imports.get(view.draft.id).draft.state == "ready"


def test_undo_is_refused_completely(imports):
    view = ready_order(imports)
    done = save(imports, view)[1]
    combined = imports.world.operations
    dragon = next(p.item for p in view.plan.rows if p.row.id == 1)
    imports.ledger.record(tx("sell", {"item": dragon, "quantity": 1, "amount": "9.00"}, date="2026-12-01"))
    before = everything(imports)
    with pytest.raises(ValueError):  # sold in the ledger
        combined.undo(done.operation_id)
    with pytest.raises(UndoError):
        UndoService.undo_last(imports.store, combined.changelog, "main.json")
    assert everything(imports) == before and combined.pending() == []
    imports.ledger.undo()

    def fewer(collection):
        collection.cards[0].variants[0].entries[1].quantity = 1
    edit(imports, fewer)  # gone from the collection
    before = everything(imports)
    with pytest.raises(ConflictError, match="no longer there"):
        combined.undo(done.operation_id)
    assert everything(imports) == before and combined.pending() == []


def test_open_rows_stay_and_are_saved_later(imports):
    text = "Name,Set Code,Rarity,Quantity,Storage\nTest Dragon,TDE-EN001,Ultra Rare,2,Box\nTest Mage,TDE-EN002,Common,3,Box\n" \
           "Test Dragon,TDE-EN001,Rare,1,Box\nLonely Knight,TLK-EN004,Rare,1,Box\n"
    view = read(imports, text)
    draft = view.draft.id
    assert view.plan.saves.open_rows == 2 and view.plan.block_reason is None
    view = imports.change_rows(draft, RowChange(exclude=True), row_ids=[4])
    with pytest.raises(ConflictError, match="2 rows are still open"):
        save(imports, view)
    part, first = save(imports, view, unresolved="keep")
    assert part.draft.state == "ready" and [p.status for p in part.plan.rows] == ["saved", "needs_decision", "needs_decision", "skipped"]
    assert part.plan.saves.cards == 0 and part.plan.saves.open_rows == 2 and sum(q for q, _ in stacks(imports).values()) == 6
    with pytest.raises(ConflictError):
        save(imports, view, unresolved="keep")  # another tab with what was there before
    with pytest.raises(ConflictError, match="saved already"):
        imports.change_rows(draft, RowChange(quantity=9), row_ids=[1])
    for options in ({"record_purchase": True}, {"mode": "replace"}):
        assert "is saved already" in imports.change(draft, DraftChange(options=OptionsInput(**options))).plan.block_reason
        imports.change(draft, DraftChange(options=OptionsInput(record_purchase=False, mode="add")))

    imports.change_rows(draft, RowChange(printing={"card_id": 1002, "variant_id": "v1002-1"}), row_ids=[2])
    view = imports.change_rows(draft, RowChange(exclude=True), row_ids=[3])
    whole, second = save(imports, view)
    assert whole.draft.state == "committed" and sum(q for q, _ in stacks(imports).values()) == 9
    combined = imports.world.operations
    combined.undo(first.operation_id)  # the older part alone
    back = imports.get(draft)
    assert back.draft.state == "ready" and [p.status for p in back.plan.rows] == ["new", "saved", "skipped", "skipped"]
    assert back.draft.operation_id == second.operation_id
    save(imports, back)
    assert sum(q for q, _ in stacks(imports).values()) == 9


def test_replace_names_every_stack_it_removes(imports, api):  # noqa: F811
    view = read(imports, "Name,Set Code,Rarity,Quantity,Storage\nLonely Knight,TLK-EN004,Rare,2,Box\n", mode="replace")
    gone = ok(api("GET", f"/imports/{view.draft.id}/removals"))
    assert (gone["total"], gone["copies"], gone["base"]) == (1, 4, view.plan.base)
    assert gone["stacks"][0] == {
        "card_id": 1001, "variant_id": "v1001-0", "name": "Test Dragon", "set_code": "TDE-EN001", "rarity": "Ultra Rare",
        "condition": "Near Mint", "language": "EN", "first_edition": True, "storage": "Box", "before": 4, "after": 0}
    assert (view.plan.saves.removed, view.plan.saves.removed_stacks) == (4, 1)
    body = {"revision": view.draft.revision, "base": view.plan.base}
    saved = ok(api("POST", f"/imports/{view.draft.id}/commit", body, key="k"))
    assert ok(api("POST", f"/imports/{view.draft.id}/commit", body, key="k"))["replayed"] is True
    assert stacks(imports) == {("v1004-0", "Box", "Near Mint", "EN", False): (2, None)}
    listed = ok(api("GET", "/undo?scope=collection:main.json"))["operations"]
    assert [(o["id"], o["affects"], o["possible"]) for o in listed] == [(saved["operation_id"], ["collection", "import"], True)]
    ok(api("POST", "/undo", {"operation_id": saved["operation_id"]}))
    assert stacks(imports) == {("v1001-0", "Box", "Near Mint", "EN", True): (4, None)}
    assert api("POST", "/undo", {"operation_id": saved["operation_id"]}).status_code == 409


@pytest.mark.parametrize("seed", range(40))
def test_the_collection_ends_as_the_preview_says(imports, seed):
    pick = random.Random(seed)
    printings = [("Test Dragon", "TDE-EN001", "Ultra Rare"), ("Lonely Knight", "TLK-EN004", "Rare"), ("Test Mage", "TDE-EN002", "Ultra Rare")]

    def table():
        rows = [f"{','.join(pick.choice(printings))},{pick.randint(1, 3)},{pick.choice(['Box', 'Shelf', ''])},{pick.choice(['', '1.50', '2.00'])}"
                for _ in range(pick.randint(1, 7))]
        return "Name,Set Code,Rarity,Quantity,Storage,Purchase Price\n" + "\n".join(rows) + "\n"

    history = [stacks(imports)]
    for _ in range(5):
        view = read(imports, table(), mode=pick.choice(["add", "add", "replace", "subtract", "prices_only"]))
        for plan in view.plan.rows:
            if plan.status == "needs_decision" or pick.random() < 0.2:
                view = imports.change_rows(view.draft.id, RowChange(exclude=True), row_ids=[plan.row.id])
        if view.plan.block_reason or view.plan.saves.open_rows:
            continue
        old = sum(q for q, _ in stacks(imports).values())
        save(imports, view)
        history.append(stacks(imports))
        new = sum(q for q, _ in history[-1].values())
        assert new == view.plan.copies_after and new - old == view.plan.saves.cards - view.plan.saves.removed
    log = imports.world.operations.changelog
    for expected in reversed(history[:-1]):
        UndoService.undo_last(imports.store, log, "main.json")
        assert stacks(imports) == expected
    assert not log.load_history("main.json")


# --------------------------------------------------------------------------- the collection was changed by something else


def interrupted(service, change):
    """Decided in the ledger, then the disk is full, and the collection is changed before the app gets to finish it."""
    view, combined = ready_order(service), service.world.operations
    real = os.replace

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "replace", lambda a, b: full() if os.path.basename(b) == "main.json" else real(a, b))
        patch.setattr(service.ledger, "undo", full)
        with pytest.raises(OperationPending):
            save(service, view)
    edit(service, change)
    return view, combined


def more_dragons(collection):
    entry = collection.cards[0].variants[0].entries[0].model_copy()
    entry.storage_location, entry.quantity = "New box", 5
    collection.cards[0].variants[0].entries.append(entry)


def test_nothing_is_overwritten_when_the_collection_fits_neither_state(imports, api):  # noqa: F811
    view, combined = interrupted(imports, more_dragons)
    assert combined.recover() == 1
    waiting = ok(api("GET", "/operations/pending"))["operations"]
    assert len(waiting) == 1 and "changed in main.json" in waiting[0]["problem"]
    now = stacks(imports)
    assert now["v1001-0", "New box", "Near Mint", "EN", True][0] == 5
    with pytest.raises(OperationPending, match="changed in main.json"):
        save(imports, imports.get(view.draft.id))
    save(imports, read(imports, "Name,Set Code,Rarity,Quantity,Storage\nLonely Knight,TLK-EN004,Rare,2,Box\n"))  # other work goes on

    assert api("POST", f"/operations/{waiting[0]['id']}/resolve", {"choice": "take_back"}).text == ''
    assert imports.ledger.lots() == [] and combined.pending() == []
    assert stacks(imports) == {**now, ("v1004-0", "Box", "Near Mint", "EN", False): (2, None)}
    save(imports, imports.get(view.draft.id))


def test_taking_back_is_finished_after_a_crash(imports):
    def some(collection):  # one of the new stacks is there, the other holds something else
        more_dragons(collection)
        mage = collection.cards[0].model_copy(deep=True)
        mage.card_id, mage.name = 1002, "Test Mage"
        variant = mage.variants[0]
        variant.variant_id, variant.set_code, variant.rarity, variant.image_id = "v1002-0", "TDE-EN002", "Common", 1002
        variant.entries = [CollectionEntry(quantity=1, condition="Excellent", language="DE", storage_location="New box",
                                           purchase_price=0.1, purchase_date="2026-11-03")]
        collection.cards.append(mage)

    _view, combined = interrupted(imports, some)
    assert combined.recover() == 1
    with pytest.MonkeyPatch.context() as patch:
        def crash(record):
            raise KeyboardInterrupt
        patch.setattr(combined, "_take_back", crash)
        with pytest.raises(KeyboardInterrupt):
            combined.resolve(combined.pending()[0]["id"], "take_back")
    assert combined.recover() == 0 and combined.pending() == [] and imports.ledger.lots() == []
    assert {key[0]: count for key, (count, _) in stacks(imports).items() if key[1] == "New box"} == {"v1001-0": 5}


def test_the_owner_keeps_the_collection_as_it_is(imports):
    view, combined = interrupted(imports, more_dragons)
    assert combined.recover() == 1
    now = stacks(imports)
    combined.resolve(combined.pending()[0]["id"], "keep")
    assert stacks(imports) == now and len(imports.ledger.lots()) == 4 and combined.pending() == []
    assert imports.get(view.draft.id).draft.state == "committed"


def test_it_asks_when_nobody_can_tell_whether_a_list_was_saved(imports):
    """Without a ledger part only the collection itself says whether it was saved."""
    view, combined = read(imports, "Name,Set Code,Rarity,Quantity,Storage\nLonely Knight,TLK-EN004,Rare,2,Box\n"), imports.world.operations

    def crash(record):
        raise KeyboardInterrupt

    for choice, state in (("take_back", "ready"), ("keep", "committed")):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(combined, "_finish", crash)
            with pytest.raises(KeyboardInterrupt):
                save(imports, view)
        combined._applied.clear()  # the next start knows nothing

        def one_more(collection):
            collection.cards[-1].variants[0].entries[0].quantity += 1
        edit(imports, one_more)
        assert combined.recover() == 1 and "changed in main.json" in combined.pending()[0]["problem"]
        combined.resolve(combined.pending()[0]["id"], choice)
        assert stacks(imports)["v1004-0", "Box", "Near Mint", "EN", False][0] == 3 and combined.pending() == []
        view = imports.get(view.draft.id)
        assert view.draft.state == state

        def none(collection):
            del collection.cards[-1]
        edit(imports, none)
        view = imports.get(view.draft.id)


def test_an_unrelated_change_does_not_matter(imports):
    def elsewhere(collection):
        collection.cards[0].variants[0].entries[0].quantity = 9

    _view, combined = interrupted(imports, elsewhere)
    assert combined.recover() == 0
    now = stacks(imports)
    assert (now["v1001-0", "Box", "Near Mint", "EN", True][0], now["v1001-0", "New box", "Near Mint", "EN", True][0]) == (9, 2)


def test_another_program_changing_the_file_stops_the_save(imports):
    combined, before = imports.world.operations, everything(imports)

    def meanwhile(collection):
        more_dragons(collection)
        os.utime(os.path.join(combined.store.data_dir, "main.json"), ns=(1, 1))
        return Parts()

    with pytest.raises(ConflictError, match="another program"):
        combined.run("test", meanwhile, collection="main.json")
    assert everything(imports) == before and combined.pending() == []


def test_a_changelog_line_cut_off_does_not_swallow_the_next(imports):
    changelog = imports.world.operations.changelog
    changelog.log_batch_change("main.json", "first", [])
    with open(os.path.join(changelog.data_dir, os.listdir(changelog.data_dir)[0]), "a") as handle:
        handle.write('{"action": "BAT')
    changelog.log_batch_change("main.json", "second", [])
    assert [e["description"] for e in changelog.load_history("main.json")] == ["first", "second"]


# --------------------------------------------------------------------------- nothing blocks for good


def damage(service, draft_id, text="{"):
    path = os.path.join(service.directory, draft_id, "draft.json")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


@pytest.mark.parametrize("text", ["{", "[]", "{}", "\x00\x00"])
def test_a_damaged_draft_does_not_stop_undo_and_can_be_thrown_away(imports, api, text):  # noqa: F811
    before = everything(imports)[0]
    view, done = save(imports, ready_order(imports))
    damage(imports, view.draft.id, text)
    answer = ok(api("POST", "/undo", {"operation_id": done.operation_id}))
    assert "file is damaged" in answer["warnings"][0] and everything(imports)[0] == before
    assert not imports.operations.pending()
    listed = ok(api("GET", "/imports"))
    assert (listed["imports"], listed["unreadable"]) == ([], [view.draft.id])
    refused = api("GET", f"/imports/{view.draft.id}")
    assert refused.status_code == 409 and "Throw it away" in refused.json()["detail"]["message"]
    assert api("DELETE", f"/imports/{view.draft.id}").status_code == 204
    assert ok(api("GET", "/imports"))["unreadable"] == []
    assert save(imports, ready_order(imports))[1].operation_id  # and the next import works


def test_a_draft_damaged_while_its_operation_waits(imports, monkeypatch):
    view = ready_order(imports)
    monkeypatch.setitem(imports.operations._stores, "import_draft", lambda data: (_ for _ in ()).throw(OSError("disk full")))
    imports.operations.run("import", lambda c: Parts({}, "x", follow=[{"store": "import_draft", "data": {
        "id": view.draft.id, "rows": [], "state": "committed"}}]), collection="main.json", uses_ledger=False)
    assert len(imports.operations.pending()) == 1
    monkeypatch.setitem(imports.operations._stores, "import_draft", imports._mark)
    damage(imports, view.draft.id)
    assert imports.operations.recover() == 0 and not imports.operations.pending()


@pytest.mark.parametrize("choice", ["keep", "take_back"])
@pytest.mark.parametrize("text", ["{", "{}", "[]", '{"id": 1}', "half"])
def test_a_damaged_note_waits_for_the_owner_and_blocks_nothing(imports, api, monkeypatch, choice, text):  # noqa: F811
    monkeypatch.setitem(imports.operations._stores, "import_draft", lambda data: (_ for _ in ()).throw(OSError("disk full")))
    done = save(imports, ready_order(imports))[1]
    monkeypatch.setitem(imports.operations._stores, "import_draft", imports._mark)
    note = imports.operations._note(done.operation_id)
    if text == "half":  # every field is there, but one holds nonsense
        with open(note, encoding="utf-8") as handle:
            text = json.dumps({**json.load(handle), "stacks": [1], "applied": False})
        imports.operations._applied.clear()
    with open(note, "w", encoding="utf-8") as handle:
        handle.write(text)
    assert imports.operations.recover() == 1
    imports.operations.run("other", lambda c: Parts({}, "y"), collection="main.json")  # nothing is held up
    [waiting] = [r for r in ok(api("GET", "/operations/pending"))["operations"]]
    assert waiting["id"] == done.operation_id
    assert api("POST", f"/operations/{done.operation_id}/resolve", {"choice": choice}).status_code == 204
    assert not imports.operations.pending() and os.path.exists(note + ".damaged")
    assert bool(imports.ledger.book().lots) == (choice == "keep")


def test_a_damaged_ledger_is_named(imports, monkeypatch):
    monkeypatch.setitem(imports.operations._stores, "import_draft", lambda data: (_ for _ in ()).throw(OSError("disk full")))
    save(imports, ready_order(imports))
    with open(imports.ledger.path, "a", encoding="utf-8") as handle:
        handle.write("nonsense\n")
    with pytest.raises(OperationPending, match="repair of the ledger"):
        imports.operations.run("other", lambda c: Parts({}, "y"), collection="main.json", uses_ledger=False)


# --------------------------------------------------------------------------- undo in order


def add_copies(service, quantity, name):
    def prepare(collection):
        entry = collection.cards[0].variants[0].entries[0]
        entry.quantity += quantity
        return Parts({}, name)
    return service.operations.run("add", prepare, collection="main.json", uses_ledger=False).operation_id


def test_an_older_change_of_the_same_cards_is_undone_after_the_later_one(imports, api):  # noqa: F811
    before = stacks(imports)
    first, second = add_copies(imports, 2, "Import A"), add_copies(imports, 3, "Import B")
    listed = ok(api("GET", "/undo?scope=collection:main.json"))["operations"]
    assert [(o["id"], o["possible"], o["undo_first"], o["reason"]) for o in listed] == [
        (second, True, None, ""), (first, False, second, 'undo "Import B" first')]
    refused = api("POST", "/undo", {"operation_id": first})
    assert refused.status_code == 409 and refused.json()["detail"]["existing_id"] == second
    assert 'undo "Import B" first' in refused.json()["detail"]["message"]
    imports.operations.undo(second)
    imports.operations.undo(first)
    assert stacks(imports) == before


def test_an_older_change_of_other_cards_can_be_undone(imports):
    before = stacks(imports)
    saved = save(imports, ready_order(imports))[1]
    storage = StorageDefinition(name="Elsewhere")

    def prepare(collection):
        collection.storage_definitions.append(storage)
        return Parts({}, "Storage")
    imports.operations.run("add", prepare, collection="main.json", uses_ledger=False)
    imports.operations.undo(saved.operation_id)
    assert stacks(imports) == before


def test_the_ledger_list_names_it_too(imports, api):  # noqa: F811
    saved = save(imports, ready_order(imports))[1]
    history = imports.operations.changelog.load_history("main.json")[-1]
    stack = history["changes"][0]["stacks"][0]
    imports.operations.changelog.log_change("main.json", "ADD", stack["card_data"], 1, [
        {**stack, "before": stack["after"], "after": {**stack["after"], "quantity": stack["after"]["quantity"] + 1}}])
    [row] = ok(api("GET", "/undo?scope=ledger"))["operations"]
    assert row["id"] == saved.operation_id and not row["possible"] and row["undo_first"].startswith("main.json#")
    with pytest.raises(ConflictError, match="purchase alone can still be deleted"):
        imports.operations.undo(saved.operation_id)


def test_random_undo_never_ends_in_a_dead_end(imports):
    before, rng = stacks(imports), random.Random(5)
    open_ones = [add_copies(imports, rng.randint(1, 3), f"Import {n}") for n in range(6)]
    while open_ones:
        blocked = imports.operations.blockers("main.json")
        possible = [o for o in open_ones if o not in blocked]
        assert possible
        chosen = rng.choice(possible)
        imports.operations.undo(chosen)
        open_ones.remove(chosen)
    assert stacks(imports) == before


def test_an_order_without_any_row_left_says_so(imports):
    draft = read(imports, ORDER).draft.id
    view = imports.change_rows(draft, RowChange(exclude=True), row_ids=[row.id for row in imports.get(draft).draft.rows])
    assert view.plan.block_reason == "Every row is left out, so there is nothing to save."


def _change_another(data, started, stop, rounds):
    """Another OpenYuGi server that changes one other stack again and again."""
    from src.core.persistence import PersistenceManager
    store, done = PersistenceManager(data, os.path.join(os.path.dirname(data), "other-decks")), 0

    def work(collection):
        entry = next(e for c in collection.cards for v in c.variants for e in v.entries if e.storage_location == "Elsewhere")
        entry.quantity += 1
        return True
    while not stop.is_set():
        store.update_collection("main.json", work)
        done += 1
        started.set()
        time.sleep(0.02)
    rounds.put(done)


def test_a_second_server_changing_the_collection_meanwhile(imports):
    from src.core import persistence as module
    context = multiprocessing.get_context("spawn")
    edit(imports, lambda c: (c.storage_definitions.append(StorageDefinition(name="Elsewhere")), c.cards[0].variants[0].entries.append(
        CollectionEntry(quantity=1, storage_location="Elsewhere"))))
    before, started, stop, rounds = stacks(imports), context.Event(), context.Event(), context.Queue()
    other = context.Process(target=_change_another, args=(imports.store.data_dir, started, stop, rounds))
    module.BUSY_SECONDS, usual = 60.0, module.BUSY_SECONDS
    try:
        other.start()
        assert started.wait(60)
        for _ in range(12):
            done = imports.operations.run("add", _one_more, collection="main.json", uses_ledger=False)
            draft = ready_order(imports).draft.id
            while True:
                try:
                    _, saved = save(imports, imports.get(draft))
                    break
                except ConflictError as exc:  # the other changed something since the preview
                    assert "changed meanwhile" in str(exc)
            imports.operations.undo(saved.operation_id)
            imports.operations.undo(done.operation_id)
    finally:
        stop.set()
        module.BUSY_SECONDS = usual
    changed = rounds.get(timeout=60)
    other.join(60)
    after = stacks(imports)
    mine = next(key for key in before if key[1] == "Elsewhere")
    assert after.pop(mine)[0] == before.pop(mine)[0] + changed and changed
    assert after == before and not imports.operations.pending() and not imports.ledger.book().lots


def _one_more(collection):
    collection.cards[0].variants[0].entries[0].quantity += 1
    return Parts({}, "One more")


def test_undoing_an_import_and_editing_one_do_not_wait_for_each_other(imports):
    """The undo takes the lock of the imports before those of collection and purchases, see src/core/file_locks.py."""
    _, done = save(imports, ready_order(imports))
    other = read(imports, ORDER).draft.id
    undo = threading.Thread(target=imports.world.operations.undo, args=(done.operation_id,), daemon=True)
    with imports._writing():  # somebody edits another import, and that needs a look at the purchases
        undo.start()
        undo.join(0.5)
        look = threading.Thread(target=imports.ledger.lots, daemon=True)
        look.start()
        look.join(5)
        assert not look.is_alive(), "the undo holds the purchases while it waits for the imports"
    undo.join(20)
    assert not undo.is_alive() and imports.get(other).draft.state != "committed"
