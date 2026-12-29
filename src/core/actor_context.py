"""Request-scoped actor context: who is performing the current operation.

The authentication middleware sets the actor for each HTTP request; services
(for example the history log) read it with :func:`get_current_actor`. Code that
runs outside a request (UI event handlers, CLI, background jobs) sees the
default local user unless it wraps its work in :func:`acting_as`.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True)
class Actor:
    kind: str  # "user" | "api_key" | "system"
    name: str
    key_id: str | None = None
    source: str = "ui"  # "ui" | "api" | "mcp" | "import" | "scan" | "system"
    # Multi-user: whose data the operation works on (immutable account id); None outside a signed-in request.
    user_id: str | None = None

    @property
    def sender(self) -> str:
        """Whose ``Idempotency-Key`` it is: two users or API keys may choose the same one."""
        return f"{self.kind}:{self.key_id or self.name}"


DEFAULT_ACTOR = Actor(kind="user", name="local-user", source="ui")

_current_actor: ContextVar[Actor] = ContextVar("openyugi_current_actor", default=DEFAULT_ACTOR)


def get_current_actor() -> Actor:
    """Return the actor for the current context (default: the local UI user)."""
    return _current_actor.get()


def set_current_actor(actor: Actor) -> Token[Actor]:
    """Set the actor for the current context; pass the token to reset it."""
    return _current_actor.set(actor)


def reset_current_actor(token: Token[Actor]) -> None:
    """Restore the actor that was active before the matching set call."""
    _current_actor.reset(token)


@contextmanager
def acting_as(actor: Actor) -> Iterator[Actor]:
    """Run a block as ``actor`` and restore the previous actor afterwards."""
    token = set_current_actor(actor)
    try:
        yield actor
    finally:
        reset_current_actor(token)
