"""What the scan lab shows about the running scanner: its last decisions about camera pictures, and limits that can be
changed until the app restarts. The scanner tells both here, so the lab does not have to know how it works.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional

KEEP = 50
_lock = threading.Lock()
_decisions: Deque[Dict[str, Any]] = deque(maxlen=KEEP)
_limits: Dict[str, "Limit"] = {}
_changed: Dict[str, float] = {}


def decided(used: bool, reason: Optional[str] = None, card: Optional[str] = None, measured: Optional[Mapping[str, float]] = None) -> None:
    """After every camera picture. ``reason``: why it was not used, or what is open about the card. In memory only, and
    never with a picture or the text that was read. ``measured``: such as sharpness and brightness."""
    row = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "used": used, "reason": reason, "card": card,
           "measured": {str(name): round(float(value), 2) for name, value in (measured or {}).items()}}
    with _lock:
        _decisions.append(row)


def decisions() -> List[Dict[str, Any]]:
    """The newest first."""
    with _lock:
        return list(reversed(_decisions))


@dataclass(frozen=True)
class Limit:
    """``apply`` gets a new value, for every scan from now on."""

    name: str
    label: str
    low: float
    high: float
    step: float
    default: float
    apply: Callable[[float], None]


def offer(limit: Limit) -> None:
    """The scanner names a limit that is safe to change. Offered again, a value that was chosen stays."""
    with _lock:
        _limits[limit.name] = limit
        chosen = _changed.get(limit.name)
    if chosen is not None:
        limit.apply(chosen)


def limits() -> List[Dict[str, Any]]:
    with _lock:
        return [{**{key: getattr(one, key) for key in ("name", "label", "low", "high", "step", "default")},
                 "value": _changed.get(one.name, one.default)} for one in _limits.values()]


def change(name: str, value: Optional[float]) -> bool:
    """``None``: back to the default. False if there is no such limit; ``ValueError`` outside its bounds."""
    with _lock:
        limit = _limits.get(name)
    if limit is None:
        return False
    wanted = limit.default if value is None else float(value)
    if not limit.low <= wanted <= limit.high:
        raise ValueError(f"{limit.label} is between {limit.low:g} and {limit.high:g}")
    limit.apply(wanted)
    with _lock:
        if value is None:
            _changed.pop(name, None)
        else:
            _changed[name] = wanted
    return True
