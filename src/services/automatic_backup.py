"""The backup the app makes by itself before a new version changes the data for the first time.

It is an ordinary backup (``src/services/backup_service.py``) without the card pictures, which can be loaded again, in
``data/backups/``. It gets its name only after it was checked, so a file with one of these names can be restored:

* ``openyugi-before-update-v2-...`` is made at the first start of a version, before anything else touches the data.
  ``v2`` is the version of the data that wanted it.
* ``openyugi-after-update-v2-...`` is made when somebody asks, or at a later start after the first one failed. The data
  may have been changed by the new version already.

Whether the new version has run is told by a small file, ``starting-2``, renamed to ``started-2`` when the backup
failed: renaming works on a full disk too. Without a sign everything counts as after the update.

The last three backups stay, the one just made and the one in the note, and every one from before an update until there
is one from before the present update. Files with other names there are never touched. ``status.json`` beside them says
which version of the data they were made for. If the backup fails, the app starts all the same: the pages show the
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
from typing import Any, Dict, Iterator, Optional

from src.core import persistence as persistence_module
from src.core.audit import audit
from src.core.persistence import persistence
from src.services import backup_service
from src.services.jobs import JobKind, JobRun, jobs, plain_reason

logger = logging.getLogger(__name__)

# Raise this with every release that writes files in a way the version before does not know: the first start then makes
# a backup. 2: the web app without NiceGUI, with the ledger and the revisions.
DATA_VERSION = 2
KEEP = 3
OURS = re.compile(r"openyugi-(before|after)-update-(?:v(\d+)-)?(\d{8}-\d{6}-\d{6})\.zip")
UNCHECKED = ".unchecked"

_one_at_a_time = threading.Lock()
_untold = threading.Event()  # that this version has started could not be written down yet


def _folder() -> str:
    return os.path.join(persistence_module.DATA_DIR, backup_service.BACKUPS_DIR_NAME)


def _status_path() -> str:
    return os.path.join(_folder(), "status.json")


def status() -> Dict[str, Any]:
    """``{data_version, file, created_at, bytes, after_update, problem}``; empty before the first one."""
    try:
        with open(_status_path(), encoding="utf-8") as file:
            stored = json.load(file)
        if isinstance(stored, dict):
            return stored
        raise ValueError("not an object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("The note about the last automatic backup cannot be read, so another one is made: %s", error)
        return {}


def _note(**values: Any) -> None:
    os.makedirs(_folder(), exist_ok=True)
    content = {**status(), **values}
    persistence._atomic_write_text(_status_path(), lambda file: json.dump(content, file, indent=2))


def _require_space(needed: int) -> None:
    """Never fill the disk: the files must fit even if nothing gets smaller, and most are copied before they are packed."""
    needed *= 2
    free = shutil.disk_usage(persistence_module.DATA_DIR).free
    if free < needed:
        raise backup_service.BackupError(f"There is not enough free space: {needed // 1_000_000 + 1} MB are needed, {free // 1_000_000} MB are free")


def _size() -> int:
    return sum(os.path.getsize(path) for rel, path in backup_service.iter_data_files(persistence_module.DATA_DIR, include_images=False)
               if not backup_service.is_rebuilt(rel, persistence_module.DATA_DIR))


def _remove(name: str) -> None:
    try:
        os.remove(os.path.join(_folder(), name))
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.warning("The old backup %s could not be removed: %s", name, error)


def _sign(name: str) -> str:
    return os.path.join(_folder(), f"{name}-{DATA_VERSION}")


def _is_untouched() -> bool:
    """Asked at the start: this version has never run on this data. Noted at once, for a start that is stopped halfway."""
    if os.path.exists(_sign("started")) or os.path.exists(_status_path()) and not status():
        return False
    try:
        os.makedirs(_folder(), exist_ok=True)
        with open(_sign("starting"), "a", encoding="utf-8"):
            return True
    except OSError:
        return False


def _tell_started() -> None:
    """The app goes on without the backup, so from now on the data may change."""
    if os.path.exists(_sign("started")):
        _untold.clear()
        return
    _untold.set()
    for old in (_sign("starting"), _status_path()):  # the note of an earlier version is worth less than this sign
        try:
            os.replace(old, _sign("started"))
        except OSError:
            continue
        _untold.clear()
        return
    try:
        os.makedirs(_folder(), exist_ok=True)
        with open(_sign("started"), "a", encoding="utf-8"):
            _untold.clear()
    except OSError:
        logger.exception("It could not be noted that the new version has started without a backup")


def _remove_old(made: str) -> None:
    found = {name: match for name in os.listdir(_folder()) if (match := OURS.fullmatch(name))}
    by_time = sorted(found, key=lambda name: found[name][3])
    before = [name for name in by_time if found[name][1] == "before"]
    of_now = [name for name in before if found[name][2] == str(DATA_VERSION)]
    stay = {made, status().get("file"), *by_time[-KEEP:], *(of_now[-1:] or before)}
    for name in by_time:
        if name not in stay:
            _remove(name)


def _remove_unfinished() -> None:
    backup_service.remove_left_staging(_folder())
    for name in os.listdir(_folder()):
        whole = name.removesuffix(".tmp").removesuffix(UNCHECKED)
        if whole != name and OURS.fullmatch(whole):
            _remove(name)


def _made_but_not_noted() -> Optional[str]:
    """A backup from before this update that holds exactly what is there now: OpenYuGi was ended before it was noted."""
    found = sorted(name for name in os.listdir(_folder())
                   if (match := OURS.fullmatch(name)) and match[1] == "before" and match[2] == str(DATA_VERSION))
    if not found:
        return None
    data_dir = persistence_module.DATA_DIR
    try:
        kept = backup_service.verify_bundle(os.path.join(_folder(), found[-1]))["manifest"]["files"]
        now = {rel: backup_service._sha256_file(path) for rel, path in backup_service.iter_data_files(data_dir, include_images=False)
               if not backup_service.is_rebuilt(rel, data_dir)}
    except Exception as error:
        logger.warning("The backup %s cannot be used, so another one is made: %s", found[-1], error)
        return None
    return found[-1] if now == {item["path"]: item["sha256"] for item in kept} else None


def make(run: JobRun, untouched: bool = False) -> None:
    """Make the backup and note it. If it fails, the reason is noted and raised. ``untouched``: this version has not
    changed anything yet, which only the start can know."""
    data_dir = persistence_module.DATA_DIR
    with _one_at_a_time:
        wanted = needed()  # otherwise somebody asked for one more, and what is noted about the update stays
        when = "before" if untouched else "after"
        name = f"openyugi-{when}-update-v{DATA_VERSION}-{backup_service._precise_stamp()}.zip"
        path = os.path.join(_folder(), name)
        try:
            os.makedirs(_folder(), exist_ok=True)
            _remove_unfinished()
            made = _made_but_not_noted() if untouched and wanted else None
            if made:
                name, path = made, os.path.join(_folder(), made)
                manifest = backup_service.verify_bundle(path)["manifest"]
            else:
                _require_space(_size())
                manifest = backup_service.export_bundle(path + UNCHECKED, data_dir, include_images=False, allow_pending_migration=True)
                backup_service.verify_bundle(path + UNCHECKED)
                with open(path + UNCHECKED, "rb+") as file:
                    os.fsync(file.fileno())  # or the name could be there after a power cut, and the content not
                os.replace(path + UNCHECKED, path)
            if wanted:
                _note(data_version=DATA_VERSION, file=name, bytes=os.path.getsize(path), problem=None, after_update=not untouched,
                      created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        except Exception as error:
            _remove(name + UNCHECKED)
            reason = plain_reason(error)
            if wanted:
                try:
                    _note(problem=reason)
                except OSError:
                    logger.exception("The failed backup could not be noted")
            raise backup_service.BackupError(reason) from error
        counts = {name: manifest["counts"][name] for name in ("files", "collections", "decks", "ledger_operations")}
        run.done = run.total = counts["files"]
        run.counts.update(counts)
        _remove_old(name)
        for sign in ("starting", "started"):
            _remove(f"{sign}-{DATA_VERSION}")
        _untold.clear()
    audit.record("backup", name, "export", after=manifest["counts"], source="system",
                 summary=f"Automatic backup {when} the update ({counts['files']} files, without card images)",
                 metadata={"bytes": manifest["total_bytes"], "left_out": (manifest.get("left_out") or [])[:50]})


def needed() -> bool:
    return status().get("data_version") != DATA_VERSION


def before_update() -> None:
    """At the start, before anything else touches the data. A new installation has nothing to save."""
    if not needed():
        return
    try:
        if next(iter(backup_service.iter_data_files(persistence_module.DATA_DIR, include_images=False)), None) is None:
            _note(data_version=DATA_VERSION)
            return
        # On the console, because the browser gets no answer until it is done.
        print(f"Making a backup of {max(1, _size() // 1_000_000):,} MB before the new version changes anything. "
              "This can take some minutes; please do not stop OpenYuGi.", flush=True)
        with jobs.follow("backup_before_update", "Backup before the update") as run:
            make(run, _is_untouched())
    except Exception as error:
        _tell_started()
        print(f"The backup failed: {plain_reason(error)}. OpenYuGi starts without it.", flush=True)
        raise
    print("The backup is finished.", flush=True)


def _again(run: JobRun) -> Iterator[None]:
    make(run)
    yield


jobs.register(JobKind("backup", "Backup", _again))


def problem() -> Optional[str]:
    """Why there is no backup of this update, for the pages."""
    if _untold.is_set():
        _tell_started()  # there may be space again
    return (status().get("problem") or "It was not finished") if needed() else None
