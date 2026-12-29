"""Edits that could not be saved when the app stopped (``/api/v1/recovery``), see ``src/services/unsaved_edits.py``.

Nothing happens by itself: somebody looks at them, then saves, downloads or discards them. Two things ask first, with
409 and a ``code``: ``maybe_saved`` (an earlier attempt broke off, so added copies could count twice) and
``save_conflict`` (the collection was changed in the same places; ``current`` has the conflicts and an ``answer`` that names this question).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from src.api import common
from src.api.common import ADMIN, _io_bound, make_router
from src.api.errors import ApiError
from src.core.audit import audit
from src.core.persistence import CollectionBusyError
from src.core.save_merge import SaveConflictError
from src.services import unsaved_edits

logger = logging.getLogger(__name__)
router = make_router("recovery")

SHOWN_STACKS = 200


class KeptStack(BaseModel):
    """A stack that the kept edits change."""

    card_id: Optional[int] = None
    name: Optional[str] = None
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    condition: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    storage_location: Optional[str] = None
    before: int = Field(..., description="Copies before the edits")
    edited: int = Field(..., description="Copies the edits lead to")
    now: int = Field(..., description="Copies in the collection now")
    after: Optional[int] = Field(None, description="Copies after saving them; null if a question comes first")


class KeptEdits(BaseModel):
    name: str = Field(..., description="Of the recovery file")
    collection: Optional[str] = Field(None, description="Null if the file is damaged")
    state: Literal["not_saved", "maybe_saved", "busy", "not_opened", "damaged"] = Field(
        ..., description="busy: the collection is in use elsewhere. not_opened: the disk refuses the file. Both pass: ask again later")
    kept_at: Optional[str] = None
    why: Optional[str] = Field(None, description="Of `not_opened`: the reason the disk gives")
    file: Optional[str] = Field(None, description="Of `not_opened`: where the file lies")
    stacks: List[KeptStack] = Field(..., description=f"At most {SHOWN_STACKS}")
    stack_count: int
    other_changes: bool = Field(..., description="Also a storage, or the collection's name or description")


class KeptEditsList(BaseModel):
    files: List[KeptEdits]


class RestoreRequest(BaseModel):
    model_config = {"extra": "forbid"}

    maybe_saved: bool = Field(False, description="Save although an earlier attempt may have saved them already")
    overwrite: Optional[str] = Field(None, description="`current.answer` of a `save_conflict`: keep the edits where both changed something")


class Restored(BaseModel):
    collection: str
    left_over: bool = Field(..., description="The edits are saved, but their recovery file could not be removed: do not save it again")
    undo_id: Optional[str] = Field(None, description="For `POST /undo`. Null if they also changed something that is no copy")


class Discarded(BaseModel):
    name: str


def _time(seconds: Optional[float]) -> Optional[str]:
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds") if seconds is not None else None
    except (OverflowError, OSError, ValueError):
        return None


def _describe(kept: Dict[str, Any]) -> KeptEdits:
    known = {"name": kept["name"], "collection": kept["collection"], "stacks": [], "stack_count": 0, "other_changes": False}
    if kept["problem"]:
        where = _where(kept["name"]) if kept["problem"] == "not_opened" else None
        return KeptEdits(**known, state=kept["problem"], why=kept["why"], file=where)
    known["state"] = "maybe_saved" if kept["interrupted"] else "not_saved"
    try:
        found = unsaved_edits.changes(common.persistence_manager(), kept["name"])
    except Exception:  # the collection itself cannot be read: the edits can still be downloaded
        logger.exception("Cannot say what the kept edits %s change", kept["name"])
        return KeptEdits(**known)
    return KeptEdits(**{**known, "kept_at": _time(found["kept_at"]), "stacks": found["stacks"][:SHOWN_STACKS],
                        "stack_count": len(found["stacks"]), "other_changes": found["other"]})


def _known(name: str) -> Dict[str, Any]:
    """Only what is in the list has a name here, so an address never leads to another file."""
    for kept in unsaved_edits.waiting(common.persistence_manager()):
        if kept["name"] == name:
            return kept
    raise _gone()


def _where(name: str) -> str:
    return os.path.abspath(os.path.join(common.persistence_manager().data_dir, name))


def _readable(name: str) -> Dict[str, Any]:
    """To save or discard them: not while nobody can say what they are, only because something is in the way."""
    kept = _known(name)
    if kept["problem"] == "busy":
        raise CollectionBusyError(kept["collection"] or name)
    if kept["problem"] == "not_opened":
        raise ApiError(409, f"The file with these edits cannot be opened ({kept['why']}), so nothing was changed. It is {_where(name)}.", "kept_edits_not_opened")
    return kept


def _gone() -> ApiError:
    return ApiError(404, "These edits are no longer there. They were saved or discarded, perhaps on another device.", "kept_edits_gone")


def _answer(conflict: SaveConflictError) -> str:
    """Names the state the question is about, so that "overwrite" never counts for a later one."""
    asked = json.dumps([conflict.conflicts, conflict.theirs], sort_keys=True, default=str)
    return hashlib.sha256(asked.encode()).hexdigest()[:20]


def _save(name: str, request: RestoreRequest, logged: List[int]) -> str:
    def save(**options: Any) -> str:
        return unsaved_edits.restore(common.persistence_manager(), common.changelog_manager, name,
                                     despite_interruption=request.maybe_saved, logged=logged, **options)

    try:
        return save()
    except SaveConflictError as conflict:
        if conflict.gone or request.overwrite != _answer(conflict):
            raise
        return save(force=True, confirmed=conflict)


def _restore(name: str, request: RestoreRequest) -> Restored:
    kept = _readable(name)
    only_copies, logged = not _describe(kept).other_changes, []

    def undo_id() -> Optional[str]:
        return f"{kept['collection']}#{logged[0]}" if only_copies and len(logged) == 1 else None

    try:
        return Restored(collection=_save(name, request, logged), left_over=False, undo_id=undo_id())
    except unsaved_edits.InterruptedSaveError:
        raise ApiError(409, "An earlier attempt to save these edits did not finish, so the collection may contain them already.",
                       "maybe_saved") from None
    except unsaved_edits.SavedButNotRemovedError as error:
        logger.error("%s", error)
        return Restored(collection=kept["collection"], left_over=True, undo_id=undo_id())
    except SaveConflictError as conflict:
        if conflict.gone:
            raise ApiError(409, "This collection was renamed or deleted, so the edits cannot be saved into it. You can download them.",
                           "collection_gone") from None
        raise ApiError(409, "The collection was changed in the same places since.", "save_conflict",
                       current={"answer": _answer(conflict), "conflicts": conflict.conflicts[:50]}) from None
    except FileNotFoundError:
        raise _gone() from None
    except ValueError as error:
        raise ApiError(422, str(error), "damaged") from None
    except OSError as error:
        logger.exception("The kept edits %s could not be saved", name)
        raise ApiError(507, f"The edits could not be saved: {error.strerror or type(error).__name__}", "not_saved") from None


@router.get("/recovery", response_model=KeptEditsList)
async def list_kept_edits() -> KeptEditsList:
    return await _io_bound(lambda: KeptEditsList(files=[_describe(kept) for kept in unsaved_edits.waiting(common.persistence_manager())]))


@router.get("/recovery/{name}/file", response_class=FileResponse, responses={200: {"content": {"application/json": {}}}})
async def download_kept_edits(name: str) -> FileResponse:
    if (await _io_bound(_known, name))["problem"] == "not_opened":
        await _io_bound(_readable, name)  # says why
    return FileResponse(os.path.join(common.persistence_manager().data_dir, name), media_type="application/json", filename=f"{name}.json")


@router.post("/recovery/{name}/restore", response_model=Restored)
async def restore_kept_edits(name: str, body: RestoreRequest = RestoreRequest()) -> Restored:
    """Saves them on top of the collection as it is now, as one change that can be undone, and removes the recovery file."""
    return await _io_bound(_restore, name, body)


@router.delete("/recovery/{name}", response_model=Discarded, dependencies=ADMIN)  # for good, as deleting a collection
async def discard_kept_edits(name: str) -> Discarded:
    """Removes them for good. The history keeps what they would have changed."""
    def discard() -> Discarded:
        known = _describe(_readable(name))
        try:
            unsaved_edits.discard(common.persistence_manager(), name)
        except FileNotFoundError:
            raise _gone() from None
        audit.record("collection", known.collection or name, "discard_kept_edits", full_diff={"before": known.model_dump(), "after": None},
                     summary=f"Discarded edits that had not been saved ({known.stack_count} stacks)")
        return Discarded(name=name)

    return await _io_bound(discard)
