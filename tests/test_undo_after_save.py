"""#600: undo/changelog entries are written only after the change they describe is saved.

A refused save (conflict) leaves no undo entry, so "Undo Last" reverts the
previous change that really was saved. Each page's save path is checked.
"""

import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.changelog_manager import ChangelogManager
from src.core.models import Collection, Deck
from src.core.save_merge import SaveConflictError
from src.services.pending_changelog import PendingChangelog
from tests.api_coverage_helpers import client, env  # noqa: F401
from tests.page_env import KINDS, copies, make, owned, pages, shown, stacks  # noqa: F401
from src.ui import collection, deck_builder, import_tools, save_conflict, scan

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


@pytest.fixture
def refused(pages, monkeypatch):
    """While active, every collection save is refused with a conflict."""
    @contextmanager
    def active():
        def refuse(*args, **kwargs):
            raise SaveConflictError("Collection c.json", ["x"])

        with monkeypatch.context() as patched:
            patched.setattr(pages.pm, "save_collection", refuse)
            yield

    pages.pm.save_collection(make("C", owned(1, {"quantity": 1}, {"quantity": 2, "storage_location": "Box"}),
                                  storages=["Box"]), "c.json")
    return active


@pytest.mark.parametrize("kind", KINDS)
def test_page_logs_after_save(pages, refused, kind):
    async def go():
        tab = await pages.open(kind, "c.json")
        with refused():
            tab.edit(quantity=5)
            assert not await tab.page.flush_pending_save()
            assert pages.log.load_history("c.json") == []
            assert not await tab.undo()  # and Undo does not revert an earlier change instead
        assert await tab.page.flush_pending_save()
        assert [(c["action"], c["quantity"]) for c in pages.log.load_history("c.json")] == [("ADD", 4)]

    run(go())


@pytest.mark.parametrize("kind", KINDS)
def test_undo_marks_undone_only_after_its_save_and_reverts_once(pages, refused, kind):
    async def go():
        tab = await pages.open(kind, "c.json")
        tab.edit(quantity=5)
        await tab.page.flush_pending_save()
        with refused():
            assert not await tab.undo()
        assert len(pages.log.load_history("c.json")) == 1 and copies(tab.collection) == 7
        assert await tab.undo()
        assert pages.log.load_history("c.json") == [] and copies(tab.collection) == 3
        assert not await tab.undo()  # nothing left: no second revert
        # Only the stack that was changed is touched, not the one in the other storage.
        assert {e.storage_location: e.quantity for e in stacks(pages.on_disk("c.json"))} == {None: 1, "Box": 2}

    run(go())
    from src.core.audit import audit
    if kind != "browse_sets":  # has no Undo button; the others name their operation (R1-01)
        assert _undo_operations(audit) == ["Undo last change"]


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


@pytest.mark.parametrize("kind", KINDS)
def test_debounced_save_runs_in_the_page_context(pages, kind):
    """Found in the browser check: the conflict dialog of a debounced save had no page to show on."""
    pages.pm.save_collection(make("C", owned(1, {"quantity": 1})), "c.json")

    async def go():
        tab = await pages.open(kind, "c.json")
        client = pages.ui.context.client
        entered = []
        client.__enter__.side_effect = lambda *a: entered.append("in")
        write = tab.page._write_collection

        async def checked(*args):
            assert entered == ["in"]
            entered.append("saved")
            await write(*args)

        tab.page._write_collection = checked
        tab.edit(quantity=2)
        await tab.page.save_task
        assert entered == ["in", "saved"]

    run(go())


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


# --------------------------------------------------------------------------- round 4


def _stacks(col):
    return {e.storage_location: e.quantity for c in col.cards for v in c.variants for e in v.entries}


def test_error_toasts_never_show_absolute_paths():
    """R2-03."""
    err = PermissionError(13, "Permission denied", "/home/someone/app/data/collections/c.json")
    assert save_conflict.error_text(err) == "Permission denied (c.json)"
    text = save_conflict.error_text(ValueError("cannot write /srv/app/data/collections/c.json now"))
    assert "/srv" not in text and "c.json" in text


@pytest.mark.parametrize("kind", KINDS)
def test_undo_toast_has_no_absolute_path(pages, monkeypatch, kind):
    pages.pm.save_collection(make("C", owned(1, {"quantity": 1})), "c.json")

    async def go():
        tab = await pages.open(kind, "c.json")
        monkeypatch.setattr(pages.log, "get_last_change", MagicMock(
            side_effect=PermissionError(13, "Permission denied", "/abs/data/collections/c.json")))
        assert not await tab.undo()

    run(go())
    assert "Undo failed: Permission denied (c.json)" in shown(pages.ui) and "/abs" not in shown(pages.ui)
