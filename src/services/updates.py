"""The app's automatic updates: which jobs exist and in which order. Works in any asyncio process:

    app.add_event_handler("startup", update_scheduler.start)
    app.add_event_handler("shutdown", update_scheduler.stop)
"""

from src.services.price_collection import PriceArchive, PriceCollection
from src.services.sources import SourceClient
from src.services.update_scheduler import UpdateScheduler

price_archive = PriceArchive()
update_scheduler = UpdateScheduler(PriceCollection(SourceClient(), price_archive).jobs())
