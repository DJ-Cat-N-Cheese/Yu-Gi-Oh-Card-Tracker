"""Whose data an operation works on (multi-user; docs/MultiUser.md).

Every account has a data folder of its own. The account taken over from the single-user installation keeps the
original layout, ``data/`` itself: nothing of an existing installation moves. Every other account has
``data/users/<account id>/`` with the same layout below it. Shared data (card databases, pictures, prices, indexes)
stays in ``data/`` for everybody and is never reached through this module.

The account comes from the actor of the operation (``actor_context``): the middleware sets it for every request, and it
follows into threads. Code without an account (the command line, jobs started by the server itself) works on the
taken-over account's data, as the single-user version did; a job for every account names each one (``acting_as``).

A folder is named by the account's immutable id only, checked to be 32 hexadecimal characters, so no name a person
types can ever lead outside ``data/users/``.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import weakref
from collections import OrderedDict
from typing import Any, Callable, Dict, Iterable, Optional

from src.core.actor_context import Actor, acting_as, get_current_actor

DATA_ROOT = "data"
USERS_DIR = os.path.join(DATA_ROOT, "users")
_ID = re.compile(r"^[0-9a-f]{32}$")
_owner_lookup: Optional[Callable[[], Optional[str]]] = None
_every: "weakref.WeakSet[UserScoped]" = weakref.WeakSet()


def set_owner_lookup(lookup: Callable[[], Optional[str]]) -> None:
    """How to find the taken-over account (``users.owner_of_old_keys``); set by ``src.services.users``."""
    global _owner_lookup
    _owner_lookup = lookup


def owner_id() -> Optional[str]:
    return _owner_lookup() if _owner_lookup else None


def current_user_id() -> Optional[str]:
    """The account of the operation; without one, the taken-over account."""
    return get_current_actor().user_id or owner_id()


def user_root(user_id: Optional[str]) -> str:
    """The data folder of an account. Refuses an id that is not one."""
    if user_id is None or user_id == owner_id():
        return DATA_ROOT
    if not isinstance(user_id, str) or not _ID.match(user_id):
        raise ValueError("Not an account id")
    return os.path.join(USERS_DIR, user_id)


def current_root() -> str:
    return user_root(current_user_id())


def _built_as(root: str, factory: Callable[[str], Any]) -> Any:
    """Make an account's instance in that account's context, whatever request asks first: a constructor that registers
    something through another ``UserScoped`` then reaches the same account."""
    user_id = None if root == DATA_ROOT else os.path.basename(root)
    with acting_as(Actor(kind="system", name="system", source="system", user_id=user_id)):
        return factory(root)


class UserScoped:
    """Stands for one service per account: every attribute and call goes to the instance of the current account.

    ``factory(root)`` makes the instance of the account whose data folder is ``root``. ``shared`` names attributes that
    every instance shares with the first one (listener lists, for example), so that code registering a listener once
    at the start reaches every account. At most ``limit`` instances are kept; the taken-over account's always.
    """

    def __init__(self, factory: Callable[[str], Any], shared: Iterable[str] = (), limit: int = 16) -> None:
        object.__setattr__(self, "_factory", factory)
        object.__setattr__(self, "_shared", tuple(shared))
        object.__setattr__(self, "_limit", limit)
        object.__setattr__(self, "_lock", threading.RLock())
        object.__setattr__(self, "_base", None)
        object.__setattr__(self, "_instances", OrderedDict())
        _every.add(self)

    def _base_instance(self) -> Any:
        base = object.__getattribute__(self, "_base")
        if base is None:
            with object.__getattribute__(self, "_lock"):
                base = object.__getattribute__(self, "_base")
                if base is None:
                    base = _built_as(DATA_ROOT, object.__getattribute__(self, "_factory"))
                    object.__setattr__(self, "_base", base)
        return base

    def for_root(self, root: str) -> Any:
        """The instance of the account whose data folder is ``root``."""
        base = self._base_instance()
        if root == DATA_ROOT:
            return base
        instances: "OrderedDict[str, Any]" = object.__getattribute__(self, "_instances")
        with object.__getattribute__(self, "_lock"):
            found = instances.get(root)
            if found is None:
                found = _built_as(root, object.__getattribute__(self, "_factory"))
                for name in object.__getattribute__(self, "_shared"):
                    setattr(found, name, getattr(base, name))
                instances[root] = found
                while len(instances) > object.__getattribute__(self, "_limit"):
                    instances.popitem(last=False)
            else:
                instances.move_to_end(root)
            return found

    def current(self) -> Any:
        return self.for_root(current_root())

    def __getattr__(self, name: str) -> Any:
        return getattr(self.current(), name)

    @property  # type: ignore[misc]
    def __dict__(self) -> Dict[str, Any]:  # what tools that read an object's attributes (pytest's monkeypatch) see
        return vars(self.current())

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self.current(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(self.current(), name)

    def __repr__(self) -> str:
        return f"<UserScoped {self.current()!r}>"


def forget_instances() -> None:
    """Every ``UserScoped`` makes its instances again (tests that change the working directory or the accounts)."""
    for scoped in list(_every):
        with object.__getattribute__(scoped, "_lock"):
            object.__setattr__(scoped, "_base", None)
            object.__getattribute__(scoped, "_instances").clear()


def forget_root(root: str, before: Callable[[Any], None] = lambda instance: None) -> None:
    """Every ``UserScoped`` makes this account's instances again (after its files were restored or it was deleted); the
    other accounts' stay. ``before`` is told each instance that goes, for example to stop its worker."""
    for scoped in list(_every):
        with object.__getattribute__(scoped, "_lock"):
            if root == DATA_ROOT:
                gone = object.__getattribute__(scoped, "_base")
                object.__setattr__(scoped, "_base", None)
            else:
                gone = object.__getattribute__(scoped, "_instances").pop(root, None)
        if gone is not None:
            try:
                before(gone)
            except Exception:  # one service that cannot stop must not keep the others from being made again
                logging.getLogger(__name__).exception("An instance of an account could not be stopped")


def instances_of(scoped: Any) -> Dict[str, Any]:
    """Every instance a ``UserScoped`` made so far, by data folder (for tests and diagnostics)."""
    if not isinstance(scoped, UserScoped):
        return {}
    base = object.__getattribute__(scoped, "_base")
    found = dict(object.__getattribute__(scoped, "_instances"))
    if base is not None:
        found[DATA_ROOT] = base
    return found
