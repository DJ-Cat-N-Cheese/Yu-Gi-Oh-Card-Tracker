from __future__ import annotations

from typing import Dict, Optional, Tuple

from src.core.models import (
    Collection,
    CollectionCard,
    CollectionEntry,
    CollectionVariant,
    language_key,
    StorageDefinition,
)
from src.core.stack_cost import Cost, entry_cost, merge_stack, set_cost
from src.core.stack_origin import stack_key
from src.core.utils import generate_variant_id
from src.services.collection_editor import _normalize_storage_position
from src.services.importers.models import (
    MergeStorageConflictPolicy,
    PurchasePriceMergePolicy,
)


def _clone_model(obj):
    if hasattr(obj, "model_copy"):
        return obj.model_copy(deep=True)
    return obj.copy(deep=True)


def _unique_storage_name(base_name: str, suffix: str, existing_names: set[str]) -> str:
    candidate = f"{base_name} ({suffix})" if suffix else f"{base_name} (2)"
    if candidate not in existing_names:
        return candidate
    idx = 2
    while True:
        candidate = f"{base_name} ({idx})"
        if candidate not in existing_names:
            return candidate
        idx += 1


class CollectionMerger:
    """
    Metadata-preserving merger for two Collection objects.
    Preserves storage_definitions (with configurable conflict policy),
    storage location and position, known purchase cost (added up, or priced as in A),
    market_value, purchase_date, and variant image_id without mutating inputs.
    """

    @staticmethod
    def merge(
        collection_a: Collection,
        collection_b: Collection,
        name: Optional[str] = None,
        description: Optional[str] = None,
        storage_conflict_policy: MergeStorageConflictPolicy = MergeStorageConflictPolicy.KEEP_A,
        purchase_price_policy: PurchasePriceMergePolicy = PurchasePriceMergePolicy.WEIGHTED_AVERAGE,
        moved: Optional[Tuple[Dict[str, str], Dict[str, str]]] = None,
        renamed_storages: Optional[Dict[str, str]] = None,
    ) -> Collection:
        """``moved``: two empty dicts, for A and B, that are filled with ``{stack: the one it is in now}``.
        ``renamed_storages``: an empty one for the storages of B that have another name now."""
        merged_name = name if name is not None else f"{collection_a.name} + {collection_b.name}"
        merged_desc = description if description is not None else (collection_a.description or collection_b.description or "")

        # 1. Merge storage_definitions and build rename map for collection_b
        storage_by_name: Dict[str, StorageDefinition] = {}
        storage_order: list[str] = []
        for sdef in collection_a.storage_definitions:
            storage_by_name[sdef.name] = _clone_model(sdef)
            if sdef.name not in storage_order:
                storage_order.append(sdef.name)

        b_storage_remap: Dict[str, str] = {}
        for sdef in collection_b.storage_definitions:
            if sdef.name not in storage_by_name:
                storage_by_name[sdef.name] = _clone_model(sdef)
                storage_order.append(sdef.name)
            else:
                if storage_conflict_policy == MergeStorageConflictPolicy.KEEP_A:
                    continue
                elif storage_conflict_policy == MergeStorageConflictPolicy.KEEP_B:
                    storage_by_name[sdef.name] = _clone_model(sdef)
                elif storage_conflict_policy == MergeStorageConflictPolicy.RENAME_B:
                    new_name = _unique_storage_name(
                        sdef.name,
                        collection_b.name,
                        set(storage_by_name.keys()),
                    )
                    cloned = _clone_model(sdef)
                    cloned.name = new_name
                    storage_by_name[new_name] = cloned
                    storage_order.append(new_name)
                    b_storage_remap[sdef.name] = new_name

        if renamed_storages is not None:
            renamed_storages.update(b_storage_remap)

        # 2. Index cards, variants, and entries from collection_a
        merged_cards: Dict[int, CollectionCard] = {}
        card_order: list[int] = []

        def _ensure_card(card_id: int, card_name: str) -> CollectionCard:
            if card_id not in merged_cards:
                merged_cards[card_id] = CollectionCard(card_id=card_id, name=card_name, variants=[])
                card_order.append(card_id)
            return merged_cards[card_id]

        def _ensure_variant(target_card: CollectionCard, src_variant: CollectionVariant) -> CollectionVariant:
            vid = src_variant.variant_id or generate_variant_id(
                target_card.card_id,
                src_variant.set_code,
                src_variant.rarity,
                src_variant.image_id,
            )
            for existing in target_card.variants:
                if existing.variant_id == vid:
                    if existing.image_id is None and src_variant.image_id is not None:
                        existing.image_id = src_variant.image_id
                    return existing
            created = CollectionVariant(
                variant_id=vid,
                set_code=src_variant.set_code,
                rarity=src_variant.rarity,
                image_id=src_variant.image_id,
                entries=[],
            )
            target_card.variants.append(created)
            return created

        def _entry_key(entry: CollectionEntry, storage_loc: Optional[str]) -> tuple:
            return (entry.condition, language_key(entry.language), entry.first_edition, storage_loc,
                    _normalize_storage_position(entry.storage_position))

        def _merge_entry(target_variant: CollectionVariant, src_entry: CollectionEntry, mapped_storage: Optional[str]) -> None:
            if src_entry.quantity <= 0:
                return
            key = _entry_key(src_entry, mapped_storage)
            existing = next(
                (e for e in target_variant.entries if _entry_key(e, e.storage_location) == key),
                None,
            )
            if existing is None:
                cloned_entry = _clone_model(src_entry)
                cloned_entry.storage_location = mapped_storage
                target_variant.entries.append(cloned_entry)
                return

            # Copies without a known price stay without one under both policies.
            old = entry_cost(existing)
            merge_stack(existing, src_entry)
            if purchase_price_policy == PurchasePriceMergePolicy.KEEP_EXISTING and old.priced:
                priced = entry_cost(existing).priced
                set_cost(existing, Cost(priced, priced * old.unit))
            if (src_entry.market_value or 0.0) > 0:
                existing.market_value = src_entry.market_value

        def _note(side: int, card: CollectionCard, variant: CollectionVariant, entry: CollectionEntry,
                  target: CollectionVariant, storage: Optional[str]) -> None:
            if moved is not None:
                now = next((e for e in target.entries if _entry_key(e, e.storage_location) == _entry_key(entry, storage)), None)
                if now is not None:
                    moved[side][stack_key(card.card_id, variant.variant_id, vars(entry))] = stack_key(card.card_id, target.variant_id, vars(now))

        # Copy A
        for card in collection_a.cards:
            t_card = _ensure_card(card.card_id, card.name)
            for variant in card.variants:
                t_var = _ensure_variant(t_card, variant)
                for entry in variant.entries:
                    _merge_entry(t_var, entry, entry.storage_location)
                    _note(0, card, variant, entry, t_var, entry.storage_location)

        # Merge B (applying storage rename map if RENAME_B)
        for card in collection_b.cards:
            t_card = _ensure_card(card.card_id, card.name)
            for variant in card.variants:
                t_var = _ensure_variant(t_card, variant)
                for entry in variant.entries:
                    loc = entry.storage_location
                    if loc is not None and loc in b_storage_remap:
                        loc = b_storage_remap[loc]
                    _merge_entry(t_var, entry, loc)
                    _note(1, card, variant, entry, t_var, loc)

        return Collection(
            name=merged_name,
            description=merged_desc,
            cards=[merged_cards[cid] for cid in card_order if merged_cards[cid].variants],
            storage_definitions=[storage_by_name[sname] for sname in storage_order],
        )
