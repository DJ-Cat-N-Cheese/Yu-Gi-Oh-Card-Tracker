"""TCGplayer's product list. Invented products."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services.market_products import DOCUMENT, MarketProducts
from src.services.price_collection import TCGCSV
from src.services.sources import Response, SourceClient, SourceError, SourceStore
from tests.test_sources import settings


@pytest.fixture
def make(tmp_path):
    clock, calls, fail = SimpleNamespace(now=datetime(2026, 12, 22, tzinfo=timezone.utc)), [], {}
    pages = {TCGCSV + "tcgplayer/2/groups": {"results": [{"groupId": g, "name": f"Set {g}"} for g in (7, 8)]}}
    for g in (7, 8):
        pages[f"{TCGCSV}tcgplayer/2/{g}/products"] = {"results": [
            {"productId": g * 10, "name": "Card", "extendedData": [{"name": "Number", "value": f"INV-EN{g}"}, {"name": "Rarity", "value": "Rare"}]},
            {"productId": g * 10 + 1, "name": "Box", "extendedData": []}]}

    async def site(url, params, headers):
        calls.append(url)
        return Response(fail.get(url, 200), {}, json.dumps(pages[url]).encode())

    async def sleep(_):
        return None

    client = SourceClient(SourceStore(str(tmp_path)), settings(), site, sleep, lambda: clock.now)
    return SimpleNamespace(job=MarketProducts(client), store=client.store, pages=pages, calls=calls, fail=fail, clock=clock)


def test_an_interrupted_list_continues_and_is_complete(make):
    last = f"{TCGCSV}tcgplayer/2/8/products"
    make.fail[last] = 503
    with pytest.raises(SourceError):
        asyncio.run(make.job.tcgplayer())
    assert make.store.read(DOCUMENT) is None
    make.fail.clear(), make.calls.clear()
    make.clock.now += timedelta(hours=1)
    assert asyncio.run(make.job.tcgplayer())["products"] == 4
    assert [u for u in make.calls if u.endswith("/products")] == [last]
    assert make.store.read(DOCUMENT)["products"][:2] == [[70, 7, "Card", "INV-EN7", "Rare"], [71, 7, "Box", None, None]]


def test_a_list_that_shrinks_replaces_nothing(make):
    asyncio.run(make.job.tcgplayer())
    make.pages[f"{TCGCSV}tcgplayer/2/8/products"] = {"results": []}
    with pytest.raises(SourceError, match="only 2 products"):
        asyncio.run(make.job.tcgplayer())
    assert len(make.store.read(DOCUMENT)["products"]) == 4
