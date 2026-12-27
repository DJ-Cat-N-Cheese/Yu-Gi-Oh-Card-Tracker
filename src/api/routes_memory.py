"""Low Memory mode: ``/api/v1/settings/memory``. Reading needs ``read``; changing the mode needs ``admin``."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from src.api.common import ADMIN, _io_bound, make_router
from src.services import memory_budget

router = make_router("settings")

Mode = Literal["auto", "on", "off"]


class MemoryStatus(BaseModel):
    """What the app found about its container and how it runs expensive work (``docs/Memory.md``)."""

    mode: Mode = Field(description="The owner's choice; auto: on with 6 GB or less")
    low_memory: bool = Field(description="Whether Low Memory mode is in effect now")
    memory_limit_mb: Optional[int] = Field(None, description="The container's (cgroup) or machine's memory, if known")
    cpus: float
    heavy_limit: int = Field(description="Expensive jobs that may run at the same time")
    running: List[str] = Field(description="Expensive jobs running now")
    server_mb: Optional[int] = Field(description="Memory of the server process (resident set); null where the system does not say")


class MemoryModeUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    mode: Mode


def _status() -> MemoryStatus:
    found = memory_budget.summary()
    return MemoryStatus(**{**found, "mode": found["mode"] if found["mode"] in ("auto", "on", "off") else "auto"})


def _set_mode(mode: str) -> None:
    from src.core.config import config_manager

    config_manager.set_low_memory_mode(mode)


@router.get("/settings/memory", response_model=MemoryStatus)
async def get_memory_status() -> MemoryStatus:
    """Low Memory mode, the limits found and the expensive jobs running now."""
    return await _io_bound(_status)


@router.patch("/settings/memory", response_model=MemoryStatus, dependencies=ADMIN)
async def set_memory_mode(request: MemoryModeUpdate) -> MemoryStatus:
    """Choose Low Memory mode: ``auto`` (on with 6 GB or less), ``on`` or ``off``. Takes effect for the next job."""
    await _io_bound(_set_mode, request.mode)
    return await _io_bound(_status)
