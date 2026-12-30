"""Collection routes (``/api/v1/collections``): collections and their cards."""

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple
from urllib.parse import quote

from fastapi import HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from src.api import common
from src.api.common import (
    ADMIN,
    _io_bound,
    display_name_for,
    filename_for_collection_name as _filename_for_collection_name,
    load_collection as _load_collection,
    make_router,
    resolve_api_card as _resolve_api_card,
    safe_collection_filename as _safe_filename,
)
from src.api.errors import STATUS_CODES, ApiError
from src.api.models import (
    BatchAdd,
    BatchEdit,
    BatchRemove,
    BatchRequest,
    BatchResponse,
    BatchSet,
    CardAddRequest,
    CardMutationRequest,
    CardSetQuantityRequest,
    CardsListResponse,
    CollectionCreateRequest,
    CollectionExport,
    CollectionListResponse,
    CollectionRenameRequest,
    CollectionUpdateRequest,
    EditedCollection,
    EntryEditRequest,
    EntryMoveRequest,
    EntryRefModel,
    LastChanges,
    MutationResponse,
    StorageCreateRequest,
)
from src.api.routes_undo import guarded
from src.api.models_merge import CollectionDeleted, KeptCollection, KeptCollections, MergedCollection, MergeRequest, MergeStep, OpenMerges, RestoreRequest
from src.core import rarities
from src.core.audit import audit
from src.core.changelog_manager import changelog_manager
from src.core.models import ApiCard, Collection, CollectionCard, language_key, meant_first
from src.core.persistence import RevisionError, check_new_collection_name, moving_files
from src.core.utils import code_contradiction, generate_variant_id
from src.services import printing_names
from src.services import collection_operations as ops
from src.services import operations as combined
from src.services import preferences, printing_correction
from src.services import storage as storage_module
from src.services.scan_printings import Printings, code_of, same_printing, without_letters
from src.services.sample_generator import generate_sample_collection
from src.services.collection_merges import CollectionMerges
from src.services.deleted_collections import DeletedCollections
from src.services.importers.merger import CollectionMerger
from src.services.sealed.old_storages import OLD_TYPE
from src.services.importers.models import MergeStorageConflictPolicy as Storages, PurchasePriceMergePolicy as Prices
from src.services.ledger.service import ConflictError, NotFoundError
from src.services.undo_service import log_records, storage_changes
from src.services.ygo_api import ygo_service

router = make_router("collections", common.revision_guard)

SAME_STORAGE = {"first": Storages.KEEP_A, "second": Storages.KEEP_B, "rename": Storages.RENAME_B}
SAME_COPIES = {"average": Prices.WEIGHTED_AVERAGE, "first": Prices.KEEP_EXISTING}


def _find_collection_card(collection: Collection, card_id: int) -> CollectionCard:
    collection_card = next((card for card in collection.cards if card.card_id == card_id), None)
    if collection_card is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Card not found in collection")
    return collection_card


def _matches(value: Optional[str], expected: Optional[str]) -> bool:
    return expected is None or value == expected


def _apply_request(
    collection: Collection,
    api_card: ApiCard,
    request: CardAddRequest | CardSetQuantityRequest,
    mode: str,
) -> ops.OperationResult:
    return ops.apply_quantity_change(
        collection, api_card, mode=mode, set_code=request.set_code, rarity=request.rarity,
        quantity=request.quantity, language=request.language, condition=request.condition,
        first_edition=request.first_edition, storage_location=request.storage_location,
        image_id=request.image_id, variant_id=request.variant_id, expected_quantity=request.expected_quantity,
    )


async def _refuse_if_gone(filename: str) -> None:
    """Before cards are loaded for a change, or even fetched. The check under the lock stays: it can go in between."""
    safe_name = _safe_filename(filename)
    if safe_name not in await _io_bound(common.persistence_manager().list_collections):
        raise common.collection_gone(safe_name)


class _TypedCodes:
    """What typed set codes without letters mean (see ``exact_code``), and whether there are such printings
    (see ``not_in_catalog``), for the requests of one change."""

    def __init__(self, cards: Optional[Dict[int, Dict[str, List[Any]]]]) -> None:
        self._cards = cards or {}
        self._is_read = cards is not None
        self._checked: Set[Tuple[int, str, str]] = set()
        self.warnings: List[str] = []

    @classmethod
    async def of(cls, requests: Iterable[Any]) -> "_TypedCodes":
        requests = list(requests)
        typed = {found[0] for found in map(_typed_code, requests) if found}
        wanted = typed | {found[0] for found in map(_named_printing, requests) if found} | {one.card_id for one in requests if _lacks_picture(one)}
        cards: Dict[int, Dict[str, List[Any]]] = {card_id: {} for card_id in wanted}
        if wanted:
            try:
                database = await common.card_database()
            except Exception:
                if typed:
                    raise
                return cls(None)  # a correction works without the catalog
            if not database:
                return cls(None)
            for name, every in {**ygo_service._cards_cache, "loaded": database}.items():
                for card in every:
                    if card.id in wanted:
                        cards[card.id].setdefault(name, []).append(card)
        return cls(cards)

    def standard_image(self, card_id: int) -> Optional[int]:
        """The picture that a printing without a picture number has."""
        return next((card.card_images[0].id for card in self._cards.get(card_id, {}).get("loaded", ()) if card.card_images), None)

    def meant(self, collection: Collection, request: Any) -> Any:
        """The request with the code that is stored."""
        request = self._lettered(collection, request)
        self._refuse_unknown(collection, request)
        self._hint_language(request)
        return self._with_picture(collection, request) if _lacks_picture(request) else request

    def _hint_language(self, request: Any) -> None:
        """Stored as sent; only said, because the owner may be right."""
        if not isinstance(request, CardMutationRequest) or not request.quantity:
            return
        said = code_contradiction(request.set_code, request.language)
        if said and said not in self.warnings:
            self.warnings.append(said)

    def _with_picture(self, collection: Collection, request: CardMutationRequest) -> CardMutationRequest:
        """Without a picture number the same copies would be another stack than with it. If there is such a stack
        already, it is the one that is meant."""
        code, rarity, first = code_of(request.set_code), _same_rarity(request.rarity), self.standard_image(request.card_id)
        variants = [variant for card in collection.cards if card.card_id == request.card_id for variant in card.variants]
        if printing_names.corrected(request.card_id, variants):
            held = printing_names.meant(request.card_id, variants, code, request.rarity)
        else:
            held = [variant for variant in variants if code_of(variant.set_code) == code and _same_rarity(variant.rarity) == rarity]
        if isinstance(request, CardSetQuantityRequest) and len({variant.image_id or first for variant in held}) > 1:
            place = (language_key(request.language), request.condition, request.first_edition, request.storage_location or None, None)
            there = [variant for variant in held if any((language_key(entry.language), entry.condition, entry.first_edition, entry.storage_location or None,
                                                         entry.storage_position) == place for entry in variant.entries)]
            if len(there) == 1:  # only one of them lies where it was asked for
                return request.model_copy(update={"variant_id": there[0].variant_id})
            # Adding is safe to guess; a new number would replace that of another artwork.
            which = " or ".join(f"{variant.variant_id} (image_id {variant.image_id or 'none'})" for variant in held)
            raise ops.OperationError(f"The collection has {code} ({request.rarity}) with more than one artwork, so nothing was changed. "
                                     f"Send variant_id or image_id to say which one: {which}", status=409)
        bare = generate_variant_id(request.card_id, request.set_code, request.rarity)
        if any(variant.variant_id == bare for variant in held):
            return request
        lines = [one for one in Printings(lambda: self._cards.get(request.card_id, {})).with_code(request.card_id, code) if _same_rarity(one.rarity) == rarity]
        every = {one.image_id for one in lines}
        if every - {None} and first not in ({one.image_id for one in lines if one.source != "region"} or every):
            first = every.pop() if len(every) == 1 else None  # only printed with another artwork, or not clear
        return request if first is None else request.model_copy(update={"image_id": first})

    def _refuse_unknown(self, collection: Collection, request: Any) -> None:
        found = _named_printing(request)
        if found is None or found[1].not_in_catalog:
            return
        card_id, named = found
        code, rarity = code_of(named.set_code), _same_rarity(named.rarity)
        if (card_id, code, rarity) in self._checked:
            return
        self._checked.add((card_id, code, rarity))
        # What the collection has can be added to, also in another language.
        if any(variant.variant_id == getattr(named, "variant_id", None) or same_printing(variant.set_code, code) and _same_rarity(variant.rarity) == rarity
               for card in collection.cards if card.card_id == card_id for variant in card.variants):
            return
        if not self._is_read:
            self.warnings.append(f"The card database could not be read, so nobody checked whether there is {named.set_code} ({named.rarity}). It was stored as sent.")
            return
        printings = Printings(lambda: self._cards[card_id])
        if any(_same_rarity(one.rarity) == rarity for one in printings.with_code(card_id, code)):
            return
        self._checked.discard((card_id, code, rarity))
        # The most alike first, because most of these are typing errors.
        listed = sorted(dict.fromkeys((one.set_code, one.rarity) for one in printings.of(card_id)),
                        key=lambda one: (not same_printing(one[0], code), one[0].split("-")[0] != code.split("-")[0]))
        more = f" and {len(listed) - 5} more" if len(listed) > 5 else ""
        raise ops.UnknownPrintingError(
            f"The catalog has no {named.set_code} ({named.rarity}) for {printings.name(card_id) or card_id}, so nothing was saved. "
            f"It has: {', '.join(f'{one} ({its})' for one, its in listed[:5]) or 'no printings of this card'}{more}. "
            "If there is such a card all the same, send not_in_catalog.",
            "printing" if isinstance(request, EntryEditRequest) else "set_code", [{"set_code": one, "rarity": its} for one, its in listed])

    def _lettered(self, collection: Collection, request: Any) -> Any:
        typed = _typed_code(request)
        if typed is None:
            return request
        card_id, code, language = typed
        if any(printing_names.is_named(card_id, variant, code) for card in collection.cards if card.card_id == card_id for variant in card.variants):
            return request
        stored = Printings(lambda: self._cards[card_id]).on_copy(card_id, code, language)
        if stored == code:
            return request
        if isinstance(request, CardSetQuantityRequest) and any(
                printing_names.is_named(card_id, variant, stored, request.rarity)
                for card in collection.cards if card.card_id == card_id for variant in card.variants):
            # Adding is safe to guess; a new number would replace that of another printing.
            raise ops.OperationError(f"The collection has {stored}, not {code}. Send {stored} to set its number, or exact_code for a printing "
                                     "without letters", status=409)
        warning = f"{code} was stored as {stored}: the catalog has it only with letters. Send exact_code to keep it as written."
        if warning not in self.warnings:
            self.warnings.append(warning)
        if isinstance(request, EntryEditRequest):
            assert request.printing is not None
            return request.model_copy(update={"printing": request.printing.model_copy(update={"set_code": stored})})
        return request.model_copy(update={"set_code": stored})


def _lacks_picture(request: Any) -> bool:
    return isinstance(request, CardMutationRequest) and request.image_id is None and request.variant_id is None and bool(request.set_code.strip())


def _same_rarity(name: str) -> str:
    """The same for every spelling of a rarity."""
    known = rarities.find(name)
    return known.name if known else name.strip().casefold()


def _named_printing(request: Any) -> Optional[Tuple[int, Any]]:
    """Card, and what names the printing, if the request puts copies into a printing."""
    if isinstance(request, EntryEditRequest):
        return (request.entry.card_id, request.printing) if request.printing else None
    if isinstance(request, (CardAddRequest, CardSetQuantityRequest)) and request.quantity > 0:
        return request.card_id, request
    return None


def _typed_code(request: Any) -> Optional[Tuple[int, str, str]]:
    """Card, code and language, if the request names a code without letters that may mean another one."""
    if isinstance(request, EntryEditRequest):
        named, language = request.printing, request.changes.language or request.entry.language
        card_id, known = request.entry.card_id, False
    elif isinstance(request, (CardAddRequest, CardSetQuantityRequest)):
        named, language, card_id, known = request, request.language, request.card_id, request.variant_id is not None
    else:
        return None
    if named is None or known or named.exact_code or not without_letters(code_of(named.set_code)):
        return None
    return card_id, named.set_code, language


@router.get("/collections", response_model=CollectionListResponse)
async def list_collections() -> CollectionListResponse:
    collections = await _io_bound(common.persistence_manager().list_collections)
    return CollectionListResponse(collections=collections)


def _new_filename(name: str) -> str:
    filename = _filename_for_collection_name(name)
    try:
        check_new_collection_name(filename)
    except ValueError as exc:
        raise ApiError(422, str(exc), "validation_failed", field="name") from None
    return filename


@router.get("/collections/merges", response_model=OpenMerges)
async def list_open_merges() -> OpenMerges:
    """Merges whose old collections are still there, so that their copies count twice. The newest first."""
    return OpenMerges(merges=await _io_bound(CollectionMerges(common.persistence_manager()).still_there))


@router.get("/collections/deleted", response_model=KeptCollections)
async def list_deleted_collections() -> KeptCollections:
    """Collections that were deleted and can come back: the latest 20, the newest first."""
    kept = await _io_bound(DeletedCollections(common.persistence_manager()).list)
    return KeptCollections(collections=[KeptCollection(deleted_id=one.id, file=one.file, at=one.at, copies=one.copies, taken=one.taken) for one in kept])


@router.get("/collections/{filename}", response_model=Collection)
async def get_collection(filename: str) -> Collection:
    return await _load_collection(filename)


@router.post("/collections", response_model=Collection, status_code=status.HTTP_201_CREATED)
async def create_collection(request: CollectionCreateRequest) -> Collection:
    filename = _new_filename(request.name)
    collection = Collection(name=request.name.removesuffix(".json").removesuffix(".yaml").removesuffix(".yml"))
    other = _safe_filename(request.storages_from) if request.storages_from else None
    manager = common.persistence_manager()

    def create() -> None:
        if other is not None:
            try:
                storages = manager.load_collection(other).storage_definitions
            except FileNotFoundError:
                raise ApiError(404, f"There is no collection {display_name_for(other)} any more", "not_found", field="storages_from") from None
            except Exception as exc:  # damaged in one way or another
                raise ApiError(422, f"The file of {display_name_for(other)} cannot be read, so its storages cannot be copied",
                               "validation_failed", field="storages_from") from exc
            # Those of the old type are products: each would be offered to become stock a second time.
            collection.storage_definitions = [one for one in storages if one.type != OLD_TYPE]
        manager.create_collection(collection, filename)

    try:
        await _io_bound(create)
    except FileExistsError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Collection already exists") from None
    common.send_revision(filename)
    return collection


class SampleCollection(BaseModel):
    file: str


@router.post("/collections/sample", response_model=SampleCollection, status_code=status.HTTP_201_CREATED)
async def create_sample_collection() -> SampleCollection:
    """A new collection of about 100 random cards, to try things out. It never takes the place of another."""
    try:
        return SampleCollection(file=await generate_sample_collection())
    except ValueError:
        raise ApiError(409, "The card database is not loaded yet.", "no_card_database") from None


@router.post("/collections/merge", response_model=MergedCollection, status_code=status.HTTP_201_CREATED)
async def merge_collections(request: MergeRequest) -> MergedCollection:
    """Make a new collection from two others. Both stay as they are."""
    first, second = _safe_filename(request.first), _safe_filename(request.second)
    if first == second:
        raise ApiError(422, "Choose two different collections", "validation_failed", field="second")
    filename = _new_filename(request.name)

    def merge() -> MergedCollection:
        manager = common.persistence_manager()
        with moving_files(*(os.path.join(manager.data_dir, name) for name in (first, second, filename))):
            known = set(manager.list_collections())
            for field, name in (("first", first), ("second", second)):
                if name not in known:
                    raise ApiError(404, f"There is no collection {display_name_for(name)} any more", "not_found", field=field)
            moved: Tuple[Dict[str, str], Dict[str, str]] = ({}, {})
            storages: Dict[str, str] = {}
            merged = CollectionMerger.merge(
                manager.load_collection(first), manager.load_collection(second), name=display_name_for(filename), moved=moved, renamed_storages=storages,
                storage_conflict_policy=SAME_STORAGE[request.same_storage], purchase_price_policy=SAME_COPIES[request.same_copies])
            with audit.batch(f"Merge {display_name_for(first)} and {display_name_for(second)}"):
                manager.create_collection(merged, filename)
            merge_id = CollectionMerges(manager).add(filename, {first: moved[0], second: moved[1]}, {second: storages})
            common.send_revision(filename)
        return MergedCollection(file=filename, merge_id=merge_id, copies=sum(
            entry.quantity for card in merged.cards for variant in card.variants for entry in variant.entries))

    try:
        return await _io_bound(merge)
    except FileExistsError:
        raise ApiError(409, "There is a collection with this name", "conflict", field="name") from None


async def _merge_step(do: Callable[[CollectionMerges], List[str]]) -> MergeStep:
    try:
        return MergeStep(files=await _io_bound(do, CollectionMerges(common.persistence_manager())))
    except NotFoundError as exc:
        raise ApiError(404, str(exc), "not_found") from None
    except ConflictError as exc:
        raise ApiError(409, str(exc), "conflict") from None


@router.post("/collections/merges/{merge_id}/delete-sources", response_model=MergeStep, dependencies=ADMIN)
async def delete_merged_sources(merge_id: str) -> MergeStep:
    """Delete the two collections that were merged. Their scans and purchases follow the copies."""
    return await _merge_step(lambda merges: merges.delete_sources(merge_id))


@router.post("/collections/merges/{merge_id}/restore-sources", response_model=MergeStep, dependencies=ADMIN)
async def restore_merged_sources(merge_id: str) -> MergeStep:
    """Take back ``delete-sources``."""
    return await _merge_step(lambda merges: merges.restore_sources(merge_id))


@router.post("/collections/merges/{merge_id}/undo", response_model=MergeStep)
async def undo_merge(merge_id: str) -> MergeStep:
    """Remove the merged collection, if both old ones are there and it was not changed since."""
    return await _merge_step(lambda merges: [merges.undo(merge_id)])


@router.delete("/collections/{filename}", response_model=CollectionDeleted, dependencies=ADMIN)
async def delete_collection(filename: str) -> CollectionDeleted:
    safe_name = _safe_filename(filename)
    try:
        deleted = await _io_bound(DeletedCollections(common.persistence_manager()).delete, safe_name, common.expected_revision())
    except RevisionError as exc:
        raise common.revision_changed(exc) from exc
    except FileNotFoundError:
        raise common.collection_gone(safe_name) from None
    return CollectionDeleted(message="Collection deleted", deleted_id=deleted.id, copies=deleted.copies)


@router.post("/collections/deleted/{deleted_id}/restore", response_model=MergeStep, dependencies=ADMIN)
async def restore_collection(deleted_id: str, request: Optional[RestoreRequest] = None) -> MergeStep:
    """Take back ``DELETE /collections/{filename}``: the file as it was, with its undo log; scans and purchases find it
    again. With a ``name`` it comes back under this one."""
    filename = _new_filename(request.name) if request and request.name else None

    def restore() -> MergeStep:
        return MergeStep(files=[DeletedCollections(common.persistence_manager()).restore(deleted_id, filename)])

    try:
        return await _io_bound(restore)
    except NotFoundError as exc:
        raise ApiError(404, str(exc), "not_found") from None
    except ConflictError as exc:
        raise ApiError(409, str(exc), "conflict") from None
    except ValueError as exc:
        raise ApiError(422, str(exc), "validation_failed", field="name") from None


@router.get("/collections/{filename}/cards", response_model=CardsListResponse)
async def list_collection_cards(
    filename: str,
    card_id: Optional[int] = None,
    name: Optional[str] = None,
    archetype: Optional[str] = None,
) -> CardsListResponse:
    collection = await _load_collection(filename)
    cards = collection.cards
    if card_id is not None:
        cards = [card for card in cards if card.card_id == card_id]
    if name:
        lowered_name = name.lower()
        cards = [card for card in cards if lowered_name in card.name.lower()]
    if archetype:
        database_cards = await ygo_service.load_card_database()
        matching_ids = {
            card.id
            for card in database_cards
            if card.archetype and archetype.lower() in card.archetype.lower()
        }
        cards = [card for card in cards if card.card_id in matching_ids]
    return CardsListResponse(cards=cards)


@router.get("/collections/{filename}/cards/{card_id}", response_model=CollectionCard)
async def get_collection_card(filename: str, card_id: int) -> CollectionCard:
    collection = await _load_collection(filename)
    return _find_collection_card(collection, card_id)


@router.post("/collections/{filename}/cards", **common.changes_collection(MutationResponse),
             status_code=status.HTTP_201_CREATED)
async def add_collection_card(filename: str, request: CardAddRequest) -> Any:
    await _refuse_if_gone(filename)
    api_card, codes = await _resolve_api_card(request.card_id), await _TypedCodes.of([request])
    collection = await _io_bound(
        _locked_apply, filename, lambda col: _apply_request(col, api_card, codes.meant(col, request), mode="ADD")
    )
    return common.saved_summary(codes.warnings) or MutationResponse(modified=True, collection=collection, warnings=codes.warnings)


@router.patch("/collections/{filename}/cards/{card_id}", **common.changes_collection(MutationResponse))
async def set_collection_card_quantity(
    filename: str,
    card_id: int,
    request: CardSetQuantityRequest,
) -> Any:
    if request.card_id != card_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Path card_id and body card_id differ")
    await _refuse_if_gone(filename)
    api_card, codes = await _resolve_api_card(card_id), await _TypedCodes.of([request])
    collection = await _io_bound(
        _locked_apply, filename, lambda col: _apply_request(col, api_card, codes.meant(col, request), mode="SET")
    )
    return common.saved_summary(codes.warnings) or MutationResponse(modified=True, collection=collection, warnings=codes.warnings)


@router.delete("/collections/{filename}/cards/{card_id}", **common.changes_collection(MutationResponse))
async def delete_collection_card(
    filename: str,
    card_id: int,
    variant_id: Optional[str] = None,
    set_code: Optional[str] = None,
    rarity: Optional[str] = None,
    language: Optional[str] = None,
    condition: Optional[str] = None,
    first_edition: Optional[bool] = None,
    storage_location: Optional[str] = None,
) -> Any:
    await _refuse_if_gone(filename)
    await _resolve_api_card(card_id)

    def remove_matching(collection: Collection) -> ops.OperationResult:
        collection_card = _find_collection_card(collection, card_id)

        chosen = None  # where codes were corrected: the one printing that this code and rarity mean
        if not variant_id and (set_code or rarity) and printing_names.corrected(card_id, collection_card.variants):
            chosen = printing_names.meant(card_id, collection_card.variants, set_code, rarity)
            if len(chosen) > 1 and printing_names.corrected(card_id, chosen):
                raise ops.OperationError(str(printing_names.unclear(set_code, rarity, chosen)), status=409)

        def matches(variant: Any, entry: Any) -> bool:
            named = ((set_code is None or variant.set_code.upper() == set_code.strip().upper())
                     and (rarity is None or variant.rarity.casefold() == rarity.strip().casefold()) if chosen is None
                     else any(one is variant for one in chosen))
            if variant_id:  # the id decides; a code sent with it may be the stored or the shown one
                named = variant.variant_id == variant_id and (named or bool(set_code) and printing_names.is_named(card_id, variant, set_code, rarity))
            return (named
                    and (language is None or language_key(entry.language) == language_key(language))
                    and _matches(entry.condition, condition)
                    and (first_edition is None or entry.first_edition == first_edition)
                    and _matches(entry.storage_location, storage_location))

        refs = []
        for variant in collection_card.variants:
            places: dict = {}  # an older file can have one place under both spellings: then only the one asked for
            for entry in variant.entries:
                if matches(variant, entry):
                    places.setdefault((entry.condition, entry.first_edition, entry.storage_location, entry.storage_position), []).append(entry)
            refs += [ops.EntryRef(card_id=card_id, variant_id=variant.variant_id, condition=entry.condition,
                                  language=entry.language, first_edition=entry.first_edition,
                                  storage_location=entry.storage_location, storage_position=entry.storage_position)
                     for stacks in places.values() for entry in meant_first(stacks, language, only=True)]
        if not refs:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Matching card entry not found")
        result = ops.OperationResult(changed=True)
        for ref in refs:
            result.records.extend(ops.edit_entry(collection, ref, {"quantity": 0}).records)
        return result

    collection = await _io_bound(_locked_apply, filename, remove_matching, "API card removal")
    return common.saved_summary() or MutationResponse(modified=True, collection=collection)


@router.get("/collections/{filename}/changelog", response_model=List[Dict[str, Any]])
async def get_collection_changelog(filename: str, limit: Optional[int] = Query(None, ge=1)) -> List[Dict[str, Any]]:
    _safe_filename(filename)
    history = await _io_bound(changelog_manager.load_history, filename)
    if limit is not None:
        return history[-limit:]
    return history




# --------------------------------------------------------------------------- details, rename, export


def check_storage_name(name: str) -> str:
    clean = name.strip()
    if not clean:
        raise common.bad_request("Storage name must not be empty")
    if "/" in clean or "\\" in clean or "\0" in clean:
        raise common.bad_request("Storage names cannot contain '/' or '\\'")
    return clean


def make_storage(collection: Collection, new: StorageCreateRequest) -> bool:
    name = check_storage_name(new.name)
    if any(one.name == name for one in collection.storage_definitions):
        raise ops.OperationError("A storage with that name already exists", status=409)
    binder = new.layout_type == "binder"
    return storage_module.storage_service.add_storage(
        collection, name, new.type, new.description, None, new.set_code, layout_type=new.layout_type,
        pages=new.pages if binder else None, rows=new.rows if binder else None, cols=new.cols if binder else None,
        dividers=new.dividers if new.layout_type == "box" else [])


Mutate = Callable[[Collection], ops.OperationResult]


def _locked_apply(filename: str, mutate: Mutate, description: Optional[str] = None) -> Collection:
    """Load, change, save and log a collection under its file lock (all or nothing).

    ``mutate`` raises :class:`OperationError` (mapped to its HTTP status) and
    leaves the file untouched; the save is recorded in the history as one
    correlated change.
    """
    safe_name = _safe_filename(filename)
    pm = common.persistence_manager()
    # One history group for both: the undo line then names the save it belongs to.
    with pm.collection_lock(safe_name), audit.batch():
        try:
            collection = pm.load_collection(safe_name)
        except FileNotFoundError:
            raise common.collection_gone(safe_name) from None
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        storages = [one.model_copy(deep=True) for one in collection.storage_definitions]
        result = _mutated(collection, safe_name, mutate)
        common.note_saved(safe_name, pm.save_collection(collection, safe_name))
        common.note_undo(safe_name, log_records(changelog_manager, safe_name, result.records, description or "API change",
                                                  storage_changes(storages, collection.storage_definitions)))
        return collection


def _mutated(collection: Collection, safe_name: str, mutate: Mutate) -> ops.OperationResult:
    """The change in memory, or the answer that says why not. Under the lock of the file."""
    try:
        common.persistence_manager().check_revision(safe_name, common.expected_revision())
    except RevisionError as exc:
        raise common.revision_changed(exc) from exc
    try:
        result = mutate(collection)
    except ops.StackChangedError as exc:
        raise ApiError(exc.status, str(exc), "stack_changed", field=exc.field, current=exc.current) from exc
    except ops.UnknownPrintingError as exc:
        raise ApiError(exc.status, str(exc), "unknown_printing", field=exc.field, current=exc.current) from exc
    except ops.OperationError as exc:
        raise ApiError(exc.status, str(exc), STATUS_CODES[exc.status], field=exc.field) from exc
    if not result.changed:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Collection was not changed")
    return result


async def _apply_edits(filename: str, mutate: Mutate, description: str, reprints: bool) -> Collection:
    """``reprints``: copies get another code or rarity. What was paid for them is in the ledger and goes along, so both
    change as one operation."""
    if reprints and combined.operations.store is common.persistence_manager():
        return await guarded(_apply_correction, _safe_filename(filename), mutate, description)
    return await _io_bound(_locked_apply, filename, mutate, description)


def _apply_correction(safe_name: str, mutate: Mutate, description: str) -> Collection:
    service, changed = combined.operations, []
    if safe_name not in service.store.list_collections():
        raise common.collection_gone(safe_name)

    def prepare(collection: Collection) -> combined.Parts:
        result = _mutated(collection, safe_name, mutate)
        changed.append(collection)
        return combined.Parts(summary=description, ledger=printing_correction.follow(service.ledger, service.store, safe_name, result.corrections))

    done = service.run(printing_correction.NAME, prepare, collection=safe_name)
    if done.saved is not None:
        common.note_saved(safe_name, done.saved)
        common.note_undo(safe_name, done.operation_id)
    return changed[0]


def _entry_ref(model: EntryRefModel) -> ops.EntryRef:
    return ops.EntryRef(**model.model_dump())


def _stand_in_api_card(collection: Collection, card_id: int) -> ApiCard:
    """The editor needs an ApiCard only for id and name; use the collection's own card."""
    card = next((c for c in collection.cards if c.card_id == card_id), None)
    if card is None:
        raise ops.OperationError(f"Card {card_id} is not in the collection", status=404)
    return ApiCard(id=card.card_id, name=card.name, type="", frameType="", desc="")


def _edit(collection: Collection, request: EntryEditRequest, codes: _TypedCodes) -> ops.OperationResult:
    try:
        changes = request.changes.provided()
    except ValueError as exc:
        raise ops.OperationError(str(exc)) from exc
    if not changes and not request.printing:
        raise ops.OperationError("No changes given")
    return ops.edit_entry(collection, _entry_ref(request.entry), changes, copies=request.copies,
                          printing=request.printing and ops.Printing(**request.printing.model_dump(exclude={"exact_code", "not_in_catalog"}),
                                                                     standard_image=codes.standard_image(request.entry.card_id)))


def _move(collection: Collection, request: EntryMoveRequest) -> ops.OperationResult:
    ref = _entry_ref(request.entry)
    return ops.move_entry(collection, _stand_in_api_card(collection, ref.card_id), ref,
                          request.to_storage, request.quantity, request.to_position)


@router.patch("/collections/{filename}", **common.changes_collection(Collection))
async def update_collection_details(filename: str, request: CollectionUpdateRequest) -> Any:
    """Change the display name or description (the file name stays; use ``/rename`` for that)."""
    if request.name is None and request.description is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No changes given")

    def mutate(collection: Collection) -> ops.OperationResult:
        changed = False
        if request.name is not None and request.name.strip() and collection.name != request.name.strip():
            collection.name = request.name.strip()
            changed = True
        if request.description is not None and collection.description != request.description:
            collection.description = request.description
            changed = True
        return ops.OperationResult(changed=changed)

    collection = await _io_bound(_locked_apply, filename, mutate)
    return common.saved_summary() or collection


UI_STATE_COLLECTION_KEYS = ("collection_selected_file", "bulk_selected_collection",
                            "deck_builder_last_collection", "last_collection", "storage_selected_file",
                            "import_last_collection", "scan_target_collection")


@router.post("/collections/{filename}/rename", response_model=Collection)
async def rename_collection(filename: str, request: CollectionRenameRequest) -> Collection:
    """Rename the collection file; the history and undo log stay linked to it."""
    old_name = _safe_filename(filename)
    new_name = _filename_for_collection_name(request.new_name)
    display = request.display_name.strip() if request.display_name else display_name_for(new_name)
    pm = common.persistence_manager()
    try:
        collection = await _io_bound(pm.rename_collection, old_name, new_name, display,
                                     common.expected_revision())
        common.send_revision(new_name)
    except RevisionError as exc:
        raise common.revision_changed(exc) from exc
    except FileNotFoundError:
        raise common.collection_gone(old_name) from None
    except FileExistsError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A collection with that name already exists") from None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if old_name != new_name:
        await _io_bound(preferences.collection_renamed, old_name, new_name)
        state = await _io_bound(pm.load_ui_state)
        updates = {key: new_name for key in UI_STATE_COLLECTION_KEYS if state.get(key) == old_name}
        if updates:
            await _io_bound(pm.save_ui_state, updates)
    return collection


@router.get("/collections/{filename}/export", response_model=CollectionExport)
async def export_collection(filename: str, response: Response, download: bool = False) -> Any:
    """The complete collection as JSON (``schema_version`` 1); ``download=true`` adds a file name."""
    safe_name = _safe_filename(filename)
    collection = await _load_collection(safe_name)
    export = CollectionExport(
        exported_at=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        filename=safe_name,
        collection=collection,
    )
    if not download:
        return export
    stem = display_name_for(safe_name)
    headers = {"Content-Disposition": f'attachment; filename="{quote(stem)}.export.json"'}
    if response.headers.get("etag"):  # a response of our own does not get the headers of the injected one
        headers["ETag"] = response.headers["etag"]
    return JSONResponse(export.model_dump(mode="json"), headers=headers)


# --------------------------------------------------------------------------- entries, moves, batches


@router.patch("/collections/{filename}/entries", **common.changes_collection(EditedCollection))
async def edit_collection_entry(filename: str, request: EntryEditRequest) -> Any:
    """Edit one entry: condition, language, edition, storage, purchase fields or quantity.

    An entry whose new identity matches another entry is merged into it.
    """
    await _refuse_if_gone(filename)
    codes = await _TypedCodes.of([request])
    collection = await _apply_edits(filename, lambda col: _edit(col, codes.meant(col, request), codes), "API entry edit", request.printing is not None)
    return common.saved_summary(codes.warnings) or EditedCollection(**dict(collection), warnings=codes.warnings)


@router.post("/collections/{filename}/entries/move", **common.changes_collection(Collection))
async def move_collection_entry(filename: str, request: EntryMoveRequest) -> Any:
    """Move copies of an entry to another storage location (``null`` = unassigned)."""
    collection = await _io_bound(_locked_apply, filename, lambda col: _move(col, request), "API storage move")
    return common.saved_summary() or collection


@router.get("/collections/{filename}/last-changes", response_model=LastChanges)
async def last_changes(filename: str) -> LastChanges:
    """When each card and printing was changed last, in seconds since 1970. What was undone does not count."""
    return LastChanges(**await _io_bound(changelog_manager.last_changes, _safe_filename(filename)))


@router.post("/collections/{filename}/batch", **common.changes_collection(BatchResponse))
async def batch_collection_operations(filename: str, request: BatchRequest) -> Any:
    """Apply several operations as one change: all succeed or none is saved.

    Operations: ``add``/``set`` (like ``POST``/``PATCH .../cards``), ``remove``
    (an entry, or ``quantity`` copies of it), ``edit`` and ``move`` (like
    ``/entries`` and ``/entries/move``). An error names the card, and in ``field`` the
    operation (``operations.0``). ``new_storage`` is made first and is undone together with the operations.
    """
    await _refuse_if_gone(filename)
    needed = {op.card_id for op in request.operations if isinstance(op, (BatchAdd, BatchSet))}
    api_cards: Dict[int, ApiCard] = {}
    if needed:
        database = await common.card_database()
        api_cards = {card.id: card for card in database if card.id in needed}
        missing = sorted(needed - set(api_cards))
        if missing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail=f"Cards not found in database: {', '.join(map(str, missing))}")

    codes = await _TypedCodes.of(request.operations)
    reprints = any(op.op == "edit" and op.printing for op in request.operations)

    def mutate(collection: Collection) -> ops.OperationResult:
        if request.of_change and not changelog_manager.has_change(_safe_filename(filename), request.of_change):
            raise ops.OperationError("This is another collection now, the one before was renamed or deleted", status=409)
        if reprints and any(op.op in ("set", "remove") or op.op == "edit" and op.changes.quantity is not None for op in request.operations):
            raise ops.OperationError("Correct a printing in a step of its own, not together with copies that go")
        operations = []
        for index, op in enumerate(request.operations):
            try:
                operations.append(codes.meant(collection, op))
            except ops.UnknownPrintingError as exc:
                exc.field = f"operations.{index}"
                raise
        # What the caller saw is the collection before the batch, not between two of its steps.
        for index, op in enumerate(operations):
            if isinstance(op, (BatchAdd, BatchSet)) and op.expected_quantity is None:
                continue
            with _naming(index, op, collection, api_cards):
                ops.expect(collection, _seen_stack(collection, op))
        total = ops.OperationResult(changed=request.new_storage is not None and make_storage(collection, request.new_storage))
        for index, op in enumerate(operations):
            with _naming(index, op, collection, api_cards):
                result = _apply_batch_op(collection, _without_expectation(op), api_cards, codes)
            total.changed = total.changed or result.changed
            total.records.extend(result.records)
            total.corrections.extend(result.corrections)
        return total

    description = request.description or f"API batch ({len(request.operations)} operations)"
    collection = await _apply_edits(filename, mutate, description, reprints)
    return common.saved_summary(codes.warnings) or BatchResponse(applied=len(request.operations), collection=collection, warnings=codes.warnings)


@contextmanager
def _naming(index: int, op: Any, collection: Collection, api_cards: Dict[int, ApiCard]) -> Iterator[None]:
    try:
        yield
    except ops.OperationError as exc:
        try:
            ref = _seen_stack(collection, op)
        except ops.OperationError:  # the very thing that was refused: what was sent names it
            ref = ops.EntryRef(card_id=op.card_id, set_code=op.set_code, storage_location=op.storage_location)
        card = next((one for one in collection.cards if one.card_id == ref.card_id), None)
        known = card or api_cards.get(ref.card_id) or ygo_service.get_card(ref.card_id)
        variant = next((one for one in card.variants if one.variant_id == ref.variant_id), None) if card else None
        code = variant.set_code if variant else ref.set_code or getattr(op, "set_code", None)
        which = ", ".join(filter(None, (code, ref.storage_location)))
        exc.args = (f"{known.name if known else f'Card {ref.card_id}'}{f' ({which})' if which else ''}: {exc}",)
        exc.field = f"operations.{index}"
        raise


def _seen_stack(collection: Collection, op: Any) -> ops.EntryRef:
    if not isinstance(op, (BatchAdd, BatchSet)):
        return _entry_ref(op.entry)
    return ops.EntryRef(
        card_id=op.card_id, variant_id=op.variant_id or ops.owned_or_new(collection, op.card_id, op.set_code, op.rarity, op.image_id),
        condition=op.condition, language=op.language, first_edition=op.first_edition,
        storage_location=op.storage_location, storage_position=op.storage_position,
        expected_quantity=op.expected_quantity)


def _without_expectation(op: Any) -> Any:
    if isinstance(op, (BatchAdd, BatchSet)):
        return op.model_copy(update={"expected_quantity": None})
    return op.model_copy(update={"entry": op.entry.model_copy(update={"expected_quantity": None})})


def _apply_batch_op(collection: Collection, op: Any, api_cards: Dict[int, ApiCard], codes: _TypedCodes) -> ops.OperationResult:
    if isinstance(op, (BatchAdd, BatchSet)):
        return ops.apply_quantity_change(
            collection, api_cards[op.card_id], mode="ADD" if op.op == "add" else "SET",
            set_code=op.set_code, rarity=op.rarity, quantity=op.quantity, language=op.language,
            condition=op.condition, first_edition=op.first_edition, storage_location=op.storage_location,
            storage_position=op.storage_position, image_id=op.image_id, variant_id=op.variant_id,
            purchase_price=op.purchase_price, market_value=op.market_value, purchase_date=op.purchase_date,
        )
    if isinstance(op, BatchRemove):
        ref = _entry_ref(op.entry)
        _card, _variant, entry = ops.find_entry(collection, ref)
        remaining = 0 if op.quantity is None else entry.quantity - op.quantity
        if remaining < 0:
            raise ops.OperationError(f"Only {entry.quantity} copies to remove")
        return ops.edit_entry(collection, ref, {"quantity": remaining})
    if isinstance(op, BatchEdit):
        return _edit(collection, op, codes)
    return _move(collection, op)
