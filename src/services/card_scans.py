"""The owner's pictures of their own cards (``data/scans/cards/``), one plain JSON file per scan.

A scan shows one exact *printing*: set code with its region, rarity, language, edition and artwork. As long as
that is not certain it has none and is ``open``; it is never guessed. A scan can also be linked to a copy, that is
to a stack of a collection.

The link is kept here and follows every save of a collection, so old pages and agents are covered too. A save only
adds one line to a journal (``scan_journal``); the scans catch up when they are used next. Nothing that goes wrong
with scans can therefore stop or slow down saving cards. A link only moves if a step of the save proves where the
copies went; if that is not certain it is loosened (``link_unclear``), and what a person said always stands.

Pictures of the old scan page (``data/scans/card_images/``) stay where they are: this module never moves, changes
or deletes them. :meth:`CardScans.settled` and :meth:`CardScans.save` are what the job that reads them needs.

Locks: nobody waits for a collection while holding the lock of the scans, and nothing here holds the lock of a
collection while it waits for scans.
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
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import Context
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Set, Tuple, TypeVar

from src.core.actor_context import Actor, acting_as
from src.core.audit import audit
from src.core.audit_snapshots import entry_rows
from src.core.file_locks import lock_for
from src.core.persistence import persistence as default_persistence
from src.core.utils import REGION_TO_LANGUAGE_MAP, language_of_code, transform_set_code
from src.services import scan_journal
from src.services.scan_journal import undoing  # noqa: F401  used by whoever undoes a change of a collection

logger = logging.getLogger(__name__)

RECORDS = "cards"  # below data/scans
OLD_PICTURES = "card_images"
STATE = "links.json"  # below data/scans: which revision of each collection the links are for
SCHEMA_VERSION = 1
SCAN_ID = re.compile(r"[0-9a-f]{32}")
MAX_PICTURE_BYTES = 20_000_000
MOST_PIXELS = 40_000_000
FULL_SIZE = (600, 875)
SMALL_SIZE = (180, 263)
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
PRINTING = ("variant_id", "set_code", "rarity", "language", "first_edition", "image_id")
KEEP_DELETED = timedelta(days=30)  # by the calendar and, as clocks can be wrong, also in time the app has run
TRAIL_LENGTH = 20

# What a change can alter, and what undoing it puts back.
_STATE = ("card_id", "state", "printing", "link", "decided_by", "deleted_at", "suggestions", "reasons", "other_name",
          "read", "hidden")
_IN_HISTORY = ("card_id", "state", "printing", "link", "decided_by", "deleted_at", "hidden")
_LATER = {"hidden": False, "redo": None, "due": None, "link_unclear": False}  # fields older records do not have

Record = Dict[str, Any]
Rows = Mapping[str, Mapping[str, Any]]
Done = TypeVar("Done")

# All by absolute path. Folder of records -> its time stamp, its records and the ids of damaged ones.
_folders: Dict[str, Tuple[int, Dict[str, Record], List[str]]] = {}
_stores: Dict[str, "_Store"] = {}
# Held while records are read into these two, and from writing or removing a record until they know it. Reading does not
# take the lock of the scans, and what was read before a change must not be kept after it: the time stamp of a folder
# does not always tell, as it can stand still for some milliseconds. Never wait for another lock while holding it.
_keeping = threading.RLock()
# The time stamp of a folder stands still for some milliseconds. One younger than this says nothing about a later change.
_SETTLED_NS = 50_000_000
# The folders that the question of this thread has read already, see `_one_question`.
_asking = threading.local()


@contextmanager
def _one_question() -> Iterator[None]:
    """One look for one question: what was read for it is not read again as long as the folder keeps its stamp, also a
    young one, which the next question does not trust."""
    if getattr(_asking, "read", None) is not None:
        yield
        return
    _asking.read = set()
    try:
        yield
    finally:
        _asking.read = None


_collections: Dict[str, Tuple[Any, "_Stacks"]] = {}
_links_checked: Set[str] = set()
_last_purge: Dict[str, float] = {}


class _Store(NamedTuple):
    """All folders together."""

    parts: List[Dict[str, Record]]
    records: Dict[str, Record]
    by_file: Dict[str, Set[str]]  # source_file -> scan ids


class _Stacks(NamedTuple):
    """The stacks of one revision of a collection."""

    revision: Optional[str]
    rows: Rows
    by_card: Dict[int, List[str]]


class ScanError(RuntimeError):
    """The scan cannot be kept or changed as asked; the message is for the user."""


class OtherPrinting(ScanError):
    """The copy is another printing than the one on the scan."""


class _Unreadable(ValueError):
    """A collection file that cannot be read."""


class UnknownScan(KeyError):
    """There is no scan with this id."""


class Undone(List[Record]):
    """The scans an undo took back, and ``left``: ``(scan_id, reason)`` of those it could not."""

    def __init__(self, records: Iterable[Record], left: Iterable[Tuple[str, str]] = ()) -> None:
        super().__init__(records)
        self.left = list(left)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _checked(record: Any, scan_id: str) -> Record:
    """The record if all of its form is right; raises for a damaged one."""
    def need(condition: Any) -> None:
        if not condition:
            raise ValueError("unexpected content")

    def check_link(link: Any) -> None:
        need(link is None or all(isinstance(link[name], str) for name in ("file", "key")))
        if link and link["gone_at"] is not None:
            _moment(link["gone_at"])

    record = {**_LATER, **record}
    need(record["scan_id"] == scan_id and record["state"] in ("assigned", "open"))
    need(isinstance(record["card_id"], int) and isinstance(record["sha256"], str))
    need(record["decided_by"] in ("scanner", "person"))
    need(isinstance(record["reasons"], list) and isinstance(record["suggestions"], list))
    need(all(isinstance(record[name], bool) for name in ("superseded", "hidden", "link_unclear")))
    need(all(record[name] is None or isinstance(record[name], str) for name in ("source_file", "captured_at")))
    need(record["due"] is None or isinstance(record["due"], (int, float)))
    if record["deleted_at"] is not None:
        need(_moment(record["deleted_at"]).tzinfo)
    printing = record["printing"]
    need(printing is not None if record["state"] == "assigned" else printing is None)
    need(printing is None or set(PRINTING) <= printing.keys()
         and isinstance(printing["set_code"], str) and isinstance(printing["rarity"], str))
    check_link(record["link"])
    redo = record["redo"]
    for trail in (record["trail"], *([redo["state"]["trail"]] if redo else [])):
        need(isinstance(trail, list))
        for step in trail:
            need(isinstance(step["change"], str))
            if step["before"] is not None:
                check_link(step["before"]["link"])
    if redo:
        need(isinstance(redo["change"], str))
        check_link(redo["state"]["link"])
    for name in ("quality", "quality_reason", "date_from", "matcher_version", "read", "other_name", "followed"):
        record[name]  # has to be there
    return record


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
    code = str(row["set_code"]).strip().upper()
    return {**{name: row.get(name) for name in PRINTING},
            "set_code": transform_set_code(code, row["language"]) if language_of_code(code) else code}


def same_printing(one: Mapping[str, Any], other: Mapping[str, Any], main_picture: int) -> bool:
    """``main_picture``: the artwork that is meant if none is named."""
    return (str(one["set_code"]).upper() == str(other["set_code"]).upper()
            and str(one["rarity"]).casefold() == str(other["rarity"]).casefold()
            and all(one.get(name) == other.get(name) for name in ("language", "first_edition"))
            and (one.get("image_id") or main_picture) == (other.get("image_id") or main_picture))


def _catalog_card(card_id: int) -> Any:
    from src.services.ygo_api import ygo_service
    return ygo_service.get_card(card_id)


def main_picture(card_id: int) -> int:
    card = _catalog_card(card_id)
    return card.get_best_image_id() if card else card_id


def contradiction(card: Any, printing: Mapping[str, Any]) -> Optional[str]:
    """What cannot be true about a printing, in a sentence for the user. ``None`` also if the catalog knows too
    little to say."""
    language, code = printing.get("language"), str(printing["set_code"]).upper()
    if language:
        if language not in {*REGION_TO_LANGUAGE_MAP.values(), "CN", "TC", "SC", "AE"}:
            return f"There is no language {language}."
        said = language_of_code(code)
        if not said and code.partition("-")[2][:1].isdigit() and any(one.set_code.upper() == code for one in (card.card_sets if card else ())):
            said = "EN"  # the catalog lists this code, without letters for a region
        spoken = REGION_TO_LANGUAGE_MAP.get(language, "ZH" if language == "CN" else language)
        if said and said != spoken:
            return f"{code} is the code of another language ({said}, not {language})."
    image_id = printing.get("image_id")
    if card and image_id is not None:
        known = {card.get_best_image_id(), *(image.id for image in card.card_images), *(one.image_id for one in card.card_sets)}
        if image_id not in known:
            return "This card has no such artwork."
    return None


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
            raise UnknownScan(scan_id)
        return os.path.join(self.records, scan_id[:2], scan_id + ending)

    # ----------------------------------------------------------------------- reading

    def _load(self) -> Dict[str, Record]:
        return self._store_now().records

    def _store_now(self) -> _Store:
        with _keeping:
            return self._read_store()

    def _read_store(self) -> _Store:
        try:
            names = os.listdir(self.records)
        except FileNotFoundError:
            return _Store([], {}, {})
        parts = [self._load_folder(os.path.join(self.records, name)) for name in names if len(name) == 2]
        kept = _stores.get(self.records)
        if kept and len(kept.parts) == len(parts) and all(one is other for one, other in zip(kept.parts, parts)):
            return kept
        found = _Store(parts, {}, {})
        for part in parts:
            for record in list(part.values()):
                self._index(found, record)
        _stores[self.records] = found
        return found

    @staticmethod
    def _index(store: _Store, record: Record) -> None:
        store.records[record["scan_id"]] = record
        if record["source_file"]:
            store.by_file.setdefault(record["source_file"], set()).add(record["scan_id"])

    @staticmethod
    def _load_folder(folder: str) -> Dict[str, Record]:
        try:
            stamp = os.stat(folder).st_mtime_ns  # before reading: a change meanwhile is noticed next time
            kept = _folders.get(folder)
            read = getattr(_asking, "read", None)
            if kept and kept[0] == stamp and (time.time_ns() - stamp > _SETTLED_NS or read is not None and folder in read):
                return kept[1]
            names = os.listdir(folder)
        except (FileNotFoundError, NotADirectoryError):
            return {}
        records, damaged = {}, []
        for name in names:
            scan_id, ending = os.path.splitext(name)
            if ending != ".json" or not SCAN_ID.fullmatch(scan_id):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as file:
                    records[scan_id] = _checked(json.load(file), scan_id)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                # One damaged file must not hide all others. It is left as it is, and counted.
                logger.error("Scan record %s cannot be read: %s", scan_id, error)
                damaged.append(scan_id)
        if kept and kept[1] == records:
            records = kept[1]  # the same object, so that nothing built from it is built again
        _folders[folder] = (stamp, records, damaged)
        if read is not None:
            read.add(folder)
        return records

    def damaged(self) -> List[str]:
        """Ids of records that cannot be read. They are left out everywhere else and never written over."""
        self._load()
        return sorted(scan_id for folder, (_, _, ids) in list(_folders.items())
                      if os.path.dirname(folder) == self.records for scan_id in ids)

    @_one_question()
    def all(self, deleted: bool = False) -> List[Record]:
        """Every scan, newest first; with ``deleted`` those that can still be brought back instead."""
        self._catch_up_for_reading()
        ran = self._state()["ran"] if deleted else 0.0
        found = [record for record in list(self._load().values())
                 if not record["superseded"] and not record["hidden"] and (record["deleted_at"] is not None) == deleted
                 and not (deleted and self._is_over(record, ran))]
        return sorted(found, key=lambda record: (record["captured_at"] or "", record["scan_id"]), reverse=True)

    @staticmethod
    def _is_over(record: Record, ran: float) -> bool:
        """Deleted more than 30 days ago, by the calendar and by the time the app has run since (``due``)."""
        return (record["deleted_at"] is not None and record["due"] is not None
                and datetime.now(timezone.utc) - _moment(record["deleted_at"]) > KEEP_DELETED
                and ran - record["due"] >= KEEP_DELETED.total_seconds())

    def _record(self, scan_id: str) -> Record:
        try:
            return self._load()[scan_id]
        except KeyError:
            raise UnknownScan(scan_id) from None

    @_one_question()
    def get(self, scan_id: str) -> Record:
        """Raises ``UnknownScan`` (a ``KeyError``)."""
        self._catch_up_for_reading()
        return copy.deepcopy(self._record(scan_id))

    def picture(self, scan_id: str, small: bool = False) -> Optional[Tuple[bytes, str]]:
        """Content and media type; ``None`` if the file is gone, or an old one has other content by now."""
        record = self._record(scan_id)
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

    # ----------------------------------------------------------------------- collections

    def _stacks(self, filename: str) -> _Stacks:
        """The stacks of a collection as it is stored now. Kept as long as the file stays the same."""
        path = os.path.abspath(os.path.join(self.persistence.data_dir, filename))
        while True:
            try:
                info = os.stat(path)
            except FileNotFoundError:
                return _Stacks(None, {}, {})
            stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
            kept = _collections.get(path)
            if kept and kept[0] == stamp:
                return kept[1]
            revision = self.persistence.collection_revision(filename)
            try:
                rows = entry_rows(self.persistence.load_collection(filename).cards)
            except FileNotFoundError:
                continue
            except Exception as error:  # JSON, YAML and pydantic each have their own
                raise _Unreadable(filename) from error
            if revision != self.persistence.collection_revision(filename):
                continue  # saved while it was read
            by_card: Dict[int, List[str]] = {}
            for key, row in rows.items():
                by_card.setdefault(row["card_id"], []).append(key)
            found = _Stacks(revision, rows, by_card)
            _collections[path] = (stamp, found)
            return found

    def _copies(self, card_id: int, printing: Mapping[str, Any]) -> List[Dict[str, str]]:
        """Every stack of exactly this printing, in all collections."""
        found, main = [], main_picture(card_id)
        for filename in self.persistence.list_collections():
            try:
                stacks = self._stacks(filename)
            except _Unreadable:
                logger.warning("Collection %s was not searched for copies: it cannot be read", filename)
                continue
            found += [{"file": filename, "key": key} for key in stacks.by_card.get(card_id, ())
                      if stacks.rows[key]["quantity"] > 0 and same_printing(printing_of(stacks.rows[key]), printing, main)]
        return found

    def _row(self, link: Mapping[str, str]) -> Optional[Mapping[str, Any]]:
        try:
            return self._stacks(link["file"]).rows.get(link["key"])
        except _Unreadable:
            raise ScanError("The collection of this copy cannot be read.") from None

    def doubt(self, card_id: int, printing: Mapping[str, Any], card: Any = None) -> Optional[str]:
        """Why this printing cannot exist, or ``None``. A copy that is entered exactly like this settles it."""
        found = contradiction(card or _catalog_card(card_id), printing)
        return found if found and not self._copies(card_id, printing) else None

    # Which revision of each collection the links are for.

    def _state(self) -> Dict[str, Any]:
        try:
            with open(os.path.join(self.folder, STATE), encoding="utf-8") as file:
                state = json.load(file)
            return {"files": dict(state["files"]), "last": state["last"], "ran": float(state["ran"]),
                    "undone": state.get("undone")}
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError) as error:  # then every link is checked again
            logger.error("The state of the links to copies cannot be read: %s", error)
        return {"files": {}, "last": None, "ran": 0.0, "undone": None}

    def _write_state(self, state: Mapping[str, Any]) -> None:
        self.persistence._atomic_write_text(os.path.join(self.folder, STATE),
                                            lambda file: json.dump({"schema_version": SCHEMA_VERSION, **state}, file))

    def _do(self, action: Callable[[], Done]) -> Done:
        """Run ``action`` with the lock of the scans, and with all links for the collections as they are now. A save
        meanwhile does not wait: its line is worked through next."""
        for _ in range(50):
            with self._lock():
                self.catch_up()
                late = self._late(self._state()["files"])
                if not late:
                    return action()
            self._settle(late)
        raise ScanError("Your collection is being changed right now. Try again.")

    def _late(self, files: Mapping[str, Optional[str]]) -> List[str]:
        """Files that are at another revision than the links, and are not only out of reach."""
        found = []
        for filename, revision in files.items():
            try:
                now = self._stacks(filename).revision
            except _Unreadable:
                continue  # damaged: it may be repaired
            if now != revision and (now is not None or self.persistence.list_collections()):
                found.append(filename)
        return found

    def _settle(self, files: Iterable[str]) -> None:
        """Tell a save that has not added its line yet from a file that somebody replaced."""
        settled = {}
        for filename in files:
            with self.persistence.collection_lock(filename):  # no save is half done now, and none waits for scans
                settled[filename] = self.persistence.collection_revision(filename)
        with self._lock():
            self.catch_up()
            known = self._state()["files"]
            late = self._late({filename: known.get(filename) for filename in settled})
            self._check_again([name for name in late if self.persistence.collection_revision(name) == settled[name]])

    def _track(self, filename: str) -> None:
        state = self._state()
        if filename not in state["files"]:
            state["files"][filename] = self._stacks(filename).revision
            self._write_state(state)

    # ----------------------------------------------------------------------- new scans

    def add(self, picture: bytes, card_id: int, printing: Optional[Mapping[str, Any]] = None,
            link: Optional[Mapping[str, str]] = None, captured_at: Optional[str] = None,
            quality: Optional[str] = None, quality_reason: Optional[str] = None,
            scan_id: Optional[str] = None, strict: bool = False) -> Record:
        """Keep a new scan. The same ``scan_id`` again changes nothing. Save the collection first, then link.

        What does not fit together never loses the picture: the scan is kept ``open`` with the reason, or without a
        link if the copy is gone. With ``strict`` it is refused instead, for a person who can correct it at once.
        """
        scan_id = scan_id or uuid.uuid4().hex
        path = self._path(scan_id)  # refuses an id that is none
        full, small = _webp(picture, FULL_SIZE, SMALL_SIZE)
        record = self._new(scan_id, hashlib.sha256(picture).hexdigest(), card_id, "person")
        record.update(captured_at=captured_at, date_from="scan" if captured_at else None, quality=quality,
                      quality_reason=quality_reason)

        def keep() -> Record:
            existing = self._load().get(scan_id)
            if existing:  # a repeat, whatever happened to the copy since
                return copy.deepcopy(existing)
            if os.path.exists(path):
                raise ScanError("The record of this scan cannot be read.")
            reason, row = None, None
            if link:
                try:
                    row = self._row(link)
                    self._check_copy(row, card_id, printing)
                    self._track(link["file"])
                    record["link"] = self._link(link)
                except ScanError as error:
                    if strict:
                        raise
                    reason = "other_printing" if isinstance(error, OtherPrinting) else None
            shown = {name: printing.get(name) for name in PRINTING} if printing else printing_of(row) if row else None
            if printing and not record["link"] and self.doubt(card_id, printing):
                reason = "contradiction"
            if reason:
                record.update(reasons=[reason], read=shown)
            elif shown:
                record.update(state="assigned", printing=shown)
            pictures = {self._path(scan_id, ".webp"): full, self._path(scan_id, "_t.webp"): small}
            try:
                for name, data in pictures.items():
                    self._write_bytes(name, data)
                return self._store(None, record, "create", "Kept a scan", by_itself=not strict)
            except OSError as error:
                for name in pictures:
                    if os.path.exists(name):
                        os.remove(name)
                raise ScanError("The scan could not be written to the disk.") from error

        return self._do(keep)

    @staticmethod
    def _new(scan_id: str, sha256: str, card_id: int, decided_by: str) -> Record:
        return {"schema_version": SCHEMA_VERSION, "scan_id": scan_id, "sha256": sha256, "source_file": None,
                "card_id": card_id, "state": "open", "printing": None, "link": None, "quality": None,
                "quality_reason": None, "captured_at": None, "date_from": None, "suggestions": [], "reasons": [],
                "other_name": None, "read": None, "decided_by": decided_by, "matcher_version": None,
                "deleted_at": None, "superseded": False, "followed": None, "trail": [], **_LATER}

    @staticmethod
    def _link(link: Optional[Mapping[str, str]]) -> Optional[Dict[str, Any]]:
        return {"file": link["file"], "key": link["key"], "gone_at": None} if link else None

    # ----------------------------------------------------------------------- the job that reads old pictures

    def _of_file(self, scan: Any) -> List[Record]:
        store = self._store_now()
        return [store.records[scan_id] for scan_id in store.by_file.get(f"{OLD_PICTURES}/{scan.name}", ())]

    def settled(self, scan: Any, version: int) -> bool:
        """True if a printing is assigned, a person decided, or this version already left the picture open."""
        return any(self._is_settled(record, version) and not record["superseded"] for record in self._of_file(scan)
                   if record["sha256"] == scan.sha256)

    @staticmethod
    def _is_settled(record: Record, version: int) -> bool:
        return (record["state"] == "assigned" or record["decided_by"] == "person"
                or record["deleted_at"] is not None or (record["matcher_version"] or 0) >= version)

    def save(self, scan: Any, match: Any, version: int) -> None:
        """Keep what the scanner read. Only ``certain`` gives a picture its printing. Twice gives the same result."""
        certain = (match.state == "certain" and bool(match.set_code and match.rarity and match.language)
                   and match.first_edition is not None)
        read = {name: getattr(match, name) for name in PRINTING}
        card_id = match.card_id if certain else scan.card_id

        def keep() -> None:
            known = self._of_file(scan)
            same = next((record for record in known if record["sha256"] == scan.sha256), None)
            settled = same is not None and self._is_settled(same, version)
            if settled and not same["superseded"]:
                return
            record = copy.deepcopy(same) if same else self._new_old(scan)
            record["superseded"] = False
            if not settled:
                record.update(card_id=card_id, state="assigned" if certain else "open", decided_by="scanner",
                              printing=read if certain else None, read=None if certain else read, matcher_version=version,
                              link=self._only_copy(card_id, read) if certain else None, link_unclear=False,
                              other_name=None if certain else match.other_name,
                              reasons=[] if certain else list(match.reasons),
                              suggestions=[] if certain else [
                                  {name: getattr(one, name) for name in
                                   ("variant_id", "set_code", "rarity", "image_id", "owned")} for one in match.suggestions])
            with audit.batch():
                for other in known:  # the file has new content: the picture of this record does not exist any more
                    if other["sha256"] != scan.sha256 and not other["superseded"]:
                        self._store(other, {**other, "superseded": True}, "supersede", "The picture of a scan changed", trail=False)
                self._store(same, record, "assign" if certain else "list", self._says(record), trail=not settled)

        self._do(keep)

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

    def _only_copy(self, card_id: int, printing: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """The link to the stack of this printing if there is exactly one. Several: none, and no question."""
        found = self._copies(card_id, printing)
        if len(found) != 1:
            return None
        self._track(found[0]["file"])
        return self._link(found[0])

    # ----------------------------------------------------------------------- what a person does

    def assign(self, scan_id: str, card_id: int, printing: Optional[Mapping[str, Any]]) -> Record:
        """Say which printing a scan shows; ``None``: not known. The scanner leaves it alone from then on."""
        shown = {name: printing.get(name) for name in PRINTING} if printing else None

        def change(record: Record) -> None:
            stays = (shown and record["printing"] and record["link"] and record["card_id"] == card_id
                     and same_printing(shown, record["printing"], main_picture(card_id)))
            record.update(card_id=card_id, state="assigned" if shown else "open", decided_by="person", printing=shown,
                          reasons=[] if shown else record["reasons"], link_unclear=False,
                          link=record["link"] if stays else self._only_copy(card_id, shown) if shown else None)

        return self._edit(scan_id, change, "assign" if shown else "unassign")

    def link(self, scan_id: str, file: Optional[str], key: Optional[str] = None, *,
             other_printing: bool = False) -> Record:
        """Say to which copy a scan belongs, or to none. An open scan gets the printing of the copy, and with
        ``other_printing`` any scan of this card does."""
        def change(record: Record) -> None:
            if file is None or key is None:
                record.update(link=None, link_unclear=False)
                return
            row = self._row({"file": file, "key": key})
            printing = None if other_printing else record["printing"]
            self._check_copy(row, record["card_id"] if record["printing"] else None, printing)
            self._track(file)
            record.update(card_id=row["card_id"], state="assigned", decided_by="person", reasons=[], link_unclear=False,
                          printing=printing or printing_of(row), link=self._link({"file": file, "key": key}))

        return self._edit(scan_id, change, "link" if file is not None and key is not None else "unlink")

    @staticmethod
    def _check_copy(row: Optional[Mapping[str, Any]], card_id: Optional[int],
                    printing: Optional[Mapping[str, Any]]) -> None:
        if row is None:
            raise ScanError("This copy is not in the collection any more.")
        if card_id not in (None, row["card_id"]) or printing and not same_printing(
                printing_of(row), printing, main_picture(row["card_id"])):
            raise OtherPrinting("This copy is another printing than the one on the scan.")

    def delete(self, scan_id: str) -> Record:
        """Into the bin. After 30 days a new scan is removed for good; an old picture only stays hidden."""
        return self._edit(scan_id, lambda record: None if record["deleted_at"] else record.update(
            deleted_at=_now(), due=None), "delete")

    def bring_back(self, scan_id: str, *, only_hidden: bool = False) -> Record:
        """Show a deleted or hidden scan again, as long as its files exist. ``only_hidden``: for a program, such as a
        scan session that is done again; it never brings back what a person deleted."""
        def change(record: Record) -> None:
            if only_hidden and record["deleted_at"]:
                raise ScanError("A person deleted this scan.")
            record.update(deleted_at=None, hidden=False, due=None)

        return self._edit(scan_id, change, "restore")

    def hide(self, scan_ids: Iterable[str]) -> List[Record]:
        """The saving that brought these scans was undone: nobody sees them, but they are kept for good and
        :meth:`bring_back` shows them again. Safe to repeat; unknown ids are left out, and one a person deleted stays
        in the bin."""
        def change() -> List[Record]:
            records = [self._load().get(scan_id) for scan_id in dict.fromkeys(scan_ids)]
            with audit.batch():
                return [self._store(old, {**old, "hidden": True}, "hide", "Hid a scan whose saving was undone", by_itself=True)
                        for old in records if old and not old["hidden"] and old["deleted_at"] is None]

        return self._do(change)

    def undo(self, correlation_id: str) -> Undone:
        """Take back the changes of one history group to scans, except where a person changed the scan again since;
        those are named in ``left``. That a link followed its copy does not count. The group of an undo can be taken
        back as well: then everything is as it was before the undo."""
        def last(record: Record) -> Dict[str, Any]:
            return next(step for step in reversed(record["trail"]) if not step.get("stock"))

        def change() -> Undone:
            records = list(self._load().values())
            again = [record for record in records if record["redo"] and record["redo"]["change"] == correlation_id]
            touched = [record for record in records if any(
                step["change"] == correlation_id and not step.get("stock") for step in record["trail"])]
            left = [(record["scan_id"], "This scan was changed again since.") for record in touched
                    if last(record)["change"] != correlation_id]
            refused = {scan_id for scan_id, _ in left}
            with audit.batch() as undo:
                done = [
                    *(self._store(old, copy.deepcopy({**old, **old["redo"]["state"], "redo": None}), "redo",
                                  "Did a change to a scan again", trail=False) for old in again),
                    *(self._store(old, self._taken_back(old, correlation_id, undo), "undo", "Undid a change to a scan",
                                  trail=False) for old in touched if old["scan_id"] not in refused)]
            if left and not done:
                raise ScanError("These scans were changed again since; nothing was undone.")
            return Undone(done, left)

        return self._do(change)

    @staticmethod
    def _taken_back(record: Record, correlation_id: str, undo: str) -> Record:
        steps = [step for step in record["trail"] if step["change"] == correlation_id and not step.get("stock")]
        before = steps[0]["before"]
        back = copy.deepcopy({**record, "trail": [step for step in record["trail"] if step not in steps]})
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
        def edit() -> Record:
            old = self._record(scan_id)
            record = copy.deepcopy(old)
            change(record)
            return record if record == old else self._store(old, record, action, self._says(record))

        return self._do(edit)

    # ----------------------------------------------------------------------- copies that move

    def _catch_up_for_reading(self) -> None:
        try:
            self.catch_up()
            self._check_links()
            self._empty_bin()
        except OSError:  # a full disk, for example: show what is known, and try again next time
            logger.exception("The scans could not follow all changes of the collections")

    def catch_up(self) -> None:
        """Let the links follow every save of a collection since the last time. All of it is worked out first, then
        each record is written once."""
        if not scan_journal.is_waiting(self.folder):
            return
        with self._lock():
            while scan_journal.is_waiting(self.folder):
                events = scan_journal.take(self.folder)
                if events:
                    self._check_again(self._follow(events))
                scan_journal.done(self.folder)

    def _follow(self, events: List[Dict[str, Any]]) -> Set[str]:
        """Returns the files for which a line is missing.

        ``undone`` in the state says what the last undo did to the links, in case it could not be recorded and is
        taken back itself."""
        state = self._state()
        undone: Optional[Dict[str, Any]] = state["undone"]
        files: Dict[str, Optional[str]] = state["files"]
        records = self._load()
        linked: Dict[str, Set[str]] = {}
        for record in list(records.values()):
            for filename in {link["file"] for link in _links_of(record)}:
                linked.setdefault(filename, set()).add(record["scan_id"])
        if undone:
            linked.setdefault(undone["file"], set()).update(scan_id for scan_id in undone["scans"] if scan_id in records)
        place = {event["id"]: number for number, event in enumerate(events)}
        now: Dict[str, Tuple[Record, Dict[str, Any]]] = {}
        gaps: Set[str] = set()
        for number in range(place.get(state["last"], -1) + 1, len(events)):  # those before were done before a crash
            event = events[number]
            filename, renamed = event["file"], event["renamed_to"]
            seen = files.get(filename)
            if event["to"] is None:  # the file is deleted
                files.pop(filename, None)
                gaps.discard(filename)
            elif seen == event["to"] and seen != event["from"]:
                continue  # its line came after a scan was linked to this revision
            elif filename in gaps or seen != event["from"]:
                if filename in linked or seen is not None:
                    gaps.add(filename)
                if not renamed:
                    continue
            elif seen is not None or event["from"] is None and filename in linked:  # or it was brought back
                files[filename] = event["to"]
            if renamed and renamed != filename:
                if filename in files:
                    files[renamed] = files.pop(filename)
                if filename in gaps:
                    gaps.remove(filename)
                    gaps.add(renamed)
            before = undone if undone and undone["line"] == event.get("reverts") else None
            undone = {"line": event["id"], "file": filename, "scans": {}} if event["undoes"] is not None else \
                undone if undone and undone["file"] != filename else None
            arrived: List[str] = []
            was = event.get("was")  # a deleted file that is back: its name then
            for scan_id in list(linked.get(was or filename, ())):
                if number <= place.get(records[scan_id]["followed"], -1):
                    if undone and undone["line"] == event["id"]:
                        undone = None  # done before a crash: what it did to the links is not known any more
                    continue
                old = now[scan_id][0] if scan_id in now else records[scan_id]
                if was:
                    old = _of_the_deleted(old, event["undoes"], filename)
                record = _renamed(old, filename, renamed) if renamed else _reverted(old, event, before["scans"]) if before \
                    else _moved(old, event)
                if record != (now[scan_id][0] if scan_id in now else records[scan_id]):
                    now[scan_id] = record, event
                    if was and was != filename:
                        files[filename] = event["to"]
                        linked.setdefault(filename, set()).add(scan_id)
                    if event.get("into"):  # from here on it follows the merged collection
                        files.setdefault(event["into"]["file"], event["into"]["revision"])
                        arrived.append(scan_id)
                    if undone and undone["line"] == event["id"]:
                        undone["scans"][scan_id] = {"to": record["link"], "was": {name: old.get(name) for name in _LINKED}}
            if arrived:
                linked.setdefault(event["into"]["file"], set()).update(arrived)
            if renamed and renamed != filename and filename in linked:
                linked.setdefault(renamed, set()).update(linked[filename])  # links into a deleted one keep the old name
        for scan_id, (record, event) in now.items():
            Context().run(self._write_followed, records[scan_id], {**record, "followed": events[-1]["id"]}, event)
        self._write_state({**state, "last": events[-1]["id"], "undone": undone})
        return gaps

    def _write_followed(self, old: Record, record: Record, event: Mapping[str, Any]) -> None:
        """In the name and the history group of whoever moved the copy."""
        with acting_as(Actor(**event["actor"])), audit.batch(correlation_id=event["change"]):
            link = record["link"]
            stays = event["renamed_to"] or _place(link) == _place(old["link"])
            self._store(old, record, None if stays else "link",
                        "It is not clear any more to which copy a scan belongs" if link is None else
                        "The copy of a scan is gone" if link["gone_at"] else "A scan moved with its copy", trail=False)

    def _check_links(self) -> None:
        """Once per start: a collection file may have been replaced from outside."""
        if self.records in _links_checked:
            return
        linked = {record["link"]["file"]: None for record in list(self._load().values())
                  if record["link"] and not record["link"]["gone_at"]}
        late = self._late({**linked, **self._state()["files"]})
        if late:
            self._settle(late)
        _links_checked.add(self.records)

    def _check_again(self, files: Iterable[str]) -> None:
        """Nobody knows what happened to these files. A link stays if its copy is the only one it can be."""
        for filename in files:
            try:
                stacks = self._stacks(filename)
            except _Unreadable:
                continue
            if stacks.revision is None and not self.persistence.list_collections():
                continue
            only: Dict[str, bool] = {}

            def where(link: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
                if link is None or link["file"] != filename or link["gone_at"]:
                    return link
                key = link["key"]
                row = stacks.rows.get(key)
                if row is None:
                    return None  # moved, changed or sold: only a save that says so proves a sale
                if key not in only:
                    only[key] = self._copies(row["card_id"], printing_of(row)) == [{"file": filename, "key": key}]
                return link if only[key] else None

            with audit.batch(source="system") as change:
                for old in list(self._load().values()):
                    record = _with_links(old, where)
                    if record["link"] != old["link"]:
                        record = _loosened(record, old["link"], change)
                    if record != old:
                        self._store(old, record, "link", "The collection was changed elsewhere, so a scan lost its copy",
                                    trail=False)
            state = self._state()
            if stacks.revision is None:
                state["files"].pop(filename, None)
            else:
                state["files"][filename] = stacks.revision
            self._write_state(state)

    def _empty_bin(self) -> None:
        """Remove what a person deleted (never what an undo hid) more than 30 days ago. Pictures of the old scan page
        always stay. The clock of a computer can be wrong, at the deletion or now, so the app also has to have run for
        30 days since it first saw the scan in the bin."""
        now = time.monotonic()
        last = _last_purge.get(self.records)
        if last is not None and now - last < 3600 or not os.path.isdir(self.records):
            return
        with self._lock():
            state = self._state()
            if last is not None:
                state["ran"] += now - last
                self._write_state(state)
            for record in list(self._load().values()):
                if record["due"] is not None or record["deleted_at"] is not None:
                    self._bin_step(record, state["ran"])
            _last_purge[self.records] = now

    def _bin_step(self, record: Record, ran: float) -> None:
        since = record["due"]
        if record["deleted_at"] is None or record["hidden"]:
            since = None
        elif since is None or since > ran:
            since = ran
        if since != record["due"]:
            self._store(record, {**record, "due": since}, None, "", trail=False)
            return
        if record["source_file"] is not None or record["hidden"] or not self._is_over(record, ran):
            return
        path = self._path(record["scan_id"])
        try:
            with open(path, encoding="utf-8") as file:
                stored = _checked(json.load(file), record["scan_id"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
        if stored != record:  # changed behind our back: look again next time
            with _keeping:
                _folders.pop(os.path.dirname(path), None)
            return
        with _keeping:
            for ending in (".webp", "_t.webp", ".json"):  # the record last, so that a stopped removal goes on
                try:
                    os.remove(self._path(record["scan_id"], ending))
                except FileNotFoundError:
                    pass
            _folders.pop(os.path.dirname(path), None)
        with audit.batch(source="system"):
            audit.record("card_scan", record["scan_id"], "remove",
                         before={name: record[name] for name in _IN_HISTORY}, after=None,
                         summary="Removed a scan that was deleted 30 days ago")

    # ----------------------------------------------------------------------- writing

    @staticmethod
    def _says(record: Record) -> str:
        if record["deleted_at"]:
            return "Deleted a scan"
        printing = record["printing"]
        return f"Scan shows {printing['set_code']} ({printing['rarity']})" if printing else "Printing of a scan is open"

    def _store(self, old: Optional[Record], record: Record, action: Optional[str], summary: str, trail: bool = True,
               by_itself: bool = False) -> Record:
        """Write one record and, with an ``action``, its line in the history. Call it with the lock held. ``by_itself``: it
        follows from a save or its undo, which the history tells already."""
        with audit.batch() as change:
            if trail:
                step = {"change": change, "before": {name: old[name] for name in _STATE} if old else None}
                record = {**record, "trail": _shortened([*record["trail"], step]), "redo": None}
            path = self._path(record["scan_id"])
            folder = os.path.dirname(path)
            with _keeping:
                store, kept = _stores.get(self.records), _folders.get(folder)
                known = store is not None and kept is not None and os.stat(folder).st_mtime_ns == kept[0]
                self.persistence._atomic_write_text(
                    path, lambda file: json.dump(record, file, ensure_ascii=False, indent=1))
                record = copy.deepcopy(record)
                if not known:
                    _folders.pop(folder, None)
                elif store and kept:  # no need to read the folder again
                    kept[1][record["scan_id"]] = record
                    self._index(store, record)
                    _folders[folder] = (os.stat(folder).st_mtime_ns, kept[1], kept[2])
            if action:
                audit.record("card_scan", record["scan_id"], action,
                             before={name: old[name] for name in _IN_HISTORY} if old else None,
                             after={name: record[name] for name in _IN_HISTORY}, summary=summary,
                             metadata={"by_itself": True} if by_itself else None)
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


# --------------------------------------------------------------------------- where links go

Link = Optional[Dict[str, Any]]


def _place(link: Link) -> Optional[Tuple[Any, ...]]:
    return link and (link["file"], link["key"], bool(link["gone_at"]))


def _links_of(record: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Every link a record holds, also those an undo would put back."""
    links = [record["link"]]
    for step in record["trail"]:
        links += [step["before"] and step["before"]["link"], step.get("to")]
    if record.get("redo"):
        links += _links_of(record["redo"]["state"])
    return [link for link in links if link]


def _with_links(record: Record, where: Callable[[Link], Link], stock: bool = False) -> Record:
    """The record with each link sent through ``where``: its own, and those an undo of a person's change would put
    back. ``stock``: also those of steps that only followed a copy."""
    def step_after(step: Dict[str, Any]) -> Dict[str, Any]:
        if step["before"] is None or step.get("stock") and not stock:
            return step
        moved = {**step, "before": {**step["before"], "link": where(step["before"]["link"])}}
        return {**moved, "to": where(step["to"])} if "to" in step else moved

    after = {**record, "link": where(record["link"]), "trail": [step_after(step) for step in record["trail"]]}
    if record.get("redo"):
        after["redo"] = {**record["redo"], "state": _with_links(record["redo"]["state"], where, stock)}
    return after


def _shortened(trail: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The last changes of a person and, counted apart, the last ones that followed a copy."""
    kept = {id(step) for stock in (True, False)
            for step in [one for one in trail if bool(one.get("stock")) == stock][-TRAIL_LENGTH:]}
    return [step for step in trail if id(step) in kept]


def _loosened(record: Record, before: Link, change: str) -> Record:
    """Note that the link followed its copy, for undoing that change."""
    step = {"change": change, "stock": True, "before": {"link": before, "printing": record["printing"]}, "to": record["link"]}
    return {**record, "trail": _shortened([*record["trail"], step]), "link_unclear": record["link"] is None}


def _renamed(record: Record, old_name: str, new_name: str) -> Record:
    """A link into a deleted collection stays: the one that is renamed is another of the same name."""
    return _with_links(record, lambda link: {**link, "file": new_name}
                       if link and link["file"] == old_name and not link.get("deleted") else link, stock=True)


def _of_the_deleted(record: Record, change: str, name: str) -> Record:
    """The collection that this history group deleted is back, as ``name``: its links are links into a file again."""
    def where(link: Link) -> Link:
        if not link or link.get("deleted") != change:
            return link
        return {**{key: value for key, value in link.items() if key != "deleted"}, "file": name}

    return _with_links(record, where, stock=True)


def _moved(old: Record, event: Mapping[str, Any]) -> Record:
    """The record after one save of a collection."""
    record = _after_save(old, event)
    if event["to"] is not None:
        return record
    # The file is deleted. A later one of its name is another collection, so the links say which one they mean.
    return _with_links(record, lambda link: {**link, "deleted": event["change"]}
                       if link and link["file"] == event["file"] and not link.get("deleted") else link, stock=True)


def _after_save(old: Record, event: Mapping[str, Any]) -> Record:
    step = _undone_step(old, event) if event["undoes"] else None
    now, gone, into = _now(), event["to"] is None, event.get("into")

    def where(link: Link) -> Link:
        if step and (link == step["to"] or link is old["link"]):
            return step["before"]["link"]
        if link is None or link["file"] != event["file"] or link["gone_at"] or link.get("deleted"):
            return link
        key = link["key"]
        if key in event["unclear"]:
            return None
        if into and key in event["moved"]:
            return {**link, "file": into["file"], "key": event["moved"][key]}
        new = None if gone else event["moved"].get(key, key)
        if new is None and event["undoes"] is not None:
            return None  # an undo sells nothing: nobody knows where the copy is
        return link if new == key else {**link, "key": new} if new else {**link, "gone_at": now}

    record = _with_links(old, where)
    if step:
        return {**record, "trail": [one for one in record["trail"] if one is not step], "link_unclear": False,
                "printing": step["before"].get("printing") or record["printing"]}
    if record["link"] == old["link"]:
        return record
    record = _loosened(record, old["link"], event["change"])
    now_shown = record["link"] and event.get("shows", {}).get(record["link"]["key"])
    return {**record, "printing": printing_of(now_shown)} if now_shown else record


_LINKED = ("link", "printing", "link_unclear", "trail", "redo")  # what following a save can change in a record


def _reverted(old: Record, event: Mapping[str, Any], scans: Mapping[str, Dict[str, Any]]) -> Record:
    """The record after an undo was taken back, from what that undo did to ``scans``."""
    done = scans.get(old["scan_id"])
    if done and done["to"] == old["link"]:
        return {**old, **done["was"]}
    if not done and (not old["link"] or old["link"]["gone_at"] or old["link"]["key"] in event["back"]):
        return old  # the undo did not touch it
    return _moved(old, event)


def _undone_step(record: Record, event: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The step in which the change being undone moved the link, if the link still is where that step left it."""
    for number in range(len(record["trail"]) - 1, -1, -1):
        step = record["trail"][number]
        if not step.get("stock") or step["change"] != event["undoes"]:
            continue
        before = step["before"]["link"]
        since = [one["before"]["link"] for one in record["trail"][number + 1:] if not one.get("stock") and one["before"]]
        # The merged collection may have been deleted since: then the copy is marked as gone in it, and is back now.
        there = record["link"] and event["from"] is None and step["to"] and {**record["link"], "gone_at": step["to"]["gone_at"]} == step["to"]
        if ((step["to"] == record["link"] or there) and all(link == step["to"] for link in since)
                and before["file"] == event["file"] and before["key"] in event["back"]):
            return step
    return None
