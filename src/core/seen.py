"""Whether something still is as somebody saw it, for changes that say what they were made from (``expected``)."""

from __future__ import annotations

from typing import Any, Mapping, Optional


class ChangedMeanwhile(Exception):
    """Somebody else changed it since. The API answers 409 ``revision_changed``; ``current`` is what it holds now."""

    def __init__(self, current: Any = None) -> None:
        super().__init__("This was changed on another device meanwhile. Look at it and save again.")
        self.current = current


def check_seen(expected: Optional[Mapping[str, Any]], current: Mapping[str, Any]) -> None:
    """Raise unless ``current`` holds what is ``expected``. Nothing and an empty text are the same.

    Call it under the lock of the write.
    """
    now = {name: current.get(name) for name in expected or {}}
    if any(_plain(now[name]) != _plain(value) for name, value in (expected or {}).items()):
        raise ChangedMeanwhile(now)


def _plain(value: Any) -> Any:
    return None if value == "" else value
