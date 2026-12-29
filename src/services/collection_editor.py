from src.core.models import Collection, CollectionCard, CollectionVariant, CollectionEntry, ApiCard, language_key, meant_first
from src.core import stack_origin
from src.core.stack_cost import UNKNOWN, EditError, check_stack, add_copies, cost_from, merge_stack, set_cost, set_price, take_copies
from src.core.utils import LANGUAGE_COUNTRY_MAP, generate_variant_id, printing_variant_id
from src.services import printing_names
import re
from typing import Any, Dict, List, Optional

def _normalize_storage_position(position: Optional[str]) -> Optional[str]:
    if position is None:
        return None
    cleaned = position.strip()
    return cleaned if cleaned else None


def remove_entry(variant: CollectionVariant, entry: CollectionEntry) -> None:
    """Take exactly this entry out. ``list.remove`` compares values: of two stacks
    that just became equal it can drop the other one, and its copies are lost."""
    variant.entries = [other for other in variant.entries if other is not entry]


def _variant_id(collection: Collection, api_card: ApiCard, set_code: str, rarity: str, image_id: Optional[int]) -> str:
    """The id for a printing given by its details. Owned printings keep the id they have."""
    card = next((one for one in collection.cards if one.card_id == api_card.id), None)
    said = printing_names.meant_id(api_card.id, card.variants if card else [], set_code, rarity, image_id)
    if said:
        return said
    plain = generate_variant_id(api_card.id, set_code, rarity, image_id)
    if card and any(v.variant_id == plain for v in card.variants):
        return plain
    return printing_variant_id(api_card, set_code, rarity, image_id)


def _spelled(language: str) -> str:
    """How a new stack writes it: codes in capitals; anything else, such as ``Unknown``, stays."""
    return language_key(language) if language_key(language) in LANGUAGE_COUNTRY_MAP else language


class CollectionEditor:
    @staticmethod
    def _merge_duplicate_entries(variant: CollectionVariant) -> bool:
        """Merges entries sharing identical identity keys (condition, language, 1st ed, location, position).

        Copies and known purchase cost add up (``src.core.stack_cost``)."""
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
                merge_stack(existing, entry)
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

        target_entry = CollectionEditor._find_entry(target_variant, condition, language, first_edition,
                                                    storage_location, storage_position)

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
            if (language_key(e.language) == language_key(language) and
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
        storage_position: Optional[str] = None,
        priced_quantity: Optional[int] = None
    ) -> bool:
        """
        Applies a change (add, set, remove) to a collection.
        Returns True if the collection was modified, False otherwise.

        Cost (``src.core.stack_cost``): added copies bring ``purchase_price`` or
        stay unpriced; SET with ``purchase_price`` prices every copy, without it
        only the difference in copies is added (unpriced) or removed.
        ``priced_quantity``: the price covers only that many of the copies.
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
             target_variant_id = _variant_id(collection, api_card, set_code, rarity, image_id)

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
            target_entry = CollectionEditor._find_entry(target_variant, condition, language, first_edition,
                                                        storage_location, norm_pos)

            # 5. Calculate New Quantity
            final_quantity = 0
            current_quantity = target_entry.quantity if target_entry else 0

            if mode == 'SET':
                final_quantity = quantity
            elif mode == 'ADD':
                final_quantity = current_quantity + quantity
            check_stack(current_quantity, final_quantity)

            # 6. Apply Quantity Change
            added_cost = cost_from(quantity, purchase_price, priced_quantity)
            if final_quantity > 0:
                if target_entry:
                    before = target_entry.model_dump()
                    delta = final_quantity - current_quantity
                    if delta > 0:
                        add_copies(target_entry, delta, added_cost if mode == 'ADD' else UNKNOWN)
                    elif delta < 0:
                        take_copies(target_entry, -delta)
                    if mode == 'SET':
                        if purchase_price is not None:
                            set_price(target_entry, purchase_price)
                            if priced_quantity is not None:
                                set_cost(target_entry, added_cost)
                        if market_value is not None:
                            target_entry.market_value = market_value
                        if purchase_date is not None:
                            target_entry.purchase_date = purchase_date
                    elif quantity > 0:
                        if market_value is not None and market_value > 0:
                            target_entry.market_value = market_value
                        if purchase_date is not None and not target_entry.purchase_date:
                            target_entry.purchase_date = purchase_date
                    if target_entry.model_dump() != before:
                        modified = True
                else:
                    target_entry = CollectionEntry(
                        condition=condition,
                        language=_spelled(language),
                        first_edition=first_edition,
                        quantity=final_quantity,
                        storage_location=storage_location,
                        storage_position=norm_pos,
                        purchase_price=purchase_price or None,  # no price is unknown, not 0
                        market_value=market_value if market_value is not None else 0.0,
                        purchase_date=purchase_date,
                    )
                    if priced_quantity is not None:
                        set_cost(target_entry, added_cost)
                    target_variant.entries.append(target_entry)
                    modified = True
            else:
                if target_entry:
                    remove_entry(target_variant, target_entry)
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

        if quantity <= 0:
            return False
        target_variant_id = variant_id or _variant_id(collection, api_card, set_code, rarity, image_id)
        card = next(c for c in collection.cards if c.card_id == api_card.id)
        variant = next(v for v in card.variants if v.variant_id == target_variant_id)
        source = CollectionEditor._find_entry(variant, condition, language, first_edition, from_storage, norm_from_pos)

        # The moved copies keep everything known about them: cost, dates, value.
        moved = CollectionEditor.split_entry(source, quantity)
        moved.storage_location, moved.storage_position = to_storage, norm_to_pos
        if source.quantity <= 0:
            remove_entry(variant, source)
        CollectionEditor.place_entry(variant, moved)
        return True

    @staticmethod
    def _find_entry(variant: CollectionVariant, condition: str, language: str, first_edition: bool,
                    storage_location: Optional[str], storage_position: Optional[str]) -> Optional[CollectionEntry]:
        """The stack of exactly this place. The language may be spelled either way; if an older file has one stack of
        each spelling there, the one spelled as asked."""
        position = _normalize_storage_position(storage_position)
        found = [e for e in variant.entries
                 if e.condition == condition and language_key(e.language) == language_key(language)
                 and e.first_edition == first_edition and e.storage_location == storage_location
                 and _normalize_storage_position(e.storage_position) == position]
        return next(iter(meant_first(found, language)), None)

    @staticmethod
    def split_entry(entry: CollectionEntry, quantity: int) -> CollectionEntry:
        """Take ``quantity`` copies out of ``entry`` as a new, unplaced stack with
        their share of the cost. The caller removes ``entry`` if it is empty."""
        part = entry.model_copy()
        cost = take_copies(entry, quantity)
        part.quantity = quantity
        set_cost(part, cost)
        stack_origin.split(entry, part)
        return part

    @staticmethod
    def place_entry(variant: CollectionVariant, entry: CollectionEntry) -> CollectionEntry:
        """Put a stack into ``variant``, merging it with one of the same identity."""
        twin = CollectionEditor._find_entry(variant, entry.condition, entry.language, entry.first_edition,
                                            entry.storage_location, entry.storage_position)
        if twin is None:
            variant.entries.append(entry)
            return entry
        merge_stack(twin, entry)
        return twin

    @staticmethod
    def correct_printing(collection: Collection, card_id: int, variant_id: str, new_id: str, set_code: str,
                         rarity: str, *, join: str = "equal") -> bool:
        """Give a printing its right set code and rarity. Every stack stays as it is, with its number, cost, dates,
        storage and position. If the collection already has the right printing, the stacks go there. ``join`` says when
        two in the same place become one: ``never``, ``equal`` (only their number differs) or ``always``. Returns
        False, with nothing changed, if that forbids it."""
        card = next(c for c in collection.cards if c.card_id == card_id)
        variant = next(v for v in card.variants if v.variant_id == variant_id)
        target = next((v for v in card.variants if v.variant_id == new_id and v is not variant), None)
        if target is None:
            variant.variant_id, variant.set_code, variant.rarity = new_id, set_code, rarity
            return True

        if not CollectionEditor._join(variant, target, join):
            return False
        card.variants.remove(variant)
        return True

    @staticmethod
    def _join(variant: CollectionVariant, target: CollectionVariant, join: str) -> bool:
        """Put all stacks of ``variant`` into ``target``; ``join`` as in :meth:`correct_printing`."""
        def details(entry: CollectionEntry) -> tuple:
            return entry.purchase_price or 0, entry.priced_quantity, entry.purchase_date, entry.market_value or 0, entry.scanned_at

        for entry in variant.entries:
            twin = CollectionEditor._find_entry(target, entry.condition, entry.language, entry.first_edition,
                                                entry.storage_location, entry.storage_position)
            if twin and join != "always" and (join == "never" or details(twin) != details(entry) or entry.priced_quantity is not None):
                return False
        for entry in list(variant.entries):
            CollectionEditor.place_entry(target, entry)
        return True

    @staticmethod
    def correct_stacks(collection: Collection, card_id: int, variant_id: str, moving: List[CollectionEntry], new_id: str, set_code: str, rarity: str,
                       new_language: str) -> int:
        """These stacks of a printing are of another printing, or in another language. They join stacks that are there
        already. Returns how many copies that are."""
        card = next(c for c in collection.cards if c.card_id == card_id)
        variant = next(v for v in card.variants if v.variant_id == variant_id)
        variant.entries = [entry for entry in variant.entries if not any(entry is one for one in moving)]
        target = next((v for v in card.variants if v.variant_id == new_id), None)
        if target is None:
            target = CollectionVariant(variant_id=new_id, set_code=set_code, rarity=rarity, image_id=variant.image_id, entries=[])
            card.variants.append(target)
        copies = sum(entry.quantity for entry in moving)
        for entry in moving:
            entry.language = new_language
            CollectionEditor.place_entry(target, entry)
        if not variant.entries:
            card.variants.remove(variant)
        return copies

    @staticmethod
    def move_to_card(collection: Collection, card_id: int, variant_id: str, to_card: int, name: str, new_id: str,
                     image_id: Optional[int], *, join: str = "equal") -> Optional[str]:
        """A printing that was stored with the wrong card goes to the right one, with every stack as it is. ``join`` is as in
        :meth:`correct_printing`. Returns the id it has there: that of the same printing, if the card has it already.
        None, with nothing changed, if ``join`` forbids it."""
        card = next(c for c in collection.cards if c.card_id == card_id)
        variant = next(v for v in card.variants if v.variant_id == variant_id)
        there = next((c for c in collection.cards if c.card_id == to_card), None)
        target = next((v for v in there.variants if v.variant_id == new_id or (v.set_code, v.rarity, v.image_id) == (
            variant.set_code, variant.rarity, image_id)), None) if there else None
        if target is not None and not CollectionEditor._join(variant, target, join):
            return None
        card.variants.remove(variant)
        if target is None:
            variant.variant_id, variant.image_id = new_id, image_id
            if there is None:
                there = CollectionCard(card_id=to_card, name=name, variants=[])
                collection.cards.insert(collection.cards.index(card), there)
            there.variants.append(variant)
        if not card.variants:
            collection.cards.remove(card)
        return target.variant_id if target else new_id

    @staticmethod
    def update_stack(
        collection: Collection,
        card_id: int,
        variant_id: str,
        *,
        condition: str,
        language: str,
        first_edition: bool,
        storage_location: Optional[str],
        storage_position: Optional[str] = None,
        new_set_code: Optional[str] = None,
        changes: Optional[Dict[str, Any]] = None,
    ) -> int:
        """
        Changes ``condition``, ``language``, ``first_edition`` or ``storage_location``
        (the keys of ``changes``) of a whole stack in one step.

        The stack keeps its position (unless it goes to another storage), its
        cost, dates and value, and merges with a stack that already has the new
        properties. ``new_set_code`` moves it to that printing of the card.
        Returns how many copies were changed (0: nothing to do).
        """
        changes = changes or {}
        unknown = set(changes) - {'condition', 'language', 'first_edition', 'storage_location'}
        if unknown:
            raise ValueError(f"Unknown stack properties: {', '.join(sorted(unknown))}")
        card = next((c for c in collection.cards if c.card_id == card_id), None)
        variant = next((v for v in card.variants if v.variant_id == variant_id), None) if card else None
        entry = CollectionEditor._find_entry(variant, condition, language, first_edition, storage_location,
                                             storage_position) if variant else None
        if entry is None:
            return 0
        changes = {name: value for name, value in changes.items() if getattr(entry, name) != value}
        if new_set_code == variant.set_code:
            new_set_code = None
        if not changes and not new_set_code:
            return 0
        remove_entry(variant, entry)
        for name, value in changes.items():
            setattr(entry, name, value)
        if 'storage_location' in changes:
            entry.storage_position = None  # a position belongs to the old storage
        target = variant
        if new_set_code:
            new_id = generate_variant_id(card_id, new_set_code, variant.rarity, variant.image_id)
            target = next((v for v in card.variants if v.variant_id == new_id), None)
            if target is None:
                target = CollectionVariant(variant_id=new_id, set_code=new_set_code, rarity=variant.rarity,
                                           image_id=variant.image_id, entries=[])
                card.variants.append(target)
        quantity = entry.quantity
        CollectionEditor.place_entry(target, entry)
        if not variant.entries:
            card.variants.remove(variant)
        return quantity

    @staticmethod
    def stacks_in(
        collection: Collection,
        card_id: int,
        variant_id: str,
        language: str,
        condition: str,
        first_edition: bool,
    ) -> List[CollectionEntry]:
        """Every stack of a card configuration, in all storages and positions."""
        return [e for c in collection.cards if c.card_id == card_id
                for v in c.variants if v.variant_id == variant_id
                for e in v.entries
                if language_key(e.language) == language_key(language) and e.condition == condition
                and e.first_edition == first_edition]

    @staticmethod
    def remove_from_storage(
        collection: Collection,
        card_id: int,
        variant_id: str,
        *,
        language: str,
        condition: str,
        first_edition: bool,
        storage_location: Optional[str],
        quantity: Optional[int] = None,
    ) -> int:
        """
        Removes copies (``None``: all) from one storage, whatever slot or divider
        they are in; copies without a position go first. Returns how many were
        removed, which is less than asked if the storage holds fewer.
        """
        stacks = [e for e in CollectionEditor.stacks_in(collection, card_id, variant_id, language, condition,
                                                        first_edition) if e.storage_location == storage_location]
        stacks.sort(key=lambda e: _normalize_storage_position(e.storage_position) or '')
        stacks = meant_first(stacks, language)
        left = sum(e.quantity for e in stacks) if quantity is None else quantity
        removed = 0
        for entry in stacks:
            take = min(entry.quantity, left - removed)
            if take > 0:
                take_copies(entry, take)
                removed += take
        if removed:
            CollectionEditor.drop_empty(collection, card_id)
        return removed

    @staticmethod
    def apply_copies(
        collection: Collection,
        api_card: ApiCard,
        *,
        set_code: str,
        rarity: str,
        language: str,
        quantity: int,
        condition: str,
        first_edition: bool,
        image_id: Optional[int] = None,
        variant_id: Optional[str] = None,
        mode: str = 'ADD',
        storage_location: Optional[str] = None,
    ) -> None:
        """
        Add, subtract or set copies the way the card view asks for them: it knows
        the storage, but not in which slots or dividers the copies are.

        Copies are taken from any slot of the storage. If "no storage" is given
        but every copy is in one storage, they are taken from there; if they are
        in several storages, :class:`EditError` names them.
        """
        if mode not in ('ADD', 'SET'):
            raise EditError(f"Unknown change {mode}.")
        variant_id = variant_id or _variant_id(collection, api_card, set_code, rarity, image_id)
        stacks = CollectionEditor.stacks_in(collection, api_card.id, variant_id, language, condition, first_edition)
        owned: dict = {}
        for entry in stacks:
            owned[entry.storage_location] = owned.get(entry.storage_location, 0) + entry.quantity
        delta = quantity if mode == 'ADD' else quantity - owned.get(storage_location, 0)
        if delta > 0:
            CollectionEditor.apply_change(
                collection, api_card, set_code, rarity, language, delta, condition, first_edition,
                image_id=image_id, variant_id=variant_id, mode='ADD', storage_location=storage_location)
            return
        if not delta and not (mode == 'SET' and quantity == 0):
            return
        if not owned.get(storage_location):
            if not owned:
                raise EditError("You do not own this card in this language, condition and edition; nothing was changed.")
            places = ", ".join(f"{place or 'no storage'}: {count}"
                               for place, count in sorted(owned.items(), key=lambda item: item[0] or ''))
            if storage_location is not None or len(owned) > 1:
                raise EditError(f"There are no copies in {storage_location or 'no storage'} ({places}). "
                                "Choose the storage first; nothing was changed.")
            storage_location = next(iter(owned))
        CollectionEditor.remove_from_storage(
            collection, api_card.id, variant_id, language=language, condition=condition, first_edition=first_edition,
            storage_location=storage_location,
            quantity=None if mode == 'SET' and quantity == 0 else -delta)

    @staticmethod
    def drop_empty(collection: Collection, card_id: int) -> None:
        """Removes empty stacks, printings and cards for ``card_id``."""
        for card in [c for c in collection.cards if c.card_id == card_id]:
            for variant in list(card.variants):
                variant.entries = [e for e in variant.entries if e.quantity > 0]
                if not variant.entries:
                    card.variants.remove(variant)
            if not card.variants:
                collection.cards.remove(card)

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
    def rename_sections(collection: Collection, storage: str, names: Dict[str, Optional[str]]) -> bool:
        """The copies in these sections of a box get the new name; ``None`` takes them out of the section only.
        All names change at once, so two sections can swap theirs. Returns True if any changes were made."""
        modified = False
        for card in collection.cards:
            for variant in card.variants:
                changed = False
                for entry in variant.entries:
                    if entry.storage_location != storage or not entry.storage_position:
                        continue
                    section = re.sub(r"^Div:\s*", "", entry.storage_position.strip(), flags=re.IGNORECASE)
                    if section in names:
                        new = names[section]
                        entry.storage_position = f"Div: {new}" if new else None
                        changed = modified = True
                if changed:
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
