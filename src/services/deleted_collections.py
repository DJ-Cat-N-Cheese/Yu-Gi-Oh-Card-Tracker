"""Collections that were deleted can come back: ``data/deleted_collections/<id>.json`` keeps the file and its undo log.

Scans, purchases, the history of the value and the records of merges follow the file by themselves
(:meth:`PersistenceManager.bring_back_collection`).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Iterable, List, NamedTuple, Optional

from src.core.audit import audit, new_correlation_id
from src.core.changelog_manager import changelog_manager
from src.core.file_locks import lock_for
from src.services.collection_merges import shown
from src.services.ledger.service import ConflictError, NotFoundError

if TYPE_CHECKING:
    from src.core.persistence import PersistenceManager

KEEP = 20  # the latest; what an older one held is still in the history
_ID = re.compile(r"[0-9]{14}-[0-9a-f]{32}")  # they sort by time


class Deleted(NamedTuple):
    id: str
    copies: int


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
        return sorted(name[:-5] for name in names if name.endswith(".json") and _ID.fullmatch(name[:-5]))

    def _stopped(self, filename: str) -> Optional[dict]:
        """The deletion of this file that never came to its end."""
        for one in reversed(self._ids()):
            record = json.loads(_read(self._path(one)) or "{}")
            if record.get("file") == filename and not record["done"]:
                return record
        return None

    def delete(self, filename: str, expected: Optional[Iterable[str]] = None) -> Deleted:
        """``FileNotFoundError`` if there is none, ``RevisionError`` if it is not at a revision in ``expected``."""
        from src.core.persistence import exclusive_files

        path, log = os.path.join(self.store.data_dir, filename), changelog_manager._get_filepath(filename)
        with exclusive_files(path):
            content, stopped = _read(path), self._stopped(filename)
            if content is None:
                if stopped is None:
                    raise FileNotFoundError(filename)
                # The server stopped in the middle of an earlier try: once more from the start, in the same history group.
                content, expected = stopped["content"], None
                self.store._atomic_write_text(path, lambda file: file.write(content))
            copies = sum(entry.quantity for card in self.store.load_collection(filename).cards for variant in card.variants for entry in variant.entries)
            moment = datetime.now(timezone.utc)
            record = {"id": f"{moment:%Y%m%d%H%M%S}-{uuid.uuid4().hex}", "at": moment.isoformat(), "file": filename, "content": content, "log": _read(log),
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

    def restore(self, deleted_id: str) -> str:
        """Put it back byte for byte, with its undo log. The answer is its file name."""
        from src.core.persistence import exclusive_files

        with lock_for(self._path(deleted_id) if _ID.fullmatch(deleted_id) else self.folder):
            text = _read(self._path(deleted_id)) if _ID.fullmatch(deleted_id) else None
            if text is None:
                raise NotFoundError("This deletion is not known any more")
            record = json.loads(text)
            filename = record["file"]
            with exclusive_files(os.path.join(self.store.data_dir, filename)):
                try:
                    with audit.batch(f"Bring back {shown(filename)}"):
                        self.store.bring_back_collection(filename, record["content"], record["change"])
                except FileExistsError:
                    raise ConflictError(f"there is another collection called {shown(filename)} now") from None
                if record["log"] is not None:
                    self.store._atomic_write_text(changelog_manager._get_filepath(filename), lambda file: file.write(record["log"]))
            os.remove(self._path(deleted_id))
            return filename
