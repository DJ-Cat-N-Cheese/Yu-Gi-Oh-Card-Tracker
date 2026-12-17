from src.core.models import Collection, CollectionCard, CollectionVariant, CollectionEntry, ApiCard
from src.core.utils import generate_variant_id
from typing import Optional

def _normalize_storage_position(position: Optional[str]) -> Optional[str]:
    if position is None:
        return None
    cleaned = position.strip()
    return cleaned if cleaned else None


class CollectionEditor:
    @staticmethod
    def _merge_duplicate_entries(variant: CollectionVariant) -> bool:
        """Merges entries sharing identical identity keys (condition, language, 1st ed, location, position)."""
        merged = []
        by_key = {}
        changed = False
        for entry in variant.entries:
            norm_pos = _normalize_storage_position(entry.storage_position)
            if entry.storage_position != norm_pos:
                entry.storage_position = norm_pos
            key = (
                entry.condition,
                entry.language,
                entry.first_edition,
                entry.storage_location,
                norm_pos,
            )
            existing = by_key.get(key)
            if existing is not None:
                existing.quantity += entry.quantity
                changed = True
            else:
                by_key[key] = entry
                merged.append(entry)
        if changed:
            variant.entries = merged
        return changed

    @staticmethod
    def get_quantity(
        collection: Collection,
        card_id: int,
        variant_id: Optional[str] = None,
        set_code: Optional[str] = None,
        rarity: Optional[str] = None,
        image_id: Optional[int] = None,
        language: str = 'EN',
        condition: str = 'Near Mint',
        first_edition: bool = False,
        storage_location: Optional[str] = None,
        storage_position: Optional[str] = None
    ) -> int:
        """
        Returns the quantity of a specific card entry (specific storage location and optional position).
        """
        target_card = next((c for c in collection.cards if c.card_id == card_id), None)
        if not target_card:
            return 0

        target_variant_id = variant_id
        if not target_variant_id and set_code and rarity:
             target_variant_id = generate_variant_id(card_id, set_code, rarity, image_id)

        if not target_variant_id:
            return 0

        target_variant = next((v for v in target_card.variants if v.variant_id == target_variant_id), None)
        if not target_variant:
            return 0

        norm_pos = _normalize_storage_position(storage_position)
        target_entry = next((e for e in target_variant.entries
                             if e.language == language and
                                e.condition == condition and
                                e.first_edition == first_edition and
                                e.storage_location == storage_location and
                                _normalize_storage_position(e.storage_position) == norm_pos), None)

        return target_entry.quantity if target_entry else 0

    @staticmethod
    def get_total_quantity(
        collection: Collection,
        card_id: int,
        variant_id: Optional[str] = None,
        set_code: Optional[str] = None,
        rarity: Optional[str] = None,
        image_id: Optional[int] = None,
        language: str = 'EN',
        condition: str = 'Near Mint',
        first_edition: bool = False
    ) -> int:
        """
        Returns the total quantity of a card configuration across all storage locations.
        """
        target_card = next((c for c in collection.cards if c.card_id == card_id), None)
        if not target_card:
            return 0

        target_variant_id = variant_id
        if not target_variant_id and set_code and rarity:
             target_variant_id = generate_variant_id(card_id, set_code, rarity, image_id)

        if not target_variant_id:
            return 0

        target_variant = next((v for v in target_card.variants if v.variant_id == target_variant_id), None)
        if not target_variant:
            return 0

        total = 0
        for e in target_variant.entries:
            if (e.language == language and
                e.condition == condition and
                e.first_edition == first_edition):
                total += e.quantity
        return total

    @staticmethod
    def apply_change(
        collection: Collection,
        api_card: ApiCard,
        set_code: str,
        rarity: str,
        language: str,
        quantity: int,
        condition: str,
        first_edition: bool,
        image_id: Optional[int] = None,
        variant_id: Optional[str] = None,
        mode: str = 'SET',
        storage_location: Optional[str] = None,
        purchase_price: Optional[float] = None,
        market_value: Optional[float] = None,
        purchase_date: Optional[str] = None,
        storage_position: Optional[str] = None
    ) -> bool:
        """
        Applies a change (add, set, remove) to a collection.
        Returns True if the collection was modified, False otherwise.
        """
        modified = False
        norm_pos = _normalize_storage_position(storage_position)

        # 1. Find or Create CollectionCard
        target_card = None
        for c in collection.cards:
            if c.card_id == api_card.id:
                target_card = c
                break

        if not target_card:
            # If removing/setting 0 and it doesn't exist, do nothing
            if quantity <= 0 and mode == 'SET':
                return False
            # Only create if we are adding positive amount
            if (mode == 'ADD' and quantity <= 0) or (mode == 'SET' and quantity <= 0):
                return False

            target_card = CollectionCard(card_id=api_card.id, name=api_card.name)
            collection.cards.append(target_card)
            modified = True

        # 2. Determine Variant ID
        target_variant_id = variant_id
        if not target_variant_id:
             target_variant_id = generate_variant_id(api_card.id, set_code, rarity, image_id)

        # 3. Find or Create CollectionVariant
        target_variant = None
        for v in target_card.variants:
            if v.variant_id == target_variant_id:
                target_variant = v
                break

        if not target_variant:
             # Need to add if quantity > 0
             should_add = False
             if mode == 'SET' and quantity > 0: should_add = True
             elif mode == 'ADD' and quantity > 0: should_add = True

             if should_add:
                 target_variant = CollectionVariant(
                     variant_id=target_variant_id,
                     set_code=set_code,
                     rarity=rarity,
                     image_id=image_id
                 )
                 target_card.variants.append(target_variant)
                 modified = True

        if target_variant:
            # 4. Find or Create CollectionEntry
            target_entry = None
            for e in target_variant.entries:
                if (e.condition == condition and
                    e.language == language and
                    e.first_edition == first_edition and
                    e.storage_location == storage_location and
                    _normalize_storage_position(e.storage_position) == norm_pos):
                    target_entry = e
                    break

            # 5. Calculate New Quantity
            final_quantity = 0
            current_quantity = target_entry.quantity if target_entry else 0

            if mode == 'SET':
                final_quantity = quantity
            elif mode == 'ADD':
                final_quantity = current_quantity + quantity

            # 6. Apply Quantity Change
            if final_quantity > 0:
                if target_entry:
                    if target_entry.quantity != final_quantity:
                        target_entry.quantity = final_quantity
                        modified = True

                    if mode == 'SET':
                        if purchase_price is not None and target_entry.purchase_price != purchase_price:
                            target_entry.purchase_price = purchase_price
                            modified = True
                        if market_value is not None and target_entry.market_value != market_value:
                            target_entry.market_value = market_value
                            modified = True
                        if purchase_date is not None and target_entry.purchase_date != purchase_date:
                            target_entry.purchase_date = purchase_date
                            modified = True
                    elif mode == 'ADD' and quantity > 0:
                        if purchase_price is not None and purchase_price > 0:
                            existing_price = target_entry.purchase_price or 0.0
                            if existing_price > 0 and current_quantity > 0:
                                weighted = round(
                                    (current_quantity * existing_price + quantity * purchase_price) / final_quantity,
                                    4,
                                )
                                if target_entry.purchase_price != weighted:
                                    target_entry.purchase_price = weighted
                                    modified = True
                            elif target_entry.purchase_price != purchase_price:
                                target_entry.purchase_price = purchase_price
                                modified = True
                        if market_value is not None and market_value > 0 and target_entry.market_value != market_value:
                            target_entry.market_value = market_value
                            modified = True
                        if purchase_date is not None and not target_entry.purchase_date:
                            target_entry.purchase_date = purchase_date
                            modified = True
                else:
                    target_variant.entries.append(CollectionEntry(
                        condition=condition,
                        language=language,
                        first_edition=first_edition,
                        quantity=final_quantity,
                        storage_location=storage_location,
                        storage_position=norm_pos,
                        purchase_price=purchase_price if purchase_price is not None else 0.0,
                        market_value=market_value if market_value is not None else 0.0,
                        purchase_date=purchase_date,
                    ))
                    modified = True
            else:
                if target_entry:
                    target_variant.entries.remove(target_entry)
                    modified = True

            # 7. Cleanup Empty Variant
            if not target_variant.entries:
                target_card.variants.remove(target_variant)
                modified = True

        # 8. Cleanup Empty Card
        if not target_card.variants:
            if target_card in collection.cards:
                collection.cards.remove(target_card)
                modified = True

        return modified

    @staticmethod
    def move_card(
        collection: Collection,
        api_card: ApiCard,
        set_code: str,
        rarity: str,
        language: str,
        condition: str,
        first_edition: bool,
        from_storage: Optional[str],
        to_storage: Optional[str],
        quantity: int = 1,
        image_id: Optional[int] = None,
        variant_id: Optional[str] = None,
        from_position: Optional[str] = None,
        to_position: Optional[str] = None
    ) -> bool:
        """
        Moves a specific quantity of a card from one storage location/position to another.
        """
        norm_from_pos = _normalize_storage_position(from_position)
        norm_to_pos = _normalize_storage_position(to_position)

        if from_storage == to_storage and norm_from_pos == norm_to_pos:
            return False

        # Verify availability
        available = CollectionEditor.get_quantity(
            collection, api_card.id, variant_id, set_code, rarity, image_id,
            language, condition, first_edition, from_storage,
            storage_position=norm_from_pos
        )

        if available < quantity:
            return False

        # Preserve entry metadata when moving between storages
        src_purchase_price = None
        src_market_value = None
        src_purchase_date = None
        target_variant_id = variant_id or generate_variant_id(api_card.id, set_code, rarity, image_id)
        src_card = next((c for c in collection.cards if c.card_id == api_card.id), None)
        if src_card:
            src_var = next((v for v in src_card.variants if v.variant_id == target_variant_id), None)
            if src_var:
                src_entry = next(
                    (
                        e for e in src_var.entries
                        if e.language == language
                        and e.condition == condition
                        and e.first_edition == first_edition
                        and e.storage_location == from_storage
                        and _normalize_storage_position(e.storage_position) == norm_from_pos
                    ),
                    None,
                )
                if src_entry:
                    src_purchase_price = src_entry.purchase_price
                    src_market_value = src_entry.market_value
                    src_purchase_date = src_entry.purchase_date

        # Remove from Source
        removed = CollectionEditor.apply_change(
            collection, api_card, set_code, rarity, language, -quantity,
            condition, first_edition, image_id, variant_id, mode='ADD',
            storage_location=from_storage,
            storage_position=norm_from_pos
        )

        # Add to Target
        added = CollectionEditor.apply_change(
            collection, api_card, set_code, rarity, language, quantity,
            condition, first_edition, image_id, variant_id, mode='ADD',
            storage_location=to_storage,
            purchase_price=src_purchase_price,
            market_value=src_market_value,
            purchase_date=src_purchase_date,
            storage_position=norm_to_pos
        )

        return removed or added

    @staticmethod
    def rename_storage_location(collection: Collection, old_name: str, new_name: str) -> bool:
        """
        Updates all references of a storage location in the collection to a new name.
        Returns True if any changes were made.
        """
        if old_name == new_name:
            return False

        modified = False
        for card in collection.cards:
            for variant in card.variants:
                variant_changed = False
                for entry in variant.entries:
                    if entry.storage_location == old_name:
                        entry.storage_location = new_name
                        modified = True
                        variant_changed = True
                if variant_changed:
                    CollectionEditor._merge_duplicate_entries(variant)

        return modified

    @staticmethod
    def clear_storage_location(
        collection: Collection,
        storage_name: str,
        remap_to: Optional[str] = None
    ) -> int:
        """
        Clears or remaps all entries assigned to `storage_name`, clearing their
        storage_position so no orphaned references remain after storage deletion.
        Merges any resulting duplicate entry stacks. Returns count of affected entries.
        """
        if not collection or not storage_name:
            return 0

        target_loc = remap_to if remap_to and remap_to != storage_name else None
        affected = 0
        for card in collection.cards:
            for variant in card.variants:
                variant_changed = False
                for entry in variant.entries:
                    if entry.storage_location == storage_name:
                        entry.storage_location = target_loc
                        entry.storage_position = None
                        affected += 1
                        variant_changed = True
                if variant_changed:
                    CollectionEditor._merge_duplicate_entries(variant)

        return affected
