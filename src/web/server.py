"""The HTTP server: its limits, and how it stops."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from types import FrameType
from typing import Any, Optional

import uvicorn
from starlette.types import ASGIApp

from src.services import collection_autosave
from src.web import live, shutdown
from src.web.shutdown import running_requests

logger = logging.getLogger(__name__)

MAX_HEADER_BYTES = 64 * 1024  # address line and headers of a request together
MAX_LIVE_MESSAGE_BYTES = 64 * 1024  # what a page may send in one piece on the live channel


def server_config(app: ASGIApp, **options: Any) -> uvicorn.Config:
    """uvicorn's settings for OpenYuGi. The limit for headers belongs to its parser h11."""
    return uvicorn.Config(app, http="h11", h11_max_incomplete_event_size=MAX_HEADER_BYTES, server_header=False,
                          access_log=False, ws_max_size=MAX_LIVE_MESSAGE_BYTES, **options)


class GracefulServer(uvicorn.Server):
    """Stops as described in ``src.web.shutdown``. uvicorn's own time limit must stay off."""

    def __init__(self, config: uvicorn.Config) -> None:
        if config.timeout_graceful_shutdown is not None:
            raise ValueError("uvicorn's limit would cancel running changes")
        super().__init__(config)
        self._first_signal: Optional[float] = None
        self._again = False

    def stop_to_start_again(self) -> None:
        """Ends as after a signal, with every change finished. Whoever called ``run`` then looks at ``start_again``."""
        self._again = self.should_exit = True

    @property
    def start_again(self) -> bool:
        return self._again and self._first_signal is None  # somebody who stops the server meanwhile wants it to stay so

    def handle_exit(self, sig: int, frame: Optional[FrameType]) -> None:
        now = time.monotonic()
        if self._first_signal is None:
            self._first_signal = now
            super().handle_exit(sig, frame)
        # One key press can arrive twice, from the terminal and from a program that started this one.
        elif now - self._first_signal >= shutdown.SECOND_SIGNAL_AFTER_SECONDS:
            self._stop_at_once()

    def _stop_at_once(self) -> None:
        """Whoever asks twice does not want to wait. A thread that is still saving would hold up a normal exit."""
        lost = [str(request) for request in running_requests.must_finish()]
        lost += [f"edits of {name}" for name in collection_autosave.unsaved_files()]
        logger.error("Stopped at once. %s", f"Not finished, probably lost: {', '.join(lost)}" if lost
                     else "Nothing was being changed")
        logging.shutdown()
        sys.stdout.flush()
        os._exit(1)

    async def shutdown(self, sockets=None) -> None:
        live.channel.stop()  # nobody has to wait for whoever waits for news
        cutting = asyncio.create_task(self._cut_off_the_rest())
        try:
            await super().shutdown(sockets=sockets)
        finally:
            cutting.cancel()

    async def _cut_off_the_rest(self) -> None:
        started = time.monotonic()
        next_report = started + shutdown.POLL_SECONDS * 4  # most changes are done by then
        while (waiting := running_requests.must_finish()) or time.monotonic() - started < shutdown.GRACE_SECONDS:
            if waiting and time.monotonic() >= next_report:
                next_report = time.monotonic() + shutdown.REPORT_SECONDS
                logger.warning("Stopping as soon as these changes are finished: %s. To stop at once and lose them, "
                               "press Ctrl+C again", ", ".join(map(str, waiting)))
            await asyncio.sleep(shutdown.POLL_SECONDS)
        await asyncio.sleep(shutdown.POLL_SECONDS * 4)  # the last answer is on its way
        for request in running_requests.all():
            logger.warning("Stopping; cut off: %s", request)
            if request.task is not None:
                request.task.cancel()
        for connection in list(self.server_state.connections):
            if connection.transport is not None:
                connection.transport.abort()
