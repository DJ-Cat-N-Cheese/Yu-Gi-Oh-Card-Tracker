"""When somebody corrects the set code or rarity of a printing in the card catalog, what names it follows (#687):
the copies in the collections, with their purchases and sales, the scans that wait, import drafts, prices and links.

A copy in another language keeps the letters of its language: only the rest of the code is corrected. Nothing is joined,
so the correction can be taken back exactly; it goes back the same way, with the moves the other way round."""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from src.core import rarities
from src.core.models import Collection
from src.core.persistence import moving_files
from src.core.utils import generate_variant_id
from src.services.art_sources import CODE_RE, same_print
from src.services.collection_editor import CollectionEditor
from src.services.ledger.journal import JournalError
from src.services.ledger.service import ConflictError
from src.services.printing_moves import Move, Moves, drafts_lock, files_back, files_follow, ledger_changes, ledger_entry, scans_by

logger = logging.getLogger(__name__)

NAME = "Card catalog correction"
STORE = "catalog_correction"


def code_in(stored: str, old: str, new: str) -> Optional[str]:
    """What a stored code is after ``old`` was corrected to ``new``: the same for the code itself, and for another
    language of it the new code with that language's letters. None: it is not this code."""
    if stored.strip().upper() == old.strip().upper():
        return new
    mine, was, now = (CODE_RE.match(code.strip()) for code in (stored, old, new))
    if not (mine and was and now) or not same_print(stored, old):
        return None
    if (mine["prefix"].upper(), mine["num"].upper()) != (was["prefix"].upper(), was["num"].upper()):
        return None
    return f"{now['prefix']}-{mine['region']}{now['num']}"


def of_collection(collection: Collection, corrections: Sequence[Move], kept: Sequence[str] = ()) -> List[Move]:
    """The printings of a collection that these corrections of the catalog rename. ``kept``: ids of printings the catalog
    has by themselves, which belong to nothing else."""
    found: List[Move] = []
    for card in collection.cards:
        mine = [one for one in corrections if one.card_id == card.card_id]
        if not mine:
            continue
        ids = {variant.variant_id for variant in card.variants}
        for variant in card.variants:
            for one in mine:
                if variant.variant_id != one.old_id and (variant.variant_id in kept or rarities.key(variant.rarity) != rarities.key(one.old_rarity)
                                                          or variant.image_id != one.old_image):
                    continue
                code = code_in(variant.set_code, one.old_code, one.set_code)
                if code is None:
                    continue
                rarity = one.rarity if rarities.key(variant.rarity) == rarities.key(one.old_rarity) else variant.rarity
                new_id = variant.variant_id if variant.variant_id == one.old_id else generate_variant_id(card.card_id, code, rarity, variant.image_id)
                if (code, rarity, new_id) == (variant.set_code, variant.rarity, variant.variant_id):
                    continue
                if new_id != variant.variant_id and new_id in ids:
                    continue  # there already: two printings are never joined here
                found.append(Move(card.card_id, variant.variant_id, new_id, code, rarity, variant.set_code, variant.rarity))
                break
    return found


class PrintingFollow:
    def __init__(self, repair: Any) -> None:
        """``repair``: the catalog repair, whose collections, operations and folders are used."""
        self.repair = repair

    def register(self, operations: Any) -> None:
        operations.add_store(STORE, self._follow, self._locks, self._may_undo)

    @contextmanager
    def _locks(self) -> Iterator[None]:
        with drafts_lock(self.repair.data_dir), moving_files():
            yield

    def _kept_at(self, name: str) -> str:
        return os.path.join(self.repair.store.directory, "corrections", scans_by(name))

    def _follow(self, data: Mapping[str, Any]) -> None:
        if data.get("undoes"):
            files_back(self.repair.data_dir, self._kept_at(data["undoes"]))
        else:
            files_follow(self.repair.data_dir, Moves.load(data["moves"]), self._kept_at(data["operation_id"]))

    def _may_undo(self, operation: Mapping[str, Any]) -> None:
        raise ConflictError("this followed a correction in the card catalog; take the correction back there", operation["id"])

    def apply(self, corrections: Sequence[Move], kept: Sequence[str], name: str) -> int:
        """Bring everything in step. ``name``: of this change, to keep what the other files said. Returns the copies
        that have another code or rarity now. Run off the event loop."""
        from src.services.operations import Parts

        if not corrections:
            return 0
        operations, collections = self.repair.operations, self.repair.collections
        every: Dict[Tuple[int, str, str], Move] = {(m.card_id, m.old_id, m.old_code): m for m in corrections}
        copies = 0
        for filename in collections.list_collections():
            if not of_collection(collections.load_collection(filename), corrections, kept):
                continue

            def prepare(collection: Optional[Collection]) -> Parts:
                nonlocal copies
                moves = of_collection(collection, corrections, kept)
                by_card = {card.card_id: card for card in collection.cards}
                for move in moves:
                    variant = next(v for v in by_card[move.card_id].variants if v.variant_id == move.old_id)
                    copies += variant.total_quantity
                    CollectionEditor.correct_printing(collection, move.card_id, move.old_id, move.new_id, move.set_code, move.rarity)
                    every[move.card_id, move.old_id, move.old_code] = move
                try:
                    entries = ledger_changes(operations.ledger, Moves(moves))
                except (JournalError, ValueError) as exc:
                    logger.error("The purchases of %s keep the old name: %s", filename, exc)
                    entries = {}
                data = {"moves": Moves(moves).dump()}
                return Parts({"printings": len(moves)}, f"{NAME}: {len(moves)} printings corrected",
                             ledger_entry(operations.ledger, entries, NAME) if entries else None,
                             follow=[{"store": STORE, "data": data}], undo_follow=[{"store": STORE, "data": {}}])

            operations.run(NAME, prepare, collection=filename, locks=[self._locks])
        # What no collection has: sold copies, scans, drafts, prices and links.
        rest = Moves(every.values())
        with self._locks():
            try:
                entries = ledger_changes(operations.ledger, rest)
            except (JournalError, ValueError) as exc:
                logger.error("Some purchases keep the old name: %s", exc)
                entries = {}
            if entries:
                ledger_entry(operations.ledger, entries, NAME)(name)
            files_follow(self.data_dir, rest, self._kept_at(name))
        return copies
