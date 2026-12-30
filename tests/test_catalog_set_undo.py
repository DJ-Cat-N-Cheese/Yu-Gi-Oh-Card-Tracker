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


def test_after_a_damaged_file_of_set_changes_the_ways_back_are_found_again(hand):
    hand.do("rename set")
    with open(os.path.join(str(hand.env.tmp), "catalog", "set_edits.json"), "w", encoding="utf-8") as handle:
        handle.write("{")
    hand.changes["other set"] = lambda: hand.service.bulk_delete_set("BET")
    edit = hand.do("other set")
    run(hand.edits.undo(edit))
    assert _undo_id(hand.edits)
    assert any(name.startswith("set_edits.json.damaged-") for name in os.listdir(os.path.join(str(hand.env.tmp), "catalog")))


def _set_names(hand, card_id=2):
    return sorted((s["set_code"], s["set_name"]) for s in _view(hand.service)[card_id]["card_sets"])


def test_an_old_correction_does_not_take_a_newer_one_along_over_a_new_code(hand):
    hand.changes["one"] = lambda: hand.service.edit_set("ALP", "Alpha", {"name": "Alpha Strike"})
    hand.changes["code"] = lambda: hand.service.bulk_update_set_prefix("ALP", "ALX")
    hand.changes["two"] = lambda: hand.service.edit_set("ALX", "Alpha Strike", {"name": "Alpha Final"})
    first, code, second = hand.do("one"), hand.do("code"), hand.do("two")
    names = _set_names(hand)
    with pytest.raises(EditRefused, match="Alpha Final was changed since"):
        run(hand.edits.undo(first))
    assert _set_names(hand) == names and ("ALX-EN005", "Alpha Final") in names
    for edit in (second, code, first):
        run(hand.edits.undo(edit))
    assert ("ALP-EN005", "Alpha") in _set_names(hand)


def test_card_changes_are_taken_back_after_an_older_set_change_was(hand):
    hand.changes["add"] = lambda: hand.service.add_card_variant(1, "Gamma", "GAM-EN841", "Common", image_id=1)
    hand.changes["gone"] = lambda: hand.service.bulk_delete_set("GAM")
    hand.changes["remove"] = lambda: hand.service.delete_card_variant(1, hand.printing(1, "ALP-EN001"))
    before = _normal(_view(hand.service))
    add, gone, remove = hand.do("add"), hand.do("gone"), hand.do("remove")
    for edit in (gone, remove, add):
        run(hand.edits.undo(edit))
    assert _normal(_view(hand.service)) == before


def test_a_change_that_a_later_deletion_covers_is_not_undone_and_does_not_come_back(hand):
    hand.changes["rarity"] = lambda: hand.service.bulk_add_rarity_to_set("ALP", "Secret Rare")
    before = _normal(_view(hand.service))
    rarity, deleted = hand.do("rarity"), hand.do("delete set")
    with pytest.raises(EditRefused, match="ALP was changed since"):
        run(hand.edits.undo(rarity))
    run(hand.edits.undo(deleted))
    run(hand.edits.undo(rarity))
    assert _normal(_view(hand.service)) == before


def test_a_value_set_back_and_forth_is_not_overwritten_by_an_old_undo(hand):
    for name, text in (("one", "A"), ("two", "B"), ("three", "A")):
        hand.changes[name] = lambda text=text: hand.service.update_card_fields(1, {"desc": text})
    one, two, three = hand.do("one"), hand.do("two"), hand.do("three")
    with pytest.raises(EditRefused, match="First Dragon was changed since"):
        run(hand.edits.undo(one))
    assert _view(hand.service)[1]["desc"] == "A"


def test_a_date_is_taken_back_after_an_own_printing_came_into_the_set(hand):
    run(hand.service.fetch_all_sets())
    hand.changes["date"] = lambda: hand.service.edit_set("ALP", "Alpha", {"date": "2001-02-03"})
    hand.changes["add"] = lambda: hand.service.add_card_variant(1, "Alpha", "ALP-EN050", "Common", image_id=1)
    date, add = hand.do("date"), hand.do("add")
    run(hand.edits.undo(date))
    assert run(hand.edits.own("en"))["sets"] == [] and any(s["set_code"] == "ALP-EN050" for s in _view(hand.service)[1]["card_sets"])


def _unwritable_sets_file(edits, monkeypatch):
    real = catalog_edits.write_json

    def full(path, *args, **kwargs):
        if path == edits.sets_path:
            raise OSError(28, "No space left on device")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(catalog_edits, "write_json", full)


def test_no_undo_is_offered_for_a_way_back_that_cannot_be_kept(hand, monkeypatch):
    hand.do("rename set")
    _later(hand)
    _old_installation(hand)
    _, edits = _device(hand)
    with monkeypatch.context() as broken:
        _unwritable_sets_file(edits, broken)
        assert _undo_id(edits) is None
    run(edits.undo(_undo_id(edits)))  # once it can be written again


def _unreadable_month(name="2999-01.jsonl"):
    os.makedirs(os.path.join(audit.directory, name))  # opening it fails


def test_an_unreadable_history_file_costs_only_what_stands_in_it(hand):
    hand.do("rename set")
    hand.changes["other"] = lambda: hand.service.bulk_update_set_prefix("BET", "BEX")
    hand.do("other")
    _later(hand)
    _old_installation(hand)  # "rename set" is only in the history now, "other" nowhere else either
    _unreadable_month()
    _, edits = _device(hand)
    lines = run(edits.own("en"))["sets"]
    assert [bool(line["undo_id"]) for line in lines] == [True, True]


def test_an_unreadable_history_does_not_take_the_known_ways_back(hand, monkeypatch):
    hand.do("rename set")
    hand.changes["older"] = lambda: hand.service.bulk_update_set_prefix("BET", "BEX")
    hand.do("older")
    _, edits = _device(hand)
    kept = edits._set_records()
    edits._replace(kept[1]["id"])  # one way is known, the other one would have to come from the history
    os.remove(edits.path)

    def unreadable(**_):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(audit, "iter_entries", unreadable)
    assert [bool(line["undo_id"]) for line in run(edits.own("en"))["sets"]] == [True, False]


def test_a_removed_own_printing_does_not_come_back_into_a_set_that_was_deleted_since(hand):
    hand.changes["rarity"] = lambda: hand.service.bulk_add_rarity_to_set("ALP", "Secret Rare")
    hand.changes["remove"] = lambda: hand.service.delete_card_variant(2, next(
        s["variant_id"] for s in _view(hand.service)[2]["card_sets"] if s["set_rarity"] == "Secret Rare"))  # the own one
    before = _normal(_view(hand.service))
    rarity, remove, deleted = hand.do("rarity"), hand.do("remove"), hand.do("delete set")
    with pytest.raises(EditRefused, match="ALP was changed since"):
        run(hand.edits.undo(remove))
    for edit in (deleted, remove, rarity):
        run(hand.edits.undo(edit))
    assert _normal(_view(hand.service)) == before


def _fifty_texts_later(hand, monkeypatch):
    monkeypatch.setattr(catalog_edits, "KEEP", 50)
    for number in range(52):
        hand.changes[f"note {number}"] = lambda number=number: hand.service.update_card_fields(1, {"desc": f"Note {number}"})
        hand.do(f"note {number}")


def test_what_stands_in_the_way_of_an_old_rename_can_be_taken_back_on_the_cards_page(hand, monkeypatch):
    hand.do("rename set")
    hand.changes["more"] = lambda: hand.service.add_card_variant(1, "Alpha", "ALX-EN051", "Common", image_id=1)
    hand.do("more")
    _fifty_texts_later(hand, monkeypatch)
    with pytest.raises(EditRefused, match=r"First Dragon was changed since: ALX-EN051\. Take that change back on the card's page"):
        run(hand.edits.undo(_undo_id(hand.edits)))
    run(hand.service.forget_card_edits(1, "variants", variant_id=hand.printing(1, "ALX-EN051")))  # as its page does
    run(hand.edits.undo(_undo_id(hand.edits)))
    card = _view(hand.service)[1]
    assert card["desc"] == "Note 51" and {one["set_code"] for one in card["card_sets"]} == {"ALP-EN001", "BET-001"}


def test_a_card_change_that_was_given_up_on_the_page_no_longer_stands_in_the_way(hand):
    hand.do("add printing")
    hand.do("rename set")
    hand.changes["rarer"] = lambda: hand.service.update_card_variant(1, hand.printing(1, "ALX-EN050"), "ALX-EN050", "Secret Rare", 1)
    hand.changes["given up"] = lambda: hand.service.forget_card_edits(1, "variants", variant_id=hand.printing(1, "ALX-EN050"))
    hand.do("rarer")
    hand.do("given up")
    run(hand.edits.undo(_undo_id(hand.edits)))
    assert run(hand.edits.own("en"))["sets"] == []


def test_a_removal_does_not_bring_back_a_rename_that_was_taken_back(hand):
    hand.do("add printing")
    hand.do("rename set")
    hand.changes["remove"] = lambda: hand.service.delete_card_variant(1, hand.printing(1, "ALX-EN050"))
    removed = hand.do("remove")
    run(hand.edits.undo(_undo_id(hand.edits)))
    with pytest.raises(EditRefused, match="ALP was taken back since"):
        run(hand.edits.undo(removed))
    assert {one["set_code"] for one in _view(hand.service)[1]["card_sets"]} == {"ALP-EN001", "BET-001"}


def test_an_addition_whose_removal_cannot_be_undone_any_more_is_still_taken_back(hand):
    hand.do("add printing")
    before = _normal(_view(hand.service))
    hand.changes["more"] = lambda: hand.service.add_card_variant(1, "Alpha", "ALP-EN051", "Common", image_id=1)
    more = hand.do("more")
    hand.do("rename set")
    hand.changes["remove"] = lambda: hand.service.delete_card_variant(1, hand.printing(1, "ALX-EN051"))
    hand.do("remove")
    run(hand.edits.undo(_undo_id(hand.edits)))
    run(hand.edits.undo(more))
    assert _normal(_view(hand.service)) == before
