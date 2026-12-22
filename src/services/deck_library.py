"""Pure-Python indexed deck catalog & folder metadata service.

Maintains an atomic sidecar index at ``<decks_dir>/.deck_library.json`` so
scanning 200+ ``.ydk`` decks across nested folders completes in <10ms on warm
cache while staying 100% synchronized with filesystem mutations.

Zero UI (NiceGUI) or heavy ML/CV imports so this module runs in lightweight CI.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from src.core import audit_snapshots
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core.models import Deck
from src.core.persistence import (
    RevisionError,
    MAX_DECK_FOLDER_DEPTH,
    PersistenceManager,
    persistence as default_persistence,
)

logger = logging.getLogger(__name__)

SIDECAR_FILENAME = ".deck_library.json"
SIDECAR_VERSION = 1
MAX_SAMPLE_CARD_IDS = 8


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
                if not line.isdigit():
                    continue

                cid = int(line)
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
    }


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


_AUDITED_DECK_FIELDS = tuple(_default_deck_meta().keys())


def _user_facing_metadata(raw: Any) -> Dict[str, Dict[str, Any]]:
    """Project the sidecar onto what users edit (drops the derived index cache)."""
    raw = raw if isinstance(raw, dict) else {}
    folders = raw.get("folders") if isinstance(raw.get("folders"), dict) else {}
    decks = raw.get("decks") if isinstance(raw.get("decks"), dict) else {}
    return {
        "folders": {k: copy.deepcopy(v) for k, v in folders.items()},
        "decks": {
            k: {f: copy.deepcopy(v.get(f)) for f in _AUDITED_DECK_FIELDS if f in v}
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
            new_value = new_map[key]
            old_value = old_map.get(key)
            if old_value is None:
                # A new key starts from the defaults, so only real edits show up.
                old_value = ({f: defaults.get(f) for f in new_value} if section == "decks"
                             else {f: None for f in new_value})
            if old_value == new_value:
                continue
            audit_snapshots.record_document_change(
                entity_type, key, old_value, new_value, depth=1, action="update",
                summary=f"Updated {'deck details' if section == 'decks' else 'folder style'} of {key}",
            )


class DeckLibraryService:
    """Indexed deck catalog, nested folder tree, and atomic metadata manager."""

    def __init__(self, persistence_manager: Optional[PersistenceManager] = None):
        self.persistence: PersistenceManager = persistence_manager or default_persistence
        self._lock = threading.RLock()
        self._meta_cache: Optional[Dict[str, Any]] = None
        self._meta_stat: Optional[Tuple[int, int]] = None  # (mtime_ns, size)

    @property
    def sidecar_path(self) -> str:
        return os.path.join(self.persistence.decks_dir, SIDECAR_FILENAME)

    def _load_metadata(self) -> Dict[str, Any]:
        """Load ``.deck_library.json`` using an mtime-validated in-memory cache."""
        path = self.sidecar_path
        try:
            st = os.stat(path)
            stat_key = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._meta_cache = _empty_metadata()
            self._meta_stat = None
            return self._meta_cache

        if self._meta_cache is not None and self._meta_stat == stat_key:
            return self._meta_cache

        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("Sidecar root must be a JSON object")
            folders = raw.get("folders") if isinstance(raw.get("folders"), dict) else {}
            decks = raw.get("decks") if isinstance(raw.get("decks"), dict) else {}
            data = {
                "version": SIDECAR_VERSION,
                "folders": folders,
                "decks": decks,
            }
            self._meta_cache = data
            self._meta_stat = stat_key
            return data
        except Exception as exc:
            logger.warning("Corrupt deck library metadata at %s (%s); resetting index", path, exc)
            self._meta_cache = _empty_metadata()
            self._meta_stat = None
            return self._meta_cache

    def _save_metadata(self, data: Dict[str, Any]) -> None:
        """Atomically persist ``.deck_library.json`` via temp file + ``os.replace``."""
        path = self.sidecar_path
        with lock_for(path):
            before = _user_facing_metadata(audit_snapshots.read_json_document(path))
            self.persistence._atomic_write_text(
                path,
                lambda f: json.dump(data, f, separators=(",", ":"), ensure_ascii=False),
            )
            _record_metadata_changes(before, _user_facing_metadata(data))
        try:
            st = os.stat(path)
            self._meta_stat = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._meta_stat = None
        self._meta_cache = data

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
            meta = self._load_metadata()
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
                    )
                )

            # Prune stale cache-only entries for deleted files (keep nothing orphaned)
            stale_keys = [k for k in decks_meta.keys() if k not in live_keys]
            if stale_keys:
                for k in stale_keys:
                    decks_meta.pop(k, None)
                dirty = True

            if dirty and os.path.isdir(self.persistence.decks_dir):
                self._save_metadata(meta)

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
            meta = self._load_metadata()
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
    ) -> str:
        with self._lock:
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
    ) -> Dict[str, str]:
        with self._lock:
            clean_path = self.persistence.normalize_deck_group(path)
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
            return style

    def rename_folder(self, old_path: str, new_path: str) -> str:
        with self._lock:
            clean_old = self.persistence.normalize_deck_group(old_path)
            clean_new = self.persistence.rename_deck_group(clean_old, new_path)

            meta = self._load_metadata()
            old_prefix = clean_old + "/"

            # Remap folder metadata (exact + descendants)
            new_folders: Dict[str, Dict[str, Any]] = {}
            for f_key, f_val in meta["folders"].items():
                if f_key == clean_old:
                    new_folders[clean_new] = f_val
                elif f_key.startswith(old_prefix):
                    remapped = clean_new + f_key[len(clean_old):]
                    new_folders[remapped] = f_val
                else:
                    new_folders[f_key] = f_val
            meta["folders"] = new_folders

            # Remap deck metadata (direct + descendants)
            new_decks: Dict[str, Dict[str, Any]] = {}
            for d_key, d_val in meta["decks"].items():
                if d_key.startswith(old_prefix):
                    remapped = clean_new + d_key[len(clean_old):]
                    new_decks[remapped] = d_val
                else:
                    new_decks[d_key] = d_val
            meta["decks"] = new_decks

            self._save_metadata(meta)
            return clean_new

    def delete_folder(
        self,
        path: str,
        mode: str = "move_to_main",
    ) -> List[Tuple[str, str, str]]:
        with self._lock:
            clean_path = self.persistence.normalize_deck_group(path)
            moved = self.persistence.delete_deck_group(clean_path, mode=mode)

            meta = self._load_metadata()
            prefix = clean_path + "/"

            # Remove folder & descendant folder styles
            meta["folders"] = {
                k: v
                for k, v in meta["folders"].items()
                if k != clean_path and not k.startswith(prefix)
            }

            if mode == "move_to_main":
                for old_grp, old_fname, new_fname in moved:
                    old_key = _deck_key(old_grp, old_fname)
                    new_key = _deck_key("main", new_fname)
                    if old_key in meta["decks"]:
                        meta["decks"][new_key] = meta["decks"].pop(old_key)

            # Remove any remaining deck keys under the deleted subtree
            meta["decks"] = {
                k: v for k, v in meta["decks"].items() if not k.startswith(prefix)
            }

            if os.path.isdir(self.persistence.decks_dir):
                self._save_metadata(meta)
            return moved

    def rename_deck(
        self,
        old_filename: str,
        new_filename: str,
        folder: str = "main",
    ) -> str:
        with self._lock:
            clean_folder = self.persistence.normalize_deck_group(folder)
            old_ydk = _ensure_ydk(old_filename)
            new_ydk = _ensure_ydk(new_filename)
            renamed = self.persistence.rename_deck(old_ydk, new_ydk, group=clean_folder)

            meta = self._load_metadata()
            old_key = _deck_key(clean_folder, old_ydk)
            new_key = _deck_key(clean_folder, renamed)
            if old_key != new_key and old_key in meta["decks"]:
                meta["decks"][new_key] = meta["decks"].pop(old_key)
                self._save_metadata(meta)
            return renamed

    def duplicate_deck(
        self,
        filename: str,
        new_filename: Optional[str] = None,
        folder: str = "main",
        target_folder: Optional[str] = None,
    ) -> str:
        with self._lock:
            clean_folder = self.persistence.normalize_deck_group(folder)
            clean_target = self.persistence.normalize_deck_group(
                target_folder if target_folder is not None else clean_folder
            )
            src_ydk = _ensure_ydk(filename)
            dst_arg = _ensure_ydk(new_filename) if new_filename is not None else None
            created = self.persistence.duplicate_deck(
                src_ydk,
                new_filename=dst_arg,
                group=clean_folder,
                target_group=clean_target,
            )

            meta = self._load_metadata()
            src_key = _deck_key(clean_folder, src_ydk)
            dst_key = _deck_key(clean_target, created)
            src_meta = meta["decks"].get(src_key)
            if src_meta:
                cloned = copy.deepcopy(src_meta)
                cloned["favorite"] = False
                cloned.pop("cache", None)
                meta["decks"][dst_key] = cloned
                self._save_metadata(meta)
            return created

    def move_deck(
        self,
        filename: str,
        source_folder: str,
        destination_folder: str,
    ) -> None:
        with self._lock:
            clean_src = self.persistence.normalize_deck_group(source_folder)
            clean_dst = self.persistence.normalize_deck_group(destination_folder)
            ydk = _ensure_ydk(filename)
            self.persistence.move_deck(ydk, clean_src, clean_dst)

            meta = self._load_metadata()
            old_key = _deck_key(clean_src, ydk)
            new_key = _deck_key(clean_dst, ydk)
            if old_key in meta["decks"]:
                meta["decks"][new_key] = meta["decks"].pop(old_key)
                self._save_metadata(meta)

    def bulk_move_decks(
        self,
        items: Sequence[Tuple[str, str]],
        destination_folder: str,
    ) -> Dict[str, Any]:
        """Move multiple ``(source_folder, filename)`` decks into ``destination_folder``."""
        with self._lock:
            clean_dst = self.persistence.normalize_deck_group(destination_folder)
            meta = self._load_metadata()
            moved: List[Tuple[str, str]] = []
            errors: List[Dict[str, str]] = []
            dirty = False

            for src_folder, fname in items:
                try:
                    clean_src = self.persistence.normalize_deck_group(src_folder)
                    ydk = _ensure_ydk(fname)
                    self.persistence.move_deck(ydk, clean_src, clean_dst)
                    old_key = _deck_key(clean_src, ydk)
                    new_key = _deck_key(clean_dst, ydk)
                    if old_key in meta["decks"]:
                        meta["decks"][new_key] = meta["decks"].pop(old_key)
                        dirty = True
                    moved.append((clean_dst, ydk))
                except Exception as exc:
                    errors.append({"folder": str(src_folder), "filename": str(fname), "error": str(exc)})

            if dirty:
                self._save_metadata(meta)
            return {"moved": moved, "errors": errors}

    def bulk_delete_decks(
        self,
        items: Sequence[Tuple[str, str]],
    ) -> Dict[str, Any]:
        """Delete multiple ``(folder, filename)`` decks and clean up their metadata.

        ``undo`` names the history entries :meth:`restore_decks` brings the decks back from.
        """
        with self._lock:
            meta = self._load_metadata()
            deleted: List[Tuple[str, str]] = []
            undo: List[str] = []
            errors: List[Dict[str, str]] = []
            dirty = False

            for folder, fname in items:
                try:
                    clean_folder = self.persistence.normalize_deck_group(folder)
                    ydk = _ensure_ydk(fname)
                    key = _deck_key(clean_folder, ydk)
                    known = meta["decks"].get(key) or {}
                    entry = self.persistence.delete_deck(
                        ydk, group=clean_folder,
                        details={field: known[field] for field in _AUDITED_DECK_FIELDS if field in known})
                    if entry and not entry.get("pending"):
                        undo.append(entry["id"])
                    if key in meta["decks"]:
                        meta["decks"].pop(key, None)
                        dirty = True
                    deleted.append((clean_folder, ydk))
                except Exception as exc:
                    errors.append({"folder": str(folder), "filename": str(fname), "error": str(exc)})

            if dirty and os.path.isdir(self.persistence.decks_dir):
                self._save_metadata(meta)
            return {"deleted": deleted, "errors": errors, "undo": undo}

    def restore_decks(self, entry_ids: Sequence[str]) -> Dict[str, Any]:
        """Bring deleted decks back from their history entries: cards, folder and details.

        A deck whose name is taken by now is left out and named in ``errors``.
        """
        with self._lock:
            meta = copy.deepcopy(self._load_metadata())
            restored: List[Tuple[str, str]] = []
            errors: List[Dict[str, str]] = []
            for entry_id in dict.fromkeys(entry_ids):
                entry = audit.get(entry_id) or {}
                saved = entry.get("metadata") or {}
                cards = entry.get("before")
                if (entry.get("entity_type"), entry.get("action")) != ("deck", "delete") or not cards or "filename" not in saved:
                    errors.append({"folder": "", "filename": entry_id, "error": "Not a deck that can be brought back"})
                    continue
                folder, filename = saved["folder"], saved["filename"]
                try:
                    # only where no file is: a new deck of that name must not be overwritten
                    self.persistence.save_deck(Deck(name=filename[:-4], **cards), filename, folder, expected=[None])
                except RevisionError:
                    errors.append({"folder": folder, "filename": filename, "error": "A deck with that name exists by now"})
                    continue
                except (OSError, ValueError) as exc:
                    errors.append({"folder": folder, "filename": filename, "error": str(exc)})
                    continue
                if saved.get("details"):
                    meta["decks"][_deck_key(folder, filename)] = {**_default_deck_meta(), **saved["details"]}
                restored.append((folder, filename))
            if restored:
                self._save_metadata(meta)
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
        clean_folder = self.persistence.normalize_deck_group(folder)
        ydk = self.persistence._sanitize_deck_filename(_ensure_ydk(filename))
        key = _deck_key(clean_folder, ydk)
        entry = meta["decks"].get(key)
        if entry is None:
            entry = _default_deck_meta()
            meta["decks"][key] = entry
        return key, entry

    def toggle_favorite(self, filename: str, folder: str = "main") -> bool:
        with self._lock:
            meta = self._load_metadata()
            _, entry = self._ensure_deck_meta_entry(meta, folder, filename)
            new_val = not bool(entry.get("favorite", False))
            entry["favorite"] = new_val
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)
            return new_val

    def set_cover_card(
        self,
        filename: str,
        card_id: Optional[int],
        folder: str = "main",
    ) -> Optional[int]:
        with self._lock:
            meta = self._load_metadata()
            _, entry = self._ensure_deck_meta_entry(meta, folder, filename)
            val = int(card_id) if card_id is not None else None
            entry["cover_card_id"] = val
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)
            return val

    def set_tags(
        self,
        filename: str,
        tags: Sequence[str],
        folder: str = "main",
    ) -> List[str]:
        with self._lock:
            meta = self._load_metadata()
            _, entry = self._ensure_deck_meta_entry(meta, folder, filename)
            cleaned = _normalize_tags(tags)
            entry["tags"] = cleaned
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)
            return cleaned

    def set_notes(
        self,
        filename: str,
        notes: str,
        folder: str = "main",
        format_label: Optional[str] = None,
    ) -> str:
        with self._lock:
            meta = self._load_metadata()
            _, entry = self._ensure_deck_meta_entry(meta, folder, filename)
            cleaned_notes = str(notes or "")
            entry["notes"] = cleaned_notes
            if format_label is not None:
                entry["format_label"] = str(format_label).strip()
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)
            return cleaned_notes

    def update_details(self, filename: str, folder: str, changes: Mapping[str, Any]) -> None:
        """Change several details of a deck with one save, so the history has one entry for them."""
        unknown = set(changes) - set(_AUDITED_DECK_FIELDS)
        if unknown:
            raise ValueError(f"Unknown deck details: {', '.join(sorted(unknown))}")
        with self._lock:
            meta = copy.deepcopy(self._load_metadata())
            _, entry = self._ensure_deck_meta_entry(meta, folder, filename)
            entry.update(changes)
            if "tags" in changes:
                entry["tags"] = _normalize_tags(changes["tags"])
            os.makedirs(self.persistence.decks_dir, exist_ok=True)
            self._save_metadata(meta)


deck_library_service = DeckLibraryService(default_persistence)
