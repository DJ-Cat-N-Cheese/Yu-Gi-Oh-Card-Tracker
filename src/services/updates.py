"""The app's automatic updates: which jobs exist and in which order. Works in any asyncio process:

    app.add_event_handler("startup", update_scheduler.start)
    app.add_event_handler("shutdown", update_scheduler.stop)

They have their own schedule (``/api/v1/updates``); what they do right now is also in ``/api/v1/jobs``.
"""

from datetime import timedelta
from typing import Any, Dict

from src.core import live
from src.core.persistence import persistence
from src.services.banlist_service import banlist_service
from src.services.catalog_updates import CatalogUpdates
from src.services.collection_values import CollectionTotals
from src.services.market_products import MarketProducts
from src.services.market_values import PriceBook, product_number
from src.services.jobs import JobRun, jobs
from src.services.price_archive_import import PriceArchiveImport
from src.services.price_collection import PriceArchive, PriceCollection
from src.services.price_thinning import PriceThinning
from src.services.pricing_service import pricing_service
from src.services.printing_ids import printing_ids
from src.services.sealed.shop_products import ShopProducts
from src.services.shown_price import ShownPrices
from src.services.sources import SourceClient
from src.services.update_scheduler import Job, Progress, UpdateScheduler
from src.services.value_job import ValueJob, collection_refs
from src.services.job_child import isolate

_runs: Dict[str, JobRun] = {}


def _tell_jobs(news: Dict[str, Any]) -> None:
    key = news["key"]
    if key not in _runs:
        _runs[key] = jobs.begin(f"update_{key}", news["title"])
    run = _runs[key]
    if news["state"] == "running":
        run.step = news["progress"] or None
        jobs.tell(run)
        return
    del _runs[key]
    numbers = {name: value for name, value in (news["result"] or {}).items() if isinstance(value, int) and not isinstance(value, bool)}
    run.counts.update(numbers)
    jobs.end(run, news["state"], news["error"])
    tell_pages()
    if key == "values":  # calculated, so nothing in the history says it
        live.publish("changes", "changed", {"areas": ["app", "decks", "sealed"]})


def tell_pages() -> None:
    """For open pages: questions, settings or results of the updates changed, which no entry of the history says."""
    live.publish("changes", "changed", {"areas": ["updates"]})


def _history() -> Any:
    from src.services.pricing_service import pricing_service

    return pricing_service.history


def _catalog() -> Any:
    from src.services.ygo_api import ygo_service

    return ygo_service


def _sealed_number(item: str) -> int:
    """Cardmarket's number of a closed product, also of one in the ledger."""
    from src.services.ledger.service import ledger_service
    from src.services.sealed.products import SealedProduct

    if item.startswith("cm-"):
        return product_number(item)
    product = ledger_service.records("product", SealedProduct).get(item)
    return product_number(f"cm-{product.external_ids.get('cardmarket')}") if product else -1


def _fill_rates() -> int:
    from src.services import order_rates
    from src.services.ledger.service import ledger_service

    return order_rates.fill_missing(ledger_service)


async def _set_pictures(report: Progress) -> Dict[str, Any]:
    from src.services import set_pictures

    return await set_pictures.look(report)


source_client = SourceClient()
banlist_service.client = source_client
price_archive = PriceArchive()
pricing_service.history.printing_ids = printing_ids
price_book = PriceBook(price_archive, source_client.store, _history, sealed_number=_sealed_number)
shop_products = ShopProducts(lambda: source_client.store)
collection_totals = CollectionTotals(price_book, lambda: persistence)
shown_prices = ShownPrices(pricing_service, price_book, owned=lambda: collection_refs(persistence), owned_stamp=collection_totals.stamps)
persistence.rename_listeners.append(collection_totals.rename)
persistence.delete_listeners.append(collection_totals.close)
persistence.back_listeners.append(collection_totals.reopen)
value_job = ValueJob(price_book, collection_totals, _catalog)
catalog_updates = CatalogUpdates(source_client)
price_thinning = PriceThinning(price_book.series)
price_collection = PriceCollection(source_client, price_archive, _fill_rates)
update_scheduler = UpdateScheduler(isolate([*price_collection.jobs(),
                                    *MarketProducts(source_client).jobs(), *catalog_updates.jobs(),
                                    Job("set_pictures", "Pictures of sets", "yugipedia", timedelta(days=1), _set_pictures, setting="catalog"),
                                    *banlist_service.jobs(), *value_job.jobs(), *price_thinning.jobs(),
                                    *PriceArchiveImport(source_client, price_collection).jobs()]), listener=_tell_jobs)
