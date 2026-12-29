"""A set code corrected in the card catalog shows on the copies, their purchases and the waiting scans (#687)."""

import json

import pytest

from src.core.utils import generate_variant_id
from src.services.collection_editor import CollectionEditor
from src.services.ledger.service import ConflictError
from src.services.printing_follow import code_in
from tests.test_catalog_auto import _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _view, run
from tests.test_catalog_repair import _stack, world  # noqa: F401
from tests.test_catalog_repair_ledger import start


@pytest.mark.parametrize("stored, old, new, expected", [
    ("ALP-EN001", "ALP-EN001", "ALP-EN011", "ALP-EN011"),
    ("ALP-DE001", "ALP-EN001", "ALP-EN011", "ALP-DE011"),  # another language keeps its letters
    ("ALP-DE001", "ALP-EN001", "ALX-EN001", "ALX-DE001"),
    ("ALP-JP001", "ALP-EN001", "ALP-EN011", None),  # another print
    ("ALP-DE002", "ALP-EN001", "ALP-EN011", None),
])
def test_the_code_of_a_copy_in_another_language(stored, old, new, expected):
    assert code_in(stored, old, new) == expected


@pytest.fixture
def owner(world):  # noqa: F811
    printing = next(s for s in _view(world.service)[1]["card_sets"] if s["set_code"] == "ALP-EN001")
    vid, rarity, image = printing["variant_id"], printing["set_rarity"], printing["card_image_id"]
    german = generate_variant_id(1, "ALP-DE001", rarity, image)
    world.own(_stack("ALP-EN001", rarity, 2, vid=vid, image=image), _stack("ALP-DE001", rarity, 1, vid=german, image=image))
    session = world.tmp / "data" / "scans" / "session.json"
    session.parent.mkdir(parents=True)
    line = {"id": "a", "card_id": 1, "variant_id": vid, "set_code": "ALP-EN001", "rarity": rarity, "state": "ready"}
    session.write_text(json.dumps({"items": {"a": line}}))
    start(world)
    world.vid, world.rarity, world.image = vid, rarity, image
    world.line = lambda: json.loads(session.read_text())["items"]["a"]["set_code"]
    world.codes = lambda: {(code, copies) for code, _, copies in world.owned()}
    world.correct = lambda code: run(world.updates.edits.change("en", "code", lambda: world.service.update_card_variant(
        1, vid, code, rarity, image)))[1]
    return world


def test_copies_and_waiting_scans_show_the_corrected_code_and_take_it_back(owner):
    edit = owner.correct("ALP-EN011")
    assert owner.codes() == {("ALP-EN011", 2), ("ALP-DE011", 1)}
    assert owner.line() == "ALP-EN011"
    run(owner.updates.edits.undo(edit))
    assert owner.codes() == {("ALP-EN001", 2), ("ALP-DE001", 1)}
    assert owner.line() == "ALP-EN001"


def test_renaming_a_set_prefix_does_the_same(owner):
    run(owner.updates.edits.change("en", "rename", lambda: owner.service.bulk_update_set_prefix("ALP", "ALX")))
    assert owner.codes() == {("ALX-EN001", 2), ("ALX-DE001", 1)} and owner.line() == "ALX-EN001"


def test_history_does_not_take_back_what_followed(owner):
    owner.correct("ALP-EN011")
    newest = owner.operations.list(limit=1)[0]
    with pytest.raises(ConflictError, match="card catalog"):
        owner.operations.undo(newest["id"])


def test_an_earlier_change_can_still_be_undone(owner):
    from src.services.operations import Parts

    def add(collection):
        api_card = owner.service.get_card_index("en")[1]
        CollectionEditor.apply_change(collection, api_card, "ALP-EN001", owner.rarity, "EN", 1, "Near Mint", False,
                                      image_id=owner.image, variant_id=owner.vid, mode="ADD")
        return Parts({}, "Added one")

    done = owner.operations.run("add", add, collection="Main.json")
    owner.correct("ALP-EN011")
    owner.operations.undo(done.operation_id)
    assert owner.codes() == {("ALP-EN011", 2), ("ALP-DE011", 1)}


def test_purchases_follow_too(owner):
    from src.services.ledger.service import TransactionInput
    from tests.test_catalog_repair_ledger import card

    item = card(vid=owner.vid, code="ALP-EN001", rarity=owner.rarity).item()
    owner.ledger.record(TransactionInput(type="buy", date="2026-11-01", lines=[{"item": item, "quantity": 1, "amount": "2.00"}]))
    owner.correct("ALP-EN011")
    assert {lot.item.info["set_code"] for lot in owner.ledger.book().lots.values()} == {"ALP-EN011"}


@pytest.mark.parametrize("listed, meant", [
    (("DS11-A012", "DS11-E012", "DS11-EN012"), "DS11-EN012"),
    (("DS11-A012", "DS11-E012"), "DS11-E012"),
])
def test_a_code_without_letters_prefers_the_en_printing_and_takes_an_asian_one_last(listed, meant, monkeypatch):
    from types import SimpleNamespace

    from src.services.scan_printings import Printings

    printings = Printings(dict)
    monkeypatch.setattr(printings, "of", lambda _: [SimpleNamespace(set_code=code) for code in listed])
    assert printings.lettered(1, "DS11-012") == meant
