"""Older US prices from the archive of TCGCSV. All products and prices here are invented."""

import asyncio
import io
import json
import zipfile
from datetime import timedelta
from types import SimpleNamespace

import pytest

from src.services import price_archive_import as older
from src.services import price_collection as pc
from src.services.price_archive_import import PriceArchiveImport
from src.services.price_series import PriceSeries, tcg_key
from src.services.sources import Response, SourceError
from tests.test_price_collection import START, make  # noqa: F401  (a fixture)

WEEKS = ["2024-02-08", "2024-02-15", "2024-02-22", "2024-02-29"]
OWN = "2024-03-03"


def rates_zip(rows):
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr("eurofxref-hist.csv", "Date,USD,JPY,\n" + "".join(f"{day},{rate},100,\n" for day, rate in rows))
    return held.getvalue()


@pytest.fixture
def world(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(older, "FEWEST", 2)
    monkeypatch.setattr(older, "can_unpack", lambda: True)
    asked, answers, free = [], {}, SimpleNamespace(bytes=10 * 1024 ** 3)

    async def site(url, params, headers):
        assert headers["User-Agent"].startswith("OpenYuGi/")
        asked.append(url.rsplit("/", 1)[-1].removeprefix("prices-").removesuffix(".ppmd.7z"))
        if url == older.ECB_ALL:
            return Response(200, {}, answers.get("rates") or rates_zip([("2024-02-29", "1.08"), ("2024-02-08", "1.077"), ("1999-01-04", "1.17"), ("2024-02-09", "N/A")]))
        answer = answers.get(asked[-1], 200)
        if isinstance(answer, int):
            return Response(answer, {}, asked[-1].encode())
        raise answer

    def unpack(body):
        price = 1 + WEEKS.index(body.decode())
        return {"7": [{"productId": 70, "subTypeName": "1st Edition", "lowPrice": price, "midPrice": 2, "highPrice": 9, "marketPrice": price * 2, "directLowPrice": None},
                      {"productId": 71, "subTypeName": "Normal", "lowPrice": None, "midPrice": 2, "highPrice": 9, "marketPrice": 5, "directLowPrice": None}]}

    monkeypatch.setattr(older, "unpack", unpack)
    make.c.client.transport = site
    service = PriceArchiveImport(make.c.client, make.c, lambda: free.bytes)
    own = pc.tcg_document({"groups": {"7": [[70, "1st Edition", 9.0, 9.0, 9.0, 9.0, None]]}, "failed": [], "published_at": f"{OWN}T20:00:00Z"}, OWN, "x")
    return SimpleNamespace(a=make.a, service=service, job=service.jobs()[0], own=lambda: make.a.store(own), asked=asked, answers=answers, free=free, c=make.c, monkeypatch=monkeypatch,
                           run=lambda: asyncio.run(service.run()), clock=make.clock)


def test_one_day_per_week_until_the_first_own_day_and_never_twice(world):
    assert not world.job.due(START, None)  # first the prices of today
    world.own()
    assert world.job.due(START, None) and not world.job.due(START, START - timedelta(hours=3))
    assert world.run() == {"stored": 4, "unusable": 0, "left": 0, "rates": 2}
    assert world.asked == [*WEEKS[::-1], "eurofxref-hist.zip"]
    assert world.a.days("tcgplayer") == [*WEEKS, OWN]
    assert not world.job.due(START, START - timedelta(days=2))
    world.run()
    assert len(world.asked) == 5
    assert world.a.rates() == {"2024-02-08": 1.077, "2024-02-29": 1.08}
    summary = world.a.summary("tcgplayer")
    assert (summary["days"], summary["first_day"], summary["missing_days"]) == (5, WEEKS[0], [])


def test_the_charts_have_them(world):
    world.own()
    world.run()
    series = PriceSeries(world.a)
    series.catch_up()
    assert [(d.date, d.prices["market"]) for d in series.read("tcgplayer", tcg_key(70, "1st Edition"))] == [
        *((day, 2.0 * (n + 1)) for n, day in enumerate(WEEKS)), (OWN, 9.0)]


def test_an_interrupted_run_goes_on_where_it_was(world):
    world.own()
    world.answers["2024-02-15"] = OSError("cable")
    with pytest.raises(SourceError):
        world.run()
    assert world.a.days("tcgplayer") == [*WEEKS[2:], OWN]
    del world.answers["2024-02-15"]
    world.clock.now += timedelta(days=1)
    world.asked.clear()
    world.run()
    assert world.asked[:2] == ["2024-02-15", "2024-02-08"] and world.a.days("tcgplayer") == [*WEEKS, OWN]


def test_a_missing_or_unusable_day_is_noted_and_not_asked_again(world):
    world.own()
    world.answers["2024-02-15"] = 404
    good = older.unpack

    def unpack(body):
        if body == b"2024-02-22":
            raise older.Unusable("it could not be unpacked")
        return {"7": [{"productId": 70}]} if body == b"2024-02-08" else good(body)

    world.monkeypatch.setattr(older, "unpack", unpack)
    assert world.run()["unusable"] == 3
    assert world.a.fetched() == {"2024-02-29": None, "2024-02-22": "it could not be unpacked", "2024-02-15": "there is no file of this day",
                                 "2024-02-08": "it has another form"}
    assert world.a.days("tcgplayer") == ["2024-02-29", OWN] and world.service.left() == []


def test_a_short_disk_waits_and_a_day_too_small_is_refused(world):
    world.own()
    world.free.bytes = 10 ** 9
    assert world.run() == {"stored": 0, "left": 4, "note": "Less than 2 GB are free on the disk"} and world.asked == []
    world.free.bytes = 10 ** 11
    world.monkeypatch.setattr(older, "FEWEST", 3)
    assert world.run()["unusable"] == 4 and world.a.fetched()["2024-02-08"] == "it has only 2 prices"


def test_an_own_day_is_never_replaced(world):
    world.own()
    before = world.a.read("tcgplayer", OWN)
    document = older.day_document(OWN, older.unpack(b"2024-02-08"), "x")
    assert world.a.store(document) is False and world.a.read("tcgplayer", OWN) == before


def test_without_the_rates_or_the_package_the_rest_works(world, monkeypatch):
    world.own()
    world.answers["rates"] = b"<html>"
    assert world.run()["rates"] == 0 and world.a.days("tcgplayer") == [*WEEKS, OWN]
    monkeypatch.setattr(older, "can_unpack", lambda: False)
    assert world.service.jobs() == []


def test_a_real_archive(tmp_path):
    py7zr = pytest.importorskip("py7zr")
    rows = [{"productId": 70, "subTypeName": "Normal", "marketPrice": 1.5}]
    held = io.BytesIO()
    with py7zr.SevenZipFile(held, "w", filters=[{"id": py7zr.FILTER_PPMD, "order": 6, "mem": 24}]) as archive:
        archive.writestr(json.dumps({"results": rows}), "2024-02-08/2/7/prices")
        archive.writestr(json.dumps({"results": [{"productId": 1}]}), "2024-02-08/3/9/prices")
        archive.writestr("x", "2024-02-08/2/7/other")
    assert older.unpack(held.getvalue()) == {"7": rows}
    with pytest.raises(older.Unusable):
        older.unpack(held.getvalue()[:50])
