"""Assembles the server: API, pictures, web app, sign-in and background work.

:func:`create_app` has no side effects; the work of a running server starts and
ends in :func:`lifespan`. So tests and the schema export can build the app
without a server.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict

from fastapi import FastAPI
from starlette.middleware.gzip import GZipMiddleware

from src.api.auth_routes import router as auth_router
from src.api.backup_routes import router as backup_router
from src.api.docs import build_docs_router
from src.api.errors import ERROR_RESPONSES, UnexpectedErrorMiddleware, install_error_handlers
from src.api.routes import router as area_router
from src.api.routes_users import public_router as public_users_router
from src.api.routes_session import public_router as public_session_router
from src.api.routes_session import router as session_router
from src.core.audit import audit
from src.core.persistence import persistence
from src.services import automatic_backup, background, older_choices
from src.services.auth_middleware import AuthenticationMiddleware
from src.services.deleted_collections import DeletedCollections
from src.services.deck_proposals import finish_interrupted
from src.services.history_events import history_events
from src.services.scan_timestamp_migration import migrate_all
from src.services.updates import catalog_updates, update_scheduler
from src.services.ygo_api import ygo_service
from src.web import live, media, opening_news, owned_pictures, pages  # noqa: F401  (opening_news and owned_pictures register themselves)
from src.web.data_guard import DataGuardMiddleware, data_guard
from src.web.idempotency import IdempotencyMiddleware
from src.web.security import SecurityHeadersMiddleware
from src.web.shutdown import RunningRequestsMiddleware

TITLE = "OpenYuGi API"
logger = logging.getLogger(__name__)

API_VERSION = "1"
DESCRIPTION = "Authenticate with a browser session or `Authorization: Bearer <api key>`. See docs/API.md."
API_ROUTERS = (area_router, auth_router, backup_router, public_users_router, public_session_router, session_router)
DATA_FOLDERS = ("data/images", "data/img", "data/sets", "data/flags", "data/collections/storage")


def _migrate_scanner_timestamps() -> None:
    """#573: move scanner timestamps out of purchase_date once (idempotent, audited)."""
    threading.Thread(target=migrate_all, args=(persistence,), name="scan-timestamp-migration", daemon=True).start()


async def _stop() -> None:
    """Every request has ended by now (``src.web.server``), and with it every change is saved. The updates and the other
    services stop, and last the history worker, so that it writes all their entries."""
    await background.run("stop of the automatic updates", update_scheduler.stop)
    await background.stop_all()
    await background.run("unfinished operations", lambda: catalog_updates.repair.operations.stop())
    await background.run("history retry worker", audit.stop_retry_worker)


@asynccontextmanager
def _take_over_account() -> None:
    """Multi-user: the single-user version's account becomes the first administrator (docs/MultiUser.md)."""
    from src.services.users import user_store

    user_store.list()


def _finish_deletions() -> None:
    from src.services import account_deletion

    account_deletion.finish_interrupted()


async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    for folder in DATA_FOLDERS:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as error:  # a full disk: what is there can still be looked at
            logger.error("The folder %s could not be made: %s", folder, error)
    data_guard.start()
    live.channel.start()
    await background.run("backup before the update", automatic_backup.before_update)  # before anything changes the data
    await background.run("accounts", _take_over_account)  # multi-user: at one known moment, after that backup
    await background.run("account deletions", _finish_deletions)  # multi-user: one that was cut off is finished
    # Write history entries that were spooled because a previous write failed, and keep retrying.
    await background.run("history recovery", audit.recover)
    await background.run("interrupted renames", persistence.finish_renames)  # first, so that every collection is there
    # Finish changes of several files that a crash interrupted, before any request sees them.
    # Through the repair, which has registered its own part of an operation then.
    await background.run("interrupted operations", lambda: catalog_updates.repair.operations.start())
    await background.run("interrupted deck suggestions", finish_interrupted)
    await background.run("interrupted deletions", lambda: DeletedCollections(persistence).finish())
    await background.run("scanner timestamps", _migrate_scanner_timestamps)
    await background.run("history retry worker", audit.start_retry_worker)
    await background.run("history events", history_events.warm)
    await background.run("choices of the older pages", older_choices.take_over)
    # Move catalog edits made before the overlay existed into it (retries while offline).
    await background.run("catalog overlay migration", ygo_service.start_overlay_migration)
    await background.run("automatic updates", update_scheduler.start)
    await background.start_all()
    try:
        yield
    finally:
        await _stop()
        live.channel.stop()


def openapi_document() -> Dict[str, Any]:
    """The schema of ``/api/v1``, the source of the web app's types (``web/openapi.json``)."""
    return _with_api(FastAPI(title=TITLE, version=API_VERSION, description=DESCRIPTION)).openapi()


def _with_api(app: FastAPI) -> FastAPI:
    for router in API_ROUTERS:
        app.include_router(router, responses=ERROR_RESPONSES)
    return app


def create_app() -> FastAPI:
    # The built-in docs pages would load scripts from another site; see src/api/docs.py.
    app = FastAPI(title=TITLE, version=API_VERSION, lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    _with_api(app)
    app.include_router(build_docs_router(openapi_document))
    app.include_router(media.router)
    if os.environ.get("OPENYUGI_ENABLE_DEBUG_STATIC", "").lower() in {"1", "true", "yes"}:
        app.include_router(media.debug_router)
    app.include_router(pages.router)  # last: it answers every other address
    install_error_handlers(app)
    app.add_middleware(IdempotencyMiddleware)
    app.add_middleware(AuthenticationMiddleware)
    app.add_middleware(DataGuardMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)  # leaves pictures and zip files alone
    app.add_middleware(UnexpectedErrorMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)  # around the others, so refusals and errors carry the headers too
    app.add_middleware(RunningRequestsMiddleware)
    return app
