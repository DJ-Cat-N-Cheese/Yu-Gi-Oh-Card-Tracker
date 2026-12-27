"""One account's own data as one file, and back (multi-user; docs/MultiUser.md, docs/Backup.md).

A personal backup holds what is the account's own: collections with their storages and storage pictures, decks, the
ledger (purchases, sales, sealed products, openings), imports in progress, the undo logs, preferences, collection
values, own card scans. Never shared data (card databases, pictures, prices, indexes, scanner models), never credentials (accounts, sessions, keys, config.json). Never the history: it
only grows, and a restore must not take entries away (``audit/``); nor the log of operations under way.

Another account's data folder (``data/users/<id>/``) is its own entirely. The taken-over account keeps ``data/``,
which holds shared data as well: its backup takes the personal paths below only.

Restoring writes only into the requesting account's own folder, whatever account the backup came from; every name in
the file is checked before anything is written (relative, no ``..``, no links, one of the personal paths), the current
state is saved first (``<account>/backups/before-restore-*.zip``), and the restored files are swapped in folder by
folder once all are unpacked.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import posixpath
import shutil
import stat
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.core import user_scope
from src.core.file_locks import lock_across_processes

FORMAT = "openyugi-personal-backup"
VERSION = 1
MANIFEST = "manifest.json"
# What is personal in the taken-over account's data/ (folders end with "/").
OWNER_PATHS = ("collections/", "decks/", "ledger/", "purchases/", "imports/", "changelogs/", "scans/cards/",
               "preferences.json", "ui_state.json", "prices/collection_totals.json")
# In another account's folder: everything is its own, but these are made again or local to this server (camera pictures
# of the scanner wait only until they are read).
NOT_IN_BACKUP = ("backups/", "audit/", "operations/", "scan_frames/")
# What a backup holds. The routine backup is what the owner keeps by hand (docs/Deployment-Proxmox.md): collections with
# their storages and storage pictures, and decks; everything else of the account's own data only in a full backup.
PARTS = {"routine": ("collections/", "decks/"), "full": None}
MAX_FILES = 200_000
MAX_BYTES = 4 * 1024 ** 3  # unpacked


class PersonalBackupError(ValueError):
    """The file cannot be restored; the message says why."""


def _allowed(rel: str, owner: bool) -> bool:
    if owner:
        return any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in OWNER_PATHS)
    return not any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in NOT_IN_BACKUP)


def _files(root: str, owner: bool) -> Iterable[Tuple[str, str]]:
    """(name in the backup, path) of every personal file, never following links. In the taken-over account's data/ only
    the personal paths are walked (not the thousands of shared pictures)."""
    starts = [os.path.join(root, *p.rstrip("/").split("/")) for p in OWNER_PATHS] if owner else [root]
    for start in starts:
        if os.path.isfile(start) and not os.path.islink(start):
            rel = os.path.relpath(start, root).replace(os.sep, "/")
            if _allowed(rel, owner):
                yield rel, start
            continue
        yield from _walk(root, start, owner)


def _walk(root: str, start: str, owner: bool) -> Iterable[Tuple[str, str]]:
    for folder, dirs, names in os.walk(start, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(folder, d)) and d != ".locks")
        for name in sorted(names):
            path = os.path.join(folder, name)
            if os.path.islink(path) or not os.path.isfile(path) or name.endswith(".lock"):
                continue
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if not rel.endswith(".tmp") and _allowed(rel, owner):
                yield rel, path


def _in_part(rel: str, parts: str) -> bool:
    if parts not in PARTS:
        raise PersonalBackupError(f"A backup holds one of: {', '.join(PARTS)}")
    wanted = PARTS[parts]
    return wanted is None or any(rel.startswith(prefix) for prefix in wanted)


def export(user_id: Optional[str], username: str, target: Any, parts: str = "full") -> Dict[str, Any]:
    """Write the account's personal backup to ``target`` (a path or a binary file); returns its manifest. ``parts``:
    ``routine`` (collections with storages, decks) or ``full`` (all of the account's own data)."""
    root, owner = user_scope.user_root(user_id), user_id in (None, user_scope.owner_id())
    files: Dict[str, str] = {}
    _in_part("", parts)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as bundle:
        for rel, path in _files(root, owner):
            if not _in_part(rel, parts):
                continue
            digest = hashlib.sha256()
            with open(path, "rb") as handle, bundle.open(rel, "w", force_zip64=True) as out:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
                    out.write(chunk)
            files[rel] = digest.hexdigest()
        manifest = {"format": FORMAT, "version": VERSION, "account_id": user_id or user_scope.owner_id(), "username": username,
                    "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "parts": parts, "files": files}
        bundle.writestr(MANIFEST, json.dumps(manifest, indent=1))
    return manifest


def check(source: Any, user_id: Optional[str]) -> Dict[str, Any]:
    """What restoring ``source`` into the account would write. Raises ``PersonalBackupError`` for anything wrong."""
    owner = user_id in (None, user_scope.owner_id())
    try:
        bundle = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as error:
        raise PersonalBackupError("This is not a personal backup of OpenYuGi") from error
    with bundle:
        try:
            manifest = json.loads(bundle.read(MANIFEST))
        except (KeyError, ValueError) as error:
            raise PersonalBackupError("The backup has no readable manifest") from error
        if manifest.get("format") != FORMAT or manifest.get("version") != VERSION or not isinstance(manifest.get("files"), dict):
            raise PersonalBackupError("This is not a personal backup of this version")
        infos = [info for info in bundle.infolist() if info.filename != MANIFEST]
        if len(infos) > MAX_FILES or sum(info.file_size for info in infos) > MAX_BYTES:
            raise PersonalBackupError("The backup is too large")
        names = set()
        for info in infos:
            name = info.filename
            clean = posixpath.normpath(name)
            mode = (info.external_attr >> 16) & 0o170000
            if (name != clean or name.startswith("/") or "\\" in name or clean.startswith("..") or ":" in name.split("/")[0]
                    or info.is_dir() or mode == stat.S_IFLNK):
                raise PersonalBackupError(f"The backup holds a name that is not allowed: {name!r}")
            if not _allowed(name, owner):
                raise PersonalBackupError(f"The backup holds something that is not personal data: {name!r}")
            if manifest["files"].get(name) is None:
                raise PersonalBackupError(f"The backup's manifest does not name {name!r}")
            names.add(name)
        if names != set(manifest["files"]):
            raise PersonalBackupError("The backup does not hold every file its manifest names")
        tops = sorted({name.split("/", 1)[0] + ("/" if "/" in name else "") for name in names})
        return {"account_id": manifest.get("account_id"), "username": manifest.get("username"), "created_at": manifest.get("created_at"),
                "kind": manifest.get("parts", "full"),
                "files": len(names), "bytes": sum(info.file_size for info in infos), "parts": tops,
                "collections": sorted(n.split("/", 1)[1] for n in names if n.startswith("collections/") and n.count("/") == 1 and n.endswith(".json")),
                "decks": sum(1 for n in names if n.startswith("decks/") and n.endswith(".ydk"))}


def _selected(names: Iterable[str], only: Optional[List[str]]) -> List[str]:
    """The backup's files that ``only`` names: files (``collections/Main.json``) or folders (``decks/``)."""
    names = list(names)
    if only is None:
        return names
    chosen = [name for name in names if any(name == one or (one.endswith("/") and name.startswith(one)) for one in only)]
    missing = [one for one in only if not any(name == one or (one.endswith("/") and name.startswith(one)) for name in names)]
    if missing:
        raise PersonalBackupError(f"The backup does not hold {', '.join(missing)}")
    return chosen


def restore(source: Any, user_id: Optional[str], username: str, only: Optional[List[str]] = None) -> Dict[str, Any]:
    """Replace the account's personal data with the backup's. The current state is saved first. ``only``: just these files
    or folders of the backup (a deleted or damaged collection); everything else stays as it is. A routine backup replaces
    only its own parts (collections and decks)."""
    plan = check(source, user_id)
    root = user_scope.user_root(user_id)
    os.makedirs(root, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    with lock_across_processes(os.path.join(root, ".personal-restore")):
        backups = os.path.join(root, "backups") if user_id not in (None, user_scope.owner_id()) else os.path.join(root, "backups", "personal")
        os.makedirs(backups, exist_ok=True)
        before = os.path.join(backups, f"before-restore-{stamp}.zip")
        export(user_id, username, before)
        staging = os.path.join(root, f".restore-{stamp}")
        os.makedirs(staging)
        try:
            with zipfile.ZipFile(source) as bundle:
                manifest = json.loads(bundle.read(MANIFEST))
                chosen = _selected(manifest["files"], only)
                for name in chosen:
                    digest = manifest["files"][name]
                    target = os.path.join(staging, *name.split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    sha = hashlib.sha256()
                    with bundle.open(name) as data, open(target, "wb") as out:
                        for chunk in iter(lambda: data.read(1024 * 1024), b""):
                            sha.update(chunk)
                            out.write(chunk)
                    if sha.hexdigest() != digest:
                        raise PersonalBackupError(f"{name} is damaged in the backup")
            owner = user_id in (None, user_scope.owner_id())
            if only is not None:
                replaced = _swap_files(root, staging, chosen, stamp)
            elif manifest.get("parts", "full") != "full":
                replaced = _swap_files(root, staging, list(PARTS[manifest["parts"]]), stamp, whole=True)
            else:
                replaced = _swap_in(root, staging, owner, stamp)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    user_scope.forget_root(root, before=_stop_workers)  # this account's services read the restored files anew; the others go on
    return {**plan, "replaced": replaced, "saved_before": os.path.relpath(before, root)}


def _stop_workers(instance: Any) -> None:
    """A scan session that goes stops its worker, so that none reads pictures of a folder another session now has."""
    from src.services.scan_session import ScanSession

    if isinstance(instance, ScanSession):
        instance.stop()


def _swap_in(root: str, staging: str, owner: bool, stamp: str) -> List[str]:
    """Every personal part goes: the restored one takes its place, or none if the backup has none."""
    parts = [p for p in OWNER_PATHS] if owner else sorted(
        {name if os.path.isfile(os.path.join(root, name)) else name + "/" for name in os.listdir(root)
         if not name.startswith(".") and not any(name + "/" == p or name == p for p in NOT_IN_BACKUP)}
        | {name if os.path.isfile(os.path.join(staging, name)) else name + "/" for name in os.listdir(staging)})
    replaced = []
    for part in parts:
        rel = part.rstrip("/")
        current, restored = os.path.join(root, *rel.split("/")), os.path.join(staging, *rel.split("/"))
        old = f"{current}.before-restore-{stamp}"
        if os.path.lexists(current):
            os.replace(current, old)
        if os.path.lexists(restored):
            os.makedirs(os.path.dirname(current), exist_ok=True)
            os.replace(restored, current)
            replaced.append(part)
        if os.path.lexists(old):
            shutil.rmtree(old) if os.path.isdir(old) and not os.path.islink(old) else os.remove(old)
    return replaced


def _swap_files(root: str, staging: str, names: List[str], stamp: str, whole: bool = False) -> List[str]:
    """Only these files (or, ``whole``, these folders as a whole) are replaced; the rest of the account stays."""
    replaced = []
    for name in names:
        rel = name.rstrip("/")
        current, restored = os.path.join(root, *rel.split("/")), os.path.join(staging, *rel.split("/"))
        if not whole and not os.path.lexists(restored):
            continue
        old = f"{current}.before-restore-{stamp}"
        if os.path.lexists(current):
            os.replace(current, old)
        if os.path.lexists(restored):
            os.makedirs(os.path.dirname(current), exist_ok=True)
            os.replace(restored, current)
            replaced.append(name)
        if os.path.lexists(old):
            shutil.rmtree(old) if os.path.isdir(old) and not os.path.islink(old) else os.remove(old)
    return replaced


ALL_FORMAT = "openyugi-all-accounts-backup"


def export_all(accounts: Iterable[Tuple[Optional[str], str]], target: Any, parts: str = "full",
               with_sign_in: bool = False) -> Dict[str, Any]:
    """Every account's personal backup in one file (``accounts/<id>.zip``), for administrators. ``with_sign_in``: also the
    accounts, keys and invitations (hashes of passwords and keys, never the passwords or keys), kept apart under ``sign-in/``."""
    import tempfile

    listed = []
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED, allowZip64=True) as bundle:
        for user_id, username in accounts:
            fd, path = tempfile.mkstemp(prefix=".openyugi-account-", suffix=".zip")
            os.close(fd)
            try:
                manifest = export(user_id, username, path, parts)
                bundle.write(path, f"accounts/{manifest['account_id']}.zip")
            finally:
                os.remove(path)
            listed.append({"account_id": manifest["account_id"], "username": username, "files": len(manifest["files"])})
        if with_sign_in:
            from src.services import auth_middleware
            from src.services.invitations import invitations
            from src.services.users import user_store

            for path in (user_store.path, invitations.path, auth_middleware.api_key_service.path):
                if os.path.exists(path):
                    bundle.write(path, f"sign-in/{os.path.basename(path)}")
        summary = {"format": ALL_FORMAT, "version": VERSION, "parts": parts, "with_sign_in": with_sign_in,
                   "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "accounts": listed}
        bundle.writestr(MANIFEST, json.dumps(summary, indent=1))
    return summary


def to_bytes(user_id: Optional[str], username: str) -> bytes:
    out = io.BytesIO()
    export(user_id, username, out)
    return out.getvalue()
