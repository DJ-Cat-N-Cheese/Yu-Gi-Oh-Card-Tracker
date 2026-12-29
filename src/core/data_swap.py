"""Puts another folder in the place of the data folder: whole or not at all, also if the process is killed at any moment.

What is being done stands in a journal beside the data. The new folder has to be complete before the journal is
written; from then on the swap only goes forward, and whoever finds the journal finishes it (:func:`forward`).

Usually the two folders change their names. The data folder can also be a volume of its own, as in Docker; then it
cannot be renamed, and nothing outside it is on the same disk. So all of this lives in ``data/.restore/`` there, and the
swap moves what is in the folders. Whoever calls holds the lock of :mod:`src.core.waiting_restore`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

INNER = ".restore"  # in a data folder that is a volume of its own
KEPT = re.compile(r"(\d{8}-\d{6})(-\d{6})?(-\d+)?")
READY, HALF, SWAPPED = "ready", "half", "swapped"


def write_json(path: str, value: Any) -> None:
    temporary = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def read_json(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as file:
            value = json.load(file)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def is_volume(data_dir: str) -> bool:
    """Whether the folder itself cannot be renamed, or not to a place beside it."""
    path = os.path.abspath(data_dir)
    parent = os.path.dirname(path)
    if not os.path.isdir(path):
        return False
    if os.path.ismount(path) or os.stat(path).st_dev != os.stat(parent).st_dev or not os.access(parent, os.W_OK):
        return True
    if not sys.platform.startswith("linux"):
        return False
    try:  # a folder of the same disk that is mounted here, as Docker does it
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as file:
            mounts = {line.split()[4].replace("\\040", " ").replace("\\134", "\\") for line in file}
    except (OSError, IndexError):
        return False
    return os.path.realpath(path) in mounts


def beside(data_dir: str, what: str) -> str:
    """The place of a file or folder that belongs to a restore."""
    path = os.path.abspath(data_dir)
    if is_volume(path):
        return os.path.join(path, INNER, what)
    return os.path.join(os.path.dirname(path), f".{os.path.basename(path)}-{what}")


def make_place(data_dir: str) -> None:
    os.makedirs(os.path.dirname(beside(data_dir, "x")), exist_ok=True)


def left(data_dir: str, start: str = "") -> List[str]:
    """Files and folders of :func:`beside` that are there, by what they are."""
    folder, prefix = os.path.split(beside(data_dir, ""))
    try:
        return sorted(name[len(prefix):] for name in os.listdir(folder) if name.startswith(prefix + start))
    except OSError:
        return []


def folder_for_old(data_dir: str, stamp: str) -> str:
    """Where the data from before is kept."""
    path = os.path.abspath(data_dir)
    base = os.path.join(path, INNER, f"before-{stamp}") if is_volume(path) else f"{path}.pre-restore-{stamp}"
    found, number = base, 0
    while os.path.lexists(found):
        number += 1
        found = f"{base}-{number}"
    return found


def kept(data_dir: str) -> List[Tuple[str, str]]:
    """The folders of :func:`folder_for_old` that are there, the newest first: path and time (``20261222-100000``)."""
    folder, prefix = os.path.split(folder_for_old(data_dir, ""))
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    found = []
    for name in names:
        time = KEPT.fullmatch(name[len(prefix):]) if name.startswith(prefix) else None
        path = os.path.join(folder, name)
        if time and _is_time(time[1]) and os.path.isdir(path) and not os.path.islink(path):
            found.append((path, time[1]))
    return sorted(found, reverse=True)


def _is_time(text: str) -> bool:
    try:
        return bool(datetime.strptime(text, "%Y%m%d-%H%M%S"))
    except ValueError:
        return False  # somebody else has named this folder


def shown(data_dir: str, folder: str) -> str:
    """The name of a kept folder for people: from the folder in which the data folder is."""
    return os.path.relpath(folder, os.path.dirname(os.path.abspath(data_dir))).replace(os.sep, "/")


# ------------------------------------------------------------------ the swap
def _journal(data_dir: str) -> str:
    return beside(data_dir, "swap.json")


def read(data_dir: str) -> Optional[Dict[str, Any]]:
    return read_json(_journal(data_dir))


def forget(data_dir: str) -> None:
    try:
        os.remove(_journal(data_dir))
    except FileNotFoundError:
        pass


def begin(data_dir: str, new: str, old: str, move: Iterable[str], **facts: Any) -> Dict[str, Any]:
    """``new`` is complete. ``move``: folders of the present data that go over instead of being copied. ``facts`` are
    kept for whoever finishes it."""
    journal = {**facts, "state": READY, "new": os.path.basename(new), "old": os.path.basename(old), "inner": is_volume(data_dir),
               "move": [name for name in move if os.path.lexists(os.path.join(data_dir, name)) and not os.path.lexists(os.path.join(new, name))]}
    write_json(_journal(data_dir), journal)
    return journal


def paths(data_dir: str, journal: Dict[str, Any]) -> Dict[str, str]:
    path = os.path.abspath(data_dir)
    folder = os.path.join(path, INNER) if journal["inner"] else os.path.dirname(path)
    return {name: os.path.join(folder, journal[name]) for name in ("new", "old")}


def _state(data_dir: str, journal: Dict[str, Any], state: str) -> None:
    write_json(_journal(data_dir), {**journal, "state": state})
    journal["state"] = state


def _move_all(source: str, target: str, but: Iterable[str] = ()) -> None:
    for name in os.listdir(source):
        if name != INNER and name not in but:
            os.replace(os.path.join(source, name), os.path.join(target, name))


def _move_some(names: Iterable[str], source: str, target: str) -> None:
    for name in names:
        if os.path.lexists(os.path.join(source, name)) and not os.path.lexists(os.path.join(target, name)):
            os.makedirs(os.path.dirname(os.path.join(target, name)), exist_ok=True)  # one may stand in a folder of its own
            os.replace(os.path.join(source, name), os.path.join(target, name))


def forward(data_dir: str, journal: Dict[str, Any]) -> None:
    """Finish the swap, from wherever it was left. If a folder cannot be moved, everything goes back and it raises."""
    try:
        _forward(os.path.abspath(data_dir), journal)
    except OSError:
        _back(os.path.abspath(data_dir), journal)
        raise


def _forward(data: str, journal: Dict[str, Any]) -> None:
    new, old = paths(data, journal).values()
    if journal["state"] == READY and journal["inner"]:
        os.makedirs(old, exist_ok=True)
        _move_some(journal["move"], data, new)
        _move_all(data, old)
        _state(data, journal, HALF)
    if journal["state"] == HALF:
        _move_all(new, data)
    elif journal["state"] == READY and os.path.isdir(new):
        if os.path.lexists(data) and not os.path.lexists(old):
            _move_some(journal["move"], data, new)
            os.replace(data, old)
        os.replace(new, data)
    if journal["state"] != SWAPPED:
        try:
            _state(data, journal, SWAPPED)
        except OSError:  # no room to write it down; it is done all the same
            journal["state"] = SWAPPED
        if journal["inner"]:
            shutil.rmtree(new, ignore_errors=True)


def _back(data: str, journal: Dict[str, Any]) -> None:
    new, old = paths(data, journal).values()
    if journal["inner"]:
        if journal["state"] == HALF:
            _move_all(data, new)
            _state(data, journal, READY)  # from here on what is in the data folder is the old data again
        if os.path.isdir(old):
            _move_all(old, data)
            os.rmdir(old)
    elif not os.path.lexists(data) and os.path.lexists(old):
        os.replace(old, data)
    _move_some(journal["move"], new, data)
    forget(data)
    if not journal.get("keep_new"):  # then it is the only copy of its data
        shutil.rmtree(new, ignore_errors=True)
