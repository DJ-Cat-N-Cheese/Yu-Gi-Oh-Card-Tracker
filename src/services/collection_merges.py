"""What became of the collections that were merged into a new one: ``data/collection_merges/<id>.json``.

A merge leaves both old collections in place, so for a while every copy is there twice. When one of the old ones is
deleted, its copies are not gone but in the merged collection. The record says in which stack, so that the scans
(``src/services/card_scans.py``) and the purchases (:class:`src.services.stack_history.Departures`) follow them. It
also keeps the old files if they were deleted from here, for undoing that.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

from src.core.audit import audit, new_correlation_id
from src.core.audit_snapshots import entry_rows
from src.core.file_locks import lock_for
from src.services.ledger.service import ConflictError, NotFoundError
from src.services.stack_history import FileNames, moment_of

if TYPE_CHECKING:
    from src.core.persistence import PersistenceManager

logger = logging.getLogger(__name__)
Record = Dict[str, Any]
_ID = re.compile(r"[0-9a-f]{32}")
_SAME = ("card_id", "variant_id", "condition", "language", "first_edition")


class Into(NamedTuple):
    """Where the copies of a collection that is being deleted are now."""

    file: str
    revision: Optional[str]
    moved: Dict[str, str]  # stack: the equal one in ``file``
    unclear: List[str]  # their printing is there, but nobody can say in which stack


class Leg(NamedTuple):
    """The time that a copy was in one collection, from ``since`` until that one was merged into the next."""

    names: FileNames
    since: datetime
    moved: Dict[str, str]  # where the next collection got the stacks of this one; empty: there is none


def _own_millisecond() -> datetime:
    """A moment after everything that is in the history, and before everything that comes. The history counts in
    milliseconds, so a finer time, or one that is shared, does not say which was first: the copies could not be followed."""
    def now() -> datetime:
        moment = datetime.now(timezone.utc)
        return moment.replace(microsecond=moment.microsecond // 1000 * 1000)

    def next_after(moment: datetime) -> datetime:
        while (later := now()) == moment:
            time.sleep(0.0002)
        return later

    own = next_after(now())
    next_after(own)
    return own


def shown(filename: str) -> str:
    return os.path.splitext(filename)[0]


class CollectionMerges:
    def __init__(self, store: "PersistenceManager") -> None:
        self.store = store
        self.folder = os.path.join(os.path.dirname(os.path.abspath(store.data_dir)), "collection_merges")

    # ----------------------------------------------------------------------- records
    def _path(self, merge_id: str) -> str:
        return os.path.join(self.folder, f"{merge_id}.json")

    def _write(self, record: Record) -> None:
        with lock_for(self._path(record["id"])):
            self.store._atomic_write_text(self._path(record["id"]), lambda file: json.dump(record, file, ensure_ascii=False))

    def _all(self) -> List[Record]:
        """Oldest first."""
        records = []
        for name in os.listdir(self.folder) if os.path.isdir(self.folder) else ():
            if _ID.fullmatch(name.removesuffix(".json")):
                try:
                    with open(os.path.join(self.folder, name), encoding="utf-8") as file:
                        records.append(json.load(file))
                except (OSError, ValueError) as error:
                    logger.error("The record %s of a merge cannot be read: %s", name, error)
        return sorted(records, key=lambda record: record["at"])

    def _get(self, merge_id: str) -> Record:
        record = next((one for one in self._all() if one["id"] == merge_id), None)
        if record is None:
            raise NotFoundError("This merge is not known any more")
        return record

    def add(self, filename: str, sources: Mapping[str, Mapping[str, str]], storages: Mapping[str, Mapping[str, str]] = {}) -> str:
        """``sources``: for each old file where its stacks are in ``filename``; ``storages``: those of it that have another
        name there. Call it under the locks of all of them."""
        revision = self.store.collection_revision
        record = {"id": uuid.uuid4().hex, "at": _own_millisecond().isoformat(timespec="milliseconds"), "file": filename, "revision": revision(filename),
                  "sources": [{"file": name, "was": name, "revision": revision(name), "moved": dict(moved), "storages": dict(storages.get(name, {})), "gone": None, "content": None}
                              for name, moved in sources.items()]}
        self._write(record)
        self.store._tell(self.store.merge_listeners, filename, {name: dict(storages.get(name, {})) for name in sources}, False)
        return record["id"]

    # ----------------------------------------------------------------------- whatever happens to the files
    def into(self, filename: str) -> Optional[Into]:
        """Ask before ``filename`` is deleted."""
        for record in reversed(self._all()):
            source = next((one for one in record["sources"] if one["file"] == filename and not one["gone"]), None)
            if source is None or record["file"] is None or record["file"] not in self.store.list_collections():
                continue
            collection, revision = self.store.load_with_revision(record["file"])
            there = entry_rows(collection.cards)
            alike: Dict[Any, List[str]] = {}
            for key, row in there.items():
                alike.setdefault(tuple(row[name] for name in _SAME), []).append(key)
            printings = {(row["card_id"], row["variant_id"]) for row in there.values()}
            moved, unclear = {}, []
            for key, row in entry_rows(self.store.load_collection(filename).cards).items():
                wanted, others = source["moved"].get(key), alike.get(tuple(row[name] for name in _SAME), [])
                if wanted in there:
                    moved[key] = wanted
                elif len(others) == 1:
                    moved[key] = others[0]
                elif (row["card_id"], row["variant_id"]) in printings:
                    unclear.append(key)
            return Into(record["file"], revision, moved, unclear)
        return None

    def way(self, filename: str, since: str) -> List[Leg]:
        """Through which collections the copies went that were in ``filename`` at that moment: each was merged into the next
        and then deleted. Collections and names that came to be later are not taken for them."""
        names, start, out = FileNames(filename, since), moment_of(since), []
        for record in self._all():
            at = moment_of(record["at"])
            if at <= start:
                continue
            name = names.at(at)
            source = next((one for one in record["sources"] if one.get("was", one["file"]) == name and one["gone"]), None)
            if source is None:
                continue
            if record.get("before") and "first" not in source:  # by an earlier version, which did not keep it
                moved: Dict[str, str] = {}
            else:
                moved = source.get("first", source["moved"])
            out.append(Leg(names, start, dict(moved)))
            names, start = FileNames(record.get("as") or [*record.get("names", ()), record["file"]][0], record["at"]), at
        return [*out, Leg(names, start, {})]

    def deleted(self, filename: str, into: Optional[Into], change: Optional[str]) -> None:
        for record in self._all():
            changed = False
            for source in record["sources"]:
                if source["file"] == filename and not source["gone"]:
                    source["gone"] = change or "deleted"
                    changed = True
            if record["file"] == filename:  # it may have been merged again itself
                record.setdefault("as", [*record.get("names", ()), filename][0])  # its name when it was made
                for source in record["sources"] if not record.get("before") else ():
                    source.setdefault("first", source["moved"])
                record["before"] = {"change": change, "moved": [dict(source["moved"]) for source in record["sources"]]}
                record["file"], changed = into and into.file, True
                for source in record["sources"] if into else ():
                    source["moved"] = {old: into.moved[new] for old, new in source["moved"].items() if new in into.moved}
            if changed:
                self._write(record)

    def back(self, filename: str, change: str, was: Optional[str] = None) -> None:
        """A collection is there again that the history group ``change`` had deleted; ``was``: its name then."""
        for record in self._all():
            changed, before = False, record.get("before")
            for source in record["sources"]:
                if source["file"] == (was or filename) and source["gone"] == change:
                    source.update(file=filename, gone=None, content=None)
                    changed = True
            if before and before["change"] == change:
                record["file"], changed = filename, True
                for source, moved in zip(record["sources"], record.pop("before")["moved"]):
                    source["moved"] = moved
            if changed:
                self._write(record)

    def renamed(self, old: str, new: str) -> None:
        for record in self._all():
            places = [record, *(source for source in record["sources"] if not source["gone"])]
            if any(place["file"] == old for place in places):
                if record["file"] == old:
                    record["names"] = [*record.get("names", ()), old]
                    record.pop("undoing", None)  # it is still there, so that Undo was stopped before it deleted anything
                for place in places:
                    place["file"] = new if place["file"] == old else place["file"]
                self._write(record)

    def still_there(self) -> List[Dict[str, Any]]:
        """Merges of which an old collection still exists beside the merged one, the newest first. ``back``: those that
        :meth:`restore_sources` can bring back, because deleting them or bringing them back was interrupted."""
        from src.core.persistence import same_name

        there, out = set(self.store.list_collections()), []
        taken = {same_name(name) for name in there}
        for record in reversed(self._all()):
            left = [source for source in record["sources"] if not source["gone"] and source["file"] in there]
            back = [source["file"] for source in record["sources"] if source["content"] is not None
                    and (source["gone"] or record.get("deleting") and source["file"] not in there)
                    and (same_name(source["file"]) not in taken
                         or source["file"] in there and self.store.holds(source["file"], source["content"]))]
            if (left or there & set(back)) and record["file"] in there:
                out.append({"merge_id": record["id"], "file": record["file"], "left": [source["file"] for source in left], "back": back,
                            "changed": [source["file"] for source in left if self.store.collection_revision(source["file"]) != source["revision"]]})
        return out

    # ----------------------------------------------------------------------- the owner's three steps
    def _finish(self, record: Record, deletes: bool = False) -> Tuple[Record, List[str]]:
        """What a stopped server left half done is completed, by looking at which files are there. So every step can
        simply be repeated. ``deleting``: the history group of the deletion, the same one for every try. The second
        part of the answer: what was brought back by this."""
        from src.core.persistence import same_name

        back: List[str] = []
        there = self.store.list_collections()
        for source in record["sources"]:
            name, content = source["file"], source["content"]
            if content is None:
                continue
            if source["gone"] and name in there and self.store.holds(name, content):
                with audit.batch(f"Bring back {shown(name)}"):
                    self.store.bring_back_collection(name, content, source["gone"])
                back.append(name)
            elif not source["gone"] and name not in there and record.get("deleting") and not any(same_name(one) == same_name(name) for one in there):
                self.store._atomic_write_text(os.path.join(self.store.data_dir, name), lambda file, text=content: file.write(text), new=True)
                with audit.batch(f"Delete {shown(name)}, merged into {shown(record['file'] or '')}", correlation_id=record["deleting"]):
                    self.store.delete_collection(name)
            elif not source["gone"] and record.get("deleting") and not deletes and self.store.holds(name, content):
                # It was never deleted, but the scans may have been told so already.
                keys = list(entry_rows(self.store.load_collection(name).cards))
                self.store._tell_scans("collection_back", name, self.store.collection_revision(name), record["deleting"], keys, name)
        return self._get(record["id"]), back

    def _locked(self, record: Record) -> Any:
        from src.core.persistence import moving_files

        return moving_files(*(os.path.join(self.store.data_dir, place["file"]) for place in (record, *record["sources"]) if place["file"]))

    def delete_sources(self, merge_id: str) -> List[str]:
        """Delete the old collections, both or none. Refuses if one of them holds something that was not merged."""
        with self._locked(self._get(merge_id)):
            record, _ = self._finish(self._get(merge_id), deletes=True)
            if record["file"] is None or record["file"] not in self.store.list_collections():
                raise ConflictError("the merged collection does not exist any more")
            left = [source for source in record["sources"] if not source["gone"]]
            for source in left:
                if self.store.collection_revision(source["file"]) != source["revision"]:
                    raise ConflictError(f"{shown(source['file'])} was changed since the merge. Look at it before you delete it.")
            for source in left:
                with open(os.path.join(self.store.data_dir, source["file"]), encoding="utf-8") as file:
                    source["content"] = file.read()
            if left:
                record["deleting"] = record.get("deleting") or new_correlation_id()
                self._write(record)  # before the first one is gone
            names = [source["file"] for source in left]
            done: List[str] = []
            try:
                with audit.batch(f"Delete {' and '.join(map(shown, names))}, merged into {shown(record['file'])}", correlation_id=record.get("deleting")):
                    for name in names:
                        self.store.delete_collection(name)
                        done.append(name)
            except BaseException:
                if done:
                    self.restore_sources(merge_id)
                raise
            record = self._get(merge_id)
            if record.pop("deleting", None):
                self._write(record)
            return names

    def restore_sources(self, merge_id: str) -> List[str]:
        """Bring back what :meth:`delete_sources` deleted, byte for byte."""
        from src.core.persistence import same_name

        with self._locked(self._get(merge_id)):
            record, finished = self._finish(self._get(merge_id))
            back = [source for source in record["sources"] if source["gone"] and source["content"] is not None]
            if not back:
                if not finished:
                    raise ConflictError("the old collections are there already")
                return finished
            there = {same_name(name) for name in self.store.list_collections()}
            for source in back:
                if same_name(source["file"]) in there:
                    raise ConflictError(f"there is another collection called {shown(source['file'])} now")
            with audit.batch(f"Bring back {' and '.join(shown(source['file']) for source in back)}"):
                for source in back:
                    self.store.bring_back_collection(source["file"], source["content"], source["gone"])
                    source.update(gone=None, content=None)
                    self._write(record)
            return finished + [source["file"] for source in back]

    def undo(self, merge_id: str) -> str:
        """Delete the merged collection, while both old ones are there and nothing else would be lost."""
        with self._locked(self._get(merge_id)):
            record, _ = self._finish(self._get(merge_id))
            there = self.store.list_collections()
            if record.get("undoing") and record["undoing"] not in there:  # a stopped server had deleted it already
                self._undone(record["undoing"], record)
                return record["undoing"]
            if record["file"] is None or record["file"] not in there:
                raise ConflictError("the merged collection does not exist any more")
            if any(source["gone"] or source["file"] not in there for source in record["sources"]):
                raise ConflictError("one of the old collections was deleted, so its cards are only in the new one")
            if self.store.collection_revision(record["file"]) != record["revision"]:
                if record.get("names"):  # its name alone makes another revision
                    raise ConflictError(f"{shown(record['file'])} is still there. It was renamed or changed since the merge")
                raise ConflictError("the cards were changed since")
            self._write({**record, "undoing": record["file"]})
            with audit.batch(f"Undo: merge into {shown(record['file'])}"):
                self.store.delete_collection(record["file"])
            self._undone(record["file"], record)
            return record["file"]

    def _undone(self, merged: str, record: Record) -> None:
        self.store._tell(self.store.merge_listeners, merged, {source["file"]: source.get("storages", {}) for source in record["sources"]}, True)
        os.remove(self._path(record["id"]))
