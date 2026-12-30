"""Versioned backup bundles: export, verify, dry-run and restore a whole instance (#572).

A bundle is a zip of everything under ``data/`` except secrets and local-only files,
plus ``manifest.json`` (format version, app version, file list with size and sha256,
counts per entity). Files are streamed in 1 MiB chunks in both directions, so a
2 GB image cache never sits in memory.

Restore never changes anything until the whole bundle has been verified. ``replace``
extracts into a staging folder next to ``data/``, checks every hash again, moves local
secrets (and the image cache, if the bundle has none) across, then swaps the folders:
the previous ``data/`` stays as ``data.pre-restore-<time>/`` (the pre-restore backup).
``merge`` only adds files that do not exist locally and reports differing ones.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import re
import tempfile
import time
import unicodedata
import zipfile
import zlib
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from itertools import chain
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from src.core import data_swap, waiting_restore, work_done
from src.core.file_locks import lock_for
from src.core.persistence import exclusive_files
from src.core.process_lock import LockTimeout, catalog_lock_file, lock_if_possible, one_turn, process_lock
from src.services import exchange_rates

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
DATA_PREFIX = "data/"
CHUNK = 1024 * 1024
STAGING_PREFIX = ".openyugi-backup-"
STAGING_KEPT_SECONDS = 24 * 3600
STAGING_GONE = "Files of the backup were removed while it was being made, so there is none; try again"
BACKUPS_DIR_NAME = "backups"

# Never in a bundle, never overwritten by a restore: secrets and machine-local state.
SECRET_NAMES = frozenset({".storage_secret", "api_keys.json", ".api_keys.json.lock", "config.json"})
# sources: the last downloads of public files, fetched again when missing. Collected prices do travel.
LOCAL_ONLY_DIRS = frozenset({".nicegui", BACKUPS_DIR_NAME, "sources", "scan_frames", "idempotency"})
# The overlay's safety copy (#591) is rebuilt from overlay.json after a restore; signed-in
# browsers belong to this instance (matched by path: a collection may be called "sessions").
LOCAL_ONLY_FILES = frozenset({"db/overlay.last-good.json", "db/overlay.last-good.info.json", "sessions.json", waiting_restore.NAME_FILE})
# Only while own card changes are missing in overlay.json: the good copy that has them, under a name that earlier versions
# accept too. A restore makes the safety copy of it again, so the question what to do is asked there as well.
OVERLAY_QUESTION = "db/overlay.missing.json"
LOCAL_ONLY_TREES = ("db/pre_overlay/", "models/second_look/")  # and 1.6 GB that can be downloaded again
FORMER_OVERLAY = re.compile(r"db/overlay\.last-good-[0-9-]{22}(?:-external)?\.json")
# ...except the migration reports kept there: the review list of possible deletions travels.
MIGRATION_REPORT = re.compile(r"db/pre_overlay/migration_report_[a-z0-9]{1,8}\.json")
IMAGE_CACHE_DIR = "images"
# Which address and set each set picture is from. It lies in a folder that stays here, and earlier versions refuse a bundle
# with a file of that folder, so it travels under another name, beside the pictures.
PICTURES_OF_SETS, SET_PICTURES = "sets/", "sources/set_pictures.json"
SET_PICTURES_NAME = "sets/pictures.json"
# Written while prices are collected and gone a moment later. Left out when exporting, accepted when restoring.
UNFINISHED_PRICES = "prices/raw/tcgplayer.partial.json.gz"
# Recorded price days cannot be fetched again: a restore adds them to those of the bundle.
PRICE_SERIES = "prices/series/"  # the same by product; the only place of days whose daily file was removed
PRICE_DAYS, PRICE_RATES, SOURCE_STATUS = "prices/raw/", "prices/rates.json", "sources/status.json"
RATES_BY_HAND = "prices/rates-by-hand.json"
# Nobody can calculate or state these again either: a restore joins both versions.
TOTALS, STATED_LINKS = "prices/collection_totals.json", "prices/recorded_links.json"
FETCHED_DAYS = "prices/archive.json"  # which days came from an archive, so that nobody misses those between them
JOINED = (TOTALS, STATED_LINKS, FETCHED_DAYS)
# Left out of bundles: the app builds them from the recorded days and the product lists.
REBUILT = frozenset({"prices/product_links.json.gz", "prices/links.json.gz", "prices/current.json.gz", "prices/values_state.json"})
PRODUCT_LISTS = tuple(f"sources/{name}.json.gz" for name in ("cardmarket_singles", "cardmarket_sealed", "tcgplayer_products"))
# The photos of the cards that wait for a look: private (``src/services/review_frames.py``), each called like its card.
REVIEW_QUEUE, REVIEW_PHOTOS = "review_queue.json", "review_queue.json.frames"
SCAN_SESSION, SCAN_PICTURES = "scans/session.json", "scan_frames"
# Moved from the old data/ into the restored one: secrets and local-only folders.
CARRY_OVER = (".storage_secret", "sessions.json", "api_keys.json", ".api_keys.json.lock", ".nicegui", BACKUPS_DIR_NAME,
              "models/second_look")

# Bundle format migrations: {from_version: fn(staging_dir, manifest)} upgrades an older
# bundle's files to the next version after extraction. Empty while FORMAT_VERSION == 1.
MIGRATIONS: Dict[int, Callable[[str, Dict[str, Any]], None]] = {}


class BackupError(Exception):
    """The bundle is invalid or the operation cannot run; nothing was changed."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _precise_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")


def _unique_path(base: str) -> str:
    """``base``, or ``base-1``, ``base-2``... when it exists."""
    candidate, counter = base, 0
    while os.path.lexists(candidate):
        counter += 1
        candidate = f"{base}-{counter}"
    return candidate


def app_version() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             timeout=5, check=False, cwd=os.path.dirname(os.path.dirname(os.path.dirname(
                                 os.path.abspath(__file__)))))
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def path_key(rel: str) -> str:
    """How a case-insensitive, normalising disk (the macOS default) sees ``rel``:
    ``API_KEYS.json`` and ``api_keys.json`` are the same file there."""
    return unicodedata.normalize("NFC", rel).casefold()


def is_excluded(rel: str, include_images: bool = True) -> bool:
    """Whether ``rel`` (a path relative to data/, with ``/``) stays out of bundles.

    Compared case-insensitively, so ``.STORAGE_SECRET`` can never reach a Mac's
    ``.storage_secret`` through a bundle."""
    rel = path_key(rel)
    parts = rel.split("/")
    if any(part in SECRET_NAMES for part in parts):
        return True
    if parts[0] in LOCAL_ONLY_DIRS or any(part == ".nicegui" for part in parts):
        return True
    if rel in LOCAL_ONLY_FILES or FORMER_OVERLAY.fullmatch(rel):
        return True
    if any(rel.startswith(tree) for tree in LOCAL_ONLY_TREES) and not MIGRATION_REPORT.fullmatch(rel):
        return True
    if parts[-1].endswith(".tmp") or parts[0].startswith(data_swap.INNER):
        return True
    if not include_images and parts[0] == IMAGE_CACHE_DIR:
        return True
    return False


def _open_photos(data_dir: str) -> Set[str]:
    """The photos of the scanned cards that nobody has decided about yet. A photo shows the surroundings too, so no
    other one leaves this computer, nor does any while the queue cannot be read."""
    try:
        with open(os.path.join(data_dir, REVIEW_QUEUE), "rb") as handle:
            return _photos_of(handle.read())
    except OSError:
        return set()


def _photos_of(queue: bytes) -> Set[str]:
    try:
        document = json.loads(queue)
        cards = document["items"] if isinstance(document, dict) else document
        return {f"{card['id']}.jpg" for card in cards if card.get("status", "pending") == "pending" or (
            card["status"] == "resolved" and not (card.get("resolution") or {}).get("committed"))}
    except (ValueError, KeyError, TypeError, AttributeError):
        return set()


def iter_data_files(data_dir: str, include_images: bool = True) -> Iterable[Tuple[str, str]]:
    """``(relative path, absolute path)`` of every regular file that belongs in a bundle."""
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel_root = os.path.relpath(root, data_dir).replace(os.sep, "/")
        rel_root = "" if rel_root == "." else rel_root + "/"
        dirs[:] = [d for d in dirs if (path_key(rel_root + d + "/") in LOCAL_ONLY_TREES
                                       or not is_excluded(rel_root + d + "/x", include_images))
                   and not os.path.islink(os.path.join(root, d))]
        if path_key(rel_root) == f"{REVIEW_PHOTOS}/":
            files = sorted(_open_photos(data_dir).intersection(files))
        for name in sorted(files):
            path = os.path.join(root, name)
            rel = rel_root + name
            if (os.path.islink(path) or not os.path.isfile(path) or is_excluded(rel, include_images)
                    or name.endswith((".part", ".lock")) or path_key(rel) in (UNFINISHED_PRICES, OVERLAY_QUESTION, SET_PICTURES_NAME)):
                continue
            yield rel, path
    known = _place(data_dir, SET_PICTURES_NAME)
    if os.path.isfile(known) and not os.path.islink(known):
        yield SET_PICTURES_NAME, known


def _place(folder: str, rel: str) -> str:
    """Where a file of a bundle belongs."""
    return os.path.join(folder, *(SET_PICTURES if rel == SET_PICTURES_NAME else rel).split("/"))


def is_rebuilt(rel: str, data_dir: str) -> bool:
    """Whether the app can make this file again. A month of the price series cannot be made again once one of its
    daily files was removed; ``thinned.json`` says so."""
    if rel.startswith(PRICE_SERIES):
        return not os.path.exists(os.path.join(data_dir, *rel.split("/")[:-1], "thinned.json"))
    return rel in REBUILT


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _count_lines(path: str) -> int:
    with open(path, "rb") as handle:
        return sum(1 for line in handle if line.strip())


def entity_counts(files: Dict[str, str]) -> Dict[str, int]:
    """Counts per entity for the manifest and the verification report.

    ``files`` maps relative path to absolute path of the files to count.
    """
    counts = {"collections": 0, "collection_cards": 0, "collection_quantity": 0, "storage_images": 0,
              "decks": 0, "audit_entries": 0, "legacy_changelog_lines": 0, "card_databases": 0,
              "price_files": 0, "banlists": 0, "card_images": 0, "set_images": 0,
              "ledger_operations": 0, "files": len(files)}
    for rel, path in files.items():
        top = rel.split("/", 1)[0]
        if top == "collections" and rel.count("/") == 1 and rel.endswith((".json", ".yaml", ".yml")):
            counts["collections"] += 1
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    doc = json.load(handle)
                cards = doc.get("cards", []) if isinstance(doc, dict) else []
                counts["collection_cards"] += len(cards)
                counts["collection_quantity"] += sum(
                    int(entry.get("quantity") or 0)
                    for card in cards for variant in card.get("variants", []) for entry in variant.get("entries", []))
            except (OSError, ValueError, AttributeError, TypeError):
                pass
        elif top == "collections" and rel.startswith("collections/storage/"):
            counts["storage_images"] += 1
        elif rel == "ledger/journal.jsonl":  # purchases, sales, sealed products, openings
            counts["ledger_operations"] = _count_lines(path)
        elif top == "decks" and rel.endswith(".ydk"):
            counts["decks"] += 1
        elif top == "audit" and rel.count("/") == 1 and rel.endswith(".jsonl") and rel[6:13].replace("-", "").isdigit():
            counts["audit_entries"] += _count_lines(path)
        elif top == "changelogs" and rel.endswith(".log"):
            counts["legacy_changelog_lines"] += _count_lines(path)
        elif top == "db" and os.path.basename(rel).startswith("card_db") and rel.endswith(".json"):
            counts["card_databases"] += 1
        elif top in ("prices", "pricing") or "pricing" in os.path.basename(rel):
            counts["price_files"] += 1
        elif top == "banlists":
            counts["banlists"] += 1
        elif top == IMAGE_CACHE_DIR:
            counts["card_images"] += 1
        elif top == "sets" and rel != SET_PICTURES_NAME:
            counts["set_images"] += 1
    return counts


# --------------------------------------------------------------------------- overlay check


def overlay_migration_statuses(data_dir: str, service: Any = None) -> Dict[str, str]:
    """Catalog overlay migration (#591) status per language with a ``card_db*.json``.

    Feature check: before #591 there is no overlay (``migration_status`` is missing), so
    there is nothing to report and the result is empty.
    """
    if service is None:
        try:
            from src.services.ygo_api import ygo_service as service  # noqa: PLC0415
        except Exception:  # pragma: no cover - the service always imports in the app
            return {}
    status_of = getattr(service, "migration_status", None)
    if not callable(status_of):
        return {}
    statuses: Dict[str, str] = {}
    db_dir = os.path.join(data_dir, "db")
    names = sorted(os.listdir(db_dir)) if os.path.isdir(db_dir) else []
    for name in names:
        if not (name.startswith("card_db") and name.endswith(".json")):
            continue
        language = "en" if name == "card_db.json" else name[len("card_db_"):-len(".json")]
        try:
            statuses[language] = str((status_of(language) or {}).get("status"))
        except Exception as exc:
            statuses[language] = f"unknown ({exc})"
    return statuses


def overlay_migration_problems(data_dir: str, service: Any = None) -> List[str]:
    """Languages whose catalog overlay migration (#591) is not ``done``."""
    return [f"{language}: catalog overlay migration is '{status}', not 'done'"
            for language, status in overlay_migration_statuses(data_dir, service).items() if status != "done"]


# --------------------------------------------------------------------------- export

# One change can touch several of these, so a backup takes them all at one moment.
WAIT_FOR_CATALOG = 120.0  # seconds: a repair writes every language and the collections
TOGETHER = ("db", "catalog", "collections", "changelogs", "ledger", "imports", "operations", REVIEW_QUEUE, REVIEW_PHOTOS, "decks", "purchases")
DECK_TRIES = 10  # about half a second: nothing can be saved meanwhile


def _belongs_together(rel: str) -> bool:
    if rel.startswith("decks/") and not rel.lower().endswith((".ydk", ".json")):
        return False  # a file somebody put into a deck folder
    if rel.startswith(("db/pre_overlay/", "catalog/backup/")):
        return False  # copies of earlier files, which nobody changes
    if rel.startswith("catalog_update/"):  # the ways back of the applies; the rest there is downloaded again
        return rel == "catalog_update/applied.json" or rel.startswith("catalog_update/applied/")
    if rel.startswith("prices/"):  # what is stored about cards, products and totals; not the many recorded days, which only grow
        return rel.count("/") == 1 and rel not in REBUILT
    return rel.split("/", 1)[0] in TOGETHER and not rel.startswith("collections/storage/")  # pictures of storages


@contextmanager
def _nothing_saves(data_dir: str) -> Iterator[None]:
    """Wait for the end of an automatic catalog update, a repair or their undo, which change several files; then
    hold back every change of collections and purchases, also by other processes, as far as the drive allows it,
    and in this process those of prices and of deck names, folders and notes. A backup is made wherever the files can be read."""
    def at(*parts: str) -> str:
        return os.path.join(data_dir, *parts)

    collections = at("collections")
    names = os.listdir(collections) if os.path.isdir(collections) else []
    with ExitStack() as held:  # in the order of ``src/core/file_locks.py``
        if os.path.isdir(at("db")):
            held.enter_context(one_turn(catalog_lock_file(at("db")), WAIT_FOR_CATALOG))
        for folder, path in (("operations", at("operations", ".lock")), ("imports", at("imports", ".lock"))):
            if os.path.isdir(at(folder)):  # without it there is nothing to hold back; collections are locked below
                held.enter_context(lock_for(path))
                held.enter_context(lock_if_possible(path))
        held.enter_context(exclusive_files(*(os.path.join(collections, n) for n in names if n.endswith((".json", ".yaml", ".yml")))))
        if os.path.isdir(at("ledger")):
            held.enter_context(lock_for(at("ledger", "journal.jsonl")))
            held.enter_context(lock_if_possible(at("ledger", "journal.jsonl.lock")))
        held.enter_context(lock_for(at("decks")))
        held.enter_context(lock_for(at("prices", "price_history.json")))
        yield


def _staging_lock(folder: str) -> str:
    return os.path.join(folder, ".lock")


def remove_left_staging(folder: str) -> None:
    """Remove what a backup that was killed has left in ``folder``. One that may still be running stays: nobody holds
    the lock of a dead one, and without a lock (its first moment, a drive that has none) it goes after a day."""
    for name in os.listdir(folder):
        staging = os.path.join(folder, name)
        if not name.startswith(STAGING_PREFIX) or not os.path.isdir(staging):
            continue
        try:
            if os.path.exists(_staging_lock(staging)):
                with process_lock(_staging_lock(staging), wait=0):
                    pass
            elif time.time() - os.path.getmtime(staging) < STAGING_KEPT_SECONDS:
                continue
        except LockTimeout:
            continue
        except OSError:
            if not os.path.isdir(staging) or time.time() - os.path.getmtime(staging) < STAGING_KEPT_SECONDS:
                continue
        shutil.rmtree(staging, ignore_errors=True)


def _copy_review(data_dir: str, folder: str, with_photos: bool) -> List[Tuple[str, str]]:
    """The queue and the photos of its open cards. Somebody may decide about a card meanwhile, which deletes its photo;
    then both are taken again."""
    source, target = os.path.join(data_dir, REVIEW_QUEUE), os.path.join(folder, REVIEW_QUEUE)
    photos = os.path.join(folder, REVIEW_PHOTOS)

    def read() -> Optional[bytes]:
        try:
            with open(source, "rb") as handle:
                return handle.read()
        except FileNotFoundError:
            return None

    queue = read()
    if queue is None or os.path.islink(source):
        return []
    for left in reversed(range(5)):
        shutil.rmtree(photos, ignore_errors=True)
        names, wanted = [], _photos_of(queue)
        if with_photos:
            os.makedirs(photos, mode=0o700)
            for path in review_photos(data_dir):
                name = os.path.basename(path)
                if name in wanted and not os.path.islink(path):
                    try:
                        shutil.copy2(path, os.path.join(photos, name))
                        names.append(name)
                    except FileNotFoundError:
                        pass
        again = read()
        if again is None or again == queue or not left:
            break
        queue = again
    with open(target, "wb") as handle:
        handle.write(queue)
    return [(REVIEW_QUEUE, target), *((f"{REVIEW_PHOTOS}/{name}", os.path.join(photos, name)) for name in names)]


def _copy_files(files: Iterable[Tuple[str, str]], folder: str) -> List[Tuple[str, str]]:
    copied = []
    for rel, path in files:
        copy = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(copy), exist_ok=True)
        try:
            shutil.copy2(path, copy)
        except FileNotFoundError:
            if os.path.exists(path):
                raise BackupError(STAGING_GONE) from None
            logger.warning("%s is gone and not in the backup", rel)
            continue
        copied.append((rel, copy))
    return copied


def _deck_files(data_dir: str) -> Dict[str, Tuple[str, int, int]]:
    """Every deck file and their details, with what tells that one was changed or moved."""
    found = {}
    for rel, path in iter_data_files(data_dir, include_images=False):
        if rel.startswith("decks/") and _belongs_together(rel):
            with suppress(FileNotFoundError):
                info = os.stat(path)
                found[rel] = (path, info.st_size, info.st_mtime_ns)
    return found


def _copy_decks(data_dir: str, folder: str) -> List[Tuple[str, str]]:
    """The decks know no lock between processes. A deck that another one moves meanwhile could be in no folder at all,
    so they are copied until nothing has changed while copying."""
    now = _deck_files(data_dir)
    for _ in range(DECK_TRIES):
        before = now
        copied = _copy_files(((rel, path) for rel, (path, *_rest) in before.items()), folder)
        if before:
            time.sleep(0.05)  # not a lock: moving a deck changes its file first and its details right after
        now = _deck_files(data_dir)
        if now == before and len(copied) == len(before):
            return copied
    raise BackupError("Another OpenYuGi process keeps changing decks, so no backup was made; try again in a moment")


def _copy_together(data_dir: str, folder: str, with_photos: bool = True) -> List[Tuple[str, str]]:
    try:
        with _nothing_saves(data_dir):  # only as long as copying takes; packing comes later
            others = [(rel, path) for rel, path in iter_data_files(data_dir, include_images=False)
                      if _belongs_together(rel) and not rel.startswith("decks/") and rel.split("/", 1)[0] not in (REVIEW_QUEUE, REVIEW_PHOTOS)]
            copied = _copy_files(others, folder) + _copy_decks(data_dir, folder) + _copy_review(data_dir, folder, with_photos)
            question = _overlay_of(data_dir).open_question()
            if question:
                copy = os.path.join(folder, *OVERLAY_QUESTION.split("/"))
                os.makedirs(os.path.dirname(copy), exist_ok=True)
                with open(copy, "w", encoding="utf-8") as handle:
                    json.dump(question, handle, ensure_ascii=False)
                copied.append((OVERLAY_QUESTION, copy))
            return copied
    except LockTimeout as exc:
        raise BackupError(f"OpenYuGi is saving something right now, so no backup was made; try again in a moment ({exc})") from None


def _overlay_of(data_dir: str) -> Any:
    from src.services.catalog_overlay import OverlayStore  # noqa: PLC0415

    return OverlayStore(lambda: os.path.join(data_dir, "db", "overlay.json"))


def _why_not(rel: str, taken: Dict[str, str]) -> Optional[str]:
    """Why a restore would refuse the whole bundle because of this file name. ``taken``: names by :func:`path_key`."""
    if not _safe_rel(rel):
        return "its name has a character that not every system can store"
    other = taken.setdefault(path_key(rel), rel)
    return None if other == rel else f"on many systems it has the same name as {other}"


def left_out_files(data_dir: str = "data", include_images: bool = True) -> List[Dict[str, str]]:
    """The files a backup would leave out because of their names: ``path`` and ``reason``."""
    taken: Dict[str, str] = {}
    reasons = ((rel, _why_not(rel, taken)) for rel, _path in iter_data_files(data_dir, include_images))
    return [{"path": rel, "reason": reason} for rel, reason in reasons if reason]


def export_bundle(output_path: str, data_dir: str = "data", include_images: bool = True,
                  check_overlay: bool = True, overlay_service: Any = None,
                  allow_pending_migration: bool = False, include_photos: bool = True) -> Dict[str, Any]:
    """Write a bundle to ``output_path`` and return its manifest.

    Refused while a language's overlay migration is not ``done``, unless
    ``allow_pending_migration``: the bundle then carries the unmigrated ``card_db*.json``
    as they are, and the instance it is restored on runs the migration (#612).
    ``left_out`` in the manifest names files whose names no restore would accept.
    Without ``include_photos`` the cards that wait for a look are in it without their photos."""
    if not os.path.isdir(data_dir):
        raise BackupError(f"No data folder at {data_dir}")
    statuses = overlay_migration_statuses(data_dir, overlay_service) if check_overlay else {}
    problems = [f"{language}: catalog overlay migration is '{status}', not 'done'"
                for language, status in statuses.items() if status != "done"]
    if problems and not allow_pending_migration:
        raise BackupError("Run the catalog overlay migration before exporting "
                          "(POST /api/v1/db/overlay/migration), or export with "
                          "--allow-pending-migration (API: allow_pending_migration=true): " + "; ".join(problems))
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    tmp = output_path + ".tmp"
    entries: List[Dict[str, Any]] = []
    files: Dict[str, str] = {}
    left_out: List[Dict[str, str]] = []
    taken: Dict[str, str] = {}
    staging = tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=os.path.dirname(os.path.abspath(output_path)))
    ours = (os.path.abspath(output_path), os.path.abspath(tmp))
    held = ExitStack()
    try:
        held.enter_context(lock_if_possible(_staging_lock(staging)))  # says that this one is not left over
        together = _copy_together(data_dir, staging, include_photos)
        rest = ((rel, path) for rel, path in iter_data_files(data_dir, include_images) if not _belongs_together(rel)
                and not is_rebuilt(rel, data_dir)
                and os.path.abspath(path) not in ours and not os.path.abspath(path).startswith(staging + os.sep))
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as bundle:
            for rel, path in chain(together, rest):
                reason = _why_not(rel, taken)
                if reason:
                    logger.warning("%r is not in the backup: %s", rel, reason)
                    left_out.append({"path": rel, "reason": reason})
                    continue
                compress = zipfile.ZIP_STORED if rel.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gz", ".zip", ".pt", ".onnx")) \
                    else zipfile.ZIP_DEFLATED
                try:
                    info = zipfile.ZipInfo.from_file(path, DATA_PREFIX + rel)
                    opened = open(path, "rb")
                except FileNotFoundError:
                    if path.startswith(staging + os.sep):  # it was there a moment ago, and nobody else may remove it
                        raise BackupError(STAGING_GONE) from None
                    logger.warning("%s is gone and not in the backup", rel)
                    continue
                info.compress_type = compress
                digest = hashlib.sha256()
                size = 0
                with opened as source, bundle.open(info, "w", force_zip64=True) as target:
                    for chunk in iter(lambda: source.read(CHUNK), b""):
                        digest.update(chunk)
                        size += len(chunk)
                        target.write(chunk)
                entries.append({"path": rel, "size": size, "sha256": digest.hexdigest()})
                files[rel] = path
            manifest = {
                "format_version": FORMAT_VERSION,
                "app": "OpenYuGi",
                "app_version": app_version(),
                "created_at": _now(),
                "include_images": include_images,
                "counts": entity_counts(files),
                "total_bytes": sum(e["size"] for e in entries),
                "files": entries,
                "left_out": left_out,
                # Languages not "done" migrate on the instance the bundle is restored on.
                "overlay_migration": statuses,
                "excluded": sorted(SECRET_NAMES | LOCAL_ONLY_DIRS | LOCAL_ONLY_FILES)
                + [tree + " (except migration_report_*.json)" for tree in LOCAL_ONLY_TREES]
                + ([] if include_images else [IMAGE_CACHE_DIR + "/"]) + ([] if include_photos else [REVIEW_PHOTOS + "/"]),
            }
            bundle.writestr(MANIFEST_NAME, json.dumps(manifest, indent=1), compress_type=zipfile.ZIP_DEFLATED)
        os.replace(tmp, output_path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    finally:
        held.close()  # Windows removes no file that is open
        shutil.rmtree(staging, ignore_errors=True)
    return manifest


def default_export_path(data_dir: str = "data") -> str:
    return os.path.join(data_dir, BACKUPS_DIR_NAME, f"openyugi-backup-{_stamp()}.zip")


# --------------------------------------------------------------------------- verify


def _safe_rel(rel: Any) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel or "\x00" in rel:
        return False
    if rel.startswith("/") or ":" in rel.split("/", 1)[0]:
        return False
    return all(part not in ("", ".", "..") for part in rel.split("/"))


def read_manifest(bundle: zipfile.ZipFile) -> Dict[str, Any]:
    try:
        manifest = json.loads(bundle.read(MANIFEST_NAME))
    except KeyError:
        raise BackupError("Not an OpenYuGi backup: manifest.json is missing") from None
    except ValueError as exc:
        raise BackupError(f"manifest.json is not valid JSON: {exc}") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise BackupError("manifest.json has no file list")
    version = manifest.get("format_version")
    if not isinstance(version, int) or version < 1:
        raise BackupError(f"Unknown bundle format version: {version!r}")
    if version > FORMAT_VERSION:
        raise BackupError(f"Bundle format {version} is newer than this app supports ({FORMAT_VERSION}); "
                          "update OpenYuGi first")
    missing = [v for v in range(version, FORMAT_VERSION) if v not in MIGRATIONS]
    if missing:
        raise BackupError(f"No migration from bundle format {missing[0]}")
    return manifest


def verify_bundle(bundle_path: str) -> Dict[str, Any]:
    """Check the whole bundle without extracting it. Raises ``BackupError`` on any problem."""
    try:
        bundle = zipfile.ZipFile(bundle_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupError(f"Not a readable zip file: {exc}") from None
    with bundle:
        manifest = read_manifest(bundle)
        errors: List[str] = []
        listed: Dict[str, Dict[str, Any]] = {}
        keys: Dict[str, str] = {}
        for item in manifest["files"]:
            rel = item.get("path") if isinstance(item, dict) else None
            if not _safe_rel(rel):
                errors.append(f"unsafe path in manifest: {rel!r}")
                continue
            if is_excluded(rel):
                errors.append(f"bundle contains a secret or local-only file: {rel}")
                continue
            if rel in listed:
                errors.append(f"listed twice: {rel}")
            elif path_key(rel) in keys:
                errors.append(f"paths collide on a case-insensitive disk: {keys[path_key(rel)]} / {rel}")
            keys.setdefault(path_key(rel), rel)
            listed[rel] = item
        members = {info.filename: info for info in bundle.infolist() if not info.is_dir()}
        for name in members:
            if name == MANIFEST_NAME:
                continue
            if not name.startswith(DATA_PREFIX) or name[len(DATA_PREFIX):] not in listed:
                errors.append(f"file not in manifest: {name}")
        total = 0
        for rel, item in listed.items():
            info = members.get(DATA_PREFIX + rel)
            if info is None:
                errors.append(f"missing from bundle: {rel}")
                continue
            if info.file_size != item.get("size"):
                errors.append(f"size mismatch: {rel}")
                continue
            digest = hashlib.sha256()
            try:
                with bundle.open(info) as handle:
                    for chunk in iter(lambda: handle.read(CHUNK), b""):
                        digest.update(chunk)
            except (zipfile.BadZipFile, zlib.error, OSError, EOFError) as exc:
                errors.append(f"is damaged: {rel} ({exc})")
                continue
            if digest.hexdigest() != item.get("sha256"):
                errors.append(f"checksum mismatch: {rel}")
            total += info.file_size
        if errors:
            raise BackupError(f"Bundle rejected ({len(errors)} problems): " + "; ".join(errors[:20]))
    return {"manifest": manifest, "files": len(listed), "bytes": total}


# --------------------------------------------------------------------------- restore


def _local_files(data_dir: str) -> Dict[str, str]:
    return dict(iter_data_files(data_dir, include_images=True)) if os.path.isdir(data_dir) else {}


def _local_keys(data_dir: str) -> Dict[str, str]:
    """Every local file, secrets included, by :func:`path_key` (for merge decisions)."""
    found: Dict[str, str] = {}
    for root, _dirs, files in os.walk(data_dir):
        for name in files:
            path = os.path.join(root, name)
            found[path_key(os.path.relpath(path, data_dir).replace(os.sep, "/"))] = path
    return found


def plan_restore(bundle_path: str, data_dir: str = "data", mode: str = "replace") -> Dict[str, Any]:
    """Dry run: verify the bundle and list what a restore would change. Changes nothing."""
    if mode not in ("replace", "merge"):
        raise BackupError("mode must be 'replace' or 'merge'")
    verified = verify_bundle(bundle_path)
    manifest = verified["manifest"]
    local = _local_files(data_dir)
    local_keys = _local_keys(data_dir) if os.path.isdir(data_dir) else {}
    added, changed, unchanged = [], [], []
    for item in manifest["files"]:
        rel = item["path"]
        if rel == OVERLAY_QUESTION:
            continue
        path = local.get(rel) or local_keys.get(path_key(rel))
        if path is None:
            added.append(rel)
        elif os.path.getsize(path) != item["size"] or _sha256_file(path) != item["sha256"]:
            changed.append(rel)
        else:
            unchanged.append(rel)
    in_bundle = {item["path"] for item in manifest["files"]}
    keep_images = not manifest.get("include_images", True)
    bundle_keys = {path_key(rel) for rel in in_bundle}
    removed = [rel for rel in local if path_key(rel) not in bundle_keys
               and not (keep_images and rel.split("/", 1)[0] == IMAGE_CACHE_DIR)
               and not rel.startswith((PRICE_DAYS, PRICE_SERIES))
               and rel not in {PRICE_RATES, *JOINED, *REBUILT}]

    def by_top(paths: List[str]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for rel in paths:
            top = rel.split("/", 1)[0] if "/" in rel else "(root)"
            out[top] = out.get(top, 0) + 1
        return dict(sorted(out.items()))

    plan = {
        "mode": mode,
        "format_version": manifest["format_version"],
        "bundle_app_version": manifest.get("app_version"),
        "bundle_created_at": manifest.get("created_at"),
        "include_images": manifest.get("include_images", True),
        "bundle_counts": {name: count for name, count in (manifest.get("counts") or {}).items() if isinstance(count, int)},
        "current_counts": entity_counts(local),
        "files": verified["files"],
        "bytes": verified["bytes"],
        "added": by_top(added),
        "unchanged": len(unchanged),
    }
    if mode == "replace":
        plan["changed"] = by_top(changed)
        plan["removed"] = by_top(removed)
    else:
        plan["conflicts"] = changed  # kept as they are locally
    return plan


def _extract_verified(bundle: zipfile.ZipFile, item: Dict[str, Any], target: str) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    digest = hashlib.sha256()
    part = f"{target}.restoring.tmp"  # half a file must not look like one that is there already
    with bundle.open(DATA_PREFIX + item["path"]) as source, open(part, "wb") as out:
        for chunk in iter(lambda: source.read(CHUNK), b""):
            digest.update(chunk)
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    if digest.hexdigest() != item["sha256"]:
        os.remove(part)
        raise BackupError(f"checksum mismatch while extracting {item['path']}")
    os.replace(part, target)
    if item["path"].startswith("decks/"):  # the file's time is when the deck was last changed
        with suppress(OSError, OverflowError, ValueError):
            changed = time.mktime((*bundle.getinfo(DATA_PREFIX + item["path"]).date_time, 0, 0, -1))
            os.utime(target, (changed, changed))


def _keep_price_days(data_dir: str, staging: str) -> Tuple[int, bool]:
    """Copy what the bundle does not have: recorded price days, exchange rates, and which sources refused the app.
    Returns the number of copied files and whether the rates were completed."""
    copied = 0
    for rel, path in iter_data_files(data_dir):
        target = os.path.join(staging, *rel.split("/"))
        if rel.startswith(PRICE_DAYS) and not os.path.lexists(target):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(path, target)
            copied += 1

    def load(folder: str, rel: str) -> Dict[str, Any]:
        try:
            with open(os.path.join(folder, *rel.split("/")), encoding="utf-8") as handle:
                value = json.load(handle)
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(rel: str, value: Dict[str, Any]) -> None:
        target = os.path.join(staging, *rel.split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=1, sort_keys=True)

    here, theirs = load(data_dir, PRICE_RATES), load(staging, PRICE_RATES)
    both = exchange_rates.merged(theirs, here)  # what is known here is newer than the backup
    more_rates = both is not None and both != exchange_rates.merged(theirs)
    if more_rates:
        save(PRICE_RATES, both)
    typed, theirs = load(data_dir, RATES_BY_HAND), load(staging, RATES_BY_HAND)
    entered = exchange_rates.merged_by_hand(theirs, typed)
    if entered != exchange_rates.merged_by_hand(theirs, {}):
        save(RATES_BY_HAND, {**theirs, **typed, "rates": entered})
        more_rates = True
    resting = {name: {k: entry[k] for k in ("not_before", "last_error", "last_error_at", "failures") if k in entry}
               for name, entry in load(data_dir, SOURCE_STATUS).items() if isinstance(entry, dict) and entry.get("not_before")}
    if resting:
        save(SOURCE_STATUS, resting)
    return copied, more_rates


def open_photos(data_dir: str) -> List[str]:
    """The photos that a backup has."""
    names = _open_photos(data_dir)
    return [path for path in review_photos(data_dir) if os.path.basename(path) in names]


def review_photos(data_dir: str) -> List[str]:
    try:
        folder = os.path.join(data_dir, REVIEW_PHOTOS)
        return [os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.endswith(".jpg")]
    except OSError:
        return []


def _keep_review_photos(data_dir: str, staging: str) -> None:
    """Older backups have the open cards without their photos: take those that are still here."""
    try:
        with open(os.path.join(staging, REVIEW_QUEUE), encoding="utf-8") as handle:
            queue = handle.read()
    except (OSError, ValueError):
        return
    for path in review_photos(data_dir):
        name = os.path.basename(path)
        target = os.path.join(staging, REVIEW_PHOTOS, name)
        if name.removesuffix(".jpg") in queue and not os.path.lexists(target):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(path, target)


def _take_overlay_question(bundle: zipfile.ZipFile, manifest: Dict[str, Any], folder: str) -> None:
    if any(item["path"] == OVERLAY_QUESTION for item in manifest["files"]):
        try:
            question = json.loads(bundle.read(DATA_PREFIX + OVERLAY_QUESTION))
        except ValueError:
            question = None
        _overlay_of(folder).take_question(question)


def _keep_scan_pictures(data_dir: str, staging: str) -> None:
    """The pictures of an open scan session are private and in no bundle, but its cards are: they get the pictures that are
    here. Copied, not moved, as the session removes those it does not know, and the data from before still needs them."""
    source = os.path.join(data_dir, SCAN_PICTURES)
    if os.path.isfile(os.path.join(staging, *SCAN_SESSION.split("/"))) and os.path.isdir(source) and not os.path.islink(source):
        shutil.copytree(source, os.path.join(staging, SCAN_PICTURES), dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.tmp"))


def _make_photos_private(data_dir: str) -> None:
    folder = os.path.join(data_dir, REVIEW_PHOTOS)
    if os.path.isdir(folder):
        os.chmod(folder, 0o700)
        for path in review_photos(data_dir):
            os.chmod(path, 0o600)


def _keep_price_series(data_dir: str, other: str, report: Dict[str, Any]) -> int:
    """Add the days to ``data_dir`` that only the price series of ``other`` has."""
    if not os.path.isdir(os.path.join(other, *PRICE_SERIES.split("/"))):
        return 0
    from src.services.price_collection import PriceArchive  # noqa: PLC0415
    from src.services.price_series import PriceSeries  # noqa: PLC0415

    problems: List[str] = []
    added = PriceSeries(PriceArchive(os.path.join(data_dir, "prices"))).take_over(
        PriceSeries(PriceArchive(os.path.join(other, "prices"))), problems)
    if problems:
        report.setdefault("unreadable", []).extend(problems)
    return added


def _keep_recorded(data_dir: str, other: str, report: Dict[str, Any], live_first: bool) -> None:
    """Join what the app or a person wrote down once: collection totals by day, stated product links by their time,
    days of prices from an archive.

    ``data_dir`` receives; for the same day it wins. Of two links for one printing the later one stays. The report
    lists the links that are not as in the bundle (``kept_links``) and files that could not be read."""
    from src.services.collection_values import close_missing, join  # noqa: PLC0415
    from src.services.sources import Unreadable, read_original, write_json  # noqa: PLC0415

    def path(folder: str, rel: str) -> str:
        return os.path.join(folder, *rel.split("/"))

    def fits(document: Dict[str, Any]) -> bool:
        def named(part: str, kind: type) -> bool:
            found = document.get(part) or {}
            return isinstance(found, dict) and all(isinstance(one, kind) for one in found.values())

        closed = document.get("closed") or []
        return (named("collections", dict) and named("links", dict) and named("days", object)
                and isinstance(closed, list) and all(isinstance(one, dict) for one in closed))

    def read(folder: str, rel: str) -> Optional[Dict[str, Any]]:
        try:
            return read_original(path(folder, rel), fits=fits) or {}
        except Unreadable as exc:
            report.setdefault("unreadable", []).append(str(exc))
            return None

    for rel in JOINED:
        with lock_for(path(data_dir, rel)):
            here, there = read(data_dir, rel), read(other, rel)
            if there is None or (here is None and live_first):
                continue  # each stays as it is; what was in a replaced folder is in the pre-restore copy
            here = here or {}  # a damaged one from the bundle: the damaged text was copied aside
            if rel == TOTALS:
                joined = join(here, there)
                close_missing(joined, {name for name in os.listdir(path(data_dir, "collections"))}
                              if os.path.isdir(path(data_dir, "collections")) else set())
            elif rel == FETCHED_DAYS:
                joined = {**there, **here, "days": {**(there.get("days") or {}), **(here.get("days") or {})}}
            else:
                mine, theirs = here.get("links") or {}, there.get("links") or {}
                links = {**theirs, **mine}
                for key in set(mine) & set(theirs):
                    links[key] = max(mine[key], theirs[key], key=lambda link: (str(link.get("recorded_at") or ""), bool(link.get("moved"))))
                bundled = theirs if live_first else mine
                report["kept_links"] = [{"item": key, **links[key]} for key in sorted(links) if links[key] != bundled.get(key)]
                joined = {**there, **here, "links": links}
            if joined != here and (here or there):
                write_json(path(data_dir, rel), joined)


def tidy_left_restore(data_dir: str) -> None:
    """What a restore that was killed has left beside ``data/``, or the one of an older version. The caller holds the lock."""
    data_dir = os.path.abspath(data_dir)
    for what in data_swap.left(data_dir):
        path = data_swap.beside(data_dir, what)
        if what.startswith(("series-", "new-")):
            shutil.rmtree(path, ignore_errors=True)
        if what.startswith("swap.json.") and what.endswith(".tmp"):
            os.remove(path)
        if not what.startswith("restore-") or what == waiting_restore.WAITING:
            continue
        if not os.path.isdir(data_dir):  # killed between the two moves of the swap: this is the complete new data
            os.replace(path, data_dir)
            continue
        for moved in (*CARRY_OVER, IMAGE_CACHE_DIR):
            if os.path.isdir(os.path.join(path, moved)) and not os.path.lexists(os.path.join(data_dir, moved)):
                os.makedirs(os.path.dirname(os.path.join(data_dir, moved)), exist_ok=True)
                os.replace(os.path.join(path, moved), os.path.join(data_dir, moved))
        shutil.rmtree(path, ignore_errors=True)


def restore_bundle(bundle_path: str, data_dir: str = "data", mode: str = "replace",
                   convert_legacy: bool = True) -> Dict[str, Any]:
    """Restore a verified bundle. Returns a verification report. Only while no server works
    with ``data_dir``; one that does notices it and starts again (``src.web.data_guard``)."""
    with waiting_restore.alone(data_dir):
        swap = data_swap.read(data_dir)
        if swap is not None:  # one was killed in the middle
            data_swap.forward(data_dir, swap)
            data_swap.forget(data_dir)
        tidy_left_restore(data_dir)
        report = restore_alone(bundle_path, data_dir, mode, convert_legacy)
        data_swap.forget(data_dir)
        return report


class _Told:
    """Says how far it is, but not for each of thousands of files."""

    def __init__(self, data_dir: str, total: int) -> None:
        self.data_dir, self.total, self.last = data_dir, total, 0.0

    def __call__(self, done: int) -> None:
        if done == self.total or time.monotonic() - self.last > 0.3:
            self.last = time.monotonic()
            waiting_restore.tell(self.data_dir, done, self.total)


def restore_alone(bundle_path: str, data_dir: str, mode: str, convert_legacy: bool, restore: Optional[str] = None) -> Dict[str, Any]:
    """:func:`restore_bundle` for whoever holds the lock and then forgets the journal of the swap. With the id
    ``restore`` it goes on with the swap that was begun for it."""
    data_dir = os.path.abspath(data_dir)
    swap = data_swap.read(data_dir)
    if swap is None:
        report: Dict[str, Any] = {"mode": mode, "plan": plan_restore(bundle_path, data_dir, mode),  # verifies everything first
                                  "restored_files": 0, "restored_bytes": 0}
        with zipfile.ZipFile(bundle_path) as bundle:
            manifest = read_manifest(bundle)
            if mode == "merge":
                _add_missing(bundle, manifest, data_dir, report, restore)
            else:
                swap = _prepare_new(bundle, manifest, data_dir, report, restore)
    if swap is not None:
        data_swap.forward(data_dir, swap)
        report = swap["report"]
        old = data_swap.paths(data_dir, swap)["old"]
        if os.path.isdir(old):
            report["pre_restore_backup"] = old
    return _finish(bundle_path, data_dir, report, convert_legacy)


def _add_missing(bundle: zipfile.ZipFile, manifest: Dict[str, Any], data_dir: str, report: Dict[str, Any], restore: Optional[str] = None) -> None:
    local_keys = _local_keys(data_dir) if os.path.isdir(data_dir) else {}
    listed = {item["path"] for item in manifest["files"]}
    # Photos are only of use with their card: of the queue here, or of the one in the bundle if there is none here.
    photos = (_open_photos(data_dir) if REVIEW_QUEUE in local_keys else
              _photos_of(bundle.read(DATA_PREFIX + REVIEW_QUEUE)) if REVIEW_QUEUE in listed else set())

    def is_joined(rel: str) -> bool:
        return rel.startswith(PRICE_SERIES) or rel in JOINED or rel == SET_PICTURES_NAME  # below

    # First, and only if there are no own changes here: a restore that goes on finds the copy and leaves it alone.
    asks = not {"db/overlay.json", "db/overlay.last-good.json"} & local_keys.keys()
    add = [item for item in manifest["files"] if item["path"] != OVERLAY_QUESTION and (is_joined(item["path"]) or (
        path_key(item["path"]) not in local_keys and not (item["path"].startswith(f"{REVIEW_PHOTOS}/") and os.path.basename(item["path"]) not in photos)))]
    counts = {"plan": report["plan"], "restored_files": len(add), "restored_bytes": sum(item["size"] for item in add)}
    if restore is not None:  # a restore that was stopped goes on with what is still missing, but tells what it did in all
        noted = os.path.join(waiting_restore.folder_of(data_dir), waiting_restore.MERGE)
        first = data_swap.read_json(noted)
        if first is None:
            data_swap.write_json(noted, counts)
        counts = first or counts
    os.makedirs(data_dir, exist_ok=True)
    data_swap.make_place(data_dir)
    waiting_restore.give_name(data_dir)  # before the first file: from now on it is other data
    if asks:
        _take_overlay_question(bundle, manifest, data_dir)
    told = _Told(data_dir, len(manifest["files"]))
    folder, prefix = os.path.split(data_swap.beside(data_dir, "series-"))
    with tempfile.TemporaryDirectory(prefix=prefix, dir=folder) as aside:
        for number, item in enumerate(add, 1):
            told(len(manifest["files"]) - len(add) + number)
            _extract_verified(bundle, item, os.path.join(aside if is_joined(item["path"]) else data_dir, *item["path"].split("/")))
            work_done.note_saved()  # a later file can still fail
        report.update(counts)
        _make_photos_private(data_dir)
        report["kept_price_days"] = _keep_price_series(data_dir, aside, report)
        _keep_recorded(data_dir, aside, report, live_first=True)
        _add_set_pictures(manifest, data_dir, os.path.join(aside, *SET_PICTURES_NAME.split("/")))


def _add_set_pictures(manifest: Dict[str, Any], data_dir: str, bundled: str) -> None:
    """What the bundle knows about the set pictures that are here exactly as they are in it. What is known here stays."""
    from src.services import sources  # noqa: PLC0415
    from src.services.image_manager import image_manager  # noqa: PLC0415

    theirs, path = sources.read_json(bundled) if os.path.isfile(bundled) else None, _place(data_dir, SET_PICTURES_NAME)
    mine = sources.read_json(path)
    if not isinstance(theirs, dict):
        return
    mine = mine if isinstance(mine, dict) else {}
    same = {os.path.basename(item["path"]) for item in manifest["files"] if item["path"].startswith(PICTURES_OF_SETS)
            and item["path"] != SET_PICTURES_NAME and os.path.isfile(_place(data_dir, item["path"]))
            and _sha256_file(_place(data_dir, item["path"])) == item["sha256"]}

    def known(entry: Any) -> bool:
        return bool(entry.get("from") if isinstance(entry, dict) else entry)

    more = {key: entry for key, entry in theirs.items()
            if not known(mine.get(key)) and os.path.basename(image_manager.get_set_image_path(key)) in same}
    if more:
        sources.write_json(path, {**mine, **more})


def _prepare_new(bundle: zipfile.ZipFile, manifest: Dict[str, Any], data_dir: str, report: Dict[str, Any], restore: Optional[str]) -> Dict[str, Any]:
    """The whole new data folder beside the present one. Nothing of the present data is touched before its files are
    all there."""
    data_swap.make_place(data_dir)
    folder, prefix = os.path.split(data_swap.beside(data_dir, "new-"))
    staging = tempfile.mkdtemp(prefix=prefix, dir=folder)
    told = _Told(data_dir, len(manifest["files"]))
    try:
        for number, item in enumerate(manifest["files"], 1):
            _extract_verified(bundle, item, _place(staging, item["path"]))
            report["restored_files"] += 1
            report["restored_bytes"] += item["size"]
            told(number)
        for item in manifest["files"]:
            if not os.path.isfile(_place(staging, item["path"])):
                raise BackupError(f"{item['path']} was removed while the backup was being restored")
        _take_overlay_question(bundle, manifest, staging)
        if os.path.isfile(os.path.join(staging, *OVERLAY_QUESTION.split("/"))):
            os.remove(os.path.join(staging, *OVERLAY_QUESTION.split("/")))
        for version in range(manifest["format_version"], FORMAT_VERSION):
            MIGRATIONS[version](staging, manifest)
        for path in set(review_photos(staging)) - set(open_photos(staging)):  # of no card that waits for a look
            os.remove(path)
        move: List[str] = []
        if os.path.exists(data_dir):
            _keep_review_photos(data_dir, staging)
            _keep_scan_pictures(data_dir, staging)
            move = _take_along(data_dir, staging, report, manifest.get("include_images", True))
        _make_photos_private(staging)
        waiting_restore.give_name(staging)
        return data_swap.begin(data_dir, staging, data_swap.folder_for_old(data_dir, _precise_stamp()), move,
                               restore=restore, restored_files=report["restored_files"], report=report)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _take_along(data_dir: str, staging: str, report: Dict[str, Any], has_images: bool) -> List[str]:
    """What the new data gets from the present one: secrets, and what cannot be fetched again. Returns the folders that
    are moved instead of copied."""
    report["kept_price_files"], report["more_rates"] = _keep_price_days(data_dir, staging)
    report["kept_price_days"] = _keep_price_series(staging, data_dir, report)
    _keep_recorded(staging, data_dir, report, live_first=False)
    for rel in PRODUCT_LISTS:  # without them no card has a value until they are fetched again
        if os.path.isfile(os.path.join(data_dir, rel)):
            os.makedirs(os.path.join(staging, "sources"), exist_ok=True)
            shutil.copy2(os.path.join(data_dir, rel), os.path.join(staging, rel))
    move = []
    for name in (*CARRY_OVER, *(() if has_images else (IMAGE_CACHE_DIR,))):
        source = os.path.join(data_dir, name)
        if os.path.isdir(source) and not os.path.islink(source):
            move.append(name)  # gigabytes are not copied
        elif os.path.lexists(source):
            os.makedirs(os.path.dirname(os.path.join(staging, name)), exist_ok=True)
            shutil.copy2(source, os.path.join(staging, name), follow_symlinks=False)
    return move


def kept_folder(data_dir: str, shown: Optional[str]) -> Optional[str]:
    """The folder with the data from before a restore that ``shown`` names, if it is still there."""
    return next((folder for folder, _ in data_swap.kept(data_dir) if data_swap.shown(data_dir, folder) == shown), None)


def kept_folders(data_dir: str) -> List[Dict[str, Any]]:
    """Every folder with the data from before a restore, the newest first."""
    found = []
    for folder, at in data_swap.kept(data_dir):
        size = 0
        for root, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    size += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    pass  # it is being deleted
        found.append({"folder": data_swap.shown(data_dir, folder), "bytes": size,
                      "at": datetime.strptime(at, "%Y%m%d-%H%M%S").strftime("%Y-%m-%dT%H:%M:%SZ")})
    return found


def delete_kept(data_dir: str, shown: str) -> None:
    """Delete one of them for good. ``LookupError``: it is not there. ``waiting_restore.Busy``: a restore may need it."""
    with waiting_restore.alone(data_dir, 0.0):
        folder = kept_folder(data_dir, shown)
        if folder is None:
            raise LookupError(shown)
        # All at once, so that nobody goes back to the half of it; the next restore deletes what is left of that.
        going = data_swap.beside(data_dir, f"new-{_precise_stamp()}")
        os.rename(folder, going)
        shutil.rmtree(going, ignore_errors=True)


def go_back_alone(data_dir: str, shown: str, restore: str) -> Dict[str, Any]:
    """Swap the data with the folder that a restore has kept, by the same swap. The present data is kept in its turn.
    For whoever holds the lock, like :func:`restore_alone`."""
    data_dir = os.path.abspath(data_dir)
    swap = data_swap.read(data_dir)
    if swap is None:
        folder = kept_folder(data_dir, shown)
        if folder is None:
            raise BackupError("The folder with the data from before is not there any more")
        report: Dict[str, Any] = {"mode": "back"}
        move = _take_along(data_dir, folder, report, os.path.isdir(os.path.join(folder, IMAGE_CACHE_DIR)))
        waiting_restore.give_name(folder)
        local = _local_files(folder)
        report.update(restored_files=len(local), counts=entity_counts(local), current_counts=entity_counts(_local_files(data_dir)))
        swap = data_swap.begin(data_dir, folder, data_swap.folder_for_old(data_dir, _precise_stamp()), move, keep_new=True,
                               restore=restore, restored_files=len(local), report=report)
    data_swap.forward(data_dir, swap)
    report = swap["report"]
    from src.core.audit import AuditLog  # noqa: PLC0415

    old = os.path.basename(data_swap.paths(data_dir, swap)["old"])
    AuditLog(os.path.join(data_dir, "audit")).record(
        "backup", shown, "restore", before=report["current_counts"], after=report["counts"], source="system",
        summary="Went back to the data from before a restore", metadata={"pre_restore_backup": old})
    return {**report, "verified": True, "mismatched": []}


def _finish(bundle_path: str, data_dir: str, report: Dict[str, Any], convert_legacy: bool) -> Dict[str, Any]:
    """Look whether every file is there, and write the restore into the history. Can be done again."""
    mode, plan = report["mode"], report["plan"]
    with zipfile.ZipFile(bundle_path) as bundle:
        manifest = read_manifest(bundle)
    restored = _local_files(data_dir)
    completed = {*JOINED, OVERLAY_QUESTION, SET_PICTURES_NAME} | {item["path"] for item in manifest["files"] if item["path"].startswith(f"{REVIEW_PHOTOS}/")
                               and item["path"] not in restored} | ({PRICE_RATES, RATES_BY_HAND} if mode == "replace" and report.pop("more_rates", False) else set())
    completed |= set(plan.get("conflicts") or [])  # `merge`: they stay as they are here, on purpose

    def is_there(item: Dict[str, Any]) -> bool:
        if item["path"] not in restored:
            return False
        size = os.path.getsize(restored[item["path"]])  # the history has this restore in it already if it was stopped after that
        return size == item["size"] or (size > item["size"] and item["path"].startswith("audit/"))

    mismatched = [item["path"] for item in manifest["files"]
                  if item["path"] not in completed and not item["path"].startswith(PRICE_SERIES) and not is_there(item)]
    report["verified"] = not mismatched
    report["mismatched"] = mismatched[:50]
    report["counts"] = entity_counts(restored)
    from src.core.audit import AuditLog  # noqa: PLC0415

    restored_log = AuditLog(os.path.join(data_dir, "audit"))
    if convert_legacy:
        from src.services.legacy_history import convert_legacy_history  # noqa: PLC0415
        report["legacy_history"] = convert_legacy_history(data_dir, audit_log=restored_log)["totals"]
    restored_log.record(
        "backup", os.path.basename(bundle_path), "restore", before=plan.get("current_counts"),
        after=report["counts"], source="system",
        summary=f"Restored backup from {manifest.get('created_at')} ({mode}, {report['restored_files']} files)",
        metadata={"format_version": manifest["format_version"], "bundle_app_version": manifest.get("app_version"),
                  "kept_links": [link["item"] for link in report.get("kept_links") or []],
                  "pre_restore_backup": os.path.basename(report.get("pre_restore_backup") or "") or None},
    )
    return report
