"""A correction of the card catalog by hand touches no file of what is owned (#687)."""

import json

from src.services import printing_names
from src.services.ledger.service import TransactionInput
from tests.test_catalog_auto import _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _view, run
from tests.test_catalog_repair import _stack, world  # noqa: F401
from tests.test_catalog_repair_ledger import card as card_input, start


def test_a_correction_and_its_undo_leave_collection_purchases_and_scans_byte_for_byte(world):  # noqa: F811
    printing = next(s for s in _view(world.service)[1]["card_sets"] if s["set_code"] == "ALP-EN001")
    vid, rarity, image = printing["variant_id"], printing["set_rarity"], printing["card_image_id"]
    world.own(_stack("ALP-EN001", rarity, 2, vid=vid, image=image))
    session = world.tmp / "data" / "scans" / "session.json"
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps({"items": {"a": {"card_id": 1, "variant_id": vid, "set_code": "ALP-EN001", "rarity": rarity}}}))
    start(world)
    world.ledger.record(TransactionInput(type="buy", date="2026-11-01", lines=[
        {"item": card_input(vid=vid, code="ALP-EN001", rarity=rarity).item(), "quantity": 1, "amount": "2.00"}]))
    owned = lambda: {str(p): p.read_bytes() for folder in ("collections", "ledger", "scans") for p in (world.tmp / "data" / folder).rglob("*")
                     if p.is_file() and not p.name.endswith(".lock")}
    before = owned()
    _, edit = run(world.updates.edits.change("en", "code", lambda: world.service.update_card_variant(1, vid, "ALP-EN011", rarity, image)))
    assert printing_names.shown(1, vid, "ALP-EN001", rarity, image)[0] == "ALP-EN011" and owned() == before
    run(world.updates.edits.undo(edit))
    assert printing_names.shown(1, vid, "ALP-EN001", rarity, image)[0] == "ALP-EN001" and owned() == before
