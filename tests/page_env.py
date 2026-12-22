"""Real pages on real files, for tests of saving, switching and undo.

The pages use a real ``PersistenceManager``, changelog and audit log in a
temporary folder; only the browser (``ui``) and the card catalog are fakes.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import (ApiCard, ApiCardImage, ApiCardSet, Collection, CollectionCard, CollectionEntry,
                             CollectionVariant, StorageDefinition)
from src.core.persistence import PersistenceManager
from src.core.utils import generate_variant_id
from src.services import collection_autosave
from src.ui import (browse_sets, bulk_add, collection, collection_saving, import_tools, save_conflict, scan, storage)
from src.ui.components import single_card_view

CODE = "TST-EN001"
VARIANT = generate_variant_id(1, CODE, "Common", 1)


def api_card(card_id=1, name=None, codes=(CODE,), **fields):
    fields = {"type": "Effect Monster", "frameType": "effect", "desc": "text", **fields}
    return ApiCard(id=card_id, name=name or f"Card {card_id}",
                   card_images=[ApiCardImage(id=card_id, image_url="u", image_url_small="s")],
                   card_sets=[ApiCardSet(set_name="Test Set", set_code=code, set_rarity="Common", image_id=card_id,
                                         variant_id=generate_variant_id(card_id, code, "Common", card_id))
                              for code in codes], **fields)


def owned(card_id, *entries, code=CODE):
    return CollectionCard(card_id=card_id, name=f"Card {card_id}", variants=[CollectionVariant(
        variant_id=generate_variant_id(card_id, code, "Common", card_id), set_code=code, rarity="Common",
        image_id=card_id, entries=[CollectionEntry(**e) for e in entries])])


def make(name, *cards, storages=()):
    return Collection(name=name, cards=list(cards), storage_definitions=[
        StorageDefinition(name=s, type="Box") for s in storages])


def stacks(col):
    return [e for c in col.cards for v in c.variants for e in v.entries]


def copies(col):
    return sum(e.quantity for e in stacks(col))


def known_cost(col):
    from src.core.stack_cost import entry_cost
    return round(sum(entry_cost(e).total for e in stacks(col)), 6)


def shown(ui):
    """The texts of all toasts so far."""
    return " | ".join(str(call.args[0]) for call in ui.notify.call_args_list)


async def _in_thread(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


def _catalog(cards):
    return MagicMock(
        load_card_database=AsyncMock(return_value=cards), get_filter_metadata=AsyncMock(return_value={}),
        ensure_card_variant=AsyncMock(return_value=True), ensure_card_variants=AsyncMock(return_value=1),
        get_card=MagicMock(side_effect=lambda i, *a: next((c for c in cards if c.id == i), None)),
        get_set_cards=AsyncMock(return_value=cards), get_all_sets_info=AsyncMock(return_value=[]),
        _cards_cache={"en": cards})


@pytest.fixture
def pages(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    pm = PersistenceManager(data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks"))
    monkeypatch.setattr(pm, "load_ui_state", lambda *a, **k: {})
    monkeypatch.setattr(pm, "save_ui_state", lambda *a, **k: None)
    log = ChangelogManager(str(tmp_path / "changelogs"))
    ui = MagicMock()
    ui.context.client.__exit__.return_value = False
    ui.run_javascript = AsyncMock(return_value=1200)
    cards = [api_card()]
    catalog = _catalog(cards)
    config = MagicMock(get_language=MagicMock(return_value="en"), get_bulk_add_page_size=MagicMock(return_value=50))
    fakes = {"persistence": pm, "changelog_manager": log, "ui": ui, "ygo_service": catalog, "config_manager": config,
             "run": SimpleNamespace(io_bound=_in_thread), "io_bound": _in_thread, "audit_io_bound": _in_thread,
             "image_manager": MagicMock(ensure_image=AsyncMock(), ensure_flag_image=AsyncMock())}
    for module in (browse_sets, bulk_add, collection, collection_saving, import_tools, save_conflict, scan, storage,
                   single_card_view):
        for name, fake in fakes.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, fake)
    for name in ("StructureDeckDialog", "SingleCardView", "FilterPane"):
        monkeypatch.setattr(bulk_add, name, MagicMock())
    monkeypatch.setattr(collection, "page_header", MagicMock())
    monkeypatch.setattr(collection_autosave, "SAVE_DELAY", 0.05)
    monkeypatch.setattr(collection_autosave, "persistence", pm)
    collection_autosave._with_unsaved_edits.clear()

    env = SimpleNamespace(pm=pm, log=log, ui=ui, cards=cards, tmp=tmp_path, catalog=catalog)
    env.on_disk = lambda name: PersistenceManager(
        data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks")).load_collection(name)
    env.open = lambda kind, name: _open(env, kind, name)
    yield env
    collection_autosave._with_unsaved_edits.clear()
    audit.set_directory(None)


KINDS = ("collection", "bulk_add", "storage", "browse_sets")
_FILE = {"collection": "selected_file", "bulk_add": "selected_collection", "storage": "selected_collection_file",
         "browse_sets": "selected_collection_file"}


class Opened:
    """One browser tab showing a page."""

    def __init__(self, env, kind, page):
        self.env, self.kind, self.page = env, kind, page

    @property
    def collection(self):
        return self.page._get_collection()

    @property
    def filename(self):
        return self.page.state[_FILE[self.kind]]

    async def switch(self, name):
        """What the collection selector of the page does."""
        if self.kind == "bulk_add":
            await self.page.on_collection_change(name)
        elif self.kind == "browse_sets":
            if await self.page.switch_collection(name):
                await self.page.load_selected_collection()
        else:
            await self.page.select_collection(name)

    def edit(self, quantity=None, **changes):
        """Change the first stack, with the delayed save and undo entry of the pages."""
        col, name = self.page.editing()
        entry = stacks(col)[0]

        def change():
            if quantity is not None:
                entry.quantity = quantity
            for field, value in changes.items():
                setattr(entry, field, value)

        self.page.record(col, name, [c.card_id for c in col.cards], change, "Edited")
        self.page.schedule_collection_save(col, name)

    async def undo(self):
        """Undo Last; whether it undid something. (Browse Sets has no such button.)"""
        before = len(self.env.log.load_history(self.filename))
        if hasattr(self.page, "undo_last_action"):
            await self.page.undo_last_action()
        else:
            await self.page.undo_last(self.env.log)
        return len(self.env.log.load_history(self.filename)) < before


async def _open(env, kind, name):
    page = {"collection": collection.CollectionPage, "bulk_add": bulk_add.BulkAddPage,
            "storage": storage.StoragePage, "browse_sets": browse_sets.BrowseSetsPage}[kind]()
    for method in ("render_header", "render_content", "render_card_display", "render_metrics_area",
                   "render_collection_content", "render_library_content", "render_detail_grid",
                   "render_pagination_controls", "render_undo_button", "render_set_header", "render_gallery_content",
                   "render_detail_pagination_controls", "render_view_scope_toggles"):
        if hasattr(page, method):
            setattr(page, method, MagicMock())
    page.prepare_current_page_images = AsyncMock()
    opened = Opened(env, kind, page)
    page.state[_FILE[kind]] = None
    await opened.switch(name)
    return opened
