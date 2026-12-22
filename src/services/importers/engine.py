from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.core.models import ApiCard, Collection, StorageDefinition
from src.services.collection_editor import CollectionEditor
from src.services.importers.adapters import (
    CardmarketAdapter,
    CsvColumnMapperAdapter,
    ImportAdapter,
    JsonBackupAdapter,
    ScanExportAdapter,
)
from src.services.importers.models import (
    AmbiguousImportItem,
    FailedImportRow,
    ImportBatchResult,
    ResolvedImportItem,
    StorageConflictPolicy,
    normalize_condition,
    normalize_language,
)
from src.services.importers.resolver import VariantResolver


class ImportEngine:
    """
    Pure-service import orchestrator coordinating:
        parse -> resolve -> stage -> apply
    via pluggable ImportAdapters, shared VariantResolver, and CollectionEditor.
    """

    def __init__(
        self,
        ygo_service: Any,
        adapters: Optional[List[ImportAdapter]] = None,
        default_language: str = "en",
    ):
        self.ygo_service = ygo_service
        self.resolver = VariantResolver(ygo_service, default_language=default_language)
        self._adapters: Dict[str, ImportAdapter] = {}
        default_list = adapters if adapters is not None else [
            ScanExportAdapter(),
            JsonBackupAdapter(),
            CardmarketAdapter(),
            CsvColumnMapperAdapter(),
        ]
        for adapter in default_list:
            self.register_adapter(adapter)

    def register_adapter(self, adapter: ImportAdapter) -> None:
        self._adapters[adapter.format_name] = adapter

    def get_adapter(self, name: str) -> Optional[ImportAdapter]:
        return self._adapters.get(name)

    def list_adapters(self) -> List[str]:
        return list(self._adapters.keys())

    def detect_adapter(self, content: bytes, filename: str = "") -> Optional[ImportAdapter]:
        for adapter in self._adapters.values():
            if adapter.can_handle(content, filename):
                return adapter
        return None

    def stage(
        self,
        content: bytes,
        filename: str = "",
        adapter_name: Optional[str] = None,
        target_collection: Optional[Collection] = None,
        **adapter_kwargs: Any,
    ) -> ImportBatchResult:
        """Parse raw bytes with the chosen/detected adapter and resolve all records."""
        adapter: Optional[ImportAdapter]
        if adapter_name:
            adapter = self.get_adapter(adapter_name)
            if adapter is None:
                return ImportBatchResult(
                    failed_rows=[
                        FailedImportRow(
                            reason=f"Unknown import adapter '{adapter_name}'",
                            source_line=filename or "<input>",
                        )
                    ],
                    source_format=adapter_name,
                )
        else:
            adapter = self.detect_adapter(content, filename)
            if adapter is None:
                return ImportBatchResult(
                    failed_rows=[
                        FailedImportRow(
                            reason=f"Could not detect an import adapter for '{filename or '<input>'}'",
                            source_line=filename or "<input>",
                        )
                    ],
                    source_format="unknown",
                )

        parse_result = adapter.parse(content, filename, **adapter_kwargs)
        batch = ImportBatchResult(
            failed_rows=list(parse_result.failed_rows),
            storage_definitions=list(parse_result.storage_definitions),
            source_format=parse_result.source_format or adapter.format_name,
            warnings=list(parse_result.warnings),
        )

        for record in parse_result.records:
            outcome = self.resolver.resolve_record(record)
            if isinstance(outcome, ResolvedImportItem):
                batch.resolved.append(outcome)
            elif isinstance(outcome, AmbiguousImportItem):
                batch.ambiguous.append(outcome)
            elif isinstance(outcome, FailedImportRow):
                batch.failed_rows.append(outcome)

        if target_collection is not None:
            batch.missing_storages = self._find_missing_storages(batch, target_collection)

        return batch

    @staticmethod
    def _find_missing_storages(batch: ImportBatchResult, target_collection: Collection) -> List[str]:
        existing = {s.name for s in target_collection.storage_definitions}
        referenced = {
            item.storage_location
            for item in batch.resolved
            if item.storage_location
        }
        return sorted(referenced - existing)

    @staticmethod
    def resolve_ambiguity(
        batch: ImportBatchResult,
        ambiguous_index: int,
        candidate_index: int,
    ) -> Optional[ResolvedImportItem]:
        """Promote a chosen candidate from batch.ambiguous into batch.resolved."""
        if ambiguous_index < 0 or ambiguous_index >= len(batch.ambiguous):
            return None
        amb = batch.ambiguous[ambiguous_index]
        if candidate_index < 0 or candidate_index >= len(amb.candidates):
            return None

        cand = amb.candidates[candidate_index]
        rec = amb.record
        item = ResolvedImportItem(
            card_id=cand.card_id,
            card_name=cand.card_name,
            variant_id=cand.variant_id,
            set_code=cand.set_code,
            rarity=cand.rarity,
            image_id=cand.image_id,
            quantity=rec.quantity,
            condition=normalize_condition(rec.condition),
            language=normalize_language(rec.language),
            first_edition=rec.first_edition,
            storage_location=rec.storage_location,
            purchase_price=rec.purchase_price,
            priced_quantity=rec.priced_quantity,
            market_value=rec.market_value,
            purchase_date=rec.purchase_date,
            source_line=rec.source_line,
        )
        batch.ambiguous.pop(ambiguous_index)
        batch.resolved.append(item)
        return item

    def apply(
        self,
        batch: ImportBatchResult,
        target_collection: Collection,
        mode: str = "ADD",
        storage_policy: StorageConflictPolicy = StorageConflictPolicy.CREATE_MISSING,
        storage_remap: Optional[Dict[str, Optional[str]]] = None,
    ) -> ImportBatchResult:
        """
        Apply staged ResolvedImportItems to target_collection through CollectionEditor,
        honoring StorageConflictPolicy and preserving all entry metadata.
        """
        missing = self._find_missing_storages(batch, target_collection)
        batch.missing_storages = missing
        batch.aborted = False
        batch.applied_count = 0
        batch.skipped_count = 0
        batch.created_storages = []

        normalized_mode = mode.upper()

        if missing and storage_policy == StorageConflictPolicy.ABORT and normalized_mode != "SUBTRACT":
            batch.aborted = True
            batch.warnings.append(
                f"Import aborted due to missing storage locations: {', '.join(missing)}"
            )
            return batch

        existing_storage_names = {s.name for s in target_collection.storage_definitions}
        batch_storage_defs = {s.name: s for s in batch.storage_definitions}

        # Apply storage_definitions when CREATE_MISSING (never create storages during SUBTRACT)
        if storage_policy == StorageConflictPolicy.CREATE_MISSING and normalized_mode != "SUBTRACT":
            # First add any storage definitions explicitly carried by the backup/export
            for sdef in batch.storage_definitions:
                if sdef.name not in existing_storage_names:
                    cloned = sdef.model_copy(deep=True) if hasattr(sdef, "model_copy") else sdef.copy(deep=True)
                    target_collection.storage_definitions.append(cloned)
                    existing_storage_names.add(sdef.name)
                    batch.created_storages.append(sdef.name)
            # Then create definitions for any remaining missing referenced storage names
            for loc in missing:
                if loc not in existing_storage_names:
                    sdef = batch_storage_defs.get(loc) or StorageDefinition(name=loc)
                    cloned = sdef.model_copy(deep=True) if hasattr(sdef, "model_copy") else sdef.copy(deep=True)
                    target_collection.storage_definitions.append(cloned)
                    existing_storage_names.add(loc)
                    batch.created_storages.append(loc)

        remap_dict = storage_remap or {}

        for item in batch.resolved:
            effective_storage = item.storage_location
            if effective_storage and effective_storage not in existing_storage_names:
                if storage_policy == StorageConflictPolicy.REMAP:
                    if effective_storage in remap_dict:
                        mapped_target = remap_dict[effective_storage]
                        if mapped_target is not None and mapped_target not in existing_storage_names:
                            batch.warnings.append(
                                f"Remap target '{mapped_target}' for '{effective_storage}' does not exist; assigning to Unassigned"
                            )
                            effective_storage = None
                        else:
                            effective_storage = mapped_target
                    else:
                        batch.warnings.append(
                            f"No remap provided for missing storage '{effective_storage}'; assigning to Unassigned"
                        )
                        effective_storage = None
                elif storage_policy == StorageConflictPolicy.UNASSIGNED:
                    effective_storage = None

            api_card = self.resolver._lookup_card_by_id(item.card_id)
            if api_card is None:
                api_card = ApiCard(
                    id=item.card_id,
                    name=item.card_name or f"Card {item.card_id}",
                    type="Monster",
                    frameType="normal",
                    desc="",
                )

            if normalized_mode == "SUBTRACT":
                qty = -abs(item.quantity)
                editor_mode = "ADD"
            elif normalized_mode == "SET":
                qty = item.quantity
                editor_mode = "SET"
            else:
                qty = item.quantity
                editor_mode = "ADD"

            modified = CollectionEditor.apply_change(
                collection=target_collection,
                api_card=api_card,
                set_code=item.set_code,
                rarity=item.rarity,
                language=item.language,
                quantity=qty,
                condition=item.condition,
                first_edition=item.first_edition,
                image_id=item.image_id,
                variant_id=item.variant_id,
                mode=editor_mode,
                storage_location=effective_storage,
                purchase_price=item.purchase_price,
                priced_quantity=item.priced_quantity,
                market_value=item.market_value,
                purchase_date=item.purchase_date,
            )
            if modified:
                batch.applied_count += 1
            else:
                batch.skipped_count += 1

        batch.missing_storages = self._find_missing_storages(batch, target_collection)
        return batch
