"""The backup the app makes by itself before a new version changes the data for the first time.

It is an ordinary backup (``src/services/backup_service.py``) without the card pictures, which can be loaded again, in
``data/backups/``. The last three stay; files with other names there are never touched. ``status.json`` beside them
says which version of the data they were made for. If the backup fails, the app starts all the same: the pages show the
reason with "Try again", and the next start tries again too.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from src.core import persistence as persistence_module
from src.core.audit import audit
from src.core.persistence import persistence
from src.services import backup_service
from src.services.jobs import JobKind, JobRun, jobs

logger = logging.getLogger(__name__)

# Raise this with every release that writes files in a way the version before does not know: the first start then makes
# a backup. 2: the web app without NiceGUI, with the ledger and the revisions.
DATA_VERSION = 2
KEEP = 3
OURS = re.compile(r"openyugi-before-update-\d{8}-\d{6}-\d{6}\.zip")

_one_at_a_time = threading.Lock()


def _folder() -> str:
    return os.path.join(persistence_module.DATA_DIR, backup_service.BACKUPS_DIR_NAME)


def _status_path() -> str:
    return os.path.join(_folder(), "status.json")


def status() -> Dict[str, Any]:
    """``{data_version, file, created_at, bytes, problem}``; empty before the first one."""
    try:
        with open(_status_path(), encoding="utf-8") as file:
            stored = json.load(file)
        return stored if isinstance(stored, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("The note about the last automatic backup cannot be read, so another one is made: %s", error)
        return {}


def _note(**values: Any) -> None:
    os.makedirs(_folder(), exist_ok=True)
    content = {**status(), **values}
    persistence._atomic_write_text(_status_path(), lambda file: json.dump(content, file, indent=2))


def _require_space(data_dir: str) -> None:
    """Never fill the disk: the files must fit even if nothing gets smaller."""
    needed = sum(os.path.getsize(path) for _rel, path in backup_service.iter_data_files(data_dir, include_images=False))
    free = shutil.disk_usage(data_dir).free
    if free < needed:
        raise backup_service.BackupError(f"There is not enough free space: {needed // 1_000_000 + 1} MB are needed, {free // 1_000_000} MB are free")


def _remove_old() -> None:
    """The names begin with the time, so the order of the names is that of the files."""
    names = sorted(os.listdir(_folder()))
    ours: List[str] = [name for name in names if OURS.fullmatch(name)]
    unfinished = [name for name in names if OURS.fullmatch(name.removesuffix(".tmp")) and name.endswith(".tmp")]
    for name in ours[:-KEEP] + unfinished:
        try:
            os.remove(os.path.join(_folder(), name))
        except OSError as error:
            logger.warning("The old backup %s could not be removed: %s", name, error)


def make(run: JobRun) -> None:
    """Make the backup and note it. If it fails, the reason is noted and raised."""
    data_dir = persistence_module.DATA_DIR
    with _one_at_a_time:
        try:
            _require_space(data_dir)
            path = os.path.join(_folder(), f"openyugi-before-update-{backup_service._precise_stamp()}.zip")
            manifest = backup_service.export_bundle(path, data_dir, include_images=False, allow_pending_migration=True)
            backup_service.verify_bundle(path)
            _note(data_version=DATA_VERSION, file=os.path.basename(path), bytes=os.path.getsize(path), problem=None,
                  created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        except Exception as error:
            reason = getattr(error, "strerror", None) or str(error) or type(error).__name__  # no paths
            try:
                _note(problem=reason[:500])
            except OSError:
                logger.exception("The failed backup could not be noted")
            raise backup_service.BackupError(reason[:500]) from error
        counts = {name: manifest["counts"][name] for name in ("files", "collections", "decks", "ledger_operations")}
        run.done = run.total = counts["files"]
        run.counts.update(counts)
        _remove_old()
    audit.record("backup", os.path.basename(path), "export", after=manifest["counts"], source="system",
                 summary=f"Automatic backup before the update ({counts['files']} files, without card images)",
                 metadata={"bytes": manifest["total_bytes"], "left_out": (manifest.get("left_out") or [])[:50]})


def needed() -> bool:
    return status().get("data_version") != DATA_VERSION


def before_update() -> None:
    """At the start, before anything else touches the data. A new installation has nothing to save."""
    if not needed():
        return
    if next(iter(backup_service.iter_data_files(persistence_module.DATA_DIR, include_images=False)), None) is None:
        _note(data_version=DATA_VERSION)
        return
    logger.info("Making a backup before the new version changes anything; this can take a minute")
    with jobs.follow("backup_before_update", "Backup before the update") as run:
        make(run)


def _again(run: JobRun) -> Iterator[None]:
    make(run)
    yield


jobs.register(JobKind("backup", "Backup", _again))


def problem() -> Optional[str]:
    """Why there is no backup from before the update, for the pages."""
    return (status().get("problem") or "It was not finished") if needed() else None
