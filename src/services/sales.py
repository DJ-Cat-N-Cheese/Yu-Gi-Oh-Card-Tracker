"""A sale (or a loss) takes the copies out of the collection too: one operation, one undo.

The ledger knows purchases and money, the collection knows where a copy lies. Which stack a sold copy comes from
is the owner's choice. If only one choice is possible, it does not have to be sent.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from src.core.models import Collection, CollectionEntry, CollectionVariant, language_key, meant_first
from src.core.persistence import CollectionFile
from src.core.stack_cost import take_copies
from src.services import operations as combined
from src.services.collection_editor import CollectionEditor, remove_entry
from src.services.ledger.model import ADJUST_OUT, NEVER_ARRIVED, ItemRef
from src.services.ledger.service import Complete, ConflictError, Draft, LineInput, Outcome, TransactionInput, _describe, with_revision
from src.services.operations import Operations, Parts
from src.services.sealed.items import held_as
from src.services.sealed.yugioh import same_language

Place = Tuple[Any, CollectionVariant, CollectionEntry]


class StackChoice(BaseModel):
    """Copies of one line and the stack they are taken from."""

    model_config = ConfigDict(extra="forbid")

    line: int = Field(ge=0, description="Which of `lines`, counted from 0")
    quantity: int = Field(ge=1)
    condition: str
    language: str
    first_edition: bool
    storage: Optional[str] = None
    position: Optional[str] = None


class ApplyTo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection: CollectionFile = Field(min_length=1, max_length=200, description="File name of the collection")
    entries: Optional[List[StackChoice]] = Field(None, max_length=5000, description="Default: chosen by itself where "
                                                 "only one choice is possible; otherwise 409 names the stacks")


class SaleService:
    def __init__(self, service: Optional[Operations] = None) -> None:
        self._service = service

    @property
    def operations(self) -> Operations:
        return self._service or combined.operations

    def record(self, data: TransactionInput, apply_to: Optional[ApplyTo], *, allow_duplicate: bool = False, revision: Optional[int] = None,
               request_id: Optional[str] = None, complete: Optional[Complete] = None) -> Outcome:
        """Record a transaction; with ``apply_to`` its cards leave the collection in the same operation."""
        ledger = self.operations.ledger
        if apply_to is None:
            if self.operations.knows(request_id):
                raise ConflictError(f"request id {request_id!r} was already used for something else")
            return ledger.record(data, request_id=request_id, allow_duplicate=allow_duplicate, complete=complete, revision=revision)
        if not any(_leaves(data, line) for line in data.lines):
            raise ValueError("no card of this entry leaves the collection; send it without apply_to")
        ledger.book()  # catches up with the file
        if request_id and request_id in ledger.journal.by_request:
            raise ConflictError(f"request id {request_id!r} was already used for something else")

        def prepare(collection: Collection) -> Parts:
            entry = complete(data, Draft(ledger)) if complete else data
            rows = [(n, line) for n, line in enumerate(entry.lines) if _leaves(entry, line)]
            chosen = apply_to.entries if apply_to.entries is not None else [c for n, line in rows for c in _only_choice(collection, n, line)]
            left = {n: line.quantity for n, line in rows}
            for choice in chosen:
                if choice.line not in left:
                    raise ValueError(f"line {choice.line} is no card that leaves the collection")
                left[choice.line] -= choice.quantity
                if left[choice.line] < 0:
                    raise ValueError(f"{_name(entry.lines[choice.line])}: more copies chosen than the entry has")
                _take(collection, entry.lines[choice.line], choice, os.path.splitext(apply_to.collection)[0])
            missing = [f"{_name(entry.lines[n])}: {count} of {entry.lines[n].quantity} copies were not taken out of the collection"
                       for n, count in left.items() if count]
            return Parts({"warnings": missing} if missing else {}, _describe(entry),
                         lambda key: ledger.record(entry, request_id=key, allow_duplicate=allow_duplicate, revision=revision))

        done = self.operations.run(f"record {data.type}", prepare, collection=apply_to.collection, request_id=request_id,
                                   payload=[data, apply_to, allow_duplicate, *with_revision(revision)])
        return Outcome(done.result, done.operation_id, done.replayed)

    def left_behind(self, transaction_id: str) -> List[str]:
        """What to say when only the ledger entry of such a sale is changed or removed."""
        for record in self.operations.list(limit=1_000_000):
            if record["result"].get("id") == transaction_id and record["name"].startswith("record ") and not record["undone"]:
                return [f"The collection {record['collection']} stays as it is; the copies this entry took out do not come back by "
                        "themselves. Undo brings them back, or add them on the card page."]
        return []


def _leaves(data: TransactionInput, line: LineInput) -> bool:
    out = data.type == "sell" or (data.type == "adjust" and line.reason in ADJUST_OUT and line.reason not in NEVER_ARRIVED)
    return out and line.item is not None and line.item.kind == "card" and line.quantity > 0


def _name(line: LineInput) -> str:
    return line.item.label or line.item.key if line.item else line.label


def _stacks(collection: Collection, item: ItemRef) -> List[Place]:
    """Every stack that can be what the line names, also if the file has the printing under another id."""
    facets, card_id = item.facets, item.key.partition("/")[0]
    return [(card, variant, entry) for card in collection.cards if str(card.card_id) == card_id for variant in card.variants
            if held_as(card, variant).same_item(item) for entry in variant.entries
            if (not facets.get("language") or same_language(entry.language) == same_language(facets["language"]))
            and facets.get("condition") in (None, entry.condition)
            and facets.get("edition") in (None, "1st" if entry.first_edition else "unlimited")]


def _where(entry: CollectionEntry) -> str:
    place = " ".join(p for p in (entry.storage_location, entry.storage_position) if p) or "no storage"
    return f"{entry.quantity} in {place} ({entry.language}, {entry.condition}{', 1st edition' if entry.first_edition else ''})"


def _only_choice(collection: Collection, number: int, line: LineInput) -> List[StackChoice]:
    found = _stacks(collection, line.item)
    if len(found) > 1 and sum(entry.quantity for *_, entry in found) > line.quantity:
        raise ConflictError(f"{_name(line)}: choose which copies leave the collection: " + "; ".join(_where(entry) for *_, entry in found))
    return [StackChoice(line=number, quantity=min(entry.quantity, line.quantity), condition=entry.condition, language=entry.language,
                        first_edition=entry.first_edition, storage=entry.storage_location, position=entry.storage_position)
            for *_, entry in found]


def _take(collection: Collection, line: LineInput, choice: StackChoice, name: str) -> None:
    wanted = (choice.condition, language_key(choice.language), choice.first_edition, choice.storage or None, choice.position or None)
    alike = [p for p in _stacks(collection, line.item) if (
        p[2].condition, language_key(p[2].language), p[2].first_edition, p[2].storage_location or None, p[2].storage_position or None) == wanted]
    alike = meant_first(alike, choice.language, lambda place: place[2].language, only=True)
    there, left = sum(entry.quantity for *_, entry in alike), choice.quantity
    if there < left:
        raise ConflictError(f"{_name(line)}: only {there} of {choice.quantity} copies are in '{name}', {choice.storage or 'no storage'}, now; "
                            "load the card again")
    for card, variant, entry in alike:  # several, if the file has the printing under several ids
        count = min(left, entry.quantity)
        if count == 0:
            break
        left -= count
        take_copies(entry, count)
        if entry.quantity == 0:
            remove_entry(variant, entry)
            CollectionEditor.drop_empty(collection, card.card_id)


sale_service = SaleService()
