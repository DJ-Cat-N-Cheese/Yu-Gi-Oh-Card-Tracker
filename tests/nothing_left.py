"""A test leaves nothing behind: what it wrote into the shared folder is deleted, and what the modules and services of the
app remember is as before. So no test sees another one, in whatever order they run."""

from __future__ import annotations

import os
import shutil
import sys
from collections import deque
from contextlib import contextmanager
from types import ModuleType
from typing import Any, Dict, Iterator, List, Tuple

CONTAINERS = (dict, list, set, deque)  # and what is made from them, like OrderedDict and Counter
MANY = 5000  # entries: a table that long is no state of a service


def _is_ours(value: Any) -> bool:
    kind = type(value)
    return getattr(kind, "__module__", "").startswith("src.") and hasattr(value, "__dict__") and not isinstance(value, type)


def _same(now: Any, then: Any) -> bool:
    """The very same entries, without comparing whole cards."""
    if len(now) != len(then):
        return False
    if isinstance(now, dict):
        return all(a is b and now[a] is then[b] for a, b in zip(now, then))
    return now == then if isinstance(now, set) else all(a is b for a, b in zip(now, then))


def _put_back(now: Any, then: Any) -> None:
    now.clear()
    now.update(then) if isinstance(now, (dict, set)) else now.extend(then)


class Memory:
    """The global names of all modules of the app, and the attributes of the services they hold."""

    def __init__(self) -> None:
        self.names: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        self.containers: List[Tuple[Any, Any]] = []
        self.cached: List[Any] = []
        self.seen: set = set()
        self.add_new()

    def add_new(self) -> None:
        """Modules that were loaded since. What is known already is as it was, because every test puts it back."""
        waiting: List[Any] = []
        for name, module in list(sys.modules.items()):
            if name.startswith("src.") and isinstance(module, ModuleType) and id(module) not in self.seen:
                self.seen.add(id(module))
                self._keep(vars(module), self.seen, waiting, is_module=True)
        while waiting:
            self._keep(vars(waiting.pop()), self.seen, waiting)

    def _keep(self, names: Dict[str, Any], seen: set, waiting: List[Any], is_module: bool = False) -> None:
        self.names.append((names, dict(names)))
        for name, value in names.items():
            if id(value) in seen:
                continue
            if isinstance(value, CONTAINERS):
                if not (is_module and name.isupper() and value) and not name.startswith("__") and len(value) <= MANY:
                    seen.add(id(value))
                    self.containers.append((value, value.copy()))
            elif _is_ours(value):
                seen.add(id(value))
                waiting.append(value)
            elif is_module and hasattr(value, "cache_clear") and value.cache_info().currsize == 0:
                self.cached.append(value)

    def restore(self) -> None:
        for now, then in self.names:
            for name, value in then.items():
                if now.get(name, self) is not value:
                    now[name] = value
            if len(now) > len(then) and "__spec__" not in now:  # a service; a module may have loaded another one
                for name in now.keys() - then.keys():
                    del now[name]
        for now, then in self.containers:
            if not _same(now, then):
                _put_back(now, then)
        for function in self.cached:
            function.cache_clear()


def _files(folder: str) -> Dict[str, bytes]:
    found = {}
    for root, folders, names in os.walk(folder):
        for name in folders:
            found[os.path.join(root, name)] = None
        for name in names:
            with open(os.path.join(root, name), "rb") as handle:
                found[os.path.join(root, name)] = handle.read()
    return found


def _clear(folder: str, before: Dict[str, bytes]) -> None:
    for entry in os.scandir(folder):
        shutil.rmtree(entry.path, ignore_errors=True) if entry.is_dir(follow_symlinks=False) else os.unlink(entry.path)
    for path, content in before.items():
        if content is None:
            os.makedirs(path, exist_ok=True)
        else:
            with open(path, "wb") as handle:
                handle.write(content)


@contextmanager
def nothing_left(folder: str, memory: Memory) -> Iterator[None]:
    files = _files(folder)
    memory.add_new()
    try:
        yield
    finally:
        os.chdir(folder)
        memory.restore()
        _clear(folder, files)
