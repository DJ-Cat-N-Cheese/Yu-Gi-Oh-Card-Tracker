"""A change of a set can be taken back however long ago it was, as long as nothing contradicts it."""

import json
import os

import pytest

import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.services import backup_service, catalog_edits
from src.services.catalog_edits import AlreadyUndone, EditRefused
from src.services.catalog_printings import PrintingStore
from src.services.catalog_updates import CatalogUpdates
from tests.test_catalog_auto import env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _normal, _view, run
from tests.test_catalog_edits import hand  # noqa: F401 (fixtures)

KEPT = 3  # stands for the 50 of the app


@pytest.fixture(autouse=True)
def few(monkeypatch):
    monkeypatch.setattr(catalog_edits, "KEEP", KEPT)


def _later(hand, count=KEPT + 2):
    for number in range(count):
        hand.changes[f"text {number}"] = lambda number=number: hand.service.update_card_fields(3, {"desc": f"Text {number}"})
        hand.do(f"text {number}")


def _undo_id(edits, at=0):
    return run(edits.own("en"))["sets"][at]["undo_id"]


def _device(hand, folder=None):
    """The app started anew on a data folder: nothing is left in memory."""
    folder = folder or hand.env.tmp
    ygo_api.DB_DIR, ygo_api.SETS_FILE = str(folder / "db"), str(folder / "db" / "sets.json")
    service = ygo_api.YugiohService()
    updates = CatalogUpdates(hand.env.updates.client, service, PrintingStore(str(folder / "catalog")), hand.env.updates.today)
    updates.printings_in_collections = hand.env.updates.printings_in_collections
    return service, updates.edits


@pytest.mark.parametrize("name", ["rename set", "delete set", "correct set"])
def test_an_old_change_of_a_set_is_taken_back_after_a_restart(hand, name):
    before = _normal(_view(hand.service))
    hand.do(name)
    _later(hand)
    service, edits = _device(hand)
    run(edits.undo(_undo_id(edits)))
    after = _normal(_view(service))
    assert after[1]["card_sets"] == before[1]["card_sets"] and after[2]["card_sets"] == before[2]["card_sets"]
    assert after[3]["desc"] == f"Text {KEPT + 1}"  # what came later stays
    assert service.overlay.language("en").get("set_rules", []) == []


def test_more_than_fifty_changes_with_the_real_limit(hand, monkeypatch):
    monkeypatch.setattr(catalog_edits, "KEEP", 50)
    hand.do("rename set")
    _later(hand, 55)
    run(hand.edits.undo(_undo_id(hand.edits)))
    assert run(hand.edits.own("en"))["sets"] == []


def test_a_later_change_of_the_same_set_is_named_and_nothing_is_overwritten(hand):
    hand.do("rename set")
    _later(hand)
    hand.changes["again"] = lambda: hand.service.bulk_update_set_prefix("ALX", "ALZ")
    hand.do("again")
    _later(hand)
    view = _view(hand.service)
    with pytest.raises(EditRefused, match="ALX was changed since"):
        run(hand.edits.undo(_undo_id(hand.edits, 0)))
    assert _view(hand.service) == view
    run(hand.edits.undo(_undo_id(hand.edits, 1)))
    run(hand.edits.undo(_undo_id(hand.edits, 0)))
    assert _view(hand.service)[1]["card_sets"][1]["set_code"].startswith(("ALP", "BET"))


def test_a_printing_changed_later_is_named_until_it_is_given_up(hand):
    hand.do("add printing")
    hand.do("rename set")
    hand.changes["rarer"] = lambda: hand.service.update_card_variant(1, hand.printing(1, "ALX-EN050"), "ALX-EN050", "Secret Rare", 1)
    hand.do("rarer")
    _later(hand)
    renamed = _undo_id(hand.edits)
    with pytest.raises(EditRefused, match="First Dragon was changed since"):
        run(hand.edits.undo(renamed))
    run(hand.service.delete_card_variant(1, hand.printing(1, "ALX-EN050")))  # as its card page does
    run(hand.edits.undo(renamed))
    codes = {one["set_code"] for one in _view(hand.service)[1]["card_sets"]}
    assert codes == {"ALP-EN001", "BET-001"}  # the removed one stays removed


def test_a_text_changed_later_on_a_card_of_the_set_stays(hand):
    hand.do("add printing")
    hand.do("rename set")
    hand.do("fields")  # the same card as the added printing
    _later(hand)
    run(hand.edits.undo(_undo_id(hand.edits)))
    card = _view(hand.service)[1]
    assert card["desc"] == "Mine" and {one["set_code"] for one in card["card_sets"]} == {"ALP-EN001", "ALP-EN050", "BET-001"}


def test_a_printing_added_later_to_the_set_is_named(hand):
    hand.do("add printing")
    hand.do("rename set")
    hand.changes["more"] = lambda: hand.service.add_card_variant(1, "Alpha", "ALX-EN051", "Common", image_id=1)
    hand.do("more")
    _later(hand)
    with pytest.raises(EditRefused, match="First Dragon was changed since"):
        run(hand.edits.undo(_undo_id(hand.edits)))


def test_a_correction_is_taken_back_although_the_code_was_changed_later(hand):
    hand.do("correct set")
    hand.do("rename set")
    _later(hand)
    run(hand.edits.undo(_undo_id(hand.edits, 0)))
    assert {(one["set_code"], one["set_name"]) for one in _view(hand.service)[2]["card_sets"]} >= {("ALX-EN005", "Alpha")}


def test_two_devices_take_the_same_old_change_back_once(hand):
    hand.do("rename set")
    first = _undo_id(hand.edits)
    _, other = _device(hand)
    _later(hand)
    assert _undo_id(other) == first
    run(other.undo(first))
    with pytest.raises(AlreadyUndone):
        run(hand.edits.undo(first))


def _old_installation(hand):
    """As a version before left it: the newest changes and nothing else."""
    path = os.path.join(str(hand.env.tmp), "catalog", "set_edits.json")
    if os.path.exists(path):
        os.remove(path)


@pytest.mark.parametrize("name", ["rename set", "delete set", "correct set"])
def test_what_an_older_version_forgot_is_found_in_the_history(hand, name):
    before = _normal(_view(hand.service))
    hand.do("add printing")
    printed = _normal(_view(hand.service))
    hand.do(name)
    _later(hand)
    _old_installation(hand)
    service, edits = _device(hand)
    found = _undo_id(edits)
    assert found and _undo_id(edits) == found
    run(edits.undo(found))
    assert _normal(_view(service))[1]["card_sets"] == printed[1]["card_sets"] != before[1]["card_sets"]


def test_what_the_history_does_not_have_has_no_way_back(hand):
    hand.do("rename set")
    _later(hand)
    _old_installation(hand)
    audit.set_directory(str(hand.env.tmp / "no-history"))
    _, edits = _device(hand)
    assert _undo_id(edits) is None


def test_found_in_the_history_a_later_change_still_counts(hand):
    hand.do("add printing")
    hand.do("rename set")
    hand.changes["rarer"] = lambda: hand.service.update_card_variant(1, hand.printing(1, "ALX-EN050"), "ALX-EN050", "Secret Rare", 1)
    hand.do("rarer")
    _later(hand)
    _old_installation(hand)
    _, edits = _device(hand)
    with pytest.raises(EditRefused, match="First Dragon was changed since"):
        run(edits.undo(_undo_id(edits)))


def test_an_old_change_is_taken_back_after_backup_and_restore(hand, tmp_path):
    hand.do("rename set")
    _later(hand)
    bundle, target = tmp_path / "bundle.zip", tmp_path / "restored"
    target.mkdir()
    backup_service.export_bundle(str(bundle), str(hand.env.tmp))
    backup_service.restore_bundle(str(bundle), str(target))
    audit.set_directory(str(target / "audit"))
    service, edits = _device(hand, target)
    run(edits.undo(_undo_id(edits)))
    assert {one["set_code"] for one in _view(service)[2]["card_sets"]} == {"ALP-EN005", "GAM-001"}


def test_the_newest_changes_are_noted_without_all_earlier_set_changes(hand):
    hand.do("rename set")
    hand.changes["again"] = lambda: hand.service.bulk_update_set_prefix("BET", "BEX")
    hand.do("again")
    with open(os.path.join(str(hand.env.tmp), "catalog", "edits.json"), encoding="utf-8") as handle:
        rules = [record["rules"] for record in json.load(handle)]
    assert [(before, len(after)) for before, after in rules] == [([], 1), ([], 1)]


def test_a_damaged_file_of_set_changes_stops_neither_changes_nor_their_undo(hand):
    hand.do("rename set")
    with open(os.path.join(str(hand.env.tmp), "catalog", "set_edits.json"), "w", encoding="utf-8") as handle:
        handle.write("{")
    hand.changes["other set"] = lambda: hand.service.bulk_delete_set("BET")
    edit = hand.do("other set")
    run(hand.edits.undo(edit))
    assert _undo_id(hand.edits)
    with open(os.path.join(str(hand.env.tmp), "catalog", "set_edits.json"), encoding="utf-8") as handle:
        assert handle.read() == "{"
