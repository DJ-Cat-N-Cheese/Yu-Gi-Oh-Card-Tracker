"""Collections that were deleted can come back: ``data/deleted_collections/<id>.json`` keeps the file and its undo log.

Scans, purchases, the history of the value and the records of merges follow the file by themselves
(:meth:`PersistenceManager.bring_back_collection`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Iterable, List, NamedTuple, Optional

from src.core.audit import audit, new_correlation_id
from src.core.changelog_manager import changelog_manager
from src.core.audit_snapshots import entry_rows
from src.core.file_locks import lock_for
from src.core.persistence import check_new_collection_name, exclusive_files, same_name
from src.services.collection_merges import shown
from src.services.ledger.service import ConflictError, NotFoundError

if TYPE_CHECKING:
    from src.core.persistence import PersistenceManager

logger = logging.getLogger(__name__)
KEEP = 20  # the latest; what an older one held is still in the history
# With microseconds: several can be deleted within one second. Earlier versions wrote only seconds.
_ID = re.compile(r"([0-9]{14})([0-9]{6})?-[0-9a-f]{32}")


class Deleted(NamedTuple):
    id: str
    copies: int


class Kept(NamedTuple):
    """A deleted collection that can come back."""
    id: str
    file: str
    at: str
    copies: Optional[int]  # None: an older version did not note it
    taken: bool  # by now another collection has this name


def _read(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        return None


class DeletedCollections:
    def __init__(self, store: "PersistenceManager") -> None:
        self.store = store
        self.folder = os.path.join(os.path.dirname(os.path.abspath(store.data_dir)), "deleted_collections")

    def _path(self, deleted_id: str) -> str:
        return os.path.join(self.folder, f"{deleted_id}.json")

    def _write(self, record: dict) -> None:
        self.store._atomic_write_text(self._path(record["id"]), lambda file: json.dump(record, file, ensure_ascii=False))

    def _ids(self) -> List[str]:
        """Oldest first."""
        names = os.listdir(self.folder) if os.path.isdir(self.folder) else []
        known = [name[:-5] for name in names if name.endswith(".json") and _ID.fullmatch(name[:-5])]
        return sorted(known, key=lambda one: (one.partition("-")[0].ljust(20, "0"), one))

    def _stopped(self, filename: str) -> Optional[dict]:
        """The deletion of this file that never came to its end."""
        for one in reversed(self._ids()):
            record = json.loads(_read(self._path(one)) or "{}")
            if record.get("file") == filename and not record["done"]:
                return record
        return None

    def delete(self, filename: str, expected: Optional[Iterable[str]] = None) -> Deleted:
        """``FileNotFoundError`` if there is none, ``RevisionError`` if it is not at a revision in ``expected``."""
        path, log = os.path.join(self.store.data_dir, filename), changelog_manager._get_filepath(filename)
        with exclusive_files(path):
            content, stopped = _read(path), self._stopped(filename)
            if content is None:
                if stopped is None:
                    raise FileNotFoundError(filename)
                # The server stopped in the middle of an earlier try: once more from the start, in the same history group.
                content, expected = stopped["content"], None
                self.store._atomic_write_text(path, lambda file: file.write(content), new=True)
            copies = sum(entry.quantity for card in self.store.load_collection(filename).cards for variant in card.variants for entry in variant.entries)
            moment = datetime.now(timezone.utc)
            record = {"copies": copies, "id": f"{moment:%Y%m%d%H%M%S%f}-{uuid.uuid4().hex}", "at": moment.isoformat(), "file": filename, "content": content, "log": _read(log),
                      "change": stopped["change"] if stopped else new_correlation_id(), "done": False}
            try:
                with audit.batch(f"Delete {shown(filename)}", correlation_id=record["change"]) as change:
                    record["change"] = change
                    self._write(record)  # before it is gone
                    self.store.delete_collection(filename, expected)
            except BaseException:
                if os.path.exists(path) and os.path.exists(self._path(record["id"])):
                    os.remove(self._path(record["id"]))
                raise
            if record["log"] is not None and os.path.exists(log):
                os.remove(log)  # a new collection of this name must not undo changes of this one
            self._write({**record, "done": True})
            if stopped:
                os.remove(self._path(stopped["id"]))
        for old in self._ids()[:-KEEP]:
            os.remove(self._path(old))
        return Deleted(record["id"], copies)

    def finish(self) -> None:
        """What a stopped server left half done is completed, by looking at which files are there. Call it once at the
        start, before anybody changes a collection."""
        for one in self._ids():
            try:
                self._finish(json.loads(_read(self._path(one)) or "{}"))
            except Exception:  # one damaged record must not keep the others from their turn
                logger.exception("The deletion %s could not be completed", one)

    def _finish(self, record: dict) -> None:
        if not record or record["done"] and not record.get("coming_back"):
            return
        file, change = record["file"], record["change"]
        content = _read(os.path.join(self.store.data_dir, file))
        if record.get("coming_back"):  # its file was written, so the rest of it follows
            if self.store.holds(record["coming_back"], record["content"]):
                self.restore(record["id"], record["coming_back"])
        elif content is None:  # its file is gone, so the rest of it goes
            self.delete(file)
        elif content == record["content"]:  # it was not deleted, but the scans may have been told so already
            keys = list(entry_rows(self.store.load_collection(file).cards))
            self.store._tell_scans("collection_back", file, self.store.collection_revision(file), change, keys, file)
            os.remove(self._path(record["id"]))
        else:
            self._write({**record, "done": True})

    def list(self) -> List[Kept]:
        """The latest first."""
        there = {same_name(name) for name in self.store.list_collections()}
        out = []
        for one in reversed(self._ids()):
            try:
                record = json.loads(_read(self._path(one)) or "{}")
                out.append(Kept(record["id"], record["file"], record["at"], record.get("copies"), same_name(record["file"]) in there))
            except (ValueError, KeyError, TypeError):
                logger.error("The record of the deletion %s cannot be read", one)
        return out

    def restore(self, deleted_id: str, as_file: Optional[str] = None) -> str:
        """Put it back byte for byte, with its undo log. ``as_file``: under this name, for its own may belong to
        another collection now. The answer is its file name."""
        with lock_for(self._path(deleted_id) if _ID.fullmatch(deleted_id) else self.folder):
            text = _read(self._path(deleted_id)) if _ID.fullmatch(deleted_id) else None
            if text is None:
                raise NotFoundError("This deletion is not known any more")
            record = json.loads(text)
            filename = as_file or record["file"]
            if filename != record["file"]:
                if os.path.splitext(filename)[1] != os.path.splitext(record["file"])[1]:
                    raise ValueError("The ending of the file stays as it was")
                check_new_collection_name(filename)
            with exclusive_files(os.path.join(self.store.data_dir, filename)):
                self._write({**record, "coming_back": filename})
                try:
                    with audit.batch(f"Bring back {shown(filename)}"):
                        self.store.bring_back_collection(filename, record["content"], record["change"], record["file"], record["at"])
                except FileExistsError:
                    self._write(record)
                    raise ConflictError(f"there is another collection called {shown(filename)} now") from None
                if record["log"] is not None:
                    self.store._atomic_write_text(changelog_manager._get_filepath(filename), lambda file: file.write(record["log"]))
            os.remove(self._path(deleted_id))
            return filename
