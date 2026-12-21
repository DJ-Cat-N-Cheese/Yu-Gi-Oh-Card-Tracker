from __future__ import annotations

import asyncio
from datetime import date
from dataclasses import dataclass
import json
import logging
from typing import Any, Dict, List, Optional

from nicegui import events, run, ui
from src.core.audit import audit, io_bound as audit_io_bound

from src.core.changelog_manager import changelog_manager
from src.core.models import ApiCard, Collection
from src.core.persistence import persistence, sanitize_collection_filename
from src.core.audit_snapshots import collection_snapshot
from src.services.undo_service import change_records, stack_rows
from src.ui.save_conflict import create_collection_from_ui, save_collection_from_ui, error_text
from src.core.save_merge import SaveConflictError
from src.services.import_session import (
    CSV_MAPPABLE_FIELDS,
    ImportCommitResult,
    ImportDryRunPreview,
    ImportSession,
    ImportStageSummary,
)
from src.services.importers import (
    CSV_PRESETS,
    CollectionMerger,
    MergeStorageConflictPolicy,
    PurchasePriceMergePolicy,
    StorageConflictPolicy,
)
from src.services.review_queue import ReviewQueueService, ReviewResolution
from src.services import purchase_import
from src.services.cardmarket_parser import OrderMeta
from src.services.pricing_service import pricing_service
from src.services.purchases_service import DuplicateOrderError, PurchaseOrder, purchases_service
from src.services.ygo_api import ygo_service
from src.ui.components.uncertainty_review import UncertaintyReviewPanel
from src.ui.theme import page_header

logger = logging.getLogger(__name__)


@dataclass
class PendingChange:
    """Backwards-compatible staged change record preserved for legacy callers/tests."""

    api_card: ApiCard
    set_code: str
    rarity: str
    quantity: int
    condition: str
    language: str
    first_edition: bool
    image_id: Optional[int] = None
    source_row: Any = None
    storage_location: Optional[str] = None


FORMAT_OPTIONS: Dict[str, str] = {
    "auto": "Auto-Detect",
    "csv": "CSV / Spreadsheet",
    "cardmarket": "Cardmarket (PDF/TXT/CSV)",
    "json_backup": "JSON / YAML Backup",
    "scan_export": "Scan Session",
}

MODE_OPTIONS: Dict[str, str] = {
    "ADD": "Add",
    "REPLACE": "Replace",
    "SUBTRACT": "Subtract",
}

STORAGE_POLICY_OPTIONS: Dict[str, str] = {
    StorageConflictPolicy.CREATE_MISSING.value: "Create Missing Storages",
    StorageConflictPolicy.REMAP.value: "Remap to Existing Storage",
    StorageConflictPolicy.UNASSIGNED.value: "Assign to Unassigned",
    StorageConflictPolicy.ABORT.value: "Abort if Missing",
}


class _LegacyMockYgoBridge:
    """Thin bridge allowing ImportEngine/VariantResolver to work with minimal MagicMock ygo_service doubles in unit tests."""

    def __init__(self, svc: Any) -> None:
        self._svc = svc

    def get_card(self, card_id: int, language: str = "en") -> Optional[ApiCard]:
        res = self._svc.get_card(card_id)
        return res if isinstance(res, ApiCard) else None

    def lookup_card_by_id_or_image(self, card_id: int, language: str = "en", fallback_languages: bool = True) -> Optional[ApiCard]:
        return self.get_card(card_id, language)


class UnifiedImportController:
    """
    Controller for the redesigned 3-step Import Tools workflow.

    Delegates all parsing, matching, review-queue handoff, dry-run merge preview,
    metadata-preserving commit, and snapshot rollback to pure-Python `ImportSession`.
    """

    # Purchase-import state (#573); class defaults keep a bare instance (tests use __new__) valid.
    purchase_mode: str = "new_cards"
    order_meta: Optional[OrderMeta] = None
    duplicate_order: Optional[PurchaseOrder] = None
    backfill_plan: Optional["purchase_import.BackfillPlan"] = None
    last_order: Optional[PurchaseOrder] = None
    backfill_overwrite: bool = False

    def __init__(self, review_queue: Optional[ReviewQueueService] = None) -> None:
        self.collections: List[str] = persistence.list_collections()
        self.selected_collection: Optional[str] = None
        self.target_collection_obj: Optional[Collection] = None
        self.available_storages: List[str] = []

        self.review_queue: ReviewQueueService = review_queue or ReviewQueueService(
            storage_path="data/review_queue.json",
            auto_save=True,
        )
        effective_ygo = (
            ygo_service
            if isinstance(getattr(ygo_service, "_cards_cache", None), dict)
            else _LegacyMockYgoBridge(ygo_service)
        )
        self.session = ImportSession(ygo_service=effective_ygo, review_queue=self.review_queue)

        # Format & mode state
        self.selected_format: str = "auto"
        self.import_type: str = "CARDMARKET"  # legacy alias kept in sync
        self.import_mode: str = "ADD"  # ADD | REPLACE | SUBTRACT
        self.default_storage: str = ""
        self.paste_text: str = ""
        self.acknowledge_unresolved: bool = False

        # Last staged/committed state
        self.last_uploaded_content: Optional[bytes] = None
        self.last_uploaded_filename: str = ""
        self.stage_summary: Optional[ImportStageSummary] = None
        self.dry_run_preview: Optional[ImportDryRunPreview] = None
        self.last_commit_result: Optional[ImportCommitResult] = None

        # Cardmarket purchase exports (#573): "new_cards" or "backfill"
        self.purchase_mode: str = "new_cards"
        self.order_meta: Optional[OrderMeta] = None
        self.duplicate_order: Optional[PurchaseOrder] = None
        self.backfill_plan: Optional[purchase_import.BackfillPlan] = None
        self.last_order: Optional[PurchaseOrder] = None
        self.backfill_overwrite: bool = False  # D2: fill only empty purchase fields unless opted in
        self._orders_by_snapshot: Dict[str, str] = {}  # Undo Import -> order to mark undone (D3)

        # Backwards-compatible pending_changes mirror (used by test_import_logic.py)
        self.pending_changes: List[PendingChange] = []

        # UI container hooks
        self.collection_select = None
        self.default_storage_select = None
        self.review_panel: Optional[UncertaintyReviewPanel] = None
        self._refresh_callbacks: List[Any] = []

        # Load persisted selection
        saved_state = persistence.load_ui_state()
        last_col = saved_state.get("import_last_collection")
        if last_col and last_col in self.collections:
            self.selected_collection = last_col
        elif self.collections:
            self.selected_collection = self.collections[0]

    def register_refresh(self, fn: Any) -> None:
        self._refresh_callbacks.append(fn)

    def trigger_refresh(self) -> None:
        for fn in self._refresh_callbacks:
            try:
                fn()
            except Exception as exc:
                logger.debug("ImportTools refresh callback error: %s", exc)

    async def load_target_collection(self) -> Optional[Collection]:
        if not self.selected_collection:
            self.target_collection_obj = None
            self.available_storages = []
            return None
        filename = self.selected_collection
        try:
            col = await run.io_bound(persistence.load_collection, filename)
            if self.selected_collection != filename:
                return None  # another one was selected meanwhile; its own load shows it
            self.target_collection_obj = col
            self.available_storages = [s.name for s in col.storage_definitions]
            if self.default_storage_select is not None:
                opts = {"": "(Use File / Unassigned)"}
                for s in self.available_storages:
                    opts[s] = s
                self.default_storage_select.options = opts
                self.default_storage_select.update()
            return col
        except Exception as exc:
            logger.warning("Could not load target collection %s: %s", self.selected_collection, exc)
            self.target_collection_obj = None
            self.available_storages = []
            return None

    async def on_collection_change(self, e: Any) -> None:
        self.selected_collection = e.value
        persistence.save_ui_state({"import_last_collection": e.value})
        await self.load_target_collection()
        await self.refresh_dry_run()
        self.trigger_refresh()

    def refresh_collections(self) -> None:
        self.collections = persistence.list_collections()
        if self.collection_select is not None:
            self.collection_select.options = self.collections
            self.collection_select.update()

    async def create_new_collection(self, name: str) -> None:
        clean_name = (name or "").strip()
        if not clean_name:
            ui.notify("Collection name cannot be empty", type="warning")
            return
        try:
            filename = sanitize_collection_filename(f"{clean_name}.json")
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return

        if filename in self.collections:
            ui.notify("Collection already exists", type="negative")
            return

        try:
            await create_collection_from_ui(Collection(name=clean_name), filename)
        except FileExistsError:
            ui.notify("Collection already exists", type="negative")
            return
        self.refresh_collections()
        self.selected_collection = filename
        if self.collection_select is not None:
            self.collection_select.value = filename
            self.collection_select.update()
        await self.load_target_collection()
        ui.notify(f"Created collection: {clean_name}", type="positive")
        self.trigger_refresh()

    def _sync_pending_changes_mirror(self) -> None:
        """Keeps legacy self.pending_changes populated from session.get_committable_items()."""
        mirrored: List[PendingChange] = []
        for item in self.session.get_committable_items():
            api_card = ygo_service.get_card(item.card_id)
            if api_card is None:
                api_card = ApiCard(
                    id=item.card_id,
                    name=item.card_name or f"Card {item.card_id}",
                    type="Monster",
                    frameType="normal",
                    desc="",
                )
            mirrored.append(
                PendingChange(
                    api_card=api_card,
                    set_code=item.set_code,
                    rarity=item.rarity,
                    quantity=item.quantity,
                    condition=item.condition,
                    language=item.language,
                    first_edition=item.first_edition,
                    image_id=item.image_id,
                    source_row=item.source_line,
                    storage_location=item.storage_location,
                )
            )
        self.pending_changes = mirrored

    async def handle_upload(self, e: events.UploadEventArguments) -> None:
        ui.notify("Processing file...", type="info")
        content = None
        filename = "unknown"

        try:
            if hasattr(e, "file"):
                content = await e.file.read()
                filename = e.file.name
            elif hasattr(e, "content"):
                content = e.content.read()
                filename = e.name

            if asyncio.iscoroutine(content):
                content = await content

            if not content:
                raise ValueError("Empty file content")

            self.last_uploaded_content = content
            self.last_uploaded_filename = filename
            await self.stage_bytes(content, filename)
        except Exception as exc:
            logger.error("Upload Error: %s", exc)
            ui.notify(f"Error reading file: {exc}", type="negative")

    async def handle_paste_parse(self) -> None:
        text = (self.paste_text or "").strip()
        if not text:
            ui.notify("Paste CSV, JSON, YAML, or Cardmarket text first.", type="warning")
            return
        ext = ".txt"
        if self.selected_format == "csv":
            ext = ".csv"
        elif self.selected_format == "json_backup":
            ext = ".json" if text.startswith(("{", "[")) else ".yaml"
        elif self.selected_format == "scan_export":
            ext = ".json"
        content = text.encode("utf-8")
        self.last_uploaded_content = content
        self.last_uploaded_filename = f"pasted_import{ext}"
        await self.stage_bytes(content, self.last_uploaded_filename)

    async def process_json(self, content: bytes) -> None:
        """Backwards-compatible JSON staging entry point used by existing tests."""
        try:
            data = json.loads(content.decode("utf-8-sig"))
        except Exception as exc:
            ui.notify(f"Invalid JSON: {exc}", type="negative")
            return

        if not isinstance(data, dict) or "cards" not in data:
            ui.notify("Invalid JSON format: missing 'cards' list", type="negative")
            return

        await ygo_service.load_card_database()
        summary = self.session.stage_input(
            content,
            filename="backup.json",
            adapter_name="json_backup",
            target_collection=self.target_collection_obj,
            default_storage=self.default_storage or None,
        )
        self.stage_summary = summary
        self._sync_pending_changes_mirror()
        count = len(self.pending_changes)
        if count > 0:
            ui.notify(f"Parsed {count} entries from JSON.", type="positive")
        else:
            ui.notify("No valid entries found in JSON.", type="warning")

    async def stage_bytes(
        self,
        content: bytes,
        filename: str,
        *,
        column_map: Optional[Dict[str, str]] = None,
        preset: Optional[str] = None,
        delimiter: Optional[str] = None,
    ) -> None:
        self.last_commit_result = None
        self.acknowledge_unresolved = False

        await ygo_service.load_card_database()
        if self.target_collection_obj is None and self.selected_collection:
            await self.load_target_collection()

        adapter_arg = None if self.selected_format == "auto" else self.selected_format
        summary = await run.io_bound(
            lambda: self.session.stage_input(
                content,
                filename=filename,
                adapter_name=adapter_arg,
                target_collection=self.target_collection_obj,
                default_storage=self.default_storage or None,
                column_map=column_map,
                preset=preset,
                delimiter=delimiter,
            )
        )
        self.stage_summary = summary
        self.last_order = None
        self.order_meta = None
        if summary.source_format == "cardmarket" and purchase_import.is_cardmarket_order(content, filename):
            try:
                self.order_meta = await run.io_bound(purchase_import.order_meta_from_upload, content, filename)
            except Exception as exc:  # the rows were parsed; order data is best effort
                logger.warning("Could not read Cardmarket order data: %s", exc)
                self.order_meta = OrderMeta()
        self._sync_pending_changes_mirror()
        await self.refresh_dry_run()

        if summary.auto_matched_count > 0 or summary.needs_review_count > 0:
            ui.notify(
                f"Staged {summary.auto_matched_count} auto-matched, "
                f"{summary.needs_review_count} need review, "
                f"{summary.unparsed_count} unparsed ({summary.source_format}).",
                type="positive" if summary.unparsed_count == 0 else "info",
            )
        else:
            ui.notify("No valid entries found in import input.", type="warning")

        if self.review_panel is not None:
            self.review_panel.refresh()
        self.trigger_refresh()

    async def reparse_csv(self) -> None:
        if not self.last_uploaded_content:
            return
        await ygo_service.load_card_database()
        summary = await run.io_bound(
            lambda: self.session.reparse_with_mapping(
                dict(self.session.column_map),
                preset=self.session.csv_preset,
                delimiter=self.session.csv_delimiter,
                target_collection=self.target_collection_obj,
            )
        )
        self.stage_summary = summary
        self._sync_pending_changes_mirror()
        await self.refresh_dry_run()
        if self.review_panel is not None:
            self.review_panel.refresh()
        ui.notify(
            f"Re-parsed CSV: {summary.auto_matched_count} matched, "
            f"{summary.needs_review_count} need review, {summary.unparsed_count} unparsed.",
            type="info",
        )
        self.trigger_refresh()

    async def refresh_dry_run(self) -> Optional[ImportDryRunPreview]:
        self.session.mode = self.import_mode
        if self.target_collection_obj is None:
            if self.selected_collection:
                await self.load_target_collection()
        if self.target_collection_obj is None:
            self.dry_run_preview = None
            return None

        preview = await run.io_bound(
            lambda: self.session.dry_run_preview(
                self.target_collection_obj,
                mode=self.import_mode,
                storage_policy=self.session.storage_policy,
                storage_remap=self.session.storage_remap,
            )
        )
        self.dry_run_preview = preview
        self._refresh_purchase_preview()
        return preview

    @property
    def is_purchase_import(self) -> bool:
        return self.order_meta is not None

    @property
    def records_order(self) -> bool:
        """New-cards mode records the order only when cards are added (ADD mode)."""
        return self.is_purchase_import and (self.purchase_mode == "backfill" or self.import_mode == "ADD")

    def _order_for(self, items: List[Any], linked: Optional[set] = None, added: bool = True):
        return purchase_import.build_order(
            self.order_meta or OrderMeta(), items, self.selected_collection,
            linked=linked, added=added, filename=self.last_uploaded_filename,
        )

    def _refresh_purchase_preview(self) -> None:
        self.duplicate_order = None
        self.backfill_plan = None
        if not self.is_purchase_import:
            return
        items = self.session.get_committable_items()
        data, fingerprint = self._order_for(items)
        self.duplicate_order = purchases_service.find_duplicate("cardmarket", data.external_order_id, fingerprint)
        if self.purchase_mode == "backfill" and self.target_collection_obj is not None:
            self.backfill_plan = purchase_import.plan_backfill(
                self.target_collection_obj, items, self.order_meta.order_date if self.order_meta else None,
                overwrite=self.backfill_overwrite,
            )

    async def set_order_field(self, name: str, value: Any) -> None:
        """Edit the order header parsed from the export before committing (R1-09)."""
        if self.order_meta is None:
            return
        if name in ("shipping", "fees", "total"):
            try:
                value = None if value in (None, "") else round(float(str(value).replace(",", ".")), 2)
            except ValueError:
                ui.notify(f"{name.title()} must be a number", type="warning")
                return
            if value is not None and value < 0:
                ui.notify(f"{name.title()} cannot be negative", type="warning")
                return
        elif name == "order_date":
            value = (value or "").strip() or None
            if value:
                try:
                    value = date.fromisoformat(value).isoformat()
                except ValueError:
                    ui.notify("Order date must be YYYY-MM-DD", type="warning")
                    return
        else:
            value = (value or "").strip() or None
        if getattr(self.order_meta, name) == value:
            return
        setattr(self.order_meta, name, value)
        await self.refresh_dry_run()
        self.trigger_refresh()

    async def set_backfill_overwrite(self, value: bool) -> None:
        self.backfill_overwrite = bool(value)
        await self.refresh_dry_run()
        self.trigger_refresh()

    async def set_purchase_mode(self, mode: str) -> None:
        if mode not in purchase_import.MODES:
            return
        self.purchase_mode = mode
        await self.refresh_dry_run()
        self.trigger_refresh()

    def _record_order(self, items: List[Any], linked: Optional[set], added: bool = True) -> PurchaseOrder:
        data, fingerprint = self._order_for(items, linked, added)
        order = purchases_service.create_order(data, source="cardmarket-import", import_fingerprint=fingerprint)
        points = purchase_import.price_points(order)
        if points:
            pricing_service.history.add_points(points, summary=f"Purchase prices from order {order.external_order_id or order.id}")
        return order

    async def commit_backfill(self) -> None:
        """Backfill mode: fill purchase price/date on existing entries, record the order and price points."""
        if not self.selected_collection:
            ui.notify("Please select a target collection first.", type="warning")
            return
        target_file = self.selected_collection  # the user may pick another one while this runs
        target_col = await run.io_bound(persistence.load_collection, target_file)
        if self.selected_collection != target_file:
            ui.notify("Another collection was selected; nothing was changed.", type="warning")
            return
        self.target_collection_obj = target_col
        self._refresh_purchase_preview()
        if self.duplicate_order is not None:
            ui.notify("This order was already imported.", type="warning")
            return
        items = list(self.session.get_committable_items())
        plan = self.backfill_plan
        if plan is None or not plan.matched_items:
            ui.notify("None of the order's cards are in this collection.", type="warning")
            return
        order_date = self.order_meta.order_date if self.order_meta else None
        if not order_date:
            ui.notify("Enter the order date first: Backfill writes it as the purchase date.", type="warning")
            return
        matched = [items[i] for i in plan.matched_items]
        overwrite = self.backfill_overwrite

        def run_backfill() -> PurchaseOrder:
            with audit.batch("Cardmarket purchase backfill", source="import"):
                changed = purchase_import.apply_backfill(target_col, matched, order_date, overwrite=overwrite)
                if changed:
                    persistence.save_collection(target_col, target_file)
                return self._record_order(items, set(plan.matched_items), added=False)

        try:
            order = await audit_io_bound(run_backfill)
        except DuplicateOrderError:
            ui.notify("This order was already imported.", type="warning")
            return
        except SaveConflictError:
            ui.notify("The collection changed elsewhere; nothing was saved. Reload it and try again.", type="warning")
            return
        except ValueError as exc:
            ui.notify(f"Could not save: {exc}", type="negative")
            return
        self.last_order = order
        self.session.auto_matched = []
        self.session.resolved_from_review = {}
        self._sync_pending_changes_mirror()
        await self.load_target_collection()
        await self.refresh_dry_run()
        ui.notify(
            f"Backfilled purchase data on {plan.entries_changed} entr{'y' if plan.entries_changed == 1 else 'ies'}; "
            f"{plan.skipped} item(s) not in the collection were skipped. Order recorded.",
            type="positive",
        )
        self.trigger_refresh()

    async def handle_review_resolved(self, resolutions: List[ReviewResolution]) -> None:
        self.session.on_review_resolved(resolutions)
        self._sync_pending_changes_mirror()
        await self.refresh_dry_run()
        self.trigger_refresh()

    async def handle_review_undone(self, resolutions: List[ReviewResolution]) -> None:
        self.session.on_review_undone(resolutions)
        self._sync_pending_changes_mirror()
        await self.refresh_dry_run()
        self.trigger_refresh()

    async def commit_import(self) -> None:
        if self.is_purchase_import and self.purchase_mode == "backfill":
            await self.commit_backfill()
            return
        if not self.selected_collection:
            ui.notify("Please select a target collection first.", type="warning")
            return
        if self.records_order:
            self._refresh_purchase_preview()
            if self.duplicate_order is not None:
                ui.notify("This order was already imported; nothing was added.", type="warning")
                return
            order_date = self.order_meta.order_date if self.order_meta else None
            for item in self.session.get_committable_items():
                if order_date and not item.purchase_date:
                    item.purchase_date = order_date

        target_file = self.selected_collection  # the user may pick another one while this runs
        import_mode = self.import_mode
        target_col = await run.io_bound(persistence.load_collection, target_file)
        if self.selected_collection != target_file:
            ui.notify("Another collection was selected; nothing was imported.", type="warning")
            return
        self.target_collection_obj = target_col
        before_import = stack_rows(target_col)

        # Capture committable items before commit clears staged buckets (R1-01)
        committable_before = list(self.session.get_committable_items())

        commit_res = await run.io_bound(
            lambda: self.session.commit(
                target_col,
                mode=import_mode,
                storage_policy=self.session.storage_policy,
                storage_remap=self.session.storage_remap,
                acknowledge_unresolved=self.acknowledge_unresolved,
                collection_filename=target_file,
            )
        )
        self.last_commit_result = commit_res

        if not commit_res.committed:
            ui.notify(commit_res.message or "Import was not committed.", type="warning")
            self.trigger_refresh()
            return

        # What exactly this import did, without changes others made meanwhile (merged by the save).
        records = change_records(before_import, stack_rows(target_col))
        imported_state = collection_snapshot(target_col)

        records_order = self.records_order
        operation = "Cardmarket purchase import" if records_order else "Collection import"
        with audit.batch(operation, source="import"):
            try:
                await save_collection_from_ui(target_col, target_file)
            except Exception as exc:
                # Not saved: drop the commit's undo snapshot and put its items back
                # in the staging area, so "Undo import" never rolls back a change
                # that was not saved (#600). No order is recorded either.
                self.session.undo_last_commit()
                self.trigger_refresh()
                if isinstance(exc, SaveConflictError):
                    return  # the conflict dialog explains it
                logger.error("Import save rejected for %r: %s", target_file, exc)
                ui.notify(f"Could not save collection: {error_text(exc)}", type="negative")
                return
            # Saved: only now record the order (same audited operation). A failure here
            # must not roll back the saved cards; the import stays undoable.
            if records_order:
                try:
                    self.last_order = await audit_io_bound(self._record_order, committable_before, None)
                    if commit_res.snapshot_id:
                        self._orders_by_snapshot[commit_res.snapshot_id] = self.last_order.id
                except DuplicateOrderError:
                    ui.notify("Cards added; the order itself was already recorded.", type="warning")
                except Exception as exc:
                    logger.error("Recording purchase order failed after import: %s", exc)
                    ui.notify(f"Cards added, but the order could not be recorded: {error_text(exc)}",
                              type="warning")

        # Log batch change to ChangelogManager
        change_id = None
        try:
            if records:
                change_id = changelog_manager.log_batch_change(
                    target_file,
                    f"Import ({import_mode}) via {self.session.source_format or 'import'}",
                    records,
                )
        except Exception as exc:
            logger.warning("Failed to record import changelog entry: %s", exc)
        if commit_res.snapshot_id:
            self._saved_imports()[commit_res.snapshot_id] = (imported_state, change_id)

        self._sync_pending_changes_mirror()
        await self.load_target_collection()
        await self.refresh_dry_run()
        ui.notify(commit_res.message, type="positive")
        self.trigger_refresh()

    def _saved_imports(self) -> Dict[str, Any]:
        """Per committed import: the collection right after it, and its changelog id."""
        if not hasattr(self, "_imports_by_snapshot"):
            self._imports_by_snapshot: Dict[str, Any] = {}
        return self._imports_by_snapshot

    async def undo_last_import(self) -> None:
        if not self.session.can_undo():
            ui.notify("No committed import to undo.", type="info")
            return

        undo_res = await run.io_bound(self.session.undo_last_commit)
        if not undo_res.undone or undo_res.restored_collection is None:
            ui.notify(undo_res.message or "Undo failed.", type="warning")
            return

        target_file = undo_res.filename or self.selected_collection
        if not target_file:
            ui.notify("No target collection file for undo.", type="negative")
            return

        imported_state, change_id = self._saved_imports().get(undo_res.snapshot_id or "", (None, None))
        already_undone = False  # with Undo Last on another page: the cards are gone, the order is still active
        if change_id is not None:
            history = await run.io_bound(changelog_manager.load_history, target_file)
            already_undone = not any(change.get("id") == change_id for change in history)
        if imported_state is not None:
            # Save as "this import taken back": cards changed since the import by
            # someone else are merged and kept, not reset to the state before it.
            persistence.set_base(undo_res.restored_collection, target_file, imported_state)

        orders_by_snapshot = getattr(self, "_orders_by_snapshot", {})
        order_id = orders_by_snapshot.get(undo_res.snapshot_id or "")
        with audit.batch("Undo collection import", source="import"):
            try:
                if not already_undone:
                    await save_collection_from_ui(
                        undo_res.restored_collection, target_file,
                        after_save=lambda: change_id is not None and changelog_manager.undo_change(target_file, change_id))
            except Exception as exc:
                # Not saved: keep the import undoable and the staging area as it was (#600);
                # its order stays active.
                self.session.cancel_last_undo()
                logger.error("Undo save failed: %s", exc)
                ui.notify(f"Undo failed: {error_text(exc)}", type="negative")
                self.trigger_refresh()
                return
            # Saved: only now mark the order undone (D3) in the same audited operation. The
            # order stays for the record but no longer owns cards, so deleting it later can
            # never remove cards twice, and it can be imported again.
            if order_id:
                orders_by_snapshot.pop(undo_res.snapshot_id or "", None)
                try:
                    await audit_io_bound(purchases_service.mark_undone, order_id)
                    await audit_io_bound(pricing_service.history.remove_order_points, order_id,
                                         reason="Import undone")
                except Exception as exc:
                    logger.error("Marking order %s undone failed: %s", order_id, exc)
                    ui.notify(f"Import undone, but the order could not be marked undone: {error_text(exc)}. "
                              "Open Purchases and delete it with 'keep cards'.", type="warning")
        self._saved_imports().pop(undo_res.snapshot_id or "", None)
        await self.load_target_collection()
        await self.refresh_dry_run()
        ui.notify("The cards were already taken back with Undo Last; the import is staged again." if already_undone
                  else undo_res.message, type="positive")
        self.trigger_refresh()

    def download_unparsed_report(self) -> None:
        if not self.session.unparsed_lines:
            return
        lines = ["Row | Source Line | Reason"]
        for row in self.session.unparsed_lines:
            idx_str = str(row.row_index) if row.row_index is not None else "-"
            lines.append(f"{idx_str} | {row.source_line} | {row.reason}")
        ui.download("\n".join(lines).encode("utf-8"), "import_unparsed_rows.txt")


class MergeController:
    """Collection Merge controller wired directly through metadata-preserving CollectionMerger."""

    def __init__(self) -> None:
        self.collections: List[str] = []
        self.coll_a: Optional[str] = None
        self.coll_b: Optional[str] = None
        self.new_name: str = ""
        self.storage_conflict_policy: str = MergeStorageConflictPolicy.KEEP_A.value
        self.purchase_price_policy: str = PurchasePriceMergePolicy.WEIGHTED_AVERAGE.value
        self.refresh_collections()

    def refresh_collections(self) -> None:
        self.collections = persistence.list_collections()

    async def handle_merge(self) -> None:
        if not self.coll_a or not self.coll_b:
            ui.notify("Please select two collections.", type="warning")
            return
        if self.coll_a == self.coll_b:
            ui.notify("Cannot merge a collection into itself.", type="warning")
            return
        clean_name = (self.new_name or "").strip()
        if not clean_name:
            ui.notify("Enter a new collection name.", type="warning")
            return

        try:
            new_filename = sanitize_collection_filename(f"{clean_name}.json")
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return

        if new_filename in self.collections:
            ui.notify("Collection already exists.", type="negative")
            return

        ui.notify("Merging collections (preserving all metadata)...", type="info")
        try:
            coll_a_obj, coll_b_obj = await asyncio.gather(
                run.io_bound(persistence.load_collection, self.coll_a),
                run.io_bound(persistence.load_collection, self.coll_b),
            )
            s_policy = MergeStorageConflictPolicy(self.storage_conflict_policy)
            p_policy = PurchasePriceMergePolicy(self.purchase_price_policy)

            merged = await run.io_bound(
                lambda: CollectionMerger.merge(
                    coll_a_obj,
                    coll_b_obj,
                    name=clean_name,
                    storage_conflict_policy=s_policy,
                    purchase_price_policy=p_policy,
                )
            )
            with audit.batch("Collection merge", source="import"):
                await create_collection_from_ui(merged, new_filename)
            ui.notify(
                f"Merged into '{clean_name}' ({len(merged.cards)} unique cards, "
                f"{len(merged.storage_definitions)} storages preserved).",
                type="positive",
            )
            self.refresh_collections()
            self.new_name = ""
        except FileExistsError:
            ui.notify("Collection already exists.", type="negative")
        except Exception as exc:
            logger.error("Merge error: %s", exc)
            ui.notify(f"Merge failed: {error_text(exc)}", type="negative")


def import_tools_page() -> None:
    controller = UnifiedImportController()
    merge_controller = MergeController()

    with ui.column().classes("w-full q-pa-md gap-5"):
        page_header(
            "Import Tools",
            "Import CSV spreadsheets, Cardmarket exports, JSON/YAML backups, Scan sessions, or Merge collections with zero metadata loss.",
        )

        # Metadata preservation guarantee banner (matches approved UX spec)
        with ui.card().classes("w-full p-3 bg-gray-900 border border-purple-800/60"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                with ui.column().classes("gap-0"):
                    ui.label("Metadata Preservation Guarantee").classes("text-sm font-bold text-white")
                    ui.label(
                        "Storage, alt-art image ID, 1st Edition, language, condition, purchase price, and purchase date are preserved across every import and merge."
                    ).classes("text-xs text-gray-400")
                with ui.row().classes("gap-1 flex-wrap"):
                    for badge_txt in ("Storage ✓", "Alt-Art ID ✓", "1st Ed ✓", "Lang & Cond ✓", "Purchase Price ✓"):
                        ui.badge(badge_txt, color="positive").props("outline").classes("text-xs px-2")

        with ui.tabs().classes("w-full text-white") as main_tabs:
            tab_import = ui.tab("Import Files & Text", icon="upload_file")
            tab_merge = ui.tab("Merge Collections", icon="merge_type")

        with ui.tab_panels(main_tabs, value=tab_import).classes("w-full bg-transparent"):
            # ==================================================================
            # TAB 1: GUIDED 3-STEP IMPORT WORKFLOW
            # ==================================================================
            with ui.tab_panel(tab_import).classes("p-0 flex flex-col gap-5"):
                # --- STEP 1: SOURCE & FORMAT ---
                with ui.card().classes("w-full p-5 bg-gray-900 border border-gray-700"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap mb-3"):
                        with ui.row().classes("items-center gap-2"):
                            ui.badge("1", color="purple").classes("text-xs font-bold px-2")
                            ui.label("Step 1 — Source, Target & Format").classes("text-base font-bold text-white")

                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            controller.collection_select = ui.select(
                                options=controller.collections,
                                label="Target Collection",
                                value=controller.selected_collection,
                                on_change=controller.on_collection_change,
                            ).classes("w-56").props("dark dense outlined")

                            def open_new_col_dialog() -> None:
                                with ui.dialog() as d, ui.card().classes("bg-gray-900 border border-gray-700 p-4"):
                                    ui.label("New Collection").classes("text-h6 text-white")
                                    name_in = ui.input(placeholder="Collection name").props("dark autofocus outlined")

                                    async def create() -> None:
                                        await controller.create_new_collection(name_in.value or "")
                                        merge_controller.refresh_collections()
                                        d.close()

                                    ui.button("Create", on_click=create).props("color=purple unelevated")
                                d.open()

                            ui.button(icon="add", on_click=open_new_col_dialog).props("flat round dense color=purple-3").tooltip(
                                "Create new target collection"
                            )

                            controller.default_storage_select = ui.select(
                                options={"": "(Use File / Unassigned)"},
                                label="Default Storage",
                                value=controller.default_storage,
                                on_change=lambda e: setattr(controller, "default_storage", e.value or ""),
                            ).classes("w-52").props("dark dense outlined")

                    # Mode & Format row
                    with ui.row().classes("w-full items-center justify-between gap-4 flex-wrap mb-3"):
                        with ui.column().classes("gap-1"):
                            ui.label("Source Format").classes("text-xs uppercase text-gray-400 font-bold")
                            ui.toggle(
                                FORMAT_OPTIONS,
                                value=controller.selected_format,
                                on_change=lambda e: setattr(controller, "selected_format", e.value),
                            ).props("dark dense no-caps toggle-color=purple")

                        with ui.column().classes("gap-1"):
                            ui.label("Merge Mode").classes("text-xs uppercase text-gray-400 font-bold")

                            async def on_mode_change(e: Any) -> None:
                                controller.import_mode = e.value
                                await controller.refresh_dry_run()
                                controller.trigger_refresh()

                            ui.toggle(
                                MODE_OPTIONS,
                                value=controller.import_mode,
                                on_change=on_mode_change,
                            ).props("dark dense no-caps toggle-color=purple")

                    @ui.refreshable
                    def render_mode_warning() -> None:
                        if controller.import_mode == "SUBTRACT":
                            with ui.card().classes("w-full p-3 bg-red-950/60 border border-red-500/70 mb-3"):
                                ui.label(
                                    "Subtract Mode Active — Verified matching cards will be REMOVED from the target collection (one-click Undo Import remains available)."
                                ).classes("text-xs font-bold text-red-200")
                        elif controller.import_mode == "REPLACE":
                            with ui.card().classes("w-full p-3 bg-amber-950/60 border border-amber-500/70 mb-3"):
                                ui.label(
                                    "Replace Mode Active — Target collection cards will be REPLACED with this import (one-click Undo Import remains available)."
                                ).classes("text-xs font-bold text-amber-200")

                    render_mode_warning()
                    controller.register_refresh(render_mode_warning.refresh)

                    # File upload & Paste tabs
                    with ui.tabs().classes("w-full text-gray-200") as src_tabs:
                        up_tab = ui.tab("Upload File", icon="cloud_upload")
                        paste_tab = ui.tab("Paste Text", icon="content_paste")

                    with ui.tab_panels(src_tabs, value=up_tab).classes("w-full bg-transparent"):
                        with ui.tab_panel(up_tab).classes("p-0 pt-2"):
                            ui.upload(
                                label="Drop CSV, TSV, Cardmarket PDF/TXT, JSON, or YAML file here",
                                auto_upload=True,
                                on_upload=controller.handle_upload,
                            ).props('dark accept=".csv,.tsv,.json,.yaml,.yml,.pdf,.txt"').classes("w-full")

                        with ui.tab_panel(paste_tab).classes("p-0 pt-2 flex flex-col gap-2"):
                            ui.textarea(
                                label="Paste CSV rows, Cardmarket order text, JSON, or YAML",
                                placeholder="Name,Set Code,Rarity,Quantity,Condition,Language,First Edition,Purchase Price,Storage",
                                on_change=lambda e: setattr(controller, "paste_text", e.value or ""),
                            ).props("dark outlined rows=5").classes("w-full font-mono text-xs")
                            with ui.row().classes("w-full justify-end"):
                                ui.button(
                                    "Parse Pasted Data",
                                    icon="play_arrow",
                                    on_click=controller.handle_paste_parse,
                                ).props("color=purple unelevated")

                    # Interactive CSV Column Mapper (shown when CSV is staged)
                    @ui.refreshable
                    def render_csv_mapper() -> None:
                        preview = controller.session.csv_preview
                        if preview is None or not preview.headers:
                            return
                        with ui.card().classes("w-full p-4 mt-4 bg-gray-950 border border-purple-700/50"):
                            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap mb-2"):
                                with ui.column().classes("gap-0"):
                                    ui.label("CSV Column Mapper").classes("text-sm font-bold text-white")
                                    ui.label(
                                        f"Detected delimiter: {preview.delimiter!r} · Preset: {preview.detected_preset} · {preview.total_rows} data row(s)"
                                    ).classes("text-xs text-gray-400")
                                with ui.row().classes("items-center gap-2"):
                                    def _on_preset_change(e: Any) -> None:
                                        controller.session.apply_csv_preset(e.value)
                                        render_csv_mapper.refresh()

                                    ui.select(
                                        options=list(CSV_PRESETS.keys()),
                                        label="Preset",
                                        value=controller.session.csv_preset or preview.detected_preset,
                                        on_change=_on_preset_change,
                                    ).props("dark dense outlined").classes("w-40")
                                    ui.button(
                                        "Re-parse with Mapping",
                                        icon="refresh",
                                        on_click=controller.reparse_csv,
                                    ).props("color=purple unelevated dense")

                            header_opts = {"": "-- Ignore --"}
                            for h in preview.headers:
                                header_opts[h] = h

                            with ui.grid().classes("grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-2 w-full mt-2"):
                                for field_key, field_label in CSV_MAPPABLE_FIELDS[:9]:
                                    current_val = controller.session.column_map.get(field_key, "")

                                    def _on_map_change(e: Any, fk: str = field_key) -> None:
                                        if e.value:
                                            controller.session.column_map[fk] = e.value
                                        else:
                                            controller.session.column_map.pop(fk, None)

                                    ui.select(
                                        options=header_opts,
                                        label=field_label,
                                        value=current_val,
                                        on_change=_on_map_change,
                                    ).props("dark dense outlined").classes("w-full")

                            if preview.sample_rows:
                                with ui.expansion("Preview Sample CSV Rows", icon="table_view").classes(
                                    "w-full mt-2 text-xs text-gray-300"
                                ):
                                    cols = [{"name": h, "label": h, "field": h, "align": "left"} for h in preview.headers]
                                    ui.table(columns=cols, rows=preview.sample_rows).props("dark dense flat").classes("w-full")

                    render_csv_mapper()
                    controller.register_refresh(render_csv_mapper.refresh)

                # --- STEP 2: PREVIEW & UNIFIED UNCERTAINTY REVIEW ---
                with ui.card().classes("w-full p-5 bg-gray-900 border border-gray-700"):
                    with ui.row().classes("items-center gap-2 mb-3"):
                        ui.badge("2", color="purple").classes("text-xs font-bold px-2")
                        ui.label("Step 2 — Preview, Unparsed Diagnostics & Unified Review Queue").classes(
                            "text-base font-bold text-white"
                        )

                    @ui.refreshable
                    def render_step2_summary() -> None:
                        auto_cnt = len(controller.session.auto_matched) + len(controller.session.resolved_from_review)
                        pending_cnt = len(controller.session.get_pending_review_items())
                        unparsed_cnt = len(controller.session.unparsed_lines)
                        warn_cnt = len(controller.session.warnings)

                        # KPI Chips
                        with ui.row().classes("w-full gap-3 flex-wrap mb-3"):
                            with ui.card().classes("p-3 bg-gray-950 border border-green-700/60 min-w-[150px]"):
                                ui.label("Auto-Matched / Ready").classes("text-xs text-gray-400")
                                ui.label(str(auto_cnt)).classes("text-2xl font-bold text-green-400")

                            with ui.card().classes("p-3 bg-gray-950 border border-amber-600/60 min-w-[150px]"):
                                ui.label("Needs Review").classes("text-xs text-gray-400")
                                ui.label(str(pending_cnt)).classes("text-2xl font-bold text-amber-300")

                            with ui.card().classes("p-3 bg-gray-950 border border-red-700/60 min-w-[170px]"):
                                ui.label("Warnings / Unparsed").classes("text-xs text-gray-400")
                                ui.label(f"{unparsed_cnt + warn_cnt}").classes("text-2xl font-bold text-red-400")

                        # Missing Storage Resolver
                        if controller.session.missing_storages:
                            with ui.card().classes("w-full p-3 mb-3 bg-amber-950/40 border border-amber-600/60"):
                                ui.label(
                                    f"Missing Storage Locations: {', '.join(controller.session.missing_storages)}"
                                ).classes("text-sm font-bold text-amber-200 mb-2")

                                async def on_policy_change(e: Any) -> None:
                                    controller.session.storage_policy = StorageConflictPolicy(e.value)
                                    await controller.refresh_dry_run()
                                    controller.trigger_refresh()

                                ui.select(
                                    options=STORAGE_POLICY_OPTIONS,
                                    label="Missing Storage Policy",
                                    value=controller.session.storage_policy.value,
                                    on_change=on_policy_change,
                                ).props("dark dense outlined").classes("w-72")

                                if controller.session.storage_policy == StorageConflictPolicy.REMAP:
                                    remap_opts = {"": "(Unassigned)"}
                                    for s in controller.available_storages:
                                        remap_opts[s] = s
                                    with ui.row().classes("w-full gap-3 flex-wrap mt-2"):
                                        for m_loc in controller.session.missing_storages:
                                            async def _set_remap(e: Any, loc: str = m_loc) -> None:
                                                controller.session.storage_remap[loc] = e.value or None
                                                await controller.refresh_dry_run()
                                                controller.trigger_refresh()

                                            ui.select(
                                                options=remap_opts,
                                                label=f"Remap '{m_loc}' →",
                                                value=controller.session.storage_remap.get(m_loc) or "",
                                                on_change=_set_remap,
                                            ).props("dark dense outlined").classes("w-56")

                        # Expandable Warnings & Unparsed Lines (zero silent drops)
                        if unparsed_cnt > 0 or warn_cnt > 0:
                            with ui.expansion(
                                f"Warnings & Unparsed Lines ({unparsed_cnt} unparsed, {warn_cnt} warnings)",
                                icon="report_problem",
                                value=(unparsed_cnt > 0),
                            ).classes("w-full mb-3 bg-gray-950 border border-red-800/50 rounded"):
                                with ui.column().classes("w-full p-3 gap-2"):
                                    for w in controller.session.warnings:
                                        ui.label(f"Warning: {w}").classes("text-xs text-amber-300")
                                    if controller.session.unparsed_lines:
                                        rows_data = [
                                            {
                                                "row": str(r.row_index) if r.row_index is not None else "-",
                                                "source_line": r.source_line,
                                                "reason": r.reason,
                                            }
                                            for r in controller.session.unparsed_lines
                                        ]
                                        cols = [
                                            {"name": "row", "label": "Row", "field": "row", "align": "left"},
                                            {"name": "source_line", "label": "Raw Source Line", "field": "source_line", "align": "left"},
                                            {"name": "reason", "label": "Reason", "field": "reason", "align": "left"},
                                        ]
                                        ui.table(columns=cols, rows=rows_data).props("dark dense flat").classes("w-full")
                                        ui.button(
                                            "Download Unparsed Report",
                                            icon="download",
                                            on_click=controller.download_unparsed_report,
                                        ).props("flat dense color=negative")

                    render_step2_summary()
                    controller.register_refresh(render_step2_summary.refresh)

                    # Embedded Shared UncertaintyReviewPanel (source="import")
                    ui.separator().classes("my-2")
                    controller.review_panel = UncertaintyReviewPanel(
                        controller.review_queue,
                        on_resolve=controller.handle_review_resolved,
                        on_undo_resolutions=controller.handle_review_undone,
                        source_filter="import",
                        panel_id="import-uncertainty-review-panel",
                    )
                    controller.review_panel.build()

                # --- STEP 3: DRY-RUN PREVIEW, COMMIT & UNDO ---
                with ui.card().classes("w-full p-5 bg-gray-900 border border-gray-700"):
                    with ui.row().classes("items-center gap-2 mb-3"):
                        ui.badge("3", color="purple").classes("text-xs font-bold px-2")
                        ui.label("Step 3 — Dry-Run Merge Preview, Commit & Undo").classes(
                            "text-base font-bold text-white"
                        )

                    @ui.refreshable
                    def render_step3_commit() -> None:
                        preview = controller.dry_run_preview
                        pending_cnt = len(controller.session.get_pending_review_items())
                        backfill = controller.is_purchase_import and controller.purchase_mode == "backfill"

                        if controller.is_purchase_import:
                            render_purchase_panel()

                        if preview is not None and not backfill:
                            with ui.row().classes("w-full gap-4 flex-wrap mb-3"):
                                with ui.card().classes("p-3 bg-gray-950 border border-gray-700"):
                                    ui.label("Mode").classes("text-xs text-gray-400")
                                    ui.label(preview.mode).classes("text-base font-bold text-purple-300")
                                with ui.card().classes("p-3 bg-gray-950 border border-gray-700"):
                                    ui.label("Items to Commit").classes("text-xs text-gray-400")
                                    ui.label(str(preview.items_to_commit)).classes("text-base font-bold text-white")
                                with ui.card().classes("p-3 bg-gray-950 border border-gray-700"):
                                    ui.label("Collection Cards (Before → After)").classes("text-xs text-gray-400")
                                    ui.label(
                                        f"{preview.before_card_count} → {preview.after_card_count} ({preview.total_quantity_delta:+d})"
                                    ).classes("text-base font-bold text-green-400")
                                if preview.created_storages:
                                    with ui.card().classes("p-3 bg-gray-950 border border-gray-700"):
                                        ui.label("Storages to Create").classes("text-xs text-gray-400")
                                        ui.label(", ".join(preview.created_storages)).classes("text-sm text-blue-300")

                        if pending_cnt > 0:
                            with ui.card().classes("w-full p-3 mb-3 bg-amber-950/50 border border-amber-500/70"):
                                ui.label(
                                    f"{pending_cnt} uncertain item(s) remain in the Review Queue. Unresolved rarities/printings are NEVER guessed."
                                ).classes("text-xs font-bold text-amber-200")
                                ui.checkbox(
                                    f"Acknowledge & commit only resolved items (keep {pending_cnt} unresolved item(s) parked in Review Queue)",
                                    value=controller.acknowledge_unresolved,
                                    on_change=lambda e: (
                                        setattr(controller, "acknowledge_unresolved", bool(e.value)),
                                        render_step3_commit.refresh(),
                                    ),
                                ).props("dark dense").classes("text-xs text-amber-100 mt-1")

                        if controller.last_commit_result and controller.last_commit_result.committed:
                            res = controller.last_commit_result
                            with ui.card().classes("w-full p-3 mb-3 bg-green-950/50 border border-green-600/60"):
                                ui.label(res.message).classes("text-sm font-bold text-green-300")
                                if res.unresolved_kept_in_queue > 0:
                                    ui.label(
                                        f"{res.unresolved_kept_in_queue} unresolved item(s) remain safely queued in Review Queue."
                                    ).classes("text-xs text-amber-200")

                        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                            undo_btn = ui.button(
                                "Undo Import",
                                icon="undo",
                                on_click=controller.undo_last_import,
                            ).props("outline color=warning")
                            if not controller.session.can_undo():
                                undo_btn.disable()
                            elif controller.session.last_undo_description():
                                undo_btn.tooltip(f"Rollback: {controller.session.last_undo_description()}")

                            can_click_commit = (
                                preview is not None
                                and not preview.aborted
                                and preview.items_to_commit > 0
                                and (pending_cnt == 0 or controller.acknowledge_unresolved)
                            )
                            label = f"Commit Import ({preview.items_to_commit if preview else 0} items)"
                            if controller.records_order and controller.duplicate_order is not None:
                                can_click_commit = False
                            if backfill:
                                plan = controller.backfill_plan
                                changed = plan.entries_changed if plan else 0
                                can_click_commit = (bool(plan and plan.matched_items) and controller.duplicate_order is None
                                                    and bool(controller.order_meta and controller.order_meta.order_date))
                                label = f"Backfill Prices ({changed} entr{'y' if changed == 1 else 'ies'})"
                            commit_btn = ui.button(
                                label,
                                icon="check_circle",
                                on_click=controller.commit_import,
                            ).props("color=positive unelevated").classes("px-6 font-bold")
                            if not can_click_commit:
                                commit_btn.disable()

                    def render_purchase_panel() -> None:
                        meta = controller.order_meta
                        items = controller.session.get_committable_items()
                        with ui.card().classes("w-full p-3 mb-3 bg-gray-950 border border-purple-700/60").props(
                            'data-testid="purchase-import-panel"'
                        ):
                            ui.label("Cardmarket purchase export").classes("text-sm font-bold text-white")
                            ui.label("Check the order details read from the export; edit them if needed.").classes(
                                "text-xs text-gray-400")
                            with ui.row().classes("w-full gap-2 flex-wrap mt-1"):
                                def money(v):
                                    return "" if v is None else f"{v:.2f}"
                                for field_name, label_text, value, width in (
                                    ("order_id", "Order number", meta.order_id or "", "w-[150px]"),
                                    ("seller", "Seller", meta.seller or "", "w-[180px]"),
                                    ("order_date", "Order date (YYYY-MM-DD)", meta.order_date or "", "w-[190px]"),
                                    ("shipping", f"Shipping ({meta.currency})", money(meta.shipping), "w-[120px]"),
                                    ("fees", f"Fees ({meta.currency})", money(meta.fees), "w-[110px]"),
                                    ("total", f"Total ({meta.currency})", money(meta.total), "w-[120px]"),
                                ):
                                    box = ui.input(label_text, value=value).props(
                                        f'dark outlined dense data-testid="order-{field_name}"').classes(width)
                                    for event in ("blur", "keydown.enter"):
                                        box.on(event, lambda _e, f=field_name, b=box: controller.set_order_field(f, b.value))
                            ui.toggle(
                                purchase_import.MODES,
                                value=controller.purchase_mode,
                                on_change=lambda e: controller.set_purchase_mode(e.value),
                            ).props("dense no-caps toggle-color=purple").classes("mt-2")
                            if controller.duplicate_order is not None:
                                dup = controller.duplicate_order
                                ui.label(
                                    f"Already imported: this order was recorded on {dup.created_at[:10]}. "
                                    "Importing it again is blocked; open Purchases to review it."
                                ).classes("text-xs font-bold text-amber-300 mt-2").props('role="alert"')
                            if controller.purchase_mode == "new_cards":
                                note = (
                                    f"Adds the {len(items)} card line(s) to the collection as usual, records one purchase "
                                    "order linked to them, sets the purchase date to the order date and records each "
                                    "card's price as a 'cardmarket-purchase' price point."
                                )
                                if controller.import_mode != "ADD":
                                    note = "The order is only recorded in Add mode; with this mode only the collection changes."
                                ui.label(note).classes("text-xs text-gray-400 mt-2")
                                return
                            ui.label(
                                "Only empty purchase prices and dates are filled, and the order is recorded. Quantities, "
                                "storage and every other field stay as they are; cards not in the collection are skipped."
                            ).classes("text-xs text-gray-400 mt-2")
                            ui.checkbox(
                                "Overwrite existing purchase data",
                                value=controller.backfill_overwrite,
                                on_change=lambda e: controller.set_backfill_overwrite(e.value),
                            ).props("dark dense").classes("text-xs text-amber-100")
                            if not meta.order_date:
                                ui.label("Enter the order date: Backfill needs it as the purchase date.").classes(
                                    "text-xs font-bold text-amber-300").props('role="alert"')
                            plan = controller.backfill_plan
                            if plan is None:
                                ui.label("Select a target collection to see the changes.").classes("text-xs text-amber-200")
                                return
                            rows = []
                            for row in plan.rows:
                                if not row["matched"]:
                                    rows.append({"card": row["card"], "printing": f"{row['set_code']} · {row['condition']}",
                                                 "price": "—", "date": "—", "status": "Not in collection: skipped"})
                                    continue
                                for change in row["entries"]:
                                    old_p = change["old_price"] or 0
                                    price_text = (f"{old_p:.2f} → {change['new_price'] or 0:.2f}" if change["price_changes"]
                                                  else f"{old_p:.2f} (kept)")
                                    date_text = (f"{change['old_date'] or '—'} → {change['new_date'] or '—'}"
                                                 if change["date_changes"] else f"{change['old_date'] or '—'} (kept)")
                                    status_text = ("Overwrites existing data" if change["overwrites"]
                                                   else "Fills empty fields" if change["changes"] else "Nothing to fill")
                                    rows.append({
                                        "card": row["card"],
                                        "printing": f"{row['set_code']} · {row['condition']} · {change['storage'] or 'No storage'} · x{change['quantity']}",
                                        "price": price_text,
                                        "date": date_text,
                                        "status": status_text,
                                    })
                            cols = [{"name": k, "label": lbl, "field": k, "align": "left"} for k, lbl in (
                                ("card", "Card"), ("printing", "Printing / entry"), ("price", "Purchase price"),
                                ("date", "Purchase date"), ("status", "Change"))]
                            ui.table(columns=cols, rows=rows).props("dark dense flat").classes("w-full mt-2")
                            ui.label(
                                f"{plan.entries_changed} entr{'y' if plan.entries_changed == 1 else 'ies'} change · "
                                f"{len(plan.matched_items)} order line(s) matched · {plan.skipped} skipped"
                            ).classes("text-xs text-green-300 mt-1")

                    render_step3_commit()
                    controller.register_refresh(render_step3_commit.refresh)

            # ==================================================================
            # TAB 2: MERGE COLLECTIONS (Metadata-Preserving CollectionMerger)
            # ==================================================================
            with ui.tab_panel(tab_merge).classes("p-0"):
                with ui.card().classes("w-full p-6 bg-gray-900 border border-gray-700"):
                    ui.label("Merge Collections").classes("text-lg font-bold text-white mb-1")
                    ui.label(
                        "Uses CollectionMerger to preserve storage definitions, storage locations, alt-art image IDs, purchase prices, market values, and purchase dates."
                    ).classes("text-xs text-gray-400 mb-4")

                    with ui.grid().classes("grid-cols-1 md:grid-cols-3 gap-4 w-full"):
                        ui.select(
                            merge_controller.collections,
                            label="Collection A",
                            on_change=lambda e: setattr(merge_controller, "coll_a", e.value),
                        ).props("dark outlined dense")
                        ui.select(
                            merge_controller.collections,
                            label="Collection B",
                            on_change=lambda e: setattr(merge_controller, "coll_b", e.value),
                        ).props("dark outlined dense")
                        ui.input(
                            label="New Merged Collection Name",
                            on_change=lambda e: setattr(merge_controller, "new_name", e.value or ""),
                        ).props("dark outlined dense")

                    with ui.grid().classes("grid-cols-1 md:grid-cols-2 gap-4 w-full mt-4"):
                        ui.select(
                            options={
                                MergeStorageConflictPolicy.KEEP_A.value: "Keep Collection A Storage Definition",
                                MergeStorageConflictPolicy.KEEP_B.value: "Keep Collection B Storage Definition",
                                MergeStorageConflictPolicy.RENAME_B.value: "Rename Collection B Duplicate Storages",
                            },
                            label="Storage Conflict Policy",
                            value=merge_controller.storage_conflict_policy,
                            on_change=lambda e: setattr(merge_controller, "storage_conflict_policy", e.value),
                        ).props("dark outlined dense")
                        ui.select(
                            options={
                                PurchasePriceMergePolicy.WEIGHTED_AVERAGE.value: "Weighted Average Purchase Price",
                                PurchasePriceMergePolicy.KEEP_EXISTING.value: "Keep Collection A Purchase Price",
                            },
                            label="Purchase Price Merge Policy",
                            value=merge_controller.purchase_price_policy,
                            on_change=lambda e: setattr(merge_controller, "purchase_price_policy", e.value),
                        ).props("dark outlined dense")

                    with ui.row().classes("w-full justify-end mt-5"):
                        ui.button(
                            "Merge Collections",
                            icon="merge_type",
                            on_click=merge_controller.handle_merge,
                        ).props("color=purple unelevated rounded").classes("px-6")

        ui.timer(0.1, controller.load_target_collection, once=True)
