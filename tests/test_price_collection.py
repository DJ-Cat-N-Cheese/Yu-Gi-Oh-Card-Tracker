"""Daily price collection. All products and prices here are invented."""

import asyncio
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services import exchange_rates
from src.services import price_collection as pc
from src.services.price_collection import PriceArchive, PriceCollection
from src.services.sources import Response, SourceClient, SourceError, SourceStore, write_json
from src.services.update_scheduler import SCHEDULER_OFF_ENV, UpdateScheduler
from tests.test_sources import settings

START = datetime(2026, 12, 22, 3, tzinfo=timezone.utc)
RATES = """<Cube><Cube time="2026-12-18"><Cube currency="JPY" rate="170.1"/><Cube currency="USD" rate="1.1"/></Cube>
<Cube time="2026-12-17"><Cube currency="USD" rate="1.2"/></Cube></Cube>"""


def all_rates(*rows):
    """The file with every day since 1999, as the ECB sends it. The numbers are invented."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr("eurofxref-hist.csv", "\n".join(["Date,USD,JPY,CYP,", *(rows or ("2026-12-17,1.2,169.5,N/A,", "2004-02-06,1.25,130,0.58,"))]) + "\n")
    return held.getvalue()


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
        self.pages = {pc.CARDMARKET_GUIDE: guide(), exchange_rates.ECB_RATES: RATES, exchange_rates.ECB_ALL: all_rates(),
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
        body = page if isinstance(page, bytes) else page.encode() if isinstance(page, str) else json.dumps(page).encode()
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
    write_json(str(tmp_path / "sources/installation.json"), {"delay": 0})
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
    assert make.a.rates() == {"2004-02-06": 1.25, "2026-12-17": 1.2, "2026-12-18": 1.1}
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
    # The two lists come with a new guide only: twice each, although the guide was asked for four times.
    assert [make.site.calls.count(url) for url in pc.CARDMARKET_PRODUCTS.values()] == [2, 2] and guides() == 4


def test_installations_do_not_ask_in_the_same_minute(make):
    path, seen = make.tmp / "sources/installation.json", set()
    for _ in range(20):
        path.unlink(missing_ok=True)
        store = SourceStore(str(make.tmp / "sources"))
        delay = store.spread()
        assert timedelta(0) <= delay <= timedelta(minutes=45) and store.spread() == delay
        assert SourceStore(store.directory).spread() == delay  # the next start of the same installation
        seen.add(delay)
    assert len(seen) > 5
    write_json(str(path), {"delay": 2700})
    asyncio.run(make.c.cardmarket())
    published = datetime(2026, 12, 22, 1, 47, tzinfo=timezone.utc)
    assert not make.c.cardmarket_due(published + timedelta(hours=25, minutes=59), START)
    assert make.c.cardmarket_due(published + timedelta(hours=26), START)


def days(m, first, n, pages):
    """Run every job every hour for ``n`` days; ``pages(day)`` changes the site at 01:50 UTC."""
    m.clock.now = datetime.fromisoformat(f"{first}T01:50:00+00:00")
    for _ in range(n):
        pages(m.clock.now.date().isoformat())
        for _ in range(24):
            run_all(m)
            m.clock.now += timedelta(hours=1)


@pytest.mark.parametrize("source", ["cardmarket", "tcgplayer"])
def test_a_lasting_smaller_size_is_believed_on_the_third_day_and_no_day_is_lost(make, source):
    def pages(day):
        small = day >= "2026-12-24"
        make.site.pages[pc.CARDMARKET_GUIDE] = guide(day, products=30 if small else 40)
        make.site.pages[pc.TCGCSV + "last-updated.txt"] = f"{day}T00:10:00+0000"
        if small:
            make.site.pages[f"{pc.TCGCSV}tcgplayer/2/9/prices"] = {"results": []}

    days(make, "2026-12-22", 4, pages)
    assert make.a.days(source) == ["2026-12-22", "2026-12-23"]
    key = {"cardmarket": "cardmarket", "tcgplayer": "tcgcsv"}[source]
    held = next(s for s in make.s.status()["sources"] if s["key"] == key)["smaller"]
    assert [(h["count"], h["before"], h["days"]) for h in held] == [
        ((30, 40) if source == "cardmarket" else (4, 6)) + (["2026-12-24", "2026-12-25"],)]
    make.site.calls = []
    days(make, "2026-12-26", 2, pages)
    assert make.a.days(source) == [f"2026-12-{d}" for d in range(22, 28)]
    assert make.a.read(source, "2026-12-25")["smaller_than"] and "smaller_than" not in make.a.read(source, "2026-12-27")
    assert not next(s for s in make.s.status()["sources"] if s["key"] == key)["smaller"]
    assert not list((make.tmp / "prices/raw/refused").glob(f"{source}*"))


def empty_sets(m, kind):
    for group in (7, 8, 9):
        page = m.site.pages[f"{pc.TCGCSV}tcgplayer/2/{group}/prices"]
        page["results"] = [] if kind == "no rows" else [
            {**row, "lowPrice": None, "midPrice": 0, "highPrice": None} for row in page["results"]]


@pytest.mark.parametrize("kind", ["no rows", "only empty prices"])
@pytest.mark.parametrize("first_run", [True, False])
def test_a_tcgplayer_day_without_prices_is_never_recorded(make, kind, first_run):
    normal = {url: json.loads(json.dumps(page)) for url, page in make.site.pages.items() if url.endswith("/prices")}

    def pages(day):
        make.site.pages[pc.CARDMARKET_GUIDE] = guide(day)
        make.site.pages[pc.TCGCSV + "last-updated.txt"] = f"{day}T00:10:00+0000"
        if day == "2026-12-28":
            make.site.pages.update(normal)
        elif first_run or day > "2026-12-22":
            empty_sets(make, kind)

    days(make, "2026-12-22", 5, pages)
    recorded = [] if first_run else ["2026-12-22"]
    gap = [f"2026-12-{d}" for d in range(22 if first_run else 23, 27)]
    summary = make.a.summary("tcgplayer")
    assert make.a.days("tcgplayer") == recorded and summary["missing_days"] == gap
    assert "have a price" in job(make, "prices_tcgplayer")["last_error"]
    assert not next(s for s in make.s.status()["sources"] if s["key"] == "tcgcsv")["smaller"]
    days(make, "2026-12-28", 1, pages)
    assert make.a.days("tcgplayer") == [*recorded, "2026-12-28"] and make.a.summary("tcgplayer")["missing_days"][:4] == gap[:4]


def test_no_source_can_store_a_day_without_prices(make):
    for source, columns in (("cardmarket", {"trend": [None, None]}), ("tcgplayer", {"market": [None, None]}), ("cardmarket", {})):
        with pytest.raises(ValueError, match="have a price"):
            make.a.store({"source": source, "date": "2026-12-22", "currency": "EUR", "published_at": "x",
                          "columns": {"product": [1, 2], **columns}})
    make.site.pages[pc.CARDMARKET_GUIDE] = guide(trend=0) | {"priceGuides": [{"idProduct": n} for n in range(9)]}
    for _ in range(4):
        make.clock.now += timedelta(days=1)
        with pytest.raises(SourceError):
            asyncio.run(make.c.cardmarket())
    assert make.a.days("cardmarket") == []


def test_one_bad_file_between_normal_days_is_never_believed(make):
    def pages(day):
        make.site.pages[pc.CARDMARKET_GUIDE] = guide(day, products=20 if int(day[-1]) % 2 else 40)

    days(make, "2026-12-22", 7, pages)
    assert make.a.days("cardmarket") == ["2026-12-22", "2026-12-24", "2026-12-26", "2026-12-28"]
    assert make.site.calls.count(pc.CARDMARKET_GUIDE) <= 7 + 3 * 5  # a refused size is not fetched again and again


def test_a_date_in_the_future_is_refused(make):
    make.site.pages[pc.CARDMARKET_GUIDE] = guide("2036-01-01")
    make.site.pages[pc.TCGCSV + "last-updated.txt"] = "2036-01-01T20:06:23+0000"
    for run in (make.c.cardmarket, make.c.tcgplayer):
        with pytest.raises(SourceError, match="in the future"):
            asyncio.run(run())
    assert make.a.days("cardmarket") == make.a.days("tcgplayer") == []


@pytest.mark.parametrize("document", ["cardmarket_guide", "tcgcsv_groups"])
def test_a_damaged_stored_download_is_fetched_again(make, document):
    run_all(make)
    path = make.tmp / f"sources/{document}.json.gz"
    path.write_bytes(path.read_bytes()[:30])
    make.site.pages[pc.TCGCSV + "last-updated.txt"] = "2026-12-22T20:06:23+0000"
    make.clock.now += timedelta(days=1)
    asyncio.run(make.c.cardmarket())
    assert asyncio.run(make.c.tcgplayer())["new"] is True
    assert make.c.client.store.read(document)


def test_a_full_disk_does_not_fetch_the_guide_again_and_again(make, monkeypatch):
    real, full = make.a.write_file, [True]

    def write_file(path, document):
        if full[0]:
            raise OSError("No space left on device")
        real(path, document)

    monkeypatch.setattr(PriceArchive, "write_file", staticmethod(write_file))
    for _ in range(11):  # eleven hours
        run_all(make)
        make.clock.now += timedelta(hours=1)
    assert make.site.calls.count(pc.CARDMARKET_GUIDE) == 1 and make.a.days("cardmarket") == []
    full[0] = False
    make.clock.now += timedelta(hours=6)
    run_all(make)
    assert make.a.days("cardmarket") == ["2026-12-22"]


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
    make.site.pages[exchange_rates.ECB_RATES] = '<Cube time="2026-12-18"><Cube currency="USD" rate="9"/></Cube>'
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
    make.site.fail = {exchange_rates.ECB_RATES: 500}
    asyncio.run(make.s.run_job("exchange_rates"))
    assert [h["state"] for h in heard] == ["running", "running", "done", "running", "failed"] and heard[-1]["error"]
