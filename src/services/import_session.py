"""
Pure-Python Import Session & Orchestration Layer.

Coordinates parse -> match -> split (auto-matched vs. ReviewQueueService source="import"
vs. warnings/unparsed_lines) -> dry-run preview -> metadata-preserving commit -> undo.

Zero NiceGUI or heavy ML imports so it runs deterministically in lightweight CI.
"""

from __future__ import annotations

import csv
import io
import json
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from src.core.models import (
    Collection,
    CollectionCard,
    CollectionEntry,
    CollectionVariant,
    StorageDefinition,
)
from src.core.utils import generate_variant_id
from src.services.importers.adapters import (
    CSV_PRESETS,
    CsvColumnMapperAdapter,
    _decode_bytes,
)
from src.services.importers.engine import ImportEngine
from src.services.importers.merger import CollectionMerger
from src.services.importers.models import (
    AmbiguousImportItem,
    FailedImportRow,
    ImportBatchResult,
    MergeStorageConflictPolicy,
    PurchasePriceMergePolicy,
    ResolvedImportItem,
    StorageConflictPolicy,
    normalize_condition,
    normalize_language,
    normalize_rarity,
)
from src.services.review_queue import (
    REASON_AMBIGUOUS_ART,
    REASON_AMBIGUOUS_RARITY,
    REASON_AMBIGUOUS_VARIANT,
    REASON_UNMATCHED_IMPORT,
    ReviewCandidate,
    ReviewItem,
    ReviewQueueService,
    ReviewResolution,
)

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore[assignment]


CSV_MAPPABLE_FIELDS: List[Tuple[str, str]] = [
    ("name", "Name"),
    ("set_code", "Set Code"),
    ("rarity", "Rarity"),
    ("quantity", "Quantity"),
    ("condition", "Condition"),
    ("language", "Language"),
    ("first_edition", "First Edition"),
    ("purchase_price", "Purchase Price"),
    ("storage_location", "Storage"),
    ("set_prefix", "Set Prefix"),
    ("card_number", "Card Number"),
    ("set_name", "Set Name"),
    ("market_value", "Market Value"),
    ("purchase_date", "Purchase Date"),
    ("card_id", "Card ID"),
    ("passcode", "Passcode"),
]

VALID_IMPORT_MODES = frozenset({"ADD", "REPLACE", "SUBTRACT"})


def _clone_model(obj: Any) -> Any:
    if hasattr(obj, "model_copy"):
        return obj.model_copy(deep=True)
    return obj.copy(deep=True)


def _is_concrete_rarity(value: Optional[str]) -> bool:
    if not value:
        return False
    return str(value).strip().lower() not in {"", "unknown", "none", "?", "tbd"}


def _count_collection_stats(collection: Collection) -> Tuple[int, int]:
    """Returns (total_card_quantity, unique_variant_count) for a Collection."""
    total_qty = 0
    unique_variants = 0
    for card in collection.cards:
        for variant in card.variants:
            variant_qty = sum(max(0, e.quantity) for e in variant.entries)
            if variant_qty > 0:
                unique_variants += 1
                total_qty += variant_qty
    return total_qty, unique_variants


def _classify_import_ambiguity(amb: AmbiguousImportItem) -> Tuple[str, str, List[str]]:
    """Classifies an AmbiguousImportItem into a canonical ReviewQueueService reason."""
    reason_lower = (amb.reason or "").lower()
    cands = amb.candidates or []
    rarities = list(dict.fromkeys(c.rarity for c in cands if _is_concrete_rarity(c.rarity)))

    if not cands:
        return REASON_UNMATCHED_IMPORT, amb.reason or "No matching printing found in database", []

    card_ids = {c.card_id for c in cands}
    set_codes = {c.set_code for c in cands}
    image_ids = {c.image_id for c in cands if c.image_id is not None}

    if "rarity" in reason_lower or (len(card_ids) == 1 and len(set_codes) == 1 and len(rarities) > 1):
        detail = amb.reason or f"Multiple rarities possible ({', '.join(rarities[:5])})"
        return REASON_AMBIGUOUS_RARITY, detail, rarities

    if "art" in reason_lower or (
        len(card_ids) == 1 and len(set_codes) == 1 and len(rarities) <= 1 and len(image_ids) > 1
    ):
        return REASON_AMBIGUOUS_ART, amb.reason or "Multiple artwork printings match this set code", rarities

    if len(cands) > 1:
        return REASON_AMBIGUOUS_VARIANT, amb.reason or "Multiple database printings matched", rarities

    return REASON_UNMATCHED_IMPORT, amb.reason or "Import row requires manual verification", rarities


class CsvPreview(BaseModel):
    """Preview of a CSV/TSV file for interactive column mapping."""

    headers: List[str] = Field(default_factory=list)
    sample_rows: List[Dict[str, str]] = Field(default_factory=list)
    delimiter: str = ","
    detected_preset: str = "custom"
    column_map: Dict[str, str] = Field(default_factory=dict)
    total_rows: int = 0


class ImportStageSummary(BaseModel):
    """Structured summary returned after staging/re-parsing an import source."""

    source_format: str = ""
    filename: str = ""
    auto_matched_count: int = 0
    needs_review_count: int = 0
    unparsed_count: int = 0
    warning_count: int = 0
    missing_storages: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    csv_preview: Optional[CsvPreview] = None


class ImportDryRunPreview(BaseModel):
    """Non-mutating preview of what Commit will do to the target collection."""

    mode: str = "ADD"
    items_to_commit: int = 0
    skipped_items: int = 0
    total_quantity_delta: int = 0
    before_card_count: int = 0
    after_card_count: int = 0
    before_unique_variants: int = 0
    after_unique_variants: int = 0
    missing_storages: List[str] = Field(default_factory=list)
    created_storages: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    unresolved_review_count: int = 0
    aborted: bool = False
    can_commit: bool = False
    block_reason: str = ""
    preview_rows: List[Dict[str, Any]] = Field(default_factory=list)
    resulting_collection: Optional[Collection] = Field(default=None, exclude=True)


class ImportCommitResult(BaseModel):
    """Result of committing a staged import session."""

    committed: bool = False
    mode: str = "ADD"
    committed_items: int = 0
    skipped_items: int = 0
    total_quantity_delta: int = 0
    before_card_count: int = 0
    after_card_count: int = 0
    created_storages: List[str] = Field(default_factory=list)
    unresolved_kept_in_queue: int = 0
    blocked_by_unresolved: bool = False
    aborted: bool = False
    can_undo: bool = False
    snapshot_id: Optional[str] = None
    message: str = ""
    warnings: List[str] = Field(default_factory=list)


class ImportUndoSnapshot(BaseModel):
    """Pre-commit snapshot enabling one-click Undo Import rollback."""

    snapshot_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    timestamp: float = Field(default_factory=time.time)
    filename: Optional[str] = None
    mode: str = "ADD"
    description: str = ""
    collection_data: Dict[str, Any] = Field(default_factory=dict)
    committed_auto_matched: List[Dict[str, Any]] = Field(default_factory=list)
    committed_resolved_from_review: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    detached_review_item_ids: List[str] = Field(default_factory=list)


class ImportUndoResult(BaseModel):
    """Result of undoing the last committed import."""

    undone: bool = False
    snapshot_id: Optional[str] = None
    filename: Optional[str] = None
    description: str = ""
    restored_collection: Optional[Collection] = Field(default=None, exclude=True)
    message: str = ""


def inspect_csv(
    content: bytes,
    *,
    delimiter: Optional[str] = None,
    preset: Optional[str] = None,
    column_map: Optional[Dict[str, str]] = None,
    max_preview_rows: int = 5,
) -> CsvPreview:
    """Inspects raw CSV/TSV bytes to return headers, auto-detected preset, mapping, and sample rows."""
    text = _decode_bytes(content)
    if not text.strip():
        return CsvPreview()

    delim = delimiter or CsvColumnMapperAdapter.detect_delimiter(text)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        return CsvPreview(delimiter=delim)

    detected_preset = preset or CsvColumnMapperAdapter.detect_preset(headers)
    resolved_map = CsvColumnMapperAdapter._build_field_to_header_map(
        headers,
        detected_preset,
        column_map=column_map,
    )

    sample_rows: List[Dict[str, str]] = []
    total_rows = 0
    for row in reader:
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        total_rows += 1
        if len(sample_rows) < max_preview_rows:
            sample_rows.append({h: (row.get(h) or "") for h in headers})

    return CsvPreview(
        headers=headers,
        sample_rows=sample_rows,
        delimiter=delim,
        detected_preset=detected_preset,
        column_map=resolved_map,
        total_rows=total_rows,
    )


def _normalize_yaml_if_needed(
    content: bytes,
    filename: str,
    adapter_name: Optional[str],
) -> Tuple[bytes, Optional[str], Optional[FailedImportRow]]:
    """
    Converts YAML backup payloads (.yaml/.yml or adapter_name='yaml') to JSON bytes
    for JsonBackupAdapter so YAML backups work seamlessly with zero silent drops.
    """
    lower = (filename or "").lower()
    wants_yaml = lower.endswith((".yaml", ".yml")) or adapter_name == "yaml"
    if not wants_yaml:
        return content, adapter_name, None

    if yaml is None:
        return (
            content,
            "json_backup",
            FailedImportRow(
                reason="PyYAML is not installed; cannot parse YAML backup.",
                source_line=filename or "<yaml>",
            ),
        )

    try:
        text = _decode_bytes(content)
        parsed = yaml.safe_load(text)
        if not isinstance(parsed, (dict, list)):
            return (
                content,
                "json_backup",
                FailedImportRow(
                    reason="Invalid YAML payload: expected a mapping or list.",
                    source_line=filename or "<yaml>",
                ),
            )
        json_bytes = json.dumps(parsed, ensure_ascii=False).encode("utf-8")
        return json_bytes, "json_backup", None
    except Exception as exc:
        return (
            content,
            "json_backup",
            FailedImportRow(
                reason=f"Invalid YAML syntax: {exc}",
                source_line=filename or "<yaml>",
            ),
        )


def _build_staged_collection(
    items: Sequence[ResolvedImportItem],
    storage_definitions: Sequence[StorageDefinition],
    existing_storage_names: set[str],
    storage_policy: StorageConflictPolicy,
    storage_remap: Dict[str, Optional[str]],
    warnings_out: List[str],
    created_storages_out: List[str],
    *,
    base_name: str = "Staged Import",
) -> Collection:
    """
    Builds a Collection object from ResolvedImportItems honoring StorageConflictPolicy
    so CollectionMerger.merge() can merge it with full metadata preservation.
    """
    effective_existing = set(existing_storage_names)
    staged_storage_defs: List[StorageDefinition] = []
    batch_defs_by_name = {s.name: s for s in storage_definitions}

    if storage_policy == StorageConflictPolicy.CREATE_MISSING:
        for sdef in storage_definitions:
            if sdef.name not in effective_existing:
                staged_storage_defs.append(_clone_model(sdef))
                effective_existing.add(sdef.name)
                created_storages_out.append(sdef.name)
        for item in items:
            loc = item.storage_location
            if loc and loc not in effective_existing:
                sdef = batch_defs_by_name.get(loc) or StorageDefinition(name=loc)
                staged_storage_defs.append(_clone_model(sdef))
                effective_existing.add(loc)
                created_storages_out.append(loc)

    cards_by_id: Dict[int, CollectionCard] = {}
    card_order: List[int] = []

    for item in items:
        if item.quantity <= 0:
            continue
        effective_storage = item.storage_location
        if effective_storage and effective_storage not in effective_existing:
            if storage_policy == StorageConflictPolicy.REMAP:
                if effective_storage in storage_remap:
                    mapped_target = storage_remap[effective_storage]
                    if mapped_target is not None and mapped_target not in effective_existing:
                        warnings_out.append(
                            f"Remap target '{mapped_target}' for '{effective_storage}' does not exist; assigning to Unassigned"
                        )
                        effective_storage = None
                    else:
                        effective_storage = mapped_target
                else:
                    warnings_out.append(
                        f"No remap provided for missing storage '{effective_storage}'; assigning to Unassigned"
                    )
                    effective_storage = None
            elif storage_policy == StorageConflictPolicy.UNASSIGNED:
                effective_storage = None

        if item.card_id not in cards_by_id:
            cards_by_id[item.card_id] = CollectionCard(
                card_id=item.card_id,
                name=item.card_name or f"Card {item.card_id}",
                variants=[],
            )
            card_order.append(item.card_id)
        card_obj = cards_by_id[item.card_id]

        vid = item.variant_id or generate_variant_id(
            item.card_id, item.set_code, item.rarity, item.image_id
        )
        variant_obj = next((v for v in card_obj.variants if v.variant_id == vid), None)
        if variant_obj is None:
            variant_obj = CollectionVariant(
                variant_id=vid,
                set_code=item.set_code,
                rarity=item.rarity,
                image_id=item.image_id,
                entries=[],
            )
            card_obj.variants.append(variant_obj)

        # Merge duplicate identical entries inside staged batch via weighted average
        entry_key = (item.condition, item.language, item.first_edition, effective_storage)
        existing_entry = next(
            (
                e
                for e in variant_obj.entries
                if (e.condition, e.language, e.first_edition, e.storage_location) == entry_key
            ),
            None,
        )
        if existing_entry is None:
            variant_obj.entries.append(
                CollectionEntry(
                    condition=item.condition,
                    language=item.language,
                    first_edition=item.first_edition,
                    quantity=item.quantity,
                    storage_location=effective_storage,
                    purchase_price=item.purchase_price,
                    market_value=item.market_value,
                    purchase_date=item.purchase_date,
                )
            )
        else:
            old_qty = existing_entry.quantity
            add_qty = item.quantity
            new_qty = old_qty + add_qty
            old_p = existing_entry.purchase_price or 0.0
            add_p = item.purchase_price or 0.0
            if old_p > 0 and add_p > 0:
                existing_entry.purchase_price = round((old_qty * old_p + add_qty * add_p) / new_qty, 4)
            elif add_p > 0 and old_p <= 0:
                existing_entry.purchase_price = add_p
            if (item.market_value or 0.0) > 0:
                existing_entry.market_value = item.market_value
            if not existing_entry.purchase_date and item.purchase_date:
                existing_entry.purchase_date = item.purchase_date
            existing_entry.quantity = new_qty

    return Collection(
        name=base_name,
        cards=[cards_by_id[cid] for cid in card_order if cards_by_id[cid].variants],
        storage_definitions=staged_storage_defs,
    )


class ImportSession:
    """
    Stateful, pure-Python import session coordinating:
      1. Source detection & parsing (JSON/YAML, Cardmarket, Generic CSV w/ column mapper, Scan)
      2. Splitting into auto_matched, ReviewQueueService(source="import"), and warnings/unparsed_lines
      3. Non-mutating dry-run merge preview (ADD / REPLACE / SUBTRACT) via CollectionMerger
      4. Guarded commit (never silently guessing unresolved items) + snapshot-based Undo Import
    """

    def __init__(
        self,
        ygo_service: Any,
        review_queue: Optional[ReviewQueueService] = None,
        *,
        engine: Optional[ImportEngine] = None,
        max_undo_snapshots: int = 20,
    ) -> None:
        self.ygo_service = ygo_service
        self.engine = engine or ImportEngine(ygo_service)
        self.review_queue = review_queue or ReviewQueueService(storage_path=None, auto_save=False)
        self.max_undo_snapshots = max(1, int(max_undo_snapshots))

        # Source & mapping state
        self.raw_content: Optional[bytes] = None
        self.filename: str = ""
        self.adapter_name: Optional[str] = None
        self.source_format: str = ""
        self.csv_preview: Optional[CsvPreview] = None
        self.column_map: Dict[str, str] = {}
        self.csv_preset: Optional[str] = None
        self.csv_delimiter: Optional[str] = None

        # Target & policy state
        self.mode: str = "ADD"
        self.default_storage: Optional[str] = None
        self.storage_policy: StorageConflictPolicy = StorageConflictPolicy.CREATE_MISSING
        self.storage_remap: Dict[str, Optional[str]] = {}
        self.purchase_price_policy: PurchasePriceMergePolicy = PurchasePriceMergePolicy.WEIGHTED_AVERAGE

        # Staged buckets
        self.batch: Optional[ImportBatchResult] = None
        self.auto_matched: List[ResolvedImportItem] = []
        self.resolved_from_review: Dict[str, ResolvedImportItem] = {}
        self.review_item_ids: List[str] = []
        self.unparsed_lines: List[FailedImportRow] = []
        self.warnings: List[str] = []
        self.missing_storages: List[str] = []

        # Undo stack for committed imports
        self._undo_stack: List[ImportUndoSnapshot] = []

    # ------------------------------------------------------------------
    # Stage / Re-parse
    # ------------------------------------------------------------------

    def _clear_previous_session_review_items(self) -> None:
        """Discards pending review items from a prior stage in the same session before re-parsing."""
        for iid in list(self.review_item_ids):
            item = self.review_queue.get_item(iid)
            if item is not None and item.status == "pending":
                try:
                    self.review_queue.discard_item(iid)
                except Exception:
                    pass
        self.review_item_ids.clear()
        self.resolved_from_review.clear()

    def stage_input(
        self,
        content: bytes,
        filename: str = "",
        *,
        adapter_name: Optional[str] = None,
        target_collection: Optional[Collection] = None,
        default_storage: Optional[str] = None,
        column_map: Optional[Dict[str, str]] = None,
        preset: Optional[str] = None,
        delimiter: Optional[str] = None,
    ) -> ImportStageSummary:
        """Parses raw input, matches records, and splits into auto-matched / review / unparsed."""
        self._clear_previous_session_review_items()

        self.raw_content = content
        self.filename = filename
        effective_adapter = None if adapter_name in (None, "", "auto") else adapter_name
        self.adapter_name = effective_adapter
        if default_storage is not None:
            self.default_storage = default_storage.strip() or None
        if column_map is not None:
            self.column_map = {k: v for k, v in column_map.items() if v}
        else:
            self.column_map = {}
        self.csv_preset = preset
        self.csv_delimiter = delimiter

        self.auto_matched = []
        self.unparsed_lines = []
        self.warnings = []
        self.missing_storages = []
        self.csv_preview = None

        # Normalize YAML -> JSON if applicable
        normalized_bytes, resolved_adapter_name, yaml_error = _normalize_yaml_if_needed(
            content, filename, effective_adapter
        )
        if yaml_error is not None:
            self.source_format = "yaml"
            self.unparsed_lines = [yaml_error]
            self.warnings = [yaml_error.reason]
            self.batch = ImportBatchResult(
                failed_rows=[yaml_error],
                source_format="yaml",
                warnings=[yaml_error.reason],
            )
            return self._build_stage_summary()

        # Detect if CSV so we can populate CsvPreview for interactive mapping
        is_csv = resolved_adapter_name == "csv" or (
            resolved_adapter_name is None and filename.lower().endswith((".csv", ".tsv"))
        )
        if is_csv:
            self.csv_preview = inspect_csv(
                normalized_bytes,
                delimiter=self.csv_delimiter,
                preset=self.csv_preset,
                column_map=self.column_map or None,
            )
            if not self.column_map and self.csv_preview.column_map:
                self.column_map = dict(self.csv_preview.column_map)
            if not self.csv_preset and self.csv_preview.detected_preset:
                self.csv_preset = self.csv_preview.detected_preset
            if not self.csv_delimiter and self.csv_preview.delimiter:
                self.csv_delimiter = self.csv_preview.delimiter

        adapter_kwargs: Dict[str, Any] = {}
        if is_csv:
            if self.column_map:
                adapter_kwargs["column_map"] = dict(self.column_map)
            if self.csv_preset:
                adapter_kwargs["preset"] = self.csv_preset
            if self.csv_delimiter:
                adapter_kwargs["delimiter"] = self.csv_delimiter

        batch = self.engine.stage(
            normalized_bytes,
            filename=filename,
            adapter_name=resolved_adapter_name,
            target_collection=target_collection,
            **adapter_kwargs,
        )
        self.batch = batch
        self.source_format = batch.source_format or (resolved_adapter_name or "unknown")

        # Apply default_storage to resolved items missing storage_location
        for item in batch.resolved:
            if not item.storage_location and self.default_storage:
                item.storage_location = self.default_storage
            self.auto_matched.append(item)

        # Enqueue every ambiguous item into shared ReviewQueueService(source="import")
        source_detail = f"{self.source_format}:{filename or '<pasted>'}"
        for amb in batch.ambiguous:
            rec = amb.record
            eff_storage = rec.storage_location or self.default_storage
            reason, reason_detail, rarity_cands = _classify_import_ambiguity(amb)
            review_candidates = [
                ReviewCandidate(
                    card_id=c.card_id,
                    name=c.card_name,
                    set_code=c.set_code,
                    rarity=c.rarity,
                    language=normalize_language(rec.language),
                    edition="1st Edition" if rec.first_edition else "Unlimited",
                    first_edition=bool(rec.first_edition),
                    variant_id=c.variant_id,
                    image_id=c.image_id,
                    confidence=min(1.0, max(0.0, float(c.score))),
                    reason_note=c.set_name or "",
                    condition=normalize_condition(rec.condition),
                    storage_location=eff_storage,
                )
                for c in amb.candidates
            ]
            top_score = max((c.confidence for c in review_candidates), default=0.0)
            queued = self.review_queue.enqueue(
                source="import",
                source_detail=source_detail,
                reason=reason,
                reason_detail=reason_detail,
                card_id=rec.card_id or (review_candidates[0].card_id if review_candidates else None),
                name=rec.name or (review_candidates[0].name if review_candidates else "Unknown Card"),
                set_code=rec.set_code or (review_candidates[0].set_code if review_candidates else None),
                language=normalize_language(rec.language),
                edition="1st Edition" if rec.first_edition else "Unlimited",
                first_edition=bool(rec.first_edition),
                condition=normalize_condition(rec.condition),
                storage_location=eff_storage,
                quantity=max(1, int(rec.quantity)),
                overall_confidence=top_score,
                rarity_candidates=rarity_cands,
                candidates=review_candidates,
                raw_metadata={
                    "source_line": amb.source_line or rec.source_line,
                    "row_index": rec.row_index,
                    "purchase_price": rec.purchase_price,
                    "market_value": rec.market_value,
                    "purchase_date": rec.purchase_date,
                    "comment": rec.comment,
                    "storage_location": eff_storage,
                    "raw_data": rec.raw_data,
                },
            )
            self.review_item_ids.append(queued.id)

        # Surface EVERY failed/unparsed row and warning — zero silent drops
        self.unparsed_lines = list(batch.failed_rows)
        self.warnings = list(batch.warnings)

        if target_collection is not None:
            self.missing_storages = self.compute_missing_storages(target_collection)
        else:
            self.missing_storages = list(batch.missing_storages)

        return self._build_stage_summary()

    def apply_csv_preset(self, preset: str) -> Optional[CsvPreview]:
        """Switches CSV preset and resets column_map from fresh header auto-detection."""
        self.csv_preset = preset
        if self.raw_content is None:
            self.column_map = {}
            return None
        preview = inspect_csv(
            self.raw_content,
            delimiter=self.csv_delimiter,
            preset=preset,
            column_map=None,
        )
        self.csv_preview = preview
        self.column_map = dict(preview.column_map)
        return preview

    def reparse_with_mapping(
        self,
        column_map: Dict[str, str],
        *,
        preset: Optional[str] = None,
        delimiter: Optional[str] = None,
        target_collection: Optional[Collection] = None,
    ) -> ImportStageSummary:
        """Re-parses the current raw CSV/TSV bytes with an updated interactive column mapping."""
        if self.raw_content is None:
            return self._build_stage_summary()
        return self.stage_input(
            self.raw_content,
            filename=self.filename,
            adapter_name="csv",
            target_collection=target_collection,
            default_storage=self.default_storage,
            column_map=column_map,
            preset=preset or self.csv_preset,
            delimiter=delimiter or self.csv_delimiter,
        )

    def _build_stage_summary(self) -> ImportStageSummary:
        return ImportStageSummary(
            source_format=self.source_format,
            filename=self.filename,
            auto_matched_count=len(self.auto_matched),
            needs_review_count=len(self.get_pending_review_items()),
            unparsed_count=len(self.unparsed_lines),
            warning_count=len(self.warnings),
            missing_storages=list(self.missing_storages),
            warnings=list(self.warnings),
            csv_preview=self.csv_preview,
        )

    # ------------------------------------------------------------------
    # Unified Review Queue Hooks
    # ------------------------------------------------------------------

    def get_pending_review_items(self) -> List[ReviewItem]:
        """Returns all review items enqueued by this session that are still pending."""
        pending: List[ReviewItem] = []
        for iid in self.review_item_ids:
            item = self.review_queue.get_item(iid)
            if item is not None and item.status == "pending":
                pending.append(item)
        return pending

    def on_review_resolved(self, resolutions: Sequence[ReviewResolution]) -> List[ResolvedImportItem]:
        """
        Called when the user resolves one or more items in UncertaintyReviewPanel.
        Converts valid import resolutions into ResolvedImportItems preserving all metadata.
        """
        added: List[ResolvedImportItem] = []
        session_id_set = set(self.review_item_ids)
        for res in resolutions:
            if res.source != "import" and res.item_id not in session_id_set:
                continue
            if res.card_id is None or not res.set_code or not _is_concrete_rarity(res.rarity):
                continue

            q_item = self.review_queue.get_item(res.item_id)
            raw_meta = q_item.raw_metadata if q_item is not None else {}
            eff_storage = res.storage_location or raw_meta.get("storage_location") or self.default_storage
            norm_rarity = normalize_rarity(res.rarity) or res.rarity
            vid = res.variant_id or generate_variant_id(
                res.card_id, res.set_code, norm_rarity, res.image_id
            )
            resolved_item = ResolvedImportItem(
                card_id=res.card_id,
                card_name=res.name or (q_item.name if q_item else f"Card {res.card_id}"),
                variant_id=vid,
                set_code=res.set_code,
                rarity=norm_rarity,
                image_id=res.image_id,
                quantity=max(1, int(res.quantity)),
                condition=normalize_condition(res.condition),
                language=normalize_language(res.language),
                first_edition=bool(res.first_edition),
                storage_location=eff_storage,
                purchase_price=raw_meta.get("purchase_price"),
                market_value=raw_meta.get("market_value"),
                purchase_date=raw_meta.get("purchase_date"),
                source_line=str(raw_meta.get("source_line") or ""),
            )
            self.resolved_from_review[res.item_id] = resolved_item
            added.append(resolved_item)
        return added

    def on_review_undone(self, resolutions: Sequence[ReviewResolution]) -> int:
        """Removes previously resolved import items if the user clicks Undo in the Review Panel."""
        removed = 0
        for res in resolutions:
            if res.item_id in self.resolved_from_review:
                del self.resolved_from_review[res.item_id]
                removed += 1
        return removed

    def get_committable_items(self) -> List[ResolvedImportItem]:
        """
        Returns all auto-matched + explicitly review-resolved items that have concrete
        card_id, set_code, and rarity. Never includes pending/unresolved review items.
        """
        combined = list(self.auto_matched) + list(self.resolved_from_review.values())
        valid: List[ResolvedImportItem] = []
        for item in combined:
            if item.card_id is None or not item.set_code or not _is_concrete_rarity(item.rarity):
                continue
            if item.quantity <= 0:
                continue
            valid.append(item)
        return valid

    def compute_missing_storages(self, target_collection: Collection) -> List[str]:
        existing = {s.name for s in target_collection.storage_definitions}
        referenced = {
            item.storage_location
            for item in self.get_committable_items()
            if item.storage_location
        }
        return sorted(referenced - existing)

    # ------------------------------------------------------------------
    # Dry-Run Preview, Commit & Snapshot Undo
    # ------------------------------------------------------------------

    def dry_run_preview(
        self,
        target_collection: Collection,
        *,
        mode: Optional[str] = None,
        storage_policy: Optional[StorageConflictPolicy] = None,
        storage_remap: Optional[Dict[str, Optional[str]]] = None,
    ) -> ImportDryRunPreview:
        """
        Computes a non-mutating dry-run merge preview for ADD, REPLACE, or SUBTRACT mode.
        target_collection is NEVER mutated by this method.
        """
        eff_mode = (mode or self.mode or "ADD").upper()
        if eff_mode not in VALID_IMPORT_MODES:
            eff_mode = "ADD"
        eff_policy = storage_policy or self.storage_policy
        eff_remap = dict(storage_remap if storage_remap is not None else self.storage_remap)

        before_qty, before_vars = _count_collection_stats(target_collection)
        committable = self.get_committable_items()
        pending_review = self.get_pending_review_items()
        unresolved_count = len(pending_review)

        missing = self.compute_missing_storages(target_collection)
        self.missing_storages = missing
        warnings: List[str] = list(self.warnings)
        created_storages: List[str] = []

        if missing and eff_policy == StorageConflictPolicy.ABORT and eff_mode != "SUBTRACT":
            warnings.append(f"Import aborted due to missing storage locations: {', '.join(missing)}")
            return ImportDryRunPreview(
                mode=eff_mode,
                items_to_commit=0,
                total_quantity_delta=0,
                before_card_count=before_qty,
                after_card_count=before_qty,
                before_unique_variants=before_vars,
                after_unique_variants=before_vars,
                missing_storages=missing,
                created_storages=[],
                warnings=warnings,
                unresolved_review_count=unresolved_count,
                aborted=True,
                can_commit=False,
                block_reason=f"Missing storage locations: {', '.join(missing)}",
                resulting_collection=_clone_model(target_collection),
            )

        target_clone: Collection = _clone_model(target_collection)
        storage_defs = list(self.batch.storage_definitions) if self.batch else []
        existing_names = {s.name for s in target_clone.storage_definitions}
        effective_items_to_commit = len(committable)
        effective_skipped_items = 0

        if eff_mode == "ADD":
            staged_col = _build_staged_collection(
                committable,
                storage_defs,
                existing_names,
                eff_policy,
                eff_remap,
                warnings,
                created_storages,
                base_name=f"{target_clone.name} (Import)",
            )
            resulting = CollectionMerger.merge(
                target_clone,
                staged_col,
                name=target_clone.name,
                description=target_clone.description,
                storage_conflict_policy=MergeStorageConflictPolicy.KEEP_A,
                purchase_price_policy=self.purchase_price_policy,
            )
        elif eff_mode == "REPLACE":
            empty_shell = Collection(
                name=target_clone.name,
                description=target_clone.description,
                cards=[],
                storage_definitions=[_clone_model(s) for s in target_clone.storage_definitions],
            )
            staged_col = _build_staged_collection(
                committable,
                storage_defs,
                existing_names,
                eff_policy,
                eff_remap,
                warnings,
                created_storages,
                base_name=target_clone.name,
            )
            resulting = CollectionMerger.merge(
                empty_shell,
                staged_col,
                name=target_clone.name,
                description=target_clone.description,
                storage_conflict_policy=MergeStorageConflictPolicy.KEEP_A,
                purchase_price_policy=self.purchase_price_policy,
            )
        else:  # SUBTRACT
            sub_batch = ImportBatchResult(
                resolved=[_clone_model(it) for it in committable],
                storage_definitions=[],
                source_format=self.source_format,
            )
            applied = self.engine.apply(
                sub_batch,
                target_clone,
                mode="SUBTRACT",
                storage_policy=eff_policy,
                storage_remap=eff_remap,
            )
            warnings.extend(applied.warnings)
            effective_items_to_commit = applied.applied_count
            effective_skipped_items = applied.skipped_count
            resulting = target_clone

        after_qty, after_vars = _count_collection_stats(resulting)
        preview_rows = [
            {
                "card_id": it.card_id,
                "card_name": it.card_name,
                "set_code": it.set_code,
                "rarity": it.rarity,
                "quantity": -it.quantity if eff_mode == "SUBTRACT" else it.quantity,
                "condition": it.condition,
                "language": it.language,
                "first_edition": it.first_edition,
                "storage_location": it.storage_location or "Unassigned",
                "purchase_price": it.purchase_price,
            }
            for it in committable
        ]

        block_reason = ""
        if unresolved_count > 0:
            block_reason = (
                f"{unresolved_count} item(s) still pending in Review Queue — resolve them or "
                "explicitly acknowledge to commit only resolved items."
            )
        elif effective_items_to_commit == 0:
            if eff_mode == "SUBTRACT" and effective_skipped_items > 0:
                block_reason = f"No matching cards found to subtract ({effective_skipped_items} skipped)."
            else:
                block_reason = "No resolved items ready to commit."

        return ImportDryRunPreview(
            mode=eff_mode,
            items_to_commit=effective_items_to_commit,
            skipped_items=effective_skipped_items,
            total_quantity_delta=after_qty - before_qty,
            before_card_count=before_qty,
            after_card_count=after_qty,
            before_unique_variants=before_vars,
            after_unique_variants=after_vars,
            missing_storages=missing,
            created_storages=created_storages,
            warnings=warnings,
            unresolved_review_count=unresolved_count,
            aborted=False,
            can_commit=(effective_items_to_commit > 0 and unresolved_count == 0),
            block_reason=block_reason,
            preview_rows=preview_rows,
            resulting_collection=resulting,
        )

    def commit(
        self,
        target_collection: Collection,
        *,
        mode: Optional[str] = None,
        storage_policy: Optional[StorageConflictPolicy] = None,
        storage_remap: Optional[Dict[str, Optional[str]]] = None,
        acknowledge_unresolved: bool = False,
        collection_filename: Optional[str] = None,
    ) -> ImportCommitResult:
        """
        Commits resolved items to target_collection in place and pushes a pre-commit
        snapshot onto the Undo stack.

        Strict safety guard: refuses to commit while unresolved Review Queue items exist
        unless acknowledge_unresolved=True (in which case unresolved items remain pending
        in ReviewQueueService and are NEVER silently guessed or committed).
        """
        preview = self.dry_run_preview(
            target_collection,
            mode=mode,
            storage_policy=storage_policy,
            storage_remap=storage_remap,
        )

        if preview.aborted:
            return ImportCommitResult(
                committed=False,
                mode=preview.mode,
                before_card_count=preview.before_card_count,
                after_card_count=preview.before_card_count,
                aborted=True,
                can_undo=self.can_undo(),
                message=preview.block_reason or "Import aborted.",
                warnings=preview.warnings,
            )

        if preview.unresolved_review_count > 0 and not acknowledge_unresolved:
            return ImportCommitResult(
                committed=False,
                mode=preview.mode,
                before_card_count=preview.before_card_count,
                after_card_count=preview.before_card_count,
                unresolved_kept_in_queue=preview.unresolved_review_count,
                blocked_by_unresolved=True,
                can_undo=self.can_undo(),
                message=preview.block_reason,
                warnings=preview.warnings,
            )

        if preview.items_to_commit == 0 or preview.resulting_collection is None:
            return ImportCommitResult(
                committed=False,
                mode=preview.mode,
                committed_items=0,
                skipped_items=preview.skipped_items,
                before_card_count=preview.before_card_count,
                after_card_count=preview.before_card_count,
                unresolved_kept_in_queue=preview.unresolved_review_count,
                can_undo=self.can_undo(),
                message=preview.block_reason or "No resolved items to commit.",
                warnings=preview.warnings,
            )

        # Save pre-commit snapshot for Undo Import (including staged items & detached review IDs)
        detached_ids = list(self.review_item_ids)
        snapshot = ImportUndoSnapshot(
            filename=collection_filename,
            mode=preview.mode,
            description=f"{preview.mode} {preview.items_to_commit} item(s) from {self.source_format or 'import'}",
            collection_data=target_collection.model_dump(mode="json"),
            committed_auto_matched=[it.model_dump(mode="json") for it in self.auto_matched],
            committed_resolved_from_review={
                k: v.model_dump(mode="json") for k, v in self.resolved_from_review.items()
            },
            detached_review_item_ids=detached_ids,
        )
        self._undo_stack.append(snapshot)
        if len(self._undo_stack) > self.max_undo_snapshots:
            self._undo_stack = self._undo_stack[-self.max_undo_snapshots :]

        # Mutate target_collection in place to match dry-run resulting_collection
        resulting = preview.resulting_collection
        target_collection.cards = resulting.cards
        target_collection.storage_definitions = resulting.storage_definitions

        # R1-01: Clear committed staged items so subsequent commits NEVER duplicate them
        self.auto_matched = []
        self.resolved_from_review = {}
        # R1-02: Detach parked unresolved review items so staging a new file never wipes them
        self.review_item_ids = []

        return ImportCommitResult(
            committed=True,
            mode=preview.mode,
            committed_items=preview.items_to_commit,
            skipped_items=preview.skipped_items,
            total_quantity_delta=preview.total_quantity_delta,
            before_card_count=preview.before_card_count,
            after_card_count=preview.after_card_count,
            created_storages=preview.created_storages,
            unresolved_kept_in_queue=preview.unresolved_review_count,
            blocked_by_unresolved=False,
            aborted=False,
            can_undo=True,
            snapshot_id=snapshot.snapshot_id,
            message=(
                f"Committed {preview.items_to_commit} item(s) ({preview.mode}, "
                f"delta {preview.total_quantity_delta:+d} cards)."
            ),
            warnings=preview.warnings,
        )

    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    def last_undo_description(self) -> Optional[str]:
        if not self._undo_stack:
            return None
        return self._undo_stack[-1].description

    def cancel_last_undo(self) -> bool:
        """The undone collection could not be saved: restore the undo snapshot
        and the staging state as they were before ``undo_last_commit`` (#600)."""
        rollback = getattr(self, "_undo_rollback", None)
        if rollback is None:
            return False
        snapshot, auto_matched, resolved, review_ids = rollback
        self._undo_stack.append(snapshot)
        self.auto_matched = auto_matched
        self.resolved_from_review = resolved
        self.review_item_ids = review_ids
        self._undo_rollback = None
        return True

    def undo_last_commit(self, target_collection: Optional[Collection] = None) -> ImportUndoResult:
        """Restores the exact pre-commit Collection snapshot and staged items from the Undo stack."""
        if not self._undo_stack:
            return ImportUndoResult(undone=False, message="No committed import to undo.")

        snapshot = self._undo_stack.pop()
        # Kept so the page can put everything back if saving the undo fails (#600).
        self._undo_rollback = (snapshot, list(self.auto_matched), dict(self.resolved_from_review),
                               list(self.review_item_ids))
        restored = Collection.model_validate(snapshot.collection_data)
        if target_collection is not None:
            target_collection.name = restored.name
            target_collection.description = restored.description
            target_collection.cards = restored.cards
            target_collection.storage_definitions = restored.storage_definitions

        # Restore staged items & any still-pending review IDs from that commit
        self.auto_matched = [
            ResolvedImportItem.model_validate(d) for d in snapshot.committed_auto_matched
        ]
        self.resolved_from_review = {
            k: ResolvedImportItem.model_validate(v)
            for k, v in snapshot.committed_resolved_from_review.items()
        }
        for iid in snapshot.detached_review_item_ids:
            if iid not in self.review_item_ids:
                item = self.review_queue.get_item(iid)
                if item is not None and item.status == "pending":
                    self.review_item_ids.append(iid)

        return ImportUndoResult(
            undone=True,
            snapshot_id=snapshot.snapshot_id,
            filename=snapshot.filename,
            description=snapshot.description,
            restored_collection=restored,
            message=f"Undid import: {snapshot.description}",
        )
