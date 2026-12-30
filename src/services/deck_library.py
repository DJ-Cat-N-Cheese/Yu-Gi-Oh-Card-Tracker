"""Pure-Python indexed deck catalog & folder metadata service.

Maintains an atomic sidecar index at ``<decks_dir>/.deck_library.json`` so
scanning 200+ ``.ydk`` decks across nested folders completes in <10ms on warm
cache while staying 100% synchronized with filesystem mutations.

Zero UI (NiceGUI) or heavy ML/CV imports so this module runs in lightweight CI.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from src.core import audit_snapshots
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core.models import Deck
from src.core.persistence import (
    MAX_DECK_FOLDER_DEPTH,
    PersistenceManager,
    persistence as default_persistence,
    same_name,
)
from src.core.seen import check_seen
from src.core.ydk import card_id
from src.services.deck_undo import DeckUndo, Operation, deck_words

logger = logging.getLogger(__name__)

SIDECAR_FILENAME = ".deck_library.json"
SIDECAR_VERSION = 1
MAX_SAMPLE_CARD_IDS = 8
DAMAGED_PREFIX = ".deck_library.damaged-"
TELL_DAMAGED_SECONDS = 7 * 24 * 3600
KEEP_MISSING_DETAILS_SECONDS = 30 * 24 * 3600


@dataclass
class DeckSummary:
    """Fast indexed summary of a single ``.ydk`` deck file."""

    key: str
    folder: str
    filename: str
    display_name: str
    main_count: int
    extra_count: int
    side_count: int
    total_count: int
    owned_count: int
    ownership_pct: float
    cover_card_id: Optional[int]
    first_card_id: Optional[int]
    card_ids_sample: List[int] = field(default_factory=list)
    favorite: bool = False
    tags: List[str] = field(default_factory=list)
    notes: str = ""
    format_label: str = ""
    updated_at: float = 0.0
    chosen_cover_id: Optional[int] = None  # None: ``cover_card_id`` is only the default
    banlist: Optional[str] = None  # None: never chosen for this deck, "": no list
    open_suggestions: int = 0


@dataclass
class FolderNode:
    """Hierarchical folder node for sidebar tree rendering."""

    path: str
    name: str
    depth: int
    direct_count: int
    total_count: int
    color: str = ""
    icon: str = "folder"
    description: str = ""
    children: List["FolderNode"] = field(default_factory=list)


def _deck_key(folder: str, filename: str) -> str:
    return f"{folder}/{filename}"


def _ensure_ydk(filename: str) -> str:
    raw = str(filename or "").strip()
    if raw and not raw.lower().endswith(".ydk"):
        return f"{raw}.ydk"
    return raw


def _display_name(filename: str) -> str:
    if filename.lower().endswith(".ydk"):
        return filename[:-4]
    return filename


def _parse_ydk_summary(filepath: str, mtime_ns: int, size: int) -> Dict[str, Any]:
    """Fast single-pass parser for a ``.ydk`` file returning compact cache metrics."""
    main_count = 0
    extra_count = 0
    side_count = 0
    first_main_id: Optional[int] = None
    first_extra_id: Optional[int] = None
    sample_extra: List[int] = []
    sample_main: List[int] = []
    seen_sample: set[int] = set()
    card_counts: Dict[str, int] = {}

    section = "main"
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                first_ch = line[0]
                if first_ch == "#":
                    low = line.lower()
                    if "main" in low:
                        section = "main"
                    elif "extra" in low:
                        section = "extra"
                    elif "side" in low:
                        section = "side"
                    continue
                if first_ch == "!":
                    if "side" in line.lower():
                        section = "side"
                    continue
                cid = card_id(line)
                if cid is None:
                    continue

                cid_str = str(cid)
                card_counts[cid_str] = card_counts.get(cid_str, 0) + 1

                if section == "main":
                    main_count += 1
                    if first_main_id is None:
                        first_main_id = cid
                    if cid not in seen_sample and len(sample_main) < MAX_SAMPLE_CARD_IDS:
                        seen_sample.add(cid)
                        sample_main.append(cid)
                elif section == "extra":
                    extra_count += 1
                    if first_extra_id is None:
                        first_extra_id = cid
                    if cid not in seen_sample and len(sample_extra) < MAX_SAMPLE_CARD_IDS:
                        seen_sample.add(cid)
                        sample_extra.append(cid)
                else:
                    side_count += 1
    except OSError as exc:
        logger.warning("Failed to parse deck %s: %s", filepath, exc)

    card_ids_sample = (sample_extra + sample_main)[:MAX_SAMPLE_CARD_IDS]
    first_card_id = first_main_id if first_main_id is not None else first_extra_id
    return {
        "mtime_ns": mtime_ns,
        "size": size,
        "main_count": main_count,
        "extra_count": extra_count,
        "side_count": side_count,
        "first_card_id": first_card_id,
        "first_extra_card_id": first_extra_id,
        "card_ids_sample": card_ids_sample,
        "card_counts": card_counts,
    }


def _decks(number: int) -> str:
    return "1 deck" if number == 1 else f"{number} decks"


def _empty_metadata() -> Dict[str, Any]:
    return {"version": SIDECAR_VERSION, "folders": {}, "decks": {}}


def _default_deck_meta() -> Dict[str, Any]:
    return {
        "favorite": False,
        "cover_card_id": None,
        "tags": [],
        "notes": "",
        "format_label": "",
        "banlist": None,
        "suggestions": [],  # see deck_suggestions
    }


def _has_details(entry: Mapping[str, Any]) -> bool:
    return any(entry.get(field, value) != value for field, value in _default_deck_meta().items())


def _suggestion_rows(entry: Mapping[str, Any]) -> List[Dict[str, Any]]:
    rows = entry.get("suggestions")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _is_usable(section: str, entry: Any) -> bool:
    """Whether an entry of the details file can be shown; ``section`` is ``folders`` or ``decks``."""
    if not isinstance(entry, dict):
        return False
    if section == "folders":
        return True
    if not isinstance(entry.get("missing_since", 0), (int, float)):
        return False
    try:
        cover = entry.get("cover_card_id")
        if cover is not None:
            int(cover)
        return all(isinstance(tag, str) for tag in entry.get("tags") or [])
    except (TypeError, ValueError, OverflowError):
        return False


def _normalize_tags(tags: Sequence[str]) -> List[str]:
    cleaned: List[str] = []
    seen_lower: set[str] = set()
    for raw in tags or ():
        tag = str(raw or "").strip()
        if not tag:
            continue
        low = tag.lower()
        if low in seen_lower:
            continue
        seen_lower.add(low)
        cleaned.append(tag)
    return cleaned


_KEPT_DECK_FIELDS = tuple(_default_deck_meta().keys())


def _user_facing_metadata(raw: Any) -> Dict[str, Dict[str, Any]]:
    """Project the sidecar onto what users edit (drops the derived index cache)."""
    raw = raw if isinstance(raw, dict) else {}
    folders = raw.get("folders") if isinstance(raw.get("folders"), dict) else {}
    decks = raw.get("decks") if isinstance(raw.get("decks"), dict) else {}
    return {
        "folders": {k: copy.deepcopy(v) for k, v in folders.items()},
        "decks": {
            k: {f: copy.deepcopy(v.get(f)) for f in _KEPT_DECK_FIELDS if f in v}
            for k, v in decks.items()
            if isinstance(v, dict)
        },
    }


def _record_metadata_changes(before: Dict[str, Dict[str, Any]], after: Dict[str, Dict[str, Any]]) -> None:
    """Audit edits to deck details and folder styles.

    Keys that disappear belong to deleted/renamed decks or folders, which the
    persistence layer already records; new keys are only recorded when they
    carry non-default values.
    """
    defaults = _default_deck_meta()
    for section, entity_type in (("decks", "deck"), ("folders", "deck_folder")):
        old_map, new_map = before[section], after[section]
        for key in sorted(new_map):
            # What happens to suggestions is recorded where it is done.
            new_value = {f: v for f, v in new_map[key].items() if f != "suggestions" or section != "decks"}
            old_value = old_map.get(key)
            if old_value is not None and section == "decks":
                old_value = {f: v for f, v in old_value.items() if f != "suggestions"}
            if old_value is None:
                # A new key starts from the defaults, so only real edits show up.
                old_value = ({f: defaults.get(f) for f in new_value} if section == "decks"
                             else {f: None for f in new_value})
            if old_value == new_value:
                continue
            what = "deck details of" if section == "decks" else "folder style of"
            if section == "decks" and {f for f in new_value if new_value[f] != old_value.get(f)} == {"banlist"}:
                what = "the ban list of deck"
            audit_snapshots.record_document_change(entity_type, key, old_value, new_value, depth=1, action="update",
                                                   summary=f"Updated {what} {key}")


class DeckDetailsUnreadable(ValueError):
    """The details file is there but cannot be read right now. Nothing may be written over it."""

    def __init__(self, cause: OSError):
        super().__init__("Notes, tags and folder colours cannot be read right now, so nothing was changed "
                         f"({cause.strerror or type(cause).__name__}). Try again in a moment.")


class DeckLibraryService:
    """Indexed deck catalog, nested folder tree, and atomic metadata manager."""

    def __init__(self, persistence_manager: Optional[PersistenceManager] = None):
        self.persistence: PersistenceManager = persistence_manager or default_persistence
        self._lock = threading.RLock()
        self._meta_cache: Optional[Dict[str, Any]] = None
        self._meta_stat: Optional[Tuple[int, int]] = None  # (mtime_ns, size)
        self.undo = DeckUndo(self)

    @property
    def sidecar_path(self) -> str:
        return os.path.join(self.persistence.decks_dir, SIDECAR_FILENAME)

    def _existing(self, folder: str, filename: str) -> Tuple[str, str]:
        """Folder and file name of a deck as they are on the disk; ``FileNotFoundError`` without it."""
        clean_folder, name, exists = self.persistence.resolve_deck(filename, folder)
        if not exists:
            raise FileNotFoundError(f"Deck file {name} not found in group {clean_folder}")
        return clean_folder, name

    @contextlib.contextmanager
    def _names_locked(self) -> Iterator[None]:
        """For changes of names: nobody else takes one of them meanwhile. The file and its details are one line in the history."""
        with self._lock, lock_for(self.persistence.decks_dir), audit.batch():
            yield

    @contextlib.contextmanager
    def _change(self, summary: str) -> Iterator[Operation]:
        """One change of names that can be undone, with the folders that come along with it."""
        with self._names_locked(), self.undo.operation(summary) as operation:
            before, first = set(self.folders()), len(operation.parts)
            try:
                yield operation
            finally:
                known = {part["folder"] for part in operation.parts if part["k"] == "folder_new"}
                places = [part["after"] for part in operation.parts[first:] if part["k"] == "folder_place"]
                new = [{"k": "folder_new", "folder": path, "style": self.folder_style(path)} for path in self.folders()
                       if path not in before | known and not any(path == place or path.startswith(place + "/") for place in places)]
                operation.parts[first:first] = new  # so that an undo removes them last

    def folders(self) -> List[str]:
        return [path for path in self.persistence.list_deck_groups() if path != "main"]

    def folder_exists(self, folder: str) -> bool:
        return folder == "main" or any(same_name(folder) == same_name(path) for path in self.folders())

    def folder_style(self, folder: str) -> Optional[Dict[str, Any]]:
        style = self._load_metadata()["folders"].get(folder)
        return dict(style) if style else None

    def _path(self, key: str) -> str:
        folder, _, name = key.rpartition("/")
        return os.path.join(self.persistence.decks_dir, *(folder.split("/") if folder != "main" else []), name)

    def content(self, key: str) -> Optional[str]:
        """The file of a deck, byte by byte as latin-1; ``None``: it is not there."""
        try:
            with open(self._path(key), "rb") as f:
                return f.read().decode("latin-1")
        except (FileNotFoundError, NotADirectoryError):
            return None

    def details(self, key: str) -> Dict[str, Any]:
        """What the user wrote and chose for a deck; suggestions of an assistant have an undo of their own."""
        found = {**_default_deck_meta(), **(_user_facing_metadata({"decks": {key: self._load_metadata()["decks"].get(key) or {}}})["decks"][key])}
        found.pop("suggestions")
        return copy.deepcopy(found)

    def _is_new(self, operation: Operation, key: str) -> None:
        operation.add("new", deck=key, content=self.content(key) or "", details=self.details(key))

    def save_cards(self, deck: Deck, filename: str, folder: str = "main", *, expected: Optional[Iterable[str]] = None) -> None:
        """Save the cards of a deck that is there already."""
        self._save_file(filename, folder, "Changed the cards of", lambda name, clean: self.persistence.save_deck(deck, name, clean, expected=expected))

    def save_content(self, content: Union[str, bytes], filename: str, folder: str = "main", summary: str = "Changed the cards of") -> None:
        """Replace the file of a deck that is there already."""
        self._save_file(filename, folder, summary, lambda name, clean: self.persistence.save_deck_content(content, name, clean))

    def _save_file(self, filename: str, folder: str, summary: str, save: Callable[[str, str], Any]) -> None:
        clean_folder, name = self._existing(folder, filename)
        key = _deck_key(clean_folder, name)
        with self.undo.operation(f"{summary} {deck_words(key)}") as operation, lock_for(self._path(key)):
            before = self.content(key)
            save(name, clean_folder)
            after = self.content(key)
            if before is not None and after is not None and before != after:
                operation.add("cards", deck=key, before=before, after=after)

    def _load_metadata(self) -> Dict[str, Any]:
        """Load ``.deck_library.json`` using an mtime-validated in-memory cache.

        A file that is damaged is put aside; if only some entries are, a copy is, and the others stay. One that is there but cannot be read raises
        :class:`DeckDetailsUnreadable`: it is not the same as an empty one, and must not be replaced.
        """
        path = self.sidecar_path
        try:
            st = os.stat(path)
        except FileNotFoundError:
            self._meta_cache = _empty_metadata()
            self._meta_stat = None
            return self._meta_cache
        except OSError as exc:
            raise DeckDetailsUnreadable(exc) from exc
        stat_key = (st.st_mtime_ns, st.st_size)
        if self._meta_cache is not None and self._meta_stat == stat_key:
            return self._meta_cache

        try:
            with open(path, "rb") as f:
                content = f.read()
        except OSError as exc:
            raise DeckDetailsUnreadable(exc) from exc
        try:
            raw = json.loads(content)
            data, bad = _empty_metadata(), []
            for section in ("folders", "decks"):
                entries = raw.get(section) or {}
                if not isinstance(entries, dict):
                    bad.append(section)
                    continue
                data[section] = {key: entry for key, entry in entries.items() if _is_usable(section, entry)}
                bad += [f"{section}: {key}" for key in entries if key not in data[section]]
        except (ValueError, AttributeError, RecursionError) as exc:
            self._put_aside(path, exc)
            data, stat_key = _empty_metadata(), None
        else:
            if bad:
                self._put_aside(path, ValueError(f"not usable: {', '.join(bad[:5])}"), keep=True)
                self._tidy_metadata(data)
                with contextlib.suppress(OSError):  # also if it was not saved: one copy is enough
                    st = os.stat(path)
                    stat_key = (st.st_mtime_ns, st.st_size)
        self._meta_cache = data
        self._meta_stat = stat_key
        return data

    def _metadata_to_show(self) -> Tuple[Dict[str, Any], bool]:
        """The details for a list, and whether they are the real ones: decks are shown without them if need be."""
        try:
            return self._load_metadata(), True
        except DeckDetailsUnreadable as exc:
            logger.error("Decks are shown without details: %s", exc.__cause__)
            return _empty_metadata(), False

    def _put_aside(self, path: str, reason: Exception, *, keep: bool = False) -> None:
        """Move a damaged file out of the way, or with ``keep`` make a copy of it."""
        aside = f"{DAMAGED_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.json"
        try:
            (shutil.copyfile if keep else os.replace)(path, os.path.join(os.path.dirname(path), aside))
        except OSError as exc:
            raise DeckDetailsUnreadable(exc) from exc
        logger.error("Deck details at %s are damaged (%s); kept as %s", path, reason, aside)
        audit.record("deck_folder", "main", "update", before={"details": SIDECAR_FILENAME}, after={"details": aside},
                     summary=f"The file with the deck details was {'partly ' if keep else ''}damaged and is kept as {aside}")

    def details_problem(self) -> Optional[str]:
        """What to tell the user about notes, tags and folder colours that are missing right now."""
        with self._lock:
            try:
                self._load_metadata()
            except DeckDetailsUnreadable as exc:
                return str(exc)
        try:
            aside = max(name for name in os.listdir(self.persistence.decks_dir) if name.startswith(DAMAGED_PREFIX))
            age = time.time() - os.stat(os.path.join(self.persistence.decks_dir, aside)).st_ctime
        except (OSError, ValueError):
            return None
        if age > TELL_DAMAGED_SECONDS:
            return None
        return ("The file with notes, tags and folder colours was damaged, so some or all of them are missing. "
                f"The damaged file is kept as {aside} in the decks folder.")

    def _save_metadata(self, data: Dict[str, Any]) -> None:
        """Atomically persist ``.deck_library.json`` via temp file + ``os.replace``."""
        path = self.sidecar_path
        with lock_for(path):
            before = _user_facing_metadata(audit_snapshots.read_json_document(path))
            try:
                self.persistence._atomic_write_text(
                    path,
                    lambda f: json.dump(data, f, separators=(",", ":"), ensure_ascii=False),
                )
            except BaseException:
                self._meta_cache = None  # ``data`` is the cache, and it is not what was saved
                raise
            _record_metadata_changes(before, _user_facing_metadata(data))
        try:
            st = os.stat(path)
            self._meta_stat = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._meta_stat = None
        self._meta_cache = data

    def _tidy_metadata(self, data: Dict[str, Any]) -> None:
        """Save what follows from a change that is already done; a full disk must not turn it into a failure."""
        try:
            self._save_metadata(data)
        except OSError as exc:
            logger.warning("Deck details could not be tidied up: %s", exc)

    @contextlib.contextmanager
    def _details_follow(self, decks: Mapping[str, str], folders: Optional[Mapping[str, str]] = None) -> Iterator[None]:
        """Take details along when files move: ``{old key: new key}``.

        They are saved under the new names before a file moves and stay under the old ones until it
        has, so a stop or a full disk in between never leaves a deck without them. What did move is
        read from the disk, so it is right however the move ended.
        """
        meta = self._load_metadata()
        there, files = self._scan_filesystem()
        live = {"folders": set(there), "decks": {_deck_key(folder, name) for folder, name, *_ in files}}
        names = {"folders": dict(folders or {}), "decks": dict(decks)}
        for section, renamed in names.items():
            for old, new in renamed.items():
                if new not in live[section]:
                    meta[section][new] = copy.deepcopy(meta[section].get(old) or {})
        self._save_metadata(meta)
        try:
            yield
        finally:
            meta = self._load_metadata()
            there, files = self._scan_filesystem()
            now = {"folders": set(there), "decks": {_deck_key(folder, name) for folder, name, *_ in files}}
            for section, renamed in names.items():
                for new in renamed.values():
                    if new not in live[section]:
                        meta[section].pop(new, None)
                for old, new in renamed.items():
                    if old not in now[section] and new in now[section] and new not in live[section]:
                        meta[section][new] = meta[section].pop(old, None) or {}
            self._tidy_metadata(meta)

    def _scan_filesystem(self) -> Tuple[List[str], List[Tuple[str, str, str, int, int]]]:
        """Single-pass ``os.scandir`` walk returning ``(folders, [(folder, fname, full_path, mtime_ns, size), ...])``."""
        decks_dir = self.persistence.decks_dir
        folders: List[str] = ["main"]
        files: List[Tuple[str, str, str, int, int]] = []

        if not os.path.isdir(decks_dir):
            return folders, files

        root_real = os.path.realpath(decks_dir)

        def _walk(current_dir: str, rel_parts: List[str]) -> None:
            folder_label = "main" if not rel_parts else "/".join(rel_parts)
            try:
                it = os.scandir(current_dir)
            except OSError:
                return
            with it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if len(rel_parts) >= MAX_DECK_FOLDER_DEPTH:
                                continue
                            if not rel_parts and name.lower() == "main":
                                continue
                            child_real = os.path.realpath(entry.path)
                            if not child_real.startswith(root_real + os.sep):
                                continue
                            next_parts = rel_parts + [name]
                            folders.append("/".join(next_parts))
                            _walk(entry.path, next_parts)
                        elif name.lower().endswith(".ydk") and entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            files.append((folder_label, name, entry.path, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue

        _walk(decks_dir, [])
        return folders, files

    @staticmethod
    def _compute_ownership(
        card_counts: Dict[str, int],
        total_count: int,
        owned_map: Optional[Dict[int, int]],
        alt_art_map: Optional[Dict[int, int]] = None,
    ) -> Tuple[int, float]:
        if owned_map is None or total_count <= 0 or not card_counts:
            return 0, 0.0

        if alt_art_map:
            aggregated: Dict[int, int] = {}
            for cid_str, qty in card_counts.items():
                cid = int(cid_str)
                base_id = alt_art_map.get(cid, cid)
                aggregated[base_id] = aggregated.get(base_id, 0) + qty
            owned_count = sum(
                min(qty, owned_map.get(base_id, 0))
                for base_id, qty in aggregated.items()
            )
        else:
            owned_count = sum(
                min(qty, owned_map.get(int(cid_str), 0))
                for cid_str, qty in card_counts.items()
            )
        pct = round((owned_count / total_count) * 100.0, 1)
        return owned_count, pct

    def list_deck_entries(
        self,
        folder: Optional[str] = None,
        include_subfolders: bool = True,
        favorites_only: bool = False,
        search_query: str = "",
        tag: Optional[str] = None,
        sort_by: str = "favorites_updated",
        owned_map: Optional[Dict[int, int]] = None,
        alt_art_map: Optional[Dict[int, int]] = None,
    ) -> List[DeckSummary]:
        """Return filtered, sorted ``DeckSummary`` objects using the mtime-validated index."""
        with self._lock:
            meta, readable = self._metadata_to_show()
            decks_meta: Dict[str, Dict[str, Any]] = meta["decks"]
            _, scanned_files = self._scan_filesystem()

            norm_folder: Optional[str] = None
            if folder is not None:
                norm_folder = self.persistence.normalize_deck_group(folder)

            q_low = (search_query or "").strip().lower()
            tag_low = (tag or "").strip().lower() if tag else ""

            dirty = False
            live_keys: set[str] = set()
            results: List[DeckSummary] = []

            for grp, fname, full_path, mtime_ns, size in scanned_files:
                key = _deck_key(grp, fname)
                live_keys.add(key)

                entry = decks_meta.get(key)
                if entry is None:
                    entry = _default_deck_meta()
                    decks_meta[key] = entry
                    dirty = True
                elif entry.pop("missing_since", None) is not None:
                    dirty = True

                cache = entry.get("cache")
                if (
                    not isinstance(cache, dict)
                    or cache.get("mtime_ns") != mtime_ns
                    or cache.get("size") != size
                ):
                    cache = _parse_ydk_summary(full_path, mtime_ns, size)
                    entry["cache"] = cache
                    dirty = True

                # Folder filter
                if norm_folder is not None:
                    if norm_folder == "main":
                        if grp != "main":
                            continue
                    elif include_subfolders:
                        if grp != norm_folder and not grp.startswith(norm_folder + "/"):
                            continue
                    else:
                        if grp != norm_folder:
                            continue

                is_fav = bool(entry.get("favorite", False))
                if favorites_only and not is_fav:
                    continue

                tags_list: List[str] = list(entry.get("tags") or [])
                if tag_low and not any(t.lower() == tag_low for t in tags_list):
                    continue

                disp = _display_name(fname)
                notes = str(entry.get("notes") or "")
                fmt = str(entry.get("format_label") or "")

                if q_low:
                    haystack = (
                        disp.lower(),
                        grp.lower(),
                        notes.lower(),
                        fmt.lower(),
                        " ".join(t.lower() for t in tags_list),
                    )
                    if not any(q_low in part for part in haystack):
                        continue

                main_count = int(cache.get("main_count", 0))
                extra_count = int(cache.get("extra_count", 0))
                side_count = int(cache.get("side_count", 0))
                total_count = main_count + extra_count + side_count

                owned_count, ownership_pct = self._compute_ownership(
                    cache.get("card_counts") or {},
                    total_count,
                    owned_map,
                    alt_art_map=alt_art_map,
                )

                user_cover = entry.get("cover_card_id")
                first_extra = cache.get("first_extra_card_id")
                first_card = cache.get("first_card_id")
                cover_id = (
                    int(user_cover)
                    if user_cover is not None
                    else (first_extra if first_extra is not None else first_card)
                )

                results.append(
                    DeckSummary(
                        key=key,
                        folder=grp,
                        filename=fname,
                        display_name=disp,
                        main_count=main_count,
                        extra_count=extra_count,
                        side_count=side_count,
                        total_count=total_count,
                        owned_count=owned_count,
                        ownership_pct=ownership_pct,
                        cover_card_id=cover_id,
                        first_card_id=first_card,
                        card_ids_sample=list(cache.get("card_ids_sample") or []),
                        favorite=is_fav,
                        tags=tags_list,
                        notes=notes,
                        format_label=fmt,
                        updated_at=mtime_ns / 1_000_000_000.0,
                        chosen_cover_id=int(user_cover) if user_cover is not None else None,
                        banlist=entry.get("banlist"),
                        open_suggestions=sum(one.get("state", "open") == "open" for one in _suggestion_rows(entry)),
                    )
                )

            # Details without a file stay for a while: the file may come back (a synced folder, a
            # move that was cut off). Entries that hold nothing of the user go at once.
            now = int(time.time())
            for key in [k for k in decks_meta if k not in live_keys]:
                entry = decks_meta[key]
                if "missing_since" not in entry:
                    entry["missing_since"] = now
                    dirty = True
                if not _has_details(entry) or now - entry["missing_since"] > KEEP_MISSING_DETAILS_SECONDS:
                    decks_meta.pop(key)
                    dirty = True

            if dirty and readable and os.path.isdir(self.persistence.decks_dir):
                self._tidy_metadata(meta)

        # Sorting
        if sort_by == "name" or sort_by == "name_asc":
            results.sort(key=lambda e: (e.display_name.lower(), e.folder.lower()))
        elif sort_by == "name_desc":
            results.sort(key=lambda e: (e.display_name.lower(), e.folder.lower()), reverse=True)
        elif sort_by == "updated":
            results.sort(key=lambda e: (-e.updated_at, e.display_name.lower()))
        elif sort_by == "ownership":
            results.sort(key=lambda e: (-e.ownership_pct, -e.owned_count, e.display_name.lower()))
        elif sort_by in ("size", "cards"):
            results.sort(key=lambda e: (-e.total_count, e.display_name.lower()))
        else:
            # Default: "favorites_updated"
            results.sort(key=lambda e: (-int(e.favorite), -e.updated_at, e.display_name.lower()))

        return results

    def get_folder_tree(self) -> List[FolderNode]:
        """Return a hierarchical ``FolderNode`` tree with direct and recursive deck counts."""
        with self._lock:
            meta, _ = self._metadata_to_show()
            folders_meta: Dict[str, Dict[str, Any]] = meta["folders"]
            folder_paths, scanned_files = self._scan_filesystem()

        direct_counts: Dict[str, int] = {p: 0 for p in folder_paths}
        for grp, _fname, _path, _mtime, _size in scanned_files:
            direct_counts[grp] = direct_counts.get(grp, 0) + 1

        nodes: Dict[str, FolderNode] = {}
        # Root 'main' node
        main_style = folders_meta.get("main") or {}
        main_node = FolderNode(
            path="main",
            name="Main",
            depth=0,
            direct_count=direct_counts.get("main", 0),
            total_count=direct_counts.get("main", 0),
            color=str(main_style.get("color") or ""),
            icon=str(main_style.get("icon") or "home"),
            description=str(main_style.get("description") or ""),
            children=[],
        )

        nested_paths = sorted(
            (p for p in direct_counts.keys() if p != "main"),
            key=lambda p: (p.count("/"), p.lower()),
        )

        top_level: List[FolderNode] = []
        for path in nested_paths:
            parts = path.split("/")
            # Ensure intermediate ancestor nodes exist
            for idx in range(len(parts)):
                sub_path = "/".join(parts[: idx + 1])
                if sub_path in nodes:
                    continue
                style = folders_meta.get(sub_path) or {}
                node = FolderNode(
                    path=sub_path,
                    name=parts[idx],
                    depth=idx,
                    direct_count=direct_counts.get(sub_path, 0),
                    total_count=direct_counts.get(sub_path, 0),
                    color=str(style.get("color") or ""),
                    icon=str(style.get("icon") or "folder"),
                    description=str(style.get("description") or ""),
                    children=[],
                )
                nodes[sub_path] = node
                if idx == 0:
                    top_level.append(node)
                else:
                    parent_path = "/".join(parts[:idx])
                    nodes[parent_path].children.append(node)

        def _rollup(node: FolderNode) -> int:
            node.children.sort(key=lambda c: c.name.lower())
            total = node.direct_count
            for child in node.children:
                total += _rollup(child)
            node.total_count = total
            return total

        top_level.sort(key=lambda n: n.name.lower())
        for n in top_level:
            _rollup(n)

        return [main_node] + top_level

    # ------------------------------------------------------------------
    # Atomic Folder & Deck Mutations (Filesystem + Sidecar in sync)
    # ------------------------------------------------------------------

    def create_folder(
        self,
        path: str,
        color: str = "",
        icon: str = "folder",
        description: str = "",
        new: bool = False,
    ) -> str:
        """``new``: ``FileExistsError`` if there is such a folder, looked up where nobody else makes one meanwhile."""
        with self._change(f"Created the folder {path}"):
            if new and self.folder_exists(path):
                raise FileExistsError("Folder already exists")
            self._load_metadata()  # if it cannot be read, nothing is changed at all
            clean_path = self.persistence.create_deck_group(path)
            meta = self._load_metadata()
            if clean_path != "main" or color or description:
                meta["folders"][clean_path] = {
                    "color": str(color or ""),
                    "icon": str(icon or "folder"),
                    "description": str(description or ""),
                }
                self._save_metadata(meta)
            return clean_path

    def set_folder_style(
        self,
        path: str,
        color: Optional[str] = None,
        icon: Optional[str] = None,
        description: Optional[str] = None,
        expected: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, str]:
        with self._lock, self.undo.operation(f"Changed the folder {path}") as operation:
            clean_path = self.persistence.normalize_deck_group(path)
            before = self.folder_style(clean_path)
            check_seen(expected, before or {})
            meta = self._load_metadata()
            style = dict(meta["folders"].get(clean_path) or {"color": "", "icon": "folder", "description": ""})
            if color is not None:
                style["color"] = str(color)
            if icon is not None:
                style["icon"] = str(icon)
            if description is not None:
                style["description"] = str(description)
            meta["folders"][clean_path] = style
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)
            if style != before:
                operation.add("style", folder=clean_path, before=before, after=dict(style))
            return style

    def rename_folder(self, old_path: str, new_path: str, expected: Optional[Mapping[str, Any]] = None) -> str:
        """``expected``: the look it has to have still."""
        with self._change(f"Renamed the folder {old_path} to {new_path}") as operation:
            clean_old = self.persistence.normalize_deck_group(old_path)
            clean_new = self.persistence.new_place_of_group(clean_old, new_path)
            check_seen(expected, self.folder_style(clean_old) or {})
            _, files = self._scan_filesystem()

            def renamed(paths: Iterable[str]) -> Dict[str, str]:
                return {path: clean_new + path[len(clean_old):] for path in paths
                        if clean_old != clean_new and (path == clean_old or path.startswith(clean_old + "/"))}

            decks = renamed(_deck_key(folder, name) for folder, name, *_ in files)
            folders = renamed(self._load_metadata()["folders"])
            with self._details_follow(decks, folders):
                self.persistence.rename_deck_group(clean_old, new_path)
                operation.add("folder_place", before=clean_old, after=clean_new)
            return clean_new

    def delete_folder(
        self,
        path: str,
        mode: str = "move_to_main",
        restore_ids: Optional[List[str]] = None,
        errors: Optional[List[Dict[str, str]]] = None,
    ) -> List[Tuple[str, str, str]]:
        """Delete a folder. ``restore_ids`` receives what :meth:`restore_decks` takes for the deleted decks,
        ``errors`` the decks that stayed, each with its reason."""
        restore_ids = restore_ids if restore_ids is not None else []
        with self._change(f"Deleted the folder {path}{' with its decks' if mode == 'delete_contents' else ''}") as operation:
            clean_path = self.persistence.normalize_deck_group(path)
            there = {one: self.folder_style(one) for one in self.folders() if one == clean_path or one.startswith(clean_path + "/")}
            first_id = len(restore_ids)
            to_main = {}
            if mode == "move_to_main" and clean_path != "main":
                group_dir = self.persistence._get_group_dir(clean_path, create=False)
                to_main = {_deck_key(folder, name): _deck_key("main", new_name)
                           for folder, name, new_name in self.persistence.names_in_main(group_dir)}
            details = copy.deepcopy(_user_facing_metadata(self._load_metadata())["decks"])
            with self._details_follow(to_main):
                moved = self.persistence.delete_deck_group(clean_path, mode=mode, details=details,
                                                           restore_ids=restore_ids, errors=errors)

            for old_folder, old_name, new_name in moved:
                operation.add("place", before=_deck_key(old_folder, old_name), after=_deck_key("main", new_name))
            for restore_id in restore_ids[first_id:]:
                kept = self.persistence.deleted_deck(restore_id)
                operation.add("gone", deck=_deck_key(kept["folder"], kept["filename"]), restore_id=restore_id)
            left = set(self.folders())
            for one in sorted(there, reverse=True):  # what is inside first
                if one not in left:
                    operation.add("folder_gone", folder=one, style=there[one])

            meta = self._load_metadata()
            prefix = clean_path + "/"

            # Remove the styles of the folders that are gone, and the details of the decks that are
            folders, files = self._scan_filesystem()
            still_there = {_deck_key(folder, name) for folder, name, *_ in files}
            meta["folders"] = {
                k: v
                for k, v in meta["folders"].items()
                if (k != clean_path and not k.startswith(prefix)) or k in folders
            }

            meta["decks"] = {
                k: v for k, v in meta["decks"].items() if not k.startswith(prefix) or k in still_there
            }

            self._tidy_metadata(meta)
            return moved

    def files_left(self, path: str) -> Optional[List[str]]:
        """What is still in a folder after :meth:`delete_folder`; ``None``: the folder is gone."""
        return self.persistence.files_in_deck_group(path)

    def add_deck(self, content: Union[Deck, str], filename: str, folder: str = "main", *,
                 next_free: bool = False) -> str:
        """Save a new deck, given as cards or as the text of its file, and return its file name.

        It never replaces a deck: ``FileExistsError`` if the name is taken, or with ``next_free`` the
        next free number. Nor does it get the notes of an earlier deck of that name.
        """
        with self._change(f"Created the deck {_display_name(filename)}") as operation:
            clean_folder = self.persistence.normalize_deck_group(folder)
            ydk = self.persistence.new_deck_filename(filename)
            if next_free:
                ydk = self.persistence.free_deck_name(clean_folder, ydk)
            meta, key = self._load_metadata(), _deck_key(clean_folder, ydk)
            taken = self.persistence.deck_name_is_taken(clean_folder, ydk)
            waiting = None if taken else meta["decks"].pop(key, None)
            if waiting is not None:
                self._save_metadata(meta)
            save = self.persistence.save_deck_content if isinstance(content, str) else self.persistence.save_deck
            try:
                save(content, ydk, clean_folder, create=True)
            except BaseException:
                if waiting is not None:
                    meta["decks"][key] = waiting
                    self._tidy_metadata(meta)
                raise
            self._is_new(operation, key)
            return ydk

    def rename_deck(
        self,
        old_filename: str,
        new_filename: str,
        folder: str = "main",
    ) -> str:
        with self._change(f"Renamed the deck {_display_name(old_filename)} to {_display_name(new_filename)}") as operation:
            clean_folder, old_ydk = self._existing(folder, old_filename)
            new_ydk = self.persistence.new_deck_filename(new_filename)
            if new_ydk == old_ydk:
                return old_ydk
            with self._details_follow({_deck_key(clean_folder, old_ydk): _deck_key(clean_folder, new_ydk)}):
                self.persistence.rename_deck(old_ydk, new_ydk, group=clean_folder)
                operation.add("place", before=_deck_key(clean_folder, old_ydk), after=_deck_key(clean_folder, new_ydk))
            return new_ydk

    def duplicate_deck(
        self,
        filename: str,
        new_filename: Optional[str] = None,
        folder: str = "main",
        target_folder: Optional[str] = None,
    ) -> str:
        with self._change(f"Copied the deck {_display_name(filename)}") as operation:
            clean_folder, src_ydk = self._existing(folder, filename)
            clean_target = self.persistence.normalize_deck_group(
                target_folder if target_folder is not None else clean_folder
            )
            dst_arg = _ensure_ydk(new_filename) if new_filename is not None else None
            self._load_metadata()  # if it cannot be read, nothing is changed at all
            created = self.persistence.duplicate_deck(
                src_ydk,
                new_filename=dst_arg,
                group=clean_folder,
                target_group=clean_target,
            )

            meta = self._load_metadata()
            src_key = _deck_key(clean_folder, src_ydk)
            dst_key = _deck_key(clean_target, created)
            waiting = meta["decks"].pop(dst_key, None)  # of an earlier deck of that name
            src_meta = meta["decks"].get(src_key)
            if src_meta:
                cloned = copy.deepcopy(src_meta)
                cloned["favorite"] = False
                cloned.pop("suggestions", None)  # they were made for the other one
                cloned.pop("cache", None)
                meta["decks"][dst_key] = cloned
            if src_meta or waiting:
                self._save_metadata(meta)
            self._is_new(operation, dst_key)
            return created

    def move_deck(
        self,
        filename: str,
        source_folder: str,
        destination_folder: str,
    ) -> None:
        with self._change(f"Moved the deck {_display_name(filename)}") as operation:
            clean_src, ydk = self._existing(source_folder, filename)
            clean_dst = self.persistence.normalize_deck_group(destination_folder)
            if clean_src == clean_dst:
                raise ValueError("Source and destination deck groups must be different")
            with self._details_follow({_deck_key(clean_src, ydk): _deck_key(clean_dst, ydk)}):
                self.persistence.move_deck(ydk, clean_src, clean_dst)
                operation.add("place", before=_deck_key(clean_src, ydk), after=_deck_key(clean_dst, ydk))

    def bulk_move_decks(
        self,
        items: Sequence[Tuple[str, str]],
        destination_folder: str,
    ) -> Dict[str, Any]:
        """Move multiple ``(source_folder, filename)`` decks into ``destination_folder``."""
        with self._change(f"Moved {_decks(len(items))}") as operation:
            clean_dst = self.persistence.normalize_deck_group(destination_folder)
            moved: List[Tuple[str, str]] = []
            errors: List[Dict[str, str]] = []
            found: List[Tuple[str, str]] = []
            for src_folder, fname in items:
                try:
                    clean_src, ydk = self._existing(src_folder, fname)
                    if clean_src == clean_dst:
                        raise ValueError("Source and destination deck groups must be different")
                    found.append((clean_src, ydk))
                except Exception as exc:
                    errors.append({"folder": str(src_folder), "filename": str(fname), "error": str(exc)})

            if found:
                names = {_deck_key(folder, ydk): _deck_key(clean_dst, ydk) for folder, ydk in found}
                with self._details_follow(names):
                    for folder, ydk in found:
                        try:
                            self.persistence.move_deck(ydk, folder, clean_dst)
                        except Exception as exc:
                            errors.append({"folder": folder, "filename": ydk, "error": str(exc)})
                        else:
                            moved.append((clean_dst, ydk))
                            operation.add("place", before=_deck_key(folder, ydk), after=_deck_key(clean_dst, ydk))
            return {"moved": moved, "errors": errors}

    def bulk_delete_decks(
        self,
        items: Sequence[Tuple[str, str]],
    ) -> Dict[str, Any]:
        """Delete multiple ``(folder, filename)`` decks and clean up their metadata.

        ``undo`` names what :meth:`restore_decks` brings the decks back with.
        """
        with self._change(f"Deleted {f'the deck {_display_name(items[0][1])}' if len(items) == 1 else _decks(len(items))}") as operation:
            meta = self._load_metadata()
            deleted: List[Tuple[str, str]] = []
            undo: List[str] = []
            details = _user_facing_metadata(meta)["decks"]
            errors: List[Dict[str, str]] = []
            dirty = False

            for folder, fname in items:
                try:
                    clean_folder, ydk = self._existing(folder, fname)
                    key = _deck_key(clean_folder, ydk)
                    restore_id = self.persistence.delete_deck(ydk, group=clean_folder, details=details.get(key))
                    if restore_id is None:
                        raise FileNotFoundError("Deck not found")
                    undo.append(restore_id)
                    operation.add("gone", deck=key, restore_id=restore_id)
                    if key in meta["decks"]:
                        meta["decks"].pop(key, None)
                        dirty = True
                    deleted.append((clean_folder, ydk))
                except Exception as exc:
                    errors.append({"folder": str(folder), "filename": str(fname), "error": str(exc)})

            if dirty:
                self._tidy_metadata(meta)
            return {"deleted": deleted, "errors": errors, "undo": undo}

    def restore_decks(self, restore_ids: Sequence[str]) -> Dict[str, Any]:
        """Bring deleted decks back exactly as they were: file, folder and details.

        A deck whose name is taken by now is left out and named in ``errors``.
        """
        with self._change(f"Brought back {_decks(len(restore_ids))}") as operation:
            restored: List[Tuple[str, str]] = []
            errors: List[Dict[str, str]] = []
            found: Dict[str, Dict[str, Any]] = {}
            names: set[str] = set()
            for restore_id in dict.fromkeys(restore_ids):
                try:
                    kept = self.persistence.deleted_deck(restore_id)
                    name = same_name(_deck_key(kept["folder"], kept["filename"]))
                    if name in names or self.persistence.deck_name_is_taken(kept["folder"], kept["filename"]):
                        errors.append({"folder": kept["folder"], "filename": kept["filename"],
                                       "error": "A deck with that name exists by now"})
                    else:
                        found[restore_id] = kept
                        names.add(name)
                except (OSError, ValueError) as exc:
                    errors.append({"folder": "", "filename": restore_id, "error": str(exc)})
            if not found:
                return {"restored": restored, "errors": errors}

            # The details first: if they cannot be saved, no deck comes back without them and Undo can be repeated.
            meta = self._load_metadata()
            for kept in found.values():
                meta["decks"][_deck_key(kept["folder"], kept["filename"])] = {**_default_deck_meta(), **kept["details"]}
            try:
                self._save_metadata(meta)
            except OSError as exc:
                reason = f"Notes and tags could not be saved ({exc.strerror or exc}), so the deck was not brought back"
                errors += [{"folder": kept["folder"], "filename": kept["filename"], "error": reason} for kept in found.values()]
                return {"restored": restored, "errors": errors}
            for restore_id, kept in found.items():
                try:
                    restored.append(self.persistence.restore_deck(restore_id))
                    self._is_new(operation, _deck_key(*restored[-1]))
                except (OSError, ValueError) as exc:
                    errors.append({"folder": kept["folder"], "filename": kept["filename"], "error": str(exc)})
            if len(restored) == len(found) and operation.undoes is None:
                self.undo.taken_back(operation, list(found))
            return {"restored": restored, "errors": errors}

    # ------------------------------------------------------------------
    # Per-Deck Metadata Mutators
    # ------------------------------------------------------------------

    def _ensure_deck_meta_entry(
        self,
        meta: Dict[str, Any],
        folder: str,
        filename: str,
    ) -> Tuple[str, Dict[str, Any]]:
        clean_folder, ydk, _ = self.persistence.resolve_deck(filename, folder)
        key = _deck_key(clean_folder, ydk)
        entry = meta["decks"].get(key)
        if entry is None:
            entry = _default_deck_meta()
            meta["decks"][key] = entry
        return key, entry

    def toggle_favorite(self, filename: str, folder: str = "main") -> bool:
        with self._lock:
            entry = self._load_metadata()["decks"].get(_deck_key(*self.persistence.resolve_deck(filename, folder)[:2])) or {}
            new_val = not bool(entry.get("favorite", False))
            self.update_details(filename, folder, {"favorite": new_val})
            return new_val

    def set_cover_card(self, filename: str, card_id: Optional[int], folder: str = "main") -> Optional[int]:
        val = int(card_id) if card_id is not None else None
        self.update_details(filename, folder, {"cover_card_id": val})
        return val

    def set_tags(self, filename: str, tags: Sequence[str], folder: str = "main") -> List[str]:
        self.update_details(filename, folder, {"tags": tags})
        return _normalize_tags(tags)

    def set_notes(self, filename: str, notes: str, folder: str = "main", format_label: Optional[str] = None) -> str:
        cleaned = str(notes or "")
        self.update_details(filename, folder, {"notes": cleaned, **({"format_label": str(format_label).strip()} if format_label is not None else {})})
        return cleaned

    def update_details(self, filename: str, folder: str, changes: Mapping[str, Any],
                       expected: Optional[Mapping[str, Any]] = None) -> None:
        """Change several details of a deck with one save, so the history has one entry for them."""
        unknown = set(changes) - set(_KEPT_DECK_FIELDS)
        if unknown:
            raise ValueError(f"Unknown deck details: {', '.join(sorted(unknown))}")
        with self._lock, self.undo.operation(f"Changed {_display_name(filename)}") as operation:
            meta = copy.deepcopy(self._load_metadata())
            key, entry = self._ensure_deck_meta_entry(meta, folder, filename)
            before = self.details(key)
            check_seen(expected, before)
            entry.update(changes)
            if "tags" in changes:
                entry["tags"] = _normalize_tags(changes["tags"])
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)
            after = self.details(key)
            changed = [name for name in after if after[name] != before[name]]
            if changed:
                operation.add("details", deck=key, before={name: before[name] for name in changed}, after={name: after[name] for name in changed})


deck_library_service = DeckLibraryService(default_persistence)
