"""#600: undo/changelog entries are written only after the change they describe is saved.

A refused save (conflict) leaves no undo entry, so "Undo Last" reverts the
previous change that really was saved. Each page's save path is checked.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.changelog_manager import ChangelogManager
from src.core.models import Collection, Deck
from src.core.save_merge import SaveConflictError
from src.services.pending_changelog import PendingChangelog
from tests.api_coverage_helpers import client, env  # noqa: F401
from src.ui import bulk_add, collection, deck_builder, import_tools, save_conflict, scan, storage

CARD = {"card_id": 1, "name": "Card", "set_code": "LOB-001", "rarity": "Common", "language": "EN",
        "condition": "Near Mint", "first_edition": False}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def cm(tmp_path):
    manager = ChangelogManager(str(tmp_path / "changelogs"))
    manager.log_change("c.json", "ADD", {**CARD, "card_id": 99}, 1)  # an earlier, saved change
    return manager


@pytest.fixture
def audit_dir(tmp_path):
    from src.core.audit import audit
    audit.set_directory(str(tmp_path / "audit"))
    yield audit
    audit.set_directory(None)


def _undo_operations(audit):
    return [e.get("operation") for e in audit.iter_entries() if e.get("action") == "undo"]


def _ids(cm, target="c.json"):
    return [entry.get("card_data", {}).get("card_id") or entry.get("description") for entry in cm.load_history(target)]


@pytest.fixture
def conflict():
    """Collection saves are refused with a conflict; the dialog is not shown."""
    with patch.object(save_conflict, "io_bound", AsyncMock(side_effect=SaveConflictError("Collection c.json", ["x"]))), \
            patch.object(save_conflict, "_ask"):
        yield


@pytest.fixture
def saves():
    with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)) as mock:
        yield mock


def test_pending_changelog_keeps_order_and_targets(cm):
    pending = PendingChangelog(cm)
    pending.log_change("c.json", "ADD", CARD, 1)
    pending.log_change("other.json", "ADD", CARD, 1)
    pending.log_batch_change("c.json", "Moved", [])
    taken = pending.take("c.json")
    pending.log_change("c.json", "ADD", {**CARD, "card_id": 2}, 1)  # logged while saving
    pending.restore(taken)
    pending.commit(pending.take("c.json"))
    assert _ids(cm) == [99, 1, "Moved", 2]
    assert pending.has_pending("other.json") and not pending.has_pending("c.json")


def test_save_helper_writes_entries_only_after_a_successful_save(cm, conflict):
    pending = PendingChangelog(cm)
    pending.log_change("c.json", "ADD", CARD, 1)
    with pytest.raises(SaveConflictError):
        run(save_conflict.save_collection_from_ui(Collection(name="c"), "c.json", pending))
    assert _ids(cm) == [99]  # Undo Last would revert the earlier, saved change
    assert cm.get_last_change("c.json")["card_data"]["card_id"] == 99
    with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
        run(save_conflict.save_collection_from_ui(Collection(name="c"), "c.json", pending))
    assert _ids(cm) == [99, 1]


def test_collection_page_logs_after_save(cm, conflict):
    page = collection.CollectionPage.__new__(collection.CollectionPage)
    page.state = {"current_collection": Collection(name="c"), "selected_file": "c.json"}
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page.pending_log.log_change("c.json", "ADD", CARD, 1)
    with patch.object(collection, "ui"):
        run(page._perform_save())
    assert _ids(cm) == [99]
    with patch.object(collection, "ui"), patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
        run(page._perform_save())
    assert _ids(cm) == [99, 1]


def test_collection_page_undo_is_refused_while_a_change_cannot_be_saved(cm, conflict):
    page = collection.CollectionPage.__new__(collection.CollectionPage)
    page.state = {"current_collection": Collection(name="c"), "selected_file": "c.json"}
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page.pending_log.log_change("c.json", "ADD", CARD, 1)
    with patch.object(collection, "ui"):
        run(page.undo_last_action())
    assert _ids(cm) == [99]  # nothing logged, nothing undone


def test_storage_page_logs_after_save(cm, conflict):
    page = storage.StoragePage.__new__(storage.StoragePage)
    page.state = {"current_collection": Collection(name="c"), "selected_collection_file": "c.json"}
    page.save_lock = asyncio.Lock()
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page.pending_log.log_batch_change("c.json", "Moved Card", [])
    with pytest.raises(SaveConflictError):
        run(page._perform_save())
    assert _ids(cm) == [99]
    page.save_lock = asyncio.Lock()
    with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
        run(page._perform_save())
    assert _ids(cm) == [99, "Moved Card"]


def test_bulk_add_page_logs_after_save(cm, conflict):
    page = bulk_add.BulkAddPage.__new__(bulk_add.BulkAddPage)
    page.state = {"selected_collection": "c.json"}
    page.current_collection_obj = Collection(name="c")
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page.pending_log.log_change("c.json", "ADD", CARD, 1)
    with patch.object(bulk_add, "ui"):
        run(page._perform_save())
    assert _ids(cm) == [99]
    with patch.object(bulk_add, "ui"), patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
        run(page._perform_save())
    assert _ids(cm) == [99, 1]


def test_scan_add_all_logs_after_save(cm):
    page = scan.ScanPage.__new__(scan.ScanPage)
    page.target_collection_file = "c.json"
    page.recent_collection = Collection.model_validate({"name": "Recent", "cards": [{
        "card_id": 1, "name": "Card", "variants": [{"variant_id": "v", "set_code": "LOB-001", "rarity": "Common",
                                                     "entries": [{"quantity": 1}]}]}]})
    with patch.object(scan, "changelog_manager", cm), patch.object(scan, "ui"), \
            patch.object(scan, "run", MagicMock(io_bound=AsyncMock(return_value=Collection(name="c")))), \
            patch.object(scan, "ygo_service", MagicMock(get_card=MagicMock(return_value=None))), \
            patch.object(scan, "save_collection_from_ui", AsyncMock(side_effect=SaveConflictError("c", ["x"]))):
        run(page.commit_cards())
    assert _ids(cm) == [99]


def test_deck_builder_logs_after_save(tmp_path):
    cm = ChangelogManager(str(tmp_path / "decks"), entity_type="deck")
    page = deck_builder.DeckBuilderPage.__new__(deck_builder.DeckBuilderPage)
    page.state = {"current_deck": Deck(main=[1]), "current_deck_name": "D", "current_deck_group": "main"}
    page.pending_log = PendingChangelog(cm)
    page._save_client = None
    page.pending_log.log_change("main_D.ydk", "ADD", {"card_id": 1, "target_zone": "main"}, 1)
    refused = AsyncMock(side_effect=SaveConflictError("Deck main/D.ydk", [], gone=True))
    with patch.object(deck_builder, "run", MagicMock(io_bound=refused)), patch.object(deck_builder, "ask_deck_reload"):
        with pytest.raises(SaveConflictError):
            run(page._save_deck_copy(Deck(main=[1]), "D.ydk", "main"))
    assert cm.load_history("main_D.ydk") == []
    page.render_header = MagicMock()
    with patch.object(deck_builder, "run", MagicMock(io_bound=AsyncMock(return_value=None))):
        run(page._save_deck_copy(Deck(main=[1]), "D.ydk", "main"))
    assert [e["action"] for e in cm.load_history("main_D.ydk")] == ["ADD"]


def test_import_save_failure_drops_the_import_undo_snapshot():
    controller = import_tools.UnifiedImportController.__new__(import_tools.UnifiedImportController)
    controller.selected_collection = "c.json"
    controller.import_mode = "ADD"
    controller.acknowledge_unresolved = True
    controller.session = MagicMock()
    controller.session.commit.return_value = MagicMock(committed=True)
    controller.trigger_refresh = MagicMock()
    fake_run = MagicMock()

    async def io_bound(fn, *args):
        return fn(*args)

    fake_run.io_bound = io_bound
    with patch.object(import_tools, "run", fake_run), patch.object(import_tools, "persistence", MagicMock()), \
            patch.object(import_tools, "ui"), patch.object(import_tools, "changelog_manager", MagicMock()) as log, \
            patch.object(import_tools, "save_collection_from_ui", AsyncMock(side_effect=SaveConflictError("c", ["x"]))):
        run(controller.commit_import())
    controller.session.undo_last_commit.assert_called_once_with()
    log.log_batch_change.assert_not_called()


@pytest.mark.parametrize("module, cls, method", [
    (bulk_add, "BulkAddPage", "_schedule_save"),
    (collection, "CollectionPage", "_schedule_save"),
    (storage, "StoragePage", "schedule_save"),
])
def test_debounced_save_runs_in_the_page_context(module, cls, method):
    """Found in the browser check: the conflict dialog of a debounced save had no page to show on."""
    page = getattr(module, cls).__new__(getattr(module, cls))
    page.save_task = None
    entered = []
    client = MagicMock()
    client.__enter__ = MagicMock(side_effect=lambda *a: entered.append("in"))

    async def perform():
        assert entered == ["in"]
        entered.append("saved")

    page._perform_save = perform

    async def scenario():
        with patch.object(module, "ui", MagicMock(context=MagicMock(client=client))), \
                patch.object(module.asyncio, "sleep", AsyncMock()):
            getattr(page, method)()
            await page.save_task

    run(scenario())
    assert entered == ["in", "saved"]


# --------------------------------------------------------------------------- Undo Last itself


def _api_card():
    from src.core.models import ApiCard
    return ApiCard(id=99, name="Card", type="Spell Card", frameType="spell", desc="")


def _collection_with_card():
    from src.services.collection_editor import CollectionEditor
    col = Collection(name="c")
    CollectionEditor.apply_change(collection=col, api_card=_api_card(), set_code="LOB-001", rarity="Common",
                                  language="EN", quantity=1, condition="Near Mint", first_edition=False, mode="ADD")
    return col


def _qty(col):
    return sum(e.quantity for c in col.cards for v in c.variants for e in v.entries)


def test_collection_undo_marks_undone_only_after_its_save(cm, conflict, audit_dir):
    page = collection.CollectionPage.__new__(collection.CollectionPage)
    col = _collection_with_card()
    page.state = {"current_collection": col, "selected_file": "c.json"}
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page.api_card_map = {99: _api_card()}
    page.load_data = AsyncMock()
    page.render_header = MagicMock()
    refused = save_conflict.io_bound
    with patch.object(collection, "ui"), patch.object(collection, "changelog_manager", cm):
        run(page.undo_last_action())  # refused
        assert refused.await_count == 1
        assert _ids(cm) == [99] and page.state["current_collection"] is col and _qty(col) == 1
        with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)) as save:
            run(page.undo_last_action())  # retry works
    assert _ids(cm) == []
    assert _qty(save.call_args.args[1]) == 0
    assert _undo_operations(audit_dir) == ["Undo last change"]  # R1-01


def test_storage_undo_marks_undone_only_after_its_save(cm, conflict):
    page = storage.StoragePage.__new__(storage.StoragePage)
    col = _collection_with_card()
    page.state = {"current_collection": col, "selected_collection_file": "c.json", "current_storage": None,
                  "in_storage_only": False}
    page.save_lock = asyncio.Lock()
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page._update_view_model = AsyncMock()
    page.render_undo_button = MagicMock()
    cache = MagicMock(_cards_cache={"en": [_api_card()]})
    refused = save_conflict.io_bound
    with patch.object(storage, "ui"), patch.object(storage, "ygo_service", cache), \
            patch.object(storage, "changelog_manager", cm), \
            patch.object(storage, "config_manager", MagicMock(get_language=MagicMock(return_value="en"))):
        run(page.undo_last_action())
        assert refused.await_count == 1
        assert _ids(cm) == [99] and page.state["current_collection"] is col and _qty(col) == 1
        page.save_lock = asyncio.Lock()
        with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
            run(page.undo_last_action())
    assert _ids(cm) == [] and _qty(page.state["current_collection"]) == 0


def test_deck_undo_marks_undone_only_after_its_save(tmp_path, audit_dir):
    cm = ChangelogManager(str(tmp_path / "decks"), entity_type="deck")
    cm.log_change("main_D.ydk", "ADD", {"card_id": 7, "target_zone": "main"}, 1)
    page = deck_builder.DeckBuilderPage.__new__(deck_builder.DeckBuilderPage)
    deck = Deck(main=[1, 7])
    page.state = {"current_deck": deck, "current_deck_name": "D", "current_deck_group": "main"}
    page.deck_changelog_manager = cm
    page.pending_log = PendingChangelog(cm)
    page._save_client = None
    page._save_debounce_task = None
    page._pending_save_payload = None
    for name in ("refresh_zone", "_refresh_downstream_zones", "update_zone_headers", "render_header"):
        setattr(page, name, MagicMock())
    refused = AsyncMock(side_effect=SaveConflictError("Deck main/D.ydk", ["x"]))
    with patch.object(deck_builder, "ui"), patch.object(deck_builder, "ask_deck_reload"), \
            patch.object(deck_builder, "run", MagicMock(io_bound=refused)):
        run(page.undo_last_action())
    assert len(cm.load_history("main_D.ydk")) == 1 and page.state["current_deck"].main == [1, 7]
    with patch.object(deck_builder, "ui"), patch.object(deck_builder, "run", MagicMock(io_bound=AsyncMock())):
        run(page.undo_last_action())
    assert cm.load_history("main_D.ydk") == [] and page.state["current_deck"].main == [1]
    assert _undo_operations(audit_dir) == ["Undo last change"]  # R1-01


def test_import_undo_is_kept_when_its_save_fails():
    from src.services.import_session import ImportSession

    session = ImportSession.__new__(ImportSession)
    snapshot = MagicMock(collection_data={"name": "c"}, committed_auto_matched=[], committed_resolved_from_review={},
                         detached_review_item_ids=[], snapshot_id="s", filename="c.json", description="d")
    session._undo_stack = [snapshot]
    session.auto_matched, session.resolved_from_review, session.review_item_ids = [], {}, []
    assert session.undo_last_commit().undone
    assert not session.can_undo()
    assert session.cancel_last_undo()
    assert session.can_undo() and session._undo_stack == [snapshot]


# --------------------------------------------------------------------------- R1-02: undoing a SET


def test_set_is_logged_as_the_difference_so_undo_restores_the_previous_quantity(client, env):
    """5 -> SET 10 -> undo -> 5: the API writes the SET as ADD 5, so its undo restores 5."""
    from src.services.undo_service import UndoService

    env.pm.save_collection(Collection(name="Main"), "main.json")
    card = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare"}
    assert client.post("/api/v1/collections/main.json/cards", json={**card, "quantity": 5}).status_code == 201
    assert client.patch("/api/v1/collections/main.json/cards/1", json={**card, "quantity": 10}).status_code == 200
    history = client.get("/api/v1/collections/main.json/changelog").json()
    assert [(e["action"], e["quantity"]) for e in history][-1] == ("ADD", 5)
    col = env.pm.load_collection("main.json")
    assert _qty(col) == 10
    UndoService.apply_inverse(col, history[-1])
    assert _qty(col) == 5


def test_set_to_lower_quantity_is_a_removal_and_legacy_set_is_refused():
    from src.services.undo_service import LEGACY_SET_MESSAGE, as_logged_change, revert_quantity

    assert as_logged_change("SET", 3, 5) == ("REMOVE", 2)
    assert as_logged_change("SET", 5, 5) is None
    assert as_logged_change("ADD", 2, 7) == ("ADD", 2)
    assert revert_quantity({"action": "REMOVE", "quantity": 2}) == 2
    with pytest.raises(ValueError, match="cannot be undone"):
        revert_quantity({"action": "SET", "quantity": 10})
    assert "previous" in LEGACY_SET_MESSAGE


def test_collection_page_set_is_logged_as_the_difference(cm):
    page = collection.CollectionPage.__new__(collection.CollectionPage)
    col = _collection_with_card()  # 1 copy of card 99
    page.state = {"current_collection": col, "selected_file": "c.json"}
    page.pending_log = PendingChangelog(cm)
    page._update_in_memory = MagicMock()
    page.apply_filters = AsyncMock()
    page._schedule_save = MagicMock()
    page.render_header = MagicMock()
    with patch.object(collection, "ui"), patch.object(collection, "ygo_service", MagicMock(ensure_card_variant=AsyncMock())), \
            patch.object(collection, "config_manager", MagicMock()):
        run(page.save_card_change(_api_card(), "LOB-001", "Common", "EN", 4, "Near Mint", False, mode="SET"))
    entries = page.pending_log.take("c.json")
    assert [(e[1], e[2][0], e[2][2]) for e in entries] == [("log_change", "ADD", 3)]


def test_bulk_add_undo_retried_after_a_refused_save_reverts_once(tmp_path, conflict, audit_dir):
    """Round 3: the page and the log stay unchanged after a refused undo; the retry reverts exactly once."""
    cm = ChangelogManager(str(tmp_path / "bulk"))
    cm.log_change("c.json", "ADD", {**CARD, "card_id": 99, "image_id": None, "variant_id": None,
                                    "storage_location": None}, 1)
    page = bulk_add.BulkAddPage.__new__(bulk_add.BulkAddPage)
    col = _collection_with_card()
    from src.services.collection_editor import CollectionEditor
    CollectionEditor.apply_change(collection=col, api_card=_api_card(), set_code="LOB-001", rarity="Common",
                                  language="EN", quantity=1, condition="Near Mint", first_edition=False, mode="ADD")
    assert _qty(col) == 2  # the logged ADD 1 (card 99) on top of an earlier copy
    page.state = {"selected_collection": "c.json"}
    page.current_collection_obj = col
    page.save_task = None
    page.undoing = False
    page.pending_log = PendingChangelog(cm)
    page.api_card_map = {99: _api_card()}
    page.render_header = MagicMock()
    page.refresh_collection_view_from_memory = AsyncMock()
    # Other tests may leave a mocked CollectionEditor in the module; use the real one.
    with patch.object(bulk_add, "ui"), patch.object(bulk_add, "changelog_manager", cm), \
            patch.object(bulk_add, "CollectionEditor", CollectionEditor):
        run(page.undo_last_action())  # refused
        assert _ids(cm) == [99] and page.current_collection_obj is col and _qty(col) == 2
        with patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
            run(page.undo_last_action())  # retry
            assert _ids(cm) == [] and _qty(page.current_collection_obj) == 1
            run(page.undo_last_action())  # nothing left: no second revert
    assert _qty(page.current_collection_obj) == 1
    assert _undo_operations(audit_dir) == ["Undo last change"]


# --------------------------------------------------------------------------- round 4


def _stacks(col):
    return {e.storage_location: e.quantity for c in col.cards for v in c.variants for e in v.entries}


def test_collection_undo_changes_the_stack_in_the_logged_storage(tmp_path):
    """R2-01: two stacks of the same card; undo touches only the one in 'Box C'."""
    from src.services.collection_editor import CollectionEditor

    cm = ChangelogManager(str(tmp_path / "r4"))
    col = Collection(name="c")
    for qty, place in ((10, None), (2, "Box C")):
        CollectionEditor.apply_change(collection=col, api_card=_api_card(), set_code="LOB-001", rarity="Common",
                                      language="EN", quantity=qty, condition="Near Mint", first_edition=False,
                                      mode="ADD", storage_location=place)
    cm.log_change("c.json", "ADD", {**CARD, "card_id": 99, "storage_location": "Box C"}, 2)
    page = collection.CollectionPage.__new__(collection.CollectionPage)
    page.state = {"current_collection": col, "selected_file": "c.json"}
    page.save_task = None
    page.pending_log = PendingChangelog(cm)
    page.api_card_map = {99: _api_card()}
    page.load_data = AsyncMock()
    page.render_header = MagicMock()
    with patch.object(collection, "ui"), patch.object(collection, "changelog_manager", cm), \
            patch.object(collection, "CollectionEditor", CollectionEditor), \
            patch.object(save_conflict, "io_bound", AsyncMock(return_value=None)):
        run(page.undo_last_action())
    assert _stacks(page.state["current_collection"]) == {None: 10}


def test_error_toasts_never_show_absolute_paths():
    """R2-03."""
    err = PermissionError(13, "Permission denied", "/home/someone/app/data/collections/c.json")
    assert save_conflict.error_text(err) == "Permission denied (c.json)"
    text = save_conflict.error_text(ValueError("cannot write /srv/app/data/collections/c.json now"))
    assert "/srv" not in text and "c.json" in text


def test_bulk_add_undo_toast_has_no_absolute_path(tmp_path):
    page = bulk_add.BulkAddPage.__new__(bulk_add.BulkAddPage)
    failing = AsyncMock(side_effect=PermissionError(13, "Permission denied", "/abs/data/collections/c.json"))
    ui = MagicMock()
    with patch.object(bulk_add, "ui", ui), patch.object(bulk_add, "save_collection_from_ui", failing):
        assert run(page._save_undo(Collection(name="c"), "c.json")) is False
    shown = ui.notify.call_args.args[0]
    assert "/abs" not in shown and "c.json" in shown
