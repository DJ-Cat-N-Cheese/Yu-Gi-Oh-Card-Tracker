"""Scans waiting for a decision (``/api/v1``). Empty until its screen is built."""

from src.api.common import make_router

router = make_router("review")
