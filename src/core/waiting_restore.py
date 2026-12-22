"""A backup is restored while no server works with the data.

A running app holds a lot of the data in memory, in many places. So a restore through the web app only puts the
checked backup beside ``data/`` (:func:`put`). The server then finishes the changes that are being made, refuses
all others (``src.web.data_guard``) and starts itself again (:func:`start_again`). The first thing the new process
does, before it reads anything, is the restore (:func:`carry_out`).

Only one process at a time does any of this: a lock of the operating system (:func:`alone`) covers it from the moment a
server takes a backup until that server has ended, and the whole restore with all tidying. A second start waits. If a
process is killed, the next one goes on where it was (``src.core.data_swap``).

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
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

from src.core import data_swap, restoring_page
from src.core.data_swap import read_json as _read, write_json as _write
from src.core.process_lock import LockTimeout, one_turn

logger = logging.getLogger(__name__)

ARGUMENT = "--restore-waiting"
AGAIN = "OPENYUGI_STARTED_AGAIN"
NAME_FILE = "restored.json"
RESULT_FILE = os.path.join("backups", "last_restore.json")
BUNDLE, HOW, PROGRESS = "backup.zip", "how.json", "progress.json"
WAITING = "restore-waiting"
FOR_EVER = 7 * 24 * 3600.0  # seconds; the lock ends with its process
STANDS_STILL = 5 * 60.0  # seconds without another file; then whoever waits is told which process that is
MERGE = "merge.json"
MOST_TRIES = 3  # it is tried again after a power cut, but not for ever


def folder_of(data_dir: str) -> str:
    return data_swap.beside(data_dir, WAITING)


class Busy(RuntimeError):
    """Another restore of the same data is going on."""


@contextmanager
def alone(data_dir: str, wait: float = FOR_EVER) -> Iterator[None]:
    """Nobody else restores this data meanwhile, in this process or another."""
    data_swap.make_place(data_dir)
    try:
        with one_turn(data_swap.beside(data_dir, "restore.lock"), wait):
            yield
    except LockTimeout as error:
        raise Busy("Another backup is being restored") from error


_held: List[Any] = []  # the lock of a server that has taken a backup: until it has ended, nobody restores


def let_go() -> None:
    while _held:
        _held.pop().__exit__(None, None, None)


# ------------------------------------------------------------------ which data this is
def name_of(data_dir: str) -> str:
    """Changes with every restore. ``first``: nothing was ever restored here."""
    return str((_read(os.path.join(data_dir, NAME_FILE)) or {}).get("id") or "first")


def give_name(folder: str) -> None:
    _write(os.path.join(folder, NAME_FILE), {"id": uuid.uuid4().hex})


# ------------------------------------------------------------------ before the restart
def put(bundle: str, data_dir: str, mode: str, legacy: bool, actor: Dict[str, Any]) -> str:
    """Take the checked ``bundle`` for the next start. With the mode ``back`` it is the name of the folder with the data
    from before, as in the last result. Returns the id under which :func:`result` answers. From now on
    this process holds the lock. ``Busy``: a backup is waiting already."""
    lock = alone(data_dir, 0.0)
    lock.__enter__()
    try:
        restore = _put(bundle, data_dir, mode, legacy, actor)
    except BaseException:
        lock.__exit__(None, None, None)
        raise
    _held.append(lock)
    return restore


def _put(bundle: str, data_dir: str, mode: str, legacy: bool, actor: Dict[str, Any]) -> str:
    folder = folder_of(data_dir)
    shutil.rmtree(folder, ignore_errors=True)
    os.mkdir(folder, 0o700)
    try:
        if mode != "back":
            shutil.move(bundle, os.path.join(folder, BUNDLE))
        restore = uuid.uuid4().hex
        # Last, and all at once: without it nothing is restored.
        _write(os.path.join(folder, HOW), {"id": restore, "mode": mode, "legacy": legacy, "actor": actor, "tries": 0, **({"folder": bundle} if mode == "back" else {})})
        tell(data_dir)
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
        if os.name != "nt":
            let_go()  # at once also for processes that this one has started
        if os.name == "nt":  # exec would leave the console to two programs
            for thread in threading.enumerate():
                if thread.name == "jobs":  # its last step may still write; elsewhere it ends with this process
                    thread.join()
            let_go()
            raise SystemExit(subprocess.run(command, env=environment, check=False).returncode)
        os.execve(sys.executable, command, environment)
    except OSError as error:
        logger.error("OpenYuGi could not start again by itself, please start it: %s", error)


def was_started_again() -> bool:
    return os.environ.pop(AGAIN, None) is not None


# ------------------------------------------------------------------ at the start
def _to_do(data_dir: str) -> bool:
    """Something waits, or a restore was stopped in the middle."""
    return data_swap.read(data_dir) is not None or any(
        what == WAITING or what.startswith(("restore-", "new-", "series-")) for what in data_swap.left(data_dir))


def words(data_dir: str) -> str:
    """For whoever waits for the app."""
    now = _read(os.path.join(folder_of(data_dir), PROGRESS)) or {}
    done, total = now.get("done"), now.get("total")
    text = "Restoring, please wait." + (f" {done:,} of {total:,} files" if total else "")
    try:
        still = time.time() - os.path.getmtime(os.path.join(folder_of(data_dir), PROGRESS))
    except OSError:
        return text
    if still < STANDS_STILL or not now.get("process"):
        return text
    return (f"{text}. Nothing has moved for {still / 60:.0f} minutes. With a large backup that can be right. If it stays so, end the "
            f"process {now['process']} on the computer with OpenYuGi; the restore then goes on, and nothing is lost.")


def tell(data_dir: str, done: int = 0, total: int = 0) -> None:
    """How far it is, and which process does it, for :func:`words`."""
    folder = folder_of(data_dir)
    if os.path.isdir(folder):
        try:
            with open(os.path.join(folder, f"{PROGRESS}.new"), "w", encoding="utf-8") as file:
                json.dump({"done": done, "total": total, "process": os.getpid()}, file)
            os.replace(os.path.join(folder, f"{PROGRESS}.new"), os.path.join(folder, PROGRESS))
        except OSError:
            pass  # only for show


def before_start(main_file: str, data_dir: str = "data", address: Optional[Tuple[str, int]] = None) -> None:
    """Restores what waits, in a process of its own: this one has not read anything yet and goes on with the new data.
    If another process restores already, or has yet to finish its changes, this waits for it. ``address`` says so
    meanwhile."""
    if not _to_do(data_dir):
        return
    print("OpenYuGi restores a backup. This can take some minutes.", flush=True)
    command = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(main_file)]
    with restoring_page.shown(address, lambda: words(data_dir)):
        for _ in range(MOST_TRIES + 2):  # it writes down each try, and gives up by itself
            subprocess.run([*command, ARGUMENT, os.path.abspath(data_dir)], check=False)
            if not _to_do(data_dir):
                return
    if data_swap.read(data_dir) is not None:
        raise SystemExit("The backup is only partly restored. Please start OpenYuGi again. Nothing is lost: the data "
                         "from before is in a folder beside the data folder.")


def carry_out(data_dir: str) -> None:
    """Only while nothing else uses the data. Whatever happens, the app can start afterwards."""
    let_go()
    with alone(data_dir):
        _carry_out(data_dir)


def _carry_out(data_dir: str) -> None:
    from src.core.actor_context import Actor, acting_as
    from src.services import backup_service

    folder = folder_of(data_dir)
    how = _read(os.path.join(folder, HOW))
    swap = data_swap.read(data_dir)
    tell(data_dir)
    goes_on = swap is not None and how is not None and swap.get("restore") == how["id"]
    if swap is not None and not goes_on:  # of a restore from the command line
        try:
            data_swap.forward(data_dir, swap)
        except OSError:
            logger.exception("The new data could not be put in its place, so the data from before stays")
        data_swap.forget(data_dir)
    if not goes_on:
        backup_service.tidy_left_restore(data_dir)
    if how is None:  # nothing waits, or it was never put there completely
        shutil.rmtree(folder, ignore_errors=True)
        return
    if (result(data_dir) or {}).get("id") != how["id"]:  # else it was stopped while it tidied up
        answer: Dict[str, Any] = {"id": how["id"], "mode": how["mode"], "ok": False}
        try:
            if not goes_on:
                how["tries"] += 1
                _write(os.path.join(folder, HOW), how)
                if how["tries"] > MOST_TRIES:
                    raise backup_service.BackupError("OpenYuGi was stopped each time while it restored the backup")
            with acting_as(Actor(**how["actor"])):
                report = (backup_service.go_back_alone(data_dir, how["folder"], how["id"]) if how["mode"] == "back" else
                          backup_service.restore_alone(os.path.join(folder, BUNDLE), data_dir, how["mode"], how["legacy"], how["id"]))
            answer.update(ok=report["verified"], files=report["restored_files"], mismatched=report["mismatched"])
            if not report["verified"]:
                answer["error"] = "Not every file is as it is in the backup"
        except Exception as error:
            logger.exception("The backup could not be restored")
            plain = isinstance(error, backup_service.BackupError)
            answer["error"] = str(error) if plain else f"{getattr(error, 'strerror', None) or type(error).__name__}"
        swap = data_swap.read(data_dir)
        if swap is not None:  # the data was replaced, whatever came afterwards
            old = data_swap.paths(data_dir, swap)["old"]
            answer.update(files=answer.get("files") or swap["restored_files"],
                          kept_in=data_swap.shown(data_dir, old) if os.path.isdir(old) else None)
        answer["at"] = backup_service._now()
        try:
            os.makedirs(os.path.join(data_dir, "backups"), exist_ok=True)
            _write(os.path.join(data_dir, RESULT_FILE), answer)
        except OSError:
            logger.exception("The result of the restore could not be written down")
    try:
        os.remove(os.path.join(folder, HOW))  # first: without it nobody restores again
    except OSError:
        logger.exception("A backup that was restored could not be removed")
    data_swap.forget(data_dir)
    backup_service.tidy_left_restore(data_dir)
    shutil.rmtree(folder, ignore_errors=True)


def result(data_dir: str) -> Optional[Dict[str, Any]]:
    """How the last restore through the app ended."""
    return _read(os.path.join(data_dir, RESULT_FILE))


def main(arguments: List[str]) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    started = time.monotonic()
    carry_out(arguments[0])
    print(f"Restoring has ended ({time.monotonic() - started:.0f} s).", flush=True)
