"""The owner's pictures of their own cards (``data/scans/cards/``), one plain JSON file per scan.

A scan shows one exact *printing*: set code with its region, rarity, language, edition and artwork. As long as
that is not certain it has none and is ``open``; it is never guessed. A scan can also be linked to a copy, that is
to a stack of a collection.

The link is kept here and follows every save of a collection, so old pages and agents are covered too. A save only
adds one line to a journal (:func:`collection_changed`); the scans catch up when they are used next. Nothing that
goes wrong with scans can therefore stop or slow down saving cards.

Pictures of the old scan page (``data/scans/card_images/``) stay where they are: this module never moves, changes
or deletes them. :meth:`CardScans.settled` and :meth:`CardScans.save` are what the job that reads them needs.

Locks: whoever holds a collection's lock may take the one of the scans, never the other way round.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import os
import re
import stat
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set, Tuple

from src.core.actor_context import Actor, acting_as, get_current_actor
from src.core.audit import audit
from src.core.audit_snapshots import entry_rows
from src.core.file_locks import lock_for
from src.core.persistence import persistence as default_persistence
from src.core.utils import transform_set_code

logger = logging.getLogger(__name__)

RECORDS = "cards"  # below data/scans
OLD_PICTURES = "card_images"
JOURNAL = "moved_copies.jsonl"
SCHEMA_VERSION = 1
SCAN_ID = re.compile(r"[0-9a-f]{32}")
MAX_PICTURE_BYTES = 20_000_000
MOST_PIXELS = 40_000_000
FULL_SIZE = (600, 875)
SMALL_SIZE = (180, 263)
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
PRINTING = ("variant_id", "set_code", "rarity", "language", "first_edition", "image_id")
KEEP_DELETED = timedelta(days=30)
TRAIL_LENGTH = 20

# What a change can alter, and what undoing it puts back.
_STATE = ("card_id", "state", "printing", "link", "decided_by", "deleted_at", "suggestions", "reasons", "other_name",
          "read", "hidden")
_IN_HISTORY = ("card_id", "state", "printing", "link", "decided_by", "deleted_at", "hidden")
_WHERE = ("variant_id", "condition", "language", "first_edition", "storage_location", "storage_position")
_LOOKS = ("variant_id", "condition", "language", "first_edition")

Record = Dict[str, Any]
Rows = Mapping[str, Mapping[str, Any]]
_undoing: ContextVar[Optional[Tuple[float, float]]] = ContextVar("undoing_scans", default=None)

# All three by absolute path. Folder of records -> its time stamp and content; records are replaced, never changed.
_folders: Dict[str, Tuple[int, Dict[str, Record]]] = {}
_unwritten: Dict[str, List[str]] = {}  # lines a journal could not take, for the next try
_links_checked: Set[str] = set()
_last_purge: Dict[str, float] = {}


class ScanError(RuntimeError):
    """The scan cannot be kept or changed as asked; the message is for the user."""


class OtherPrinting(ScanError):
    """The copy is another printing than the one on the scan."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _read_picture(path: str) -> Optional[bytes]:
    """The content of a regular file of sensible size. Links are not followed."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        handle = os.open(path, flags)
    except OSError:
        return None
    with os.fdopen(handle, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_PICTURE_BYTES:
            return None
        return file.read(MAX_PICTURE_BYTES + 1)


def _webp(data: bytes, *sizes: Tuple[int, int]) -> List[bytes]:
    """The picture in each size, without what the camera wrote into it."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as opened:
            if opened.width * opened.height > MOST_PIXELS:
                raise ScanError("The picture has more than 40 million pixels.")
            picture = ImageOps.exif_transpose(opened).convert("RGB")
    except ScanError:
        raise
    except Exception:  # Pillow has many ways to say no
        raise ScanError("This is not a JPEG, PNG or WebP picture.") from None
    picture.info.clear()
    found = []
    for size in sizes:
        smaller = picture.copy()
        smaller.thumbnail(size)
        out = io.BytesIO()
        smaller.save(out, "WEBP", quality=80)
        found.append(out.getvalue())
    return found


# --------------------------------------------------------------------------- printings and copies


def printing_of(row: Mapping[str, Any]) -> Dict[str, Any]:
    """The exact printing of a stack. Some files keep the English code for copies in another language."""
    return {**{name: row.get(name) for name in PRINTING},
            "set_code": transform_set_code(str(row["set_code"]).strip().upper(), row["language"])}


def same_printing(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    return (str(one["set_code"]).upper() == str(other["set_code"]).upper()
            and str(one["rarity"]).casefold() == str(other["rarity"]).casefold()
            and all(one.get(name) == other.get(name) for name in ("language", "first_edition", "image_id")))


def _where_to(key: str, before: Rows, after: Rows) -> Optional[str]:
    """Where the copies of a stack are after a save; ``None``: gone, or it cannot be told."""
    if key in after:
        return key  # also after a part was moved or sold
    row = before[key]

    def quantity(rows: Rows, name: str) -> int:
        return rows[name]["quantity"] if name in rows else 0

    names = {name for rows in (before, after) for name, one in rows.items() if one["card_id"] == row["card_id"]}
    change = {name: quantity(after, name) - quantity(before, name) for name in names}
    gained = [name for name, number in change.items() if number > 0]
    if sum(change.values()) != 0:
        # Copies came or went as well. Clear only if no other stack lost any and the cards look the same.
        if sum(number < 0 for number in change.values()) > 1:
            return None
        gained = [name for name in gained if all(after[name][field] == row[field] for field in _LOOKS)]
    alike = {name: sum(after[name][field] == row[field] for field in _WHERE) for name in gained}
    best = [name for name, score in alike.items() if score == max(alike.values())]
    return best[0] if len(best) == 1 else None


# --------------------------------------------------------------------------- the store


class CardScans:
    def __init__(self, persistence: Any = None) -> None:
        self.persistence = persistence or default_persistence

    @property
    def folder(self) -> str:
        """``data/scans``, beside the collections."""
        return os.path.join(os.path.dirname(os.path.abspath(self.persistence.data_dir)), "scans")

    @property
    def records(self) -> str:
        return os.path.join(self.folder, RECORDS)

    def _lock(self) -> Any:
        return lock_for(self.records)

    def _path(self, scan_id: str, ending: str = ".json") -> str:
        if not SCAN_ID.fullmatch(scan_id):
            raise KeyError(scan_id)
        return os.path.join(self.records, scan_id[:2], scan_id + ending)

    # ----------------------------------------------------------------------- reading

    def _load(self) -> Dict[str, Record]:
        found: Dict[str, Record] = {}
        try:
            names = os.listdir(self.records)
        except FileNotFoundError:
            return found
        for name in names:
            if len(name) == 2:
                found.update(self._load_folder(os.path.join(self.records, name)))
        return found

    @staticmethod
    def _load_folder(folder: str) -> Dict[str, Record]:
        try:
            stamp = os.stat(folder).st_mtime_ns  # before reading: a change meanwhile is noticed next time
            kept = _folders.get(folder)
            if kept and kept[0] == stamp:
                return kept[1]
            names = os.listdir(folder)
        except (FileNotFoundError, NotADirectoryError):
            return {}
        records = {}
        for name in names:
            scan_id, ending = os.path.splitext(name)
            if ending != ".json" or not SCAN_ID.fullmatch(scan_id):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as file:
                    record = json.load(file)
                if record["scan_id"] != scan_id or record["state"] not in ("assigned", "open"):
                    raise ValueError("unexpected content")
                records[scan_id] = {"hidden": False, "redo": None, **record}  # an older record has neither
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError) as error:
                # One damaged file must not hide all others. It is left as it is.
                logger.error("Scan record %s cannot be read: %s", scan_id, error)
        _folders[folder] = (stamp, records)
        return records

    def all(self, deleted: bool = False) -> List[Record]:
        """Every scan, newest first; with ``deleted`` those that can still be brought back instead."""
        self._catch_up_for_reading()
        found = [record for record in self._load().values()
                 if not record["superseded"] and not record["hidden"]
                 and (self._in_bin(record) if deleted else record["deleted_at"] is None)]
        return sorted(found, key=lambda record: (record["captured_at"] or "", record["scan_id"]), reverse=True)

    @staticmethod
    def _in_bin(record: Record) -> bool:
        return (record["deleted_at"] is not None
                and datetime.now(timezone.utc) - _moment(record["deleted_at"]) <= KEEP_DELETED)

    def get(self, scan_id: str) -> Record:
        """Raises ``KeyError`` for an unknown scan."""
        self._catch_up_for_reading()
        return copy.deepcopy(self._load()[scan_id])

    def picture(self, scan_id: str, small: bool = False) -> Optional[Tuple[bytes, str]]:
        """Content and media type; ``None`` if the file is gone, or an old one has other content by now."""
        record = self._load()[scan_id]
        if record["source_file"] is None:
            data = _read_picture(self._path(scan_id, "_t.webp" if small else ".webp"))
            return (data, "image/webp") if data else None
        root = os.path.realpath(self.folder)
        path = os.path.join(root, *record["source_file"].split("/"))
        media_type = MEDIA_TYPES.get(os.path.splitext(path)[1].lower())
        if media_type is None or os.path.realpath(os.path.dirname(path)) != os.path.join(root, OLD_PICTURES):
            return None
        data = _read_picture(path)
        if data is None or hashlib.sha256(data).hexdigest() != record["sha256"]:
            return None
        if not small:
            return data, media_type
        try:
            return _webp(data, SMALL_SIZE)[0], "image/webp"
        except ScanError:
            return None

    def _rows(self, filename: str) -> Dict[str, Dict[str, Any]]:
        return entry_rows(self.persistence.load_collection(filename).cards)

    def _copies(self, card_id: int, printing: Mapping[str, Any]) -> List[Dict[str, str]]:
        """Every stack of exactly this printing, in all collections."""
        found = []
        for filename in self.persistence.list_collections():
            try:
                rows = self._rows(filename)
            except (OSError, ValueError) as error:
                logger.warning("Collection %s was not searched for copies: %s", filename, error)
                continue
            found += [{"file": filename, "key": key} for key, row in rows.items()
                      if row["card_id"] == card_id and row["quantity"] > 0
                      and same_printing(printing_of(row), printing)]
        return found

    @contextmanager
    def _copy(self, file: str, key: str) -> Iterator[Optional[Mapping[str, Any]]]:
        """The stack, which stays as it is inside the block; ``None`` if there is none."""
        with self.persistence.collection_lock(file):
            try:
                row = self._rows(file).get(key)
            except FileNotFoundError:
                row = None
            yield row

    # ----------------------------------------------------------------------- new scans

    def add(self, picture: bytes, card_id: int, printing: Optional[Mapping[str, Any]] = None,
            link: Optional[Mapping[str, str]] = None, captured_at: Optional[str] = None,
            quality: Optional[str] = None, quality_reason: Optional[str] = None,
            scan_id: Optional[str] = None) -> Record:
        """Keep a new scan. The same ``scan_id`` again changes nothing. Save the collection first, then link."""
        scan_id = scan_id or uuid.uuid4().hex
        self._path(scan_id)  # refuses an id that is none
        full, small = _webp(picture, FULL_SIZE, SMALL_SIZE)
        record = self._new(scan_id, hashlib.sha256(picture).hexdigest(), card_id, "person")
        record.update(captured_at=captured_at, date_from="scan" if captured_at else None, quality=quality,
                      quality_reason=quality_reason)
        if not link:
            return self._add(record, full, small, printing)
        with self._copy(link["file"], link["key"]) as row:
            existing = self._load().get(scan_id)
            if existing:  # a repeat, whatever happened to the copy since
                return copy.deepcopy(existing)
            self._check_copy(row, card_id, printing)
            record["link"] = self._link(link)
            return self._add(record, full, small, printing or printing_of(row))

    def _add(self, record: Record, full: bytes, small: bytes, printing: Optional[Mapping[str, Any]]) -> Record:
        scan_id = record["scan_id"]
        if printing:
            record.update(state="assigned", printing={name: printing.get(name) for name in PRINTING})
        with self._lock():
            self.catch_up()
            existing = self._load().get(scan_id)
            if existing:
                return copy.deepcopy(existing)
            if os.path.exists(self._path(scan_id)):
                raise ScanError("The record of this scan cannot be read.")
            pictures = {self._path(scan_id, ".webp"): full, self._path(scan_id, "_t.webp"): small}
            try:
                for path, data in pictures.items():
                    self._write_bytes(path, data)
                return self._store(None, record, "create", "Kept a scan")
            except OSError as error:
                for path in pictures:
                    if os.path.exists(path):
                        os.remove(path)
                raise ScanError("The scan could not be written to the disk.") from error

    @staticmethod
    def _new(scan_id: str, sha256: str, card_id: int, decided_by: str) -> Record:
        return {"schema_version": SCHEMA_VERSION, "scan_id": scan_id, "sha256": sha256, "source_file": None,
                "card_id": card_id, "state": "open", "printing": None, "link": None, "quality": None,
                "quality_reason": None, "captured_at": None, "date_from": None, "suggestions": [], "reasons": [],
                "other_name": None, "read": None, "decided_by": decided_by, "matcher_version": None,
                "deleted_at": None, "superseded": False, "hidden": False, "followed": 0.0,
                "trail": [], "redo": None}

    @staticmethod
    def _link(link: Optional[Mapping[str, str]]) -> Optional[Dict[str, Any]]:
        return {"file": link["file"], "key": link["key"], "gone_at": None} if link else None

    # ----------------------------------------------------------------------- the job that reads old pictures

    def _of_file(self, scan: Any) -> List[Record]:
        source = f"{OLD_PICTURES}/{scan.name}"
        return [record for record in self._load().values() if record["source_file"] == source]

    def settled(self, scan: Any, version: int) -> bool:
        """True if a printing is assigned, a person decided, or this version already left the picture open."""
        return any(self._is_settled(record, version) for record in self._of_file(scan)
                   if record["sha256"] == scan.sha256)

    @staticmethod
    def _is_settled(record: Record, version: int) -> bool:
        return not record["superseded"] and (
            record["state"] == "assigned" or record["decided_by"] == "person"
            or record["deleted_at"] is not None or (record["matcher_version"] or 0) >= version)

    def save(self, scan: Any, match: Any, version: int) -> None:
        """Keep what the scanner read. Only ``certain`` gives a picture its printing. Twice gives the same result."""
        certain = (match.state == "certain" and bool(match.set_code and match.rarity and match.language)
                   and match.first_edition is not None)
        read = {name: getattr(match, name) for name in PRINTING}
        card_id = match.card_id if certain else scan.card_id
        with self._only_copy(card_id, read if certain else None) as link, self._lock():
            self.catch_up()
            known = self._of_file(scan)
            same = next((record for record in known if record["sha256"] == scan.sha256), None)
            if same and self._is_settled(same, version):
                return
            record = copy.deepcopy(same) if same else self._new_old(scan)
            record.update(card_id=card_id, state="assigned" if certain else "open", decided_by="scanner",
                          printing=read if certain else None, link=self._link(link), read=None if certain else read,
                          matcher_version=version, superseded=False,
                          other_name=None if certain else match.other_name,
                          reasons=[] if certain else list(match.reasons),
                          suggestions=[] if certain else [
                              {name: getattr(one, name) for name in
                               ("variant_id", "set_code", "rarity", "image_id", "owned")} for one in match.suggestions])
            with audit.batch():
                for other in known:  # the file has new content: the picture of this record does not exist any more
                    if other["sha256"] != scan.sha256 and not other["superseded"]:
                        self._store(other, {**other, "superseded": True}, "supersede", "The picture of a scan changed")
                self._store(same, record, "assign" if certain else "list", self._says(record))

    def _new_old(self, scan: Any) -> Record:
        record = self._new(uuid.uuid4().hex, scan.sha256, scan.card_id, "scanner")
        record["source_file"] = f"{OLD_PICTURES}/{scan.name}"
        try:
            written = os.stat(os.path.join(self.folder, OLD_PICTURES, scan.name)).st_mtime
        except OSError:
            return record
        day = datetime.fromtimestamp(written, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        record.update(date_from="file", captured_at=day)
        return record

    @contextmanager
    def _only_copy(self, card_id: int, printing: Optional[Mapping[str, Any]]) -> Iterator[Optional[Dict[str, str]]]:
        """The stack of this printing if there is exactly one. Several different ones: none, and no question."""
        found = self._copies(card_id, printing) if printing else []
        if len(found) != 1:
            yield None
            return
        with self._copy(**found[0]) as row:
            yield found[0] if row else None

    # ----------------------------------------------------------------------- what a person does

    def assign(self, scan_id: str, card_id: int, printing: Optional[Mapping[str, Any]]) -> Record:
        """Say which printing a scan shows; ``None``: not known. The scanner leaves it alone from then on."""
        shown = {name: printing.get(name) for name in PRINTING} if printing else None
        with self._only_copy(card_id, shown) as link:
            def change(record: Record) -> None:
                stays = (shown and record["printing"] and record["link"] and record["card_id"] == card_id
                         and same_printing(shown, record["printing"]))
                record.update(card_id=card_id, state="assigned" if shown else "open", decided_by="person",
                              printing=shown, link=record["link"] if stays else self._link(link))

            return self._edit(scan_id, change, "assign" if shown else "unassign")

    def link(self, scan_id: str, file: Optional[str], key: Optional[str] = None, *,
             other_printing: bool = False) -> Record:
        """Say to which copy a scan belongs, or to none. An open scan gets the printing of the copy, and with
        ``other_printing`` any scan of this card does."""
        if file is None or key is None:
            return self._edit(scan_id, lambda record: record.update(link=None), "unlink")
        with self._copy(file, key) as row:
            def change(record: Record) -> None:
                printing = None if other_printing else record["printing"]
                self._check_copy(row, record["card_id"] if record["printing"] else None, printing)
                record.update(card_id=row["card_id"], state="assigned", decided_by="person",
                              printing=printing or printing_of(row),
                              link=self._link({"file": file, "key": key}))

            return self._edit(scan_id, change, "link")

    @staticmethod
    def _check_copy(row: Optional[Mapping[str, Any]], card_id: Optional[int],
                    printing: Optional[Mapping[str, Any]]) -> None:
        if row is None:
            raise ScanError("This copy is not in the collection any more.")
        if card_id not in (None, row["card_id"]) or printing and not same_printing(printing_of(row), printing):
            raise OtherPrinting("This copy is another printing than the one on the scan.")

    def delete(self, scan_id: str) -> Record:
        """Into the bin. After 30 days a new scan is removed for good; an old picture only stays hidden."""
        return self._edit(scan_id, lambda record: record.update(deleted_at=record["deleted_at"] or _now()), "delete")

    def bring_back(self, scan_id: str) -> Record:
        def change(record: Record) -> None:
            if record["deleted_at"] and not self._in_bin(record):
                raise ScanError("This scan was deleted more than 30 days ago.")
            record.update(deleted_at=None, hidden=False)

        return self._edit(scan_id, change, "restore")

    def undo(self, correlation_id: str) -> List[Record]:
        """Take back every change of one history group, or none if a scan was changed again since. The group of an
        undo can be taken back as well: then everything is as it was before the undo."""
        with self._lock():
            self.catch_up()
            records = self._load().values()
            again = [record for record in records if record["redo"] and record["redo"]["change"] == correlation_id]
            touched = [record for record in records if any(step["change"] == correlation_id for step in record["trail"])]
            if any(record["trail"][-1]["change"] != correlation_id for record in touched):
                raise ScanError("Some of these scans were changed again since; nothing was undone.")
            with audit.batch() as undo:
                return [
                    *(self._store(old, copy.deepcopy({**old, **old["redo"]["state"], "redo": None}), "redo",
                                  "Did a change to a scan again", trail=False) for old in again),
                    *(self._store(old, self._taken_back(old, correlation_id, undo), "undo", "Undid a change to a scan",
                                  trail=False) for old in touched)]

    @staticmethod
    def _taken_back(record: Record, correlation_id: str, undo: str) -> Record:
        number = next(place for place, step in enumerate(record["trail"]) if step["change"] == correlation_id)
        before = record["trail"][number]["before"]
        back = copy.deepcopy({**record, "trail": record["trail"][:number]})
        if before is not None:
            back.update(copy.deepcopy(before))
        elif record["source_file"]:
            back.update(state="open", printing=None, link=None)
        else:
            back["hidden"] = True
        if back["deleted_at"] and not record["deleted_at"]:
            # Only a person who deletes a scan starts the 30 days, never an undo.
            back.update(deleted_at=None, hidden=True)
        back["decided_by"] = "person"  # otherwise the job would do the same again
        back["redo"] = {"change": undo, "state": copy.deepcopy({name: record[name] for name in (*_STATE, "trail")})}
        return back

    def _edit(self, scan_id: str, change: Callable[[Record], None], action: str) -> Record:
        with self._lock():
            self.catch_up()
            old = self._load()[scan_id]
            record = copy.deepcopy(old)
            change(record)
            return record if record == old else self._store(old, record, action, self._says(record))

    # ----------------------------------------------------------------------- copies that move

    def _catch_up_for_reading(self) -> None:
        try:
            self.catch_up()
            self._check_links()
            self._empty_bin()
        except OSError:  # a full disk, for example: show what is known, and try again next time
            logger.exception("The scans could not follow all changes of the collections")

    def catch_up(self) -> None:
        """Let the links follow every save of a collection since the last time."""
        journal = os.path.join(self.folder, JOURNAL)
        if not os.path.exists(journal) and not _unwritten.get(journal):
            return
        with self._lock():
            with lock_for(journal):
                _append(journal, [])
                try:
                    with open(journal, "rb") as file:
                        content = file.read()
                except FileNotFoundError:
                    return
            for line in filter(None, content.splitlines()):
                try:
                    event = json.loads(line)
                    actor = Actor(**event["actor"])
                except (ValueError, KeyError, TypeError) as error:  # half a line after a crash
                    logger.error("Skipped an unreadable line about moved copies: %s", error)
                    continue
                with acting_as(actor), audit.batch(correlation_id=event["change"]):
                    self._follow(event)
            with lock_for(journal):  # lines added meanwhile stay
                with open(journal, "rb") as file:
                    rest = file.read()[len(content):]
                if rest:
                    self._write_bytes(journal, rest)
                else:
                    os.remove(journal)

    def _follow(self, event: Mapping[str, Any]) -> None:
        for old in list(self._load().values()):
            if event["at"] <= old["followed"]:
                continue  # done before a crash
            if event.get("new_name"):
                self._rename(old, event)
                continue
            link = old["link"]
            if link is None or link["file"] != event["file"]:
                continue
            if event["undoing"]:
                record = self._undone(old, event)
                if record is not None:
                    self._store(old, record, "link", "A scan is back at its copy", trail=False)
                    continue
            if link["gone_at"] or link["key"] in event["after"]:
                continue
            if link["key"] in event["before"]:
                new = _where_to(link["key"], event["before"], event["after"])
            elif event["deleted"]:
                new = None
            else:
                continue
            moved = {**link, "key": new} if new else {**link, "gone_at": _now()}
            self._store(old, {**old, "link": moved, "followed": event["at"]}, "link",
                        "A scan moved with its copy" if new else "The copy of a scan is gone", stock_at=event["at"])

    @staticmethod
    def _undone(record: Record, event: Mapping[str, Any]) -> Optional[Record]:
        """The record before the change that is being undone, if that change moved its link."""
        since, until = event["undoing"]
        for number, step in enumerate(record["trail"]):
            if step.get("stock") and since < step["at"] <= until:
                link = step["before"]["link"]
                if link["file"] == event["file"] and link["key"] in event["after"]:
                    # Only the link: what a person said about the scan since stays.
                    return {**record, "link": link, "trail": record["trail"][:number], "followed": event["at"],
                            "redo": None}
        return None

    def _rename(self, old: Record, event: Mapping[str, Any]) -> None:
        """A collection file has another name now. The trail follows too, so that undo still works."""
        def renamed(link: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            return {**link, "file": event["new_name"]} if link and link["file"] == event["file"] else link

        record = {**old, "link": renamed(old["link"]), "trail": [
            {**step, "before": step["before"] and {**step["before"], "link": renamed(step["before"]["link"])}}
            for step in old["trail"]]}
        if record != old:
            self._store(old, {**record, "followed": event["at"]}, "link", "The collection of a scan was renamed",
                        trail=False)

    def _check_links(self) -> None:
        """Once per start: a collection file may have been replaced from outside. Links to copies that are not in
        it are loosened."""
        if self.records in _links_checked:
            return
        with self._lock():
            linked: Dict[str, List[Record]] = {}
            for record in self._load().values():
                if record["link"] and not record["link"]["gone_at"]:
                    linked.setdefault(record["link"]["file"], []).append(record)
            there = self.persistence.list_collections()
            for filename, records in linked.items():
                try:
                    rows = self._rows(filename) if filename in there else {}
                except (OSError, ValueError):
                    continue  # damaged: it may be repaired
                if os.path.exists(os.path.join(self.folder, JOURNAL)):
                    return  # changed meanwhile: next time
                with audit.batch(source="system"):
                    for old in records:
                        if there and old["link"]["key"] not in rows:
                            self._store(old, {**old, "link": {**old["link"], "gone_at": _now()}}, "link",
                                        "The copy of a scan is not in the collection")
            _links_checked.add(self.records)

    def _empty_bin(self) -> None:
        """Remove what a person deleted (never what an undo hid) more than 30 days ago. Pictures of the old scan page always stay."""
        if time.monotonic() - _last_purge.get(self.records, float("-inf")) < 3600:
            return
        with self._lock():
            for record in list(self._load().values()):
                if record["deleted_at"] is None or record["hidden"] or self._in_bin(record) or record["source_file"] is not None:
                    continue
                for ending in (".webp", "_t.webp", ".json"):  # the record last, so that a stopped removal goes on
                    try:
                        os.remove(self._path(record["scan_id"], ending))
                    except FileNotFoundError:
                        pass
                _folders.pop(os.path.dirname(self._path(record["scan_id"])), None)
                with audit.batch(source="system"):
                    audit.record("card_scan", record["scan_id"], "remove",
                                 before={name: record[name] for name in _IN_HISTORY}, after=None,
                                 summary="Removed a scan that was deleted 30 days ago")
            _last_purge[self.records] = time.monotonic()

    # ----------------------------------------------------------------------- writing

    @staticmethod
    def _says(record: Record) -> str:
        if record["deleted_at"]:
            return "Deleted a scan"
        printing = record["printing"]
        return f"Scan shows {printing['set_code']} ({printing['rarity']})" if printing else "Printing of a scan is open"

    def _store(self, old: Optional[Record], record: Record, action: str, summary: str, trail: bool = True,
               stock_at: Optional[float] = None) -> Record:
        """Write one record and its line in the history. Call it with the lock held."""
        with audit.batch() as change:
            if trail:
                step = {"at": stock_at or time.time(), "change": change, "stock": stock_at is not None,
                        "before": {name: old[name] for name in _STATE} if old else None}
                record = {**record, "trail": [*record["trail"], step][-TRAIL_LENGTH:], "redo": None}
            path = self._path(record["scan_id"])
            self.persistence._atomic_write_text(
                path, lambda file: json.dump(record, file, ensure_ascii=False, indent=1))
            _folders.pop(os.path.dirname(path), None)
            audit.record("card_scan", record["scan_id"], action,
                         before={name: old[name] for name in _IN_HISTORY} if old else None,
                         after={name: record[name] for name in _IN_HISTORY}, summary=summary)
        return copy.deepcopy(record)

    @staticmethod
    def _write_bytes(path: str, data: bytes) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = f"{path}.{uuid.uuid4().hex}.tmp"
        try:
            with open(temporary, "xb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)


card_scans = CardScans()


# --------------------------------------------------------------------------- called when a collection file changes


@contextmanager
def undoing(since: float, until: Optional[float] = None) -> Iterator[None]:
    """Saves in the block take back what was done to a collection between these two moments (``time.time()``):
    links go back exactly to where they were."""
    token = _undoing.set((since, time.time() if until is None else until))
    try:
        yield
    finally:
        _undoing.reset(token)


def collection_changed(collections: str, filename: str, before: Optional[Rows], after: Optional[Rows],
                       change: Optional[str]) -> None:
    """Note what a save did to the stacks. ``after=None``: the file was deleted."""
    before, now = before or {}, after or {}
    window = _undoing.get()
    differ = [key for key in {**before, **now} if window or key not in now if before.get(key) != now.get(key)]
    if not differ:
        return  # no stack disappeared: every link stays
    cards = {(before.get(key) or now[key])["card_id"] for key in differ}

    def short(rows: Rows) -> Dict[str, Dict[str, Any]]:
        return {key: {name: row.get(name) for name in ("card_id", "quantity", *_WHERE)}
                for key, row in rows.items() if row["card_id"] in cards}

    _note(collections, {"file": filename, "deleted": after is None, "undoing": window, "change": change,
                        "before": {} if after is None else short(before), "after": short(now)})


def collection_renamed(collections: str, old_name: str, new_name: str) -> None:
    if old_name != new_name:
        _note(collections, {"file": old_name, "new_name": new_name, "change": audit.current_correlation_id()})


def _note(collections: str, event: Dict[str, Any]) -> None:
    folder = os.path.join(os.path.dirname(os.path.abspath(collections)), "scans")
    if not os.path.isdir(os.path.join(folder, RECORDS)):
        return  # no scans yet
    actor = get_current_actor()
    event = {"at": time.time(), **event,
             "actor": {"kind": actor.kind, "name": actor.name, "key_id": actor.key_id, "source": actor.source}}
    _append(os.path.join(folder, JOURNAL), [json.dumps(event, ensure_ascii=False, separators=(",", ":"))])


def _append(journal: str, lines: List[str]) -> None:
    with lock_for(journal):
        waiting = _unwritten.setdefault(journal, [])
        waiting += lines
        if waiting:
            with open(journal, "ab") as file:
                # The empty line ends one that a crash cut off.
                file.write(("\n" + "\n".join(waiting) + "\n").encode())
            waiting.clear()
