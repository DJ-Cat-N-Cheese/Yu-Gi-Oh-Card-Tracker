"""#585: a stale save merges changes made since load instead of overwriting them."""

import copy

import pytest

from tests.api_coverage_helpers import client, env, history  # noqa: F401

from src.core.models import ApiCard, Collection, Deck, StorageDefinition
from src.core.save_merge import SaveConflictError, merge_deck_sections, rebase_live_deck
from src.services.collection_editor import CollectionEditor

CARD = ApiCard(id=1, name="Blue-Eyes", type="Monster", frameType="normal", desc="")
CARD2 = ApiCard(id=2, name="Dark Magician", type="Monster", frameType="normal", desc="")


def _add(col, card=CARD, qty=1, storage=None, set_code="LOB-001", price=None):
    CollectionEditor.apply_change(col, card, set_code, "Ultra Rare", "EN", qty, "Near Mint", False,
                                  mode="ADD", storage_location=storage, purchase_price=price)


def _qty(col):
    return {(c.card_id, e.storage_location): e.quantity for c in col.cards for v in c.variants for e in v.entries}


def test_ui_copy_keeps_api_addition_and_own_edit(env):
    pm = env.pm
    col = Collection(name="Main", storage_definitions=[StorageDefinition(name="Box")])
    _add(col, qty=2)
    pm.save_collection(col, "main.json")

    ui_copy = pm.load_collection("main.json")          # page opened
    api_copy = pm.load_collection("main.json")         # API adds a card meanwhile
    _add(api_copy, CARD2, qty=1)
    pm.save_collection(api_copy, "main.json")

    _add(ui_copy, qty=1)                               # UI edit on its stale copy
    pm.save_collection(ui_copy, "main.json")

    on_disk = pm.load_collection("main.json")
    assert _qty(on_disk) == {(1, None): 3, (2, None): 1}
    assert _qty(ui_copy) == _qty(on_disk)              # the page's object now shows both
    # The history records only the UI's own change for the second save.
    last = [e for e in history("collection", "main.json") if e["action"] == "update"][0]
    assert last["metadata"]["quantity_delta"] == 1

    _add(ui_copy, qty=1)                               # a later save does not re-apply anything
    pm.save_collection(ui_copy, "main.json")
    assert _qty(pm.load_collection("main.json")) == {(1, None): 4, (2, None): 1}


def test_concurrent_quantity_changes_on_the_same_entry_add_up(env):
    pm = env.pm
    col = Collection(name="Main")
    _add(col, qty=3)
    pm.save_collection(col, "main.json")
    ui_copy, api_copy = pm.load_collection("main.json"), pm.load_collection("main.json")
    _add(api_copy, qty=2)
    pm.save_collection(api_copy, "main.json")
    _add(ui_copy, qty=-1)
    pm.save_collection(ui_copy, "main.json")
    assert _qty(pm.load_collection("main.json")) == {(1, None): 4}


def test_both_sides_editing_the_same_field_is_a_conflict_and_nothing_is_written(env):
    pm = env.pm
    col = Collection(name="Main")
    _add(col, qty=1)
    pm.save_collection(col, "main.json")
    ui_copy, api_copy = pm.load_collection("main.json"), pm.load_collection("main.json")
    api_copy.cards[0].variants[0].entries[0].purchase_price = 5.0
    pm.save_collection(api_copy, "main.json")
    ui_copy.cards[0].variants[0].entries[0].purchase_price = 7.0
    with pytest.raises(SaveConflictError) as info:
        pm.save_collection(ui_copy, "main.json")
    assert "purchase_price" in str(info.value)
    assert pm.load_collection("main.json").cards[0].variants[0].entries[0].purchase_price == 5.0
    pm.save_collection(ui_copy, "main.json", force=True)  # the user chose to overwrite
    assert pm.load_collection("main.json").cards[0].variants[0].entries[0].purchase_price == 7.0


def test_removing_more_than_exists_is_a_conflict(env):
    pm = env.pm
    col = Collection(name="Main")
    _add(col, qty=2)
    pm.save_collection(col, "main.json")
    ui_copy, api_copy = pm.load_collection("main.json"), pm.load_collection("main.json")
    _add(api_copy, qty=-2)
    pm.save_collection(api_copy, "main.json")
    _add(ui_copy, qty=-1)
    with pytest.raises(SaveConflictError):
        pm.save_collection(ui_copy, "main.json")


def test_storage_and_details_merge_per_field(env):
    pm = env.pm
    pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Box")]), "main.json")
    ui_copy, api_copy = pm.load_collection("main.json"), pm.load_collection("main.json")
    api_copy.storage_definitions.append(StorageDefinition(name="Binder"))
    api_copy.description = "from api"
    pm.save_collection(api_copy, "main.json")
    ui_copy.storage_definitions[0].description = "from ui"
    pm.save_collection(ui_copy, "main.json")
    final = pm.load_collection("main.json")
    assert final.description == "from api"
    assert {s.name: s.description for s in final.storage_definitions} == {"Box": "from ui", "Binder": ""}


def test_new_objects_and_api_saves_are_not_merged(env):
    pm = env.pm
    pm.save_collection(Collection(name="A"), "a.json")
    replacement = Collection(name="B")  # never loaded: an explicit replace keeps working
    pm.save_collection(replacement, "a.json")
    assert pm.load_collection("a.json").name == "B"


def test_deck_merge_keeps_other_changes():
    base = {"main": [1, 2, 3], "extra": [], "side": []}
    mine = {"main": [1, 2, 3, 4], "extra": [], "side": [9]}
    theirs = {"main": [1, 3, 5], "extra": [7], "side": []}
    assert merge_deck_sections(base, mine, theirs) == {"main": [1, 3, 5, 4], "extra": [7], "side": [9]}


def test_stale_deck_save_and_live_rebase(env):
    pm = env.pm
    pm.save_deck(Deck(main=[1, 2]), "d.ydk")
    live = pm.load_deck("d.ydk")                 # deck builder
    api = pm.load_deck("d.ydk")                  # API adds a card
    api.main.append(3)
    pm.save_deck(api, "d.ydk")

    live.main.append(4)
    sent = copy.deepcopy(live)                   # the builder saves a copy
    sent_sections = {"main": list(sent.main), "extra": [], "side": []}
    pm.save_deck(sent, "d.ydk")
    assert pm.load_deck("d.ydk").main == [1, 2, 3, 4]
    live.side.append(9)                          # edited while the save ran
    assert rebase_live_deck(live, sent_sections, sent)
    assert live.main == [1, 2, 4, 3] and live.side == [9]
    pm.save_deck(copy.deepcopy(live), "d.ydk")
    assert sorted(pm.load_deck("d.ydk").main) == [1, 2, 3, 4]
    assert pm.load_deck("d.ydk").side == [9]


def test_issue_585_scenario_via_api(client, env):
    """Open the collection in the UI, add a card via the API, edit in the UI: both are kept."""
    pm = env.pm
    col = Collection(name="Main")
    _add(col, qty=1)
    pm.save_collection(col, "main.json")
    page_copy = pm.load_collection("main.json")
    r = client.post("/api/v1/collections/main.json/cards",
                    json={"card_id": 2, "set_code": "SDY-006", "rarity": "Ultra Rare", "quantity": 2})
    assert r.status_code == 201
    page_copy.cards[0].variants[0].entries[0].purchase_price = 3.5   # UI edit
    pm.save_collection(page_copy, "main.json")
    final = pm.load_collection("main.json")
    assert {c.card_id: c.total_quantity for c in final.cards} == {1: 1, 2: 2}
    assert final.cards[0].variants[0].entries[0].purchase_price == 3.5


def test_overwrite_with_mine_keeps_other_non_conflicting_changes(env):
    """R1-01 / D1: mine wins only on the conflicting field; the 3 API cards stay."""
    pm = env.pm
    pm.save_collection(Collection(name="Main", storage_definitions=[
        StorageDefinition(name="Box B"), StorageDefinition(name="Box D")]), "main.json")
    page = pm.load_collection("main.json")
    api = pm.load_collection("main.json")
    api.storage_definitions[0].description = "A"
    _add(api, qty=3, storage="Box D")
    pm.save_collection(api, "main.json")
    page.storage_definitions[0].description = "B"
    with pytest.raises(SaveConflictError):
        pm.save_collection(page, "main.json")
    pm.save_collection(page, "main.json", force=True)
    final = pm.load_collection("main.json")
    assert {s.name: s.description for s in final.storage_definitions}["Box B"] == "B"
    assert _qty(final) == {(1, "Box D"): 3}


def test_renamed_or_deleted_collection_is_not_recreated(env):
    """R1-02: a page whose collection was renamed elsewhere must not recreate the old file."""
    pm = env.pm
    pm.save_collection(Collection(name="Main"), "main.json")
    page = pm.load_collection("main.json")
    pm.rename_collection("main.json", "binder.json", "Binder")
    _add(page)
    with pytest.raises(SaveConflictError) as info:
        pm.save_collection(page, "main.json")
    assert info.value.gone
    assert pm.list_collections() == ["binder.json"]
    # Saving a loaded copy under another name must be asked for (save as).
    pm.save_collection(pm.load_collection("binder.json"), "copy.json", save_as=True)
    assert sorted(pm.list_collections()) == ["binder.json", "copy.json"]


def test_moved_or_deleted_deck_is_not_recreated(env):
    pm = env.pm
    pm.save_deck(Deck(main=[1]), "d.ydk")
    page = pm.load_deck("d.ydk")
    pm.delete_deck("d.ydk")
    page.main.append(2)
    with pytest.raises(SaveConflictError) as info:
        pm.save_deck(page, "d.ydk")
    assert info.value.gone and pm.list_decks() == []


def test_ui_move_does_not_bring_back_copies_removed_elsewhere(env):
    """R1-06: the page moves a stack Box C -> Box A while the API removes it."""
    pm = env.pm
    pm.save_collection(Collection(name="Main", storage_definitions=[
        StorageDefinition(name="Box A"), StorageDefinition(name="Box C")]), "main.json")
    seed = pm.load_collection("main.json")
    _add(seed, qty=1, storage="Box C")
    pm.save_collection(seed, "main.json")
    page, api = pm.load_collection("main.json"), pm.load_collection("main.json")
    _add(api, qty=-1, storage="Box C")
    pm.save_collection(api, "main.json")
    CollectionEditor.move_card(page, CARD, "LOB-001", "Ultra Rare", "EN", "Near Mint", False, "Box C", "Box A")
    with pytest.raises(SaveConflictError) as info:
        pm.save_collection(page, "main.json")
    assert "both sides moved, edited or removed copies" in str(info.value)
    assert _qty(pm.load_collection("main.json")) == {}


def test_ui_move_merges_with_unrelated_api_change(env):
    pm = env.pm
    pm.save_collection(Collection(name="Main", storage_definitions=[
        StorageDefinition(name="Box A"), StorageDefinition(name="Box C")]), "main.json")
    seed = pm.load_collection("main.json")
    _add(seed, qty=2, storage="Box C")
    pm.save_collection(seed, "main.json")
    page, api = pm.load_collection("main.json"), pm.load_collection("main.json")
    _add(api, CARD2, qty=1)
    pm.save_collection(api, "main.json")
    CollectionEditor.move_card(page, CARD, "LOB-001", "Ultra Rare", "EN", "Near Mint", False, "Box C", "Box A")
    pm.save_collection(page, "main.json")
    assert _qty(pm.load_collection("main.json")) == {(1, "Box C"): 1, (1, "Box A"): 1, (2, None): 1}
