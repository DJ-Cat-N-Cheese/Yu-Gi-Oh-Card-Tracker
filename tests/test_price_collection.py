"""Daily price collection. All products and prices here are invented."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services import price_collection as pc
from src.services.price_collection import PriceArchive, PriceCollection
from src.services.sources import Response, SourceClient, SourceError, SourceStore
from src.services.update_scheduler import SCHEDULER_OFF_ENV, UpdateScheduler
from tests.test_sources import settings

START = datetime(2026, 12, 22, 3, tzinfo=timezone.utc)
RATES = """<Cube><Cube time="2026-12-18"><Cube currency="JPY" rate="170.1"/><Cube currency="USD" rate="1.1"/></Cube>
<Cube time="2026-12-17"><Cube currency="USD" rate="1.2"/></Cube></Cube>"""


def guide(day="2026-12-22", products=40, trend=2.0, **extra):
    rows = [{"idProduct": 1000 - n, "idCategory": 5, "avg": 1.5, "low": 0, "trend": trend, "avg30": None,
             "low-foil": 3} for n in range(products)]
    return {"version": 1, "createdAt": f"{day}T02:47:00+0100", "priceGuides": rows, **extra}


def product_list(n=3):
    return {"version": 1, "createdAt": "2026-12-22T02:00:00+0100",
            "products": [{"idProduct": i, "name": f"Test Card {i}"} for i in range(n)]}


class Site:
    """Answers by address; ``pages`` can be changed between runs."""

    def __init__(self):
        self.calls, self.fail = [], {}
        self.pages = {pc.CARDMARKET_GUIDE: guide(), pc.ECB_RATES: RATES,
                      **{url: product_list() for url in pc.CARDMARKET_PRODUCTS.values()},
                      pc.TCGCSV + "last-updated.txt": "2026-12-21T20:06:23+0000",
                      pc.TCGCSV + "tcgplayer/2/groups": {"results": [{"groupId": g} for g in (7, 8, 9)]}}
        for group in (7, 8, 9):
            self.pages[f"{pc.TCGCSV}tcgplayer/2/{group}/prices"] = {"results": [
                {"productId": group * 10, "subTypeName": edition, "lowPrice": 1.25, "midPrice": 2, "highPrice": 9,
                 "marketPrice": None, "directLowPrice": None} for edition in ("Unlimited", "1st Edition")]}

    async def __call__(self, url, params, headers):
        self.calls.append(url)
        if url in self.fail:
            answer = self.fail[url]
            if isinstance(answer, Exception):
                raise answer
            return Response(answer, {}, b"")
        page = self.pages[url]
        body = page.encode() if isinstance(page, str) else json.dumps(page).encode()
        tag = str(hash(body))
        if headers.get("If-None-Match") == tag:
            return Response(304, {}, b"")
        return Response(200, {"ETag": tag}, body)


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.delenv(SCHEDULER_OFF_ENV, raising=False)
    clock, site = SimpleNamespace(now=START), Site()

    async def sleep(_):
        return None

    client = SourceClient(SourceStore(str(tmp_path / "sources")), settings(), site, sleep, lambda: clock.now)
    collection = PriceCollection(client, PriceArchive(str(tmp_path / "prices")))
    scheduler = UpdateScheduler(collection.jobs(), client.store, client.settings, lambda: clock.now)
    return SimpleNamespace(c=collection, a=collection.archive, site=site, clock=clock, s=scheduler, tmp=tmp_path)


def run_all(m):
    ran = []
    while key := asyncio.run(m.s.step()):
        ran.append(key)
    return ran


def job(m, key):
    return next(j for j in m.s.status()["jobs"] if j["key"] == key)


def test_everything_is_collected_in_one_go(make):
    assert run_all(make) == ["prices_cardmarket", "exchange_rates", "prices_tcgplayer"]
    eur = make.a.read("cardmarket", "2026-12-22")
    assert eur["currency"] == "EUR" and eur["published_at"] == "2026-12-22T01:47:00Z"
    assert eur["columns"]["product"] == list(range(961, 1001))
    assert eur["columns"]["trend"][0] == 2.0 and eur["columns"]["low"][0] is None  # 0 is "no price"
    assert eur["columns"]["low_foil"][0] == 3 and eur["columns"]["avg7"][0] is None
    usd = make.a.read("tcgplayer", "2026-12-21")
    assert usd["columns"]["product"] == [70, 70, 80, 80, 90, 90]
    assert usd["columns"]["edition"][:2] == ["1st Edition", "Unlimited"] and usd["columns"]["market"][0] is None
    assert not (make.tmp / "prices/raw/tcgplayer.partial.json.gz").exists()
    assert make.a.rates() == {"2026-12-17": 1.2, "2026-12-18": 1.1}
    assert make.c.client.store.read("cardmarket_singles")["products"]


def test_the_next_guide_is_asked_for_after_four_and_then_hourly(make):
    run_all(make)
    guides = lambda: make.site.calls.count(pc.CARDMARKET_GUIDE)  # noqa: E731
    seen = []
    make.clock.now = datetime(2026, 12, 22, 23, tzinfo=timezone.utc)
    for _ in range(8 * 4):  # until 08:00 in Germany, every 15 minutes; the new file comes only at 05:40
        make.clock.now += timedelta(minutes=15)
        if make.clock.now == datetime(2026, 12, 23, 4, 45, tzinfo=timezone.utc):
            make.site.pages[pc.CARDMARKET_GUIDE] = guide("2026-12-23")
        before = guides()
        run_all(make)
        if guides() > before:
            seen.append(make.clock.now.strftime("%H:%M"))
    assert seen == ["03:15", "04:15", "05:15"]  # UTC
    assert make.a.days("cardmarket") == ["2026-12-22", "2026-12-23"]


def test_no_connection_is_tried_again_within_the_hour_and_the_day_is_not_lost(make):
    make.site.fail = {pc.CARDMARKET_GUIDE: OSError("offline")}
    for _ in range(12):
        asyncio.run(make.s.run_job("prices_cardmarket"))
        retry = datetime.fromisoformat(job(make, "prices_cardmarket")["retry_at"].replace("Z", "+00:00"))
        assert timedelta(0) < retry - make.clock.now <= timedelta(hours=1)
        make.clock.now = retry
    make.site.fail = {}
    asyncio.run(make.s.run_job("prices_cardmarket"))
    assert make.a.days("cardmarket") == ["2026-12-22"] and job(make, "prices_cardmarket")["last_error"] is None


def test_a_broken_product_list_does_not_hold_up_the_prices(make):
    make.site.pages[pc.CARDMARKET_PRODUCTS["cardmarket_singles"]] = {"oops": 1}
    asyncio.run(make.s.run_job("prices_cardmarket"))
    assert make.a.days("cardmarket") == ["2026-12-22"]
    assert job(make, "prices_cardmarket")["last_error"] is None and job(make, "prices_cardmarket")["result"]["problems"]


@pytest.mark.parametrize("bad", [guide("2026-12-23", products=30), guide("2026-12-23", trend=0, products=0),
                                 {"createdAt": "2026-12-23T02:47:00+0100", "prices": []}])
def test_a_suspicious_guide_is_refused_but_kept_aside(make, bad):
    run_all(make)
    make.clock.now += timedelta(days=1, hours=1)
    make.site.pages[pc.CARDMARKET_GUIDE] = bad
    with pytest.raises(SourceError, match="refused"):
        asyncio.run(make.c.cardmarket())
    assert make.a.days("cardmarket") == ["2026-12-22"]
    assert (make.tmp / "prices/raw/refused/cardmarket-2026-12-23.gz").exists()


def test_a_day_is_not_replaced_by_an_older_or_smaller_file(make):
    big, small = (pc.guide_document(guide(products=n), "x") for n in (40, 20))
    small["published_at"] = "2026-12-22T09:00:00Z"
    assert make.a.store(big) and not make.a.store(big) and not make.a.store(small)
    later = dict(big, published_at="2026-12-22T09:00:00Z")
    assert make.a.store(later) and make.a.read("cardmarket", "2026-12-22")["published_at"] == "2026-12-22T09:00:00Z"


def test_a_missing_day_comes_back_from_the_last_download(make):
    run_all(make)
    (make.tmp / "prices/raw/cardmarket/2026-12-22.json.gz").unlink()
    asyncio.run(make.c.cardmarket())
    assert make.a.days("cardmarket") == ["2026-12-22"]


def test_an_interrupted_tcgplayer_day_continues_where_it_stopped(make):
    last = f"{pc.TCGCSV}tcgplayer/2/9/prices"
    make.site.fail = {last: 503}
    with pytest.raises(SourceError):
        asyncio.run(make.c.tcgplayer())
    assert make.a.days("tcgplayer") == []
    make.site.fail, make.site.calls = {}, []
    make.clock.now += timedelta(hours=1)
    assert asyncio.run(make.c.tcgplayer())["new"] is True
    assert [u for u in make.site.calls if u.endswith("/prices")] == [last]
    make.site.calls = []
    assert asyncio.run(make.c.tcgplayer())["new"] is False and len(make.site.calls) == 1


def test_too_many_sets_without_prices_do_not_make_a_day(make):
    make.site.fail = {f"{pc.TCGCSV}tcgplayer/2/8/prices": 404}
    with pytest.raises(SourceError, match="1 of 3"):
        asyncio.run(make.c.tcgplayer())
    assert make.a.days("tcgplayer") == []


def test_rates_are_kept_and_carried_over_a_weekend_but_not_for_long(make):
    asyncio.run(make.c.rates())
    make.site.pages[pc.ECB_RATES] = '<Cube time="2026-12-18"><Cube currency="USD" rate="9"/></Cube>'
    with pytest.raises(SourceError):
        asyncio.run(make.c.rates())
    assert make.a.rate("2026-12-20") == ("2026-12-18", 1.1) and make.a.rate("2026-12-17") == ("2026-12-17", 1.2)
    assert make.a.rate("2026-12-26") is None and make.a.rate("2026-12-16") is None


def test_gaps_between_days_are_reported(make):
    for day in ("2026-12-20", "2026-12-22"):
        make.a.store(pc.guide_document(guide(day), "x"))
    summary = make.a.summary("cardmarket")
    assert summary["days"] == 2 and summary["missing_days"] == ["2026-12-21"] and summary["bytes"] > 0


def test_a_damaged_file_is_replaced_by_a_good_one(make):
    path = make.tmp / "prices/raw/cardmarket/2026-12-22.json.gz"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\x1f\x8bgarbage")
    assert make.a.read("cardmarket", "2026-12-22") is None
    assert make.a.store(pc.guide_document(guide(), "x")) and make.a.read("cardmarket", "2026-12-22")


def test_a_listener_hears_start_progress_and_end(make):
    heard = []
    make.s.listener = heard.append
    asyncio.run(make.s.run_job("exchange_rates"))
    make.site.fail = {pc.ECB_RATES: 500}
    asyncio.run(make.s.run_job("exchange_rates"))
    assert [h["state"] for h in heard] == ["running", "done", "running", "failed"] and heard[-1]["error"]
