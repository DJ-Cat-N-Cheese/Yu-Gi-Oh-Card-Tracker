"""The scan of a bought card stays with it, wherever the app ends while the card is corrected (#696). Everything is invented."""

import json
import os
import shutil

import pytest

from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.stack_origin import stack_key
from src.core.utils import generate_variant_id
from src.services import printing_correction
from src.services.card_scans import CardScans
from src.services.collection_operations import EntryRef, Printing, edit_entry
from src.services.operations import Parts
from src.services.purchases_service import PurchaseItem, PurchaseOrderInput
from tests.operation_steps import App, child, good, trouble
from tests.test_card_scans import picture

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
WRONG, RIGHT = ("TDE-EN001", "Common", 1001), ("TDE-EN001", "Ultra Rare", 1001)
OLD, FILES = generate_variant_id(1001, *WRONG), ("main.json", "second.json")


def _prepare(data):
    """In each collection a bought card with a scan."""
    app = App(data)
    entry = CollectionEntry(quantity=1, storage_location=None)
    for name in FILES:
        app.store.save_collection(Collection(name=name, cards=[CollectionCard(card_id=1001, name="Test Dragon", variants=[
            CollectionVariant(variant_id=OLD, set_code=WRONG[0], rarity=WRONG[1], image_id=1001, entries=[entry.model_copy()])])]), name)
        CardScans(app.store).add(picture(), 1001, link={"file": name, "key": stack_key(1001, OLD, vars(entry))}, scan_id=f"{FILES.index(name):032x}")
    app.purchases.create_order(PurchaseOrderInput(order_date="2026-12-01", items=[PurchaseItem(
        card_id=1001, variant_id=OLD, card_name="Test Dragon", set_code=WRONG[0], rarity=WRONG[1], image_id=1001, quantity=1, unit_price=3.0, collection="main.json")]))
    return _seen(app)


def _seen(app):
    """What a person sees of each scan, and what the ledger says."""
    scans = {one["scan_id"]: [one["link"] and [one["link"]["file"], one["link"]["key"], one["link"]["gone_at"] is not None], one["link_unclear"],
                              one["printing"]["rarity"]] for one in CardScans(app.store).all()}
    return [scans, [lot.item.key for lot in app.ledger.book().lots.values()]]


def _correct(app):
    def prepare(collection, more):
        done = [edit_entry(one, EntryRef(card_id=1001, variant_id=OLD), {}, printing=Printing(*RIGHT)) for one in (collection, more["second.json"])]
        return Parts(ledger=printing_correction.follow(app.ledger, app.store, "main.json", done[0].corrections))

    app.operations.run(printing_correction.NAME, prepare, collection="main.json", more=["second.json"])


def _undo(app):
    app.operations.undo(app.operations.list()[0]["id"])


@pytest.mark.parametrize("name", ["correct", "undo"])
def test_the_scan_stays_with_its_card_wherever_the_app_ends(tmp_path, name):
    start, folder, action = str(tmp_path / "start"), str(tmp_path / "try"), {"correct": _correct, "undo": _undo}[name]
    good(child(lambda: _prepare(start)))
    if name == "undo":
        good(child(lambda: _correct(App(start))))
    before = good(child(lambda: _seen(App(start))))
    shutil.copytree(start, folder)
    good(child(lambda: action(App(folder))))
    after = good(child(lambda: _seen(App(folder))))
    assert before != after and all(link and not link[2] and not unclear for link, unclear, _ in after[0].values()), after

    def struck(step):
        app = App(folder)
        stop = trouble("kill", step)
        action(app)
        return stop()

    def next_start():
        app = App(folder)
        app.operations.recover()
        return _seen(app)

    step, ends, wrong = 0, [], []
    while True:
        step += 1
        shutil.rmtree(folder)
        shutil.copytree(start, folder)
        ran = child(lambda: struck(step))
        if ran is not None and good(ran) < step:
            break
        found = good(child(next_start))
        ends.append(found == after)
        if found not in (before, after):
            wrong.append(f"{step}: {json.dumps(found[0])}")
    assert wrong == []
    assert ends.count(True) > 20 and ends.count(False) > 10, "it did interrupt something"
