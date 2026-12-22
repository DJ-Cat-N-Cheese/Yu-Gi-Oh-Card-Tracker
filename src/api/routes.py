"""The single place where the ``/api/v1`` area routers are registered.

Each area lives in its own module and creates its router with
``src.api.common.make_router`` (default scope rule: GET needs ``read``,
mutations need ``write``; admin routes add ``dependencies=ADMIN``). To add an
area, create ``src/api/routes_<area>.py`` and append its router to
``AREA_ROUTERS`` below; ``main.py`` and the OpenAPI docs pick it up from
``router``.
"""

from fastapi import APIRouter

from src.api import (
    routes_catalog,
    routes_collections,
    routes_db,
    routes_decks,
    routes_history,
    routes_images,
    routes_imports,
    routes_ledger,
    routes_results,
    routes_old_orders,
    routes_openings,
    routes_prices,
    routes_purchases,
    routes_scan,
    routes_sealed,
    routes_settings,
    routes_storage,
    routes_undo,
    routes_updates,
    routes_values,
)
from src.api.common import ADMIN, _io_bound  # noqa: F401  (re-exported for older imports)

AREA_ROUTERS = [
    routes_catalog.router,
    routes_collections.router,
    routes_db.router,
    routes_decks.router,
    routes_history.router,
    routes_images.router,
    routes_imports.router,
    routes_ledger.router,
    routes_results.router,
    routes_old_orders.router,
    routes_openings.router,
    routes_prices.router,
    routes_purchases.router,
    routes_scan.router,
    routes_sealed.router,
    routes_settings.router,
    routes_storage.router,
    routes_undo.router,
    routes_updates.router,
    routes_values.router,
]

router = APIRouter()
for _area_router in AREA_ROUTERS:
    router.include_router(_area_router)
