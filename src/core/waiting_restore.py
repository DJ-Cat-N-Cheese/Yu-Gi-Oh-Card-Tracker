"""A backup is restored while no server works with the data.

A running app holds a lot of the data in memory, in many places. So a restore through the web app only puts the
checked backup beside ``data/`` (:func:`put`). The server then finishes the changes that are being made, refuses
all others (``src.web.data_guard``) and starts itself again (:func:`start_again`). The first thing the new process
does, before it reads anything, is the restore (:func:`carry_out`).

Every restore gives the data a new name (:func:`name_of`). Pages say with each request which data they show, so one
that was loaded before can neither show nor change anything any more.

This module is loaded before the rest of the app: it imports nothing of it at the top.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ARGUMENT = "--restore-waiting"
AGAIN = "OPENYUGI_STARTED_AGAIN"
NAME_FILE = "restored.json"
RESULT_FILE = os.path.join("backups", "last_restore.json")
BUNDLE, HOW = "backup.zip", "how.json"
MOST_TRIES = 3  # it is tried again after a power cut, but not for ever


def folder_of(data_dir: str) -> str:
    data_dir = os.path.abspath(data_dir)
    return os.path.join(os.path.dirname(data_dir), f".{os.path.basename(data_dir)}-restore-waiting")


def _write(path: str, value: Any) -> None:
    temporary = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def _read(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as file:
            value = json.load(file)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


# ------------------------------------------------------------------ which data this is
def name_of(data_dir: str) -> str:
    """Changes with every restore. ``first``: nothing was ever restored here."""
    return str((_read(os.path.join(data_dir, NAME_FILE)) or {}).get("id") or "first")


def give_name(folder: str) -> None:
    _write(os.path.join(folder, NAME_FILE), {"id": uuid.uuid4().hex})


# ------------------------------------------------------------------ before the restart
def put(bundle: str, data_dir: str, mode: str, legacy: bool, actor: Dict[str, Any]) -> str:
    """Take the checked ``bundle`` for the next start. Returns the id under which :func:`result` answers."""
    folder = folder_of(data_dir)
    shutil.rmtree(folder, ignore_errors=True)
    os.mkdir(folder, 0o700)
    try:
        shutil.move(bundle, os.path.join(folder, BUNDLE))
        restore = uuid.uuid4().hex
        # Last, and all at once: without it nothing is restored.
        _write(os.path.join(folder, HOW), {"id": restore, "mode": mode, "legacy": legacy, "actor": actor, "tries": 0})
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return restore


def start_again() -> None:
    """This process becomes a new one with the same arguments. Returns only if that fails."""
    environment = {**os.environ, AGAIN: "1"}
    if getattr(sys, "frozen", False):
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        command = [sys.executable, *sys.argv[1:]]
    else:
        command = [sys.executable, *sys.orig_argv[1:]]
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        if os.name == "nt":  # exec would leave the console to two programs
            for thread in threading.enumerate():
                if thread.name == "jobs":  # its last step may still write; elsewhere it ends with this process
                    thread.join()
            raise SystemExit(subprocess.run(command, env=environment, check=False).returncode)
        os.execve(sys.executable, command, environment)
    except OSError as error:
        logger.error("OpenYuGi could not start again by itself, please start it: %s", error)


def was_started_again() -> bool:
    return os.environ.pop(AGAIN, None) is not None


# ------------------------------------------------------------------ at the start
def before_start(main_file: str, data_dir: str = "data") -> None:
    """Restores what waits, in a process of its own: this one has not read anything yet and goes on with the new data."""
    parent = os.path.dirname(os.path.abspath(data_dir))
    try:
        left = [name for name in os.listdir(parent) if name.startswith(f".{os.path.basename(data_dir)}-restore-")]
    except OSError:
        return
    if not left:
        return
    print("OpenYuGi restores a backup. This can take some minutes.", flush=True)
    command = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(main_file)]
    subprocess.run([*command, ARGUMENT, os.path.abspath(data_dir)], check=False)


def carry_out(data_dir: str) -> None:
    """Only while nothing else uses the data. Whatever happens, the app can start afterwards."""
    from src.core.actor_context import Actor, acting_as
    from src.services import backup_service

    backup_service.tidy_left_restore(data_dir)
    folder = folder_of(data_dir)
    if not os.path.isdir(folder):
        return
    how = _read(os.path.join(folder, HOW))
    if how is None:  # it was never put there completely
        shutil.rmtree(folder, ignore_errors=True)
        return
    answer: Dict[str, Any] = {"id": how["id"], "mode": how["mode"], "ok": False}
    try:
        how["tries"] += 1
        _write(os.path.join(folder, HOW), how)
        if how["tries"] > MOST_TRIES:
            raise backup_service.BackupError("OpenYuGi was stopped each time while it restored the backup")
        with acting_as(Actor(**how["actor"])):
            report = backup_service.restore_bundle(os.path.join(folder, BUNDLE), data_dir, how["mode"], how["legacy"])
        answer.update(ok=report["verified"], files=report["restored_files"], mismatched=report["mismatched"],
                      kept_in=os.path.basename(report.get("pre_restore_backup") or "") or None)
        if not report["verified"]:
            answer["error"] = "Not every file is as it is in the backup"
    except Exception as error:
        logger.exception("The backup could not be restored")
        plain = isinstance(error, backup_service.BackupError)
        answer["error"] = str(error) if plain else f"{getattr(error, 'strerror', None) or type(error).__name__}"
    answer["at"] = backup_service._now()
    try:
        os.makedirs(os.path.join(data_dir, "backups"), exist_ok=True)
        _write(os.path.join(data_dir, RESULT_FILE), answer)
    except OSError:
        logger.exception("The result of the restore could not be written down")
    shutil.rmtree(folder, ignore_errors=True)


def result(data_dir: str) -> Optional[Dict[str, Any]]:
    """How the last restore through the app ended."""
    return _read(os.path.join(data_dir, RESULT_FILE))


def main(arguments: List[str]) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    started = time.monotonic()
    carry_out(arguments[0])
    print(f"Restoring has ended ({time.monotonic() - started:.0f} s).", flush=True)
