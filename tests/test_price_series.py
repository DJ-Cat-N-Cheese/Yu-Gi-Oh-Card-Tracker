"""Price series: same content as the daily files, one product at a time. Invented numbers."""

import random
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.services.price_collection import PriceArchive
from src.services.price_series import METRICS, PriceSeries, tcg_key


def cardmarket(day, prices):
    ids = sorted(prices)
    return {"schema_version": 1, "source": "cardmarket", "date": day, "currency": "EUR", "published_at": day,
            "columns": {"product": ids, **{m: [prices[i].get(m) for i in ids] for m in METRICS["cardmarket"]}}}


def tcgplayer(day, rows):
    return {"schema_version": 1, "source": "tcgplayer", "date": day, "currency": "USD", "published_at": day,
            "columns": {"product": [r[0] for r in rows], "edition": [r[1] for r in rows],
                        "market": [r[2] for r in rows], "low": [None for _ in rows]}}


@pytest.fixture
def archive(tmp_path):
    return PriceArchive(str(tmp_path / "prices"))


def test_series_equal_the_daily_files_and_can_be_rebuilt(archive):
    rng, truth, day = random.Random(3), {}, date(2026, 11, 20)
    ids = rng.sample(range(1, 5000), 300)
    for n in range(40):
        stamp = (day + timedelta(days=n)).isoformat()
        if n in (5, 6, 30):
            continue  # not collected
        prices = {i: {"trend": round(rng.uniform(.02, 900), 2), "low": rng.choice([None, .5])} for i in rng.sample(ids, 250)}
        truth[stamp] = prices
        archive.store(cardmarket(stamp, prices))
    series = PriceSeries(archive)
    assert series.catch_up() == 37 and series.catch_up() == 0 and list(series.days("cardmarket")) == sorted(truth)

    def check():
        for i in ids[:60]:
            got = {d.date: (d.prices["trend"], d.prices["low"], d.prices["avg7"]) for d in series.read("cardmarket", i)}
            assert got == {s: (p[i]["trend"], p[i]["low"], None) for s, p in truth.items() if i in p}

    check()
    before = series.revision()
    shutil.rmtree(Path(archive.directory) / "series")
    assert series.catch_up() == 37
    check()
    assert series.revision() != before


def test_a_later_publication_of_a_day_replaces_it_and_a_removed_daily_file_does_not(archive):
    archive.store(cardmarket("2026-12-30", {7: {"trend": 1.0}}))
    series = PriceSeries(archive)
    series.catch_up()
    archive.store({**cardmarket("2026-12-30", {7: {"trend": 123.45}}), "published_at": "2026-12-30T09"})
    assert series.catch_up() == 1 and series.read("cardmarket", 7)[0].prices["trend"] == 123.45
    Path(archive.path("cardmarket", "2026-12-30")).unlink()
    assert series.catch_up() == 0 and len(series.read("cardmarket", 7)) == 1


def test_a_day_is_replaced_not_doubled_and_ranges_are_inclusive(archive):
    series = PriceSeries(archive)
    for day, price in (("2026-12-30", 1.0), ("2026-12-31", 2.0), ("2027-01-01", 3.0), ("2026-12-31", 2.5)):
        series.add(cardmarket(day, {7: {"trend": price}}))
    assert [(d.date, d.prices["trend"]) for d in series.read("cardmarket", 7)] == [
        ("2026-12-30", 1.0), ("2026-12-31", 2.5), ("2027-01-01", 3.0)]
    assert [d.date for d in series.read("cardmarket", 7, "2026-12-31", "2026-12-31")] == ["2026-12-31"]
    assert series.read("cardmarket", 39) == []  # same shard, other product


def test_editions_stay_apart(archive):
    series = PriceSeries(archive)
    series.add(tcgplayer("2026-12-30", [(5, "Unlimited", 1.0), (5, "1st Edition", 9.0), (5, "Odd new edition", 4.0)]))
    assert series.read("tcgplayer", tcg_key(5, "1st Edition"))[0].prices["market"] == 9.0
    assert series.read("tcgplayer", tcg_key(5, "Unlimited"))[0].prices["market"] == 1.0
    assert series.read("tcgplayer", tcg_key(5, "Limited")) == []


def test_a_damaged_shard_is_built_again(archive):
    archive.store(cardmarket("2026-12-30", {i: {"trend": 1.0} for i in range(64)}))
    series = PriceSeries(archive)
    series.catch_up()
    next(Path(archive.directory).glob("series/cardmarket/*/00.gz")).write_bytes(b"x")
    assert series.read("cardmarket", 32) == []
    assert series.catch_up() == 1 and series.read("cardmarket", 32)[0].prices["trend"] == 1.0


def test_a_damaged_later_shard_loses_no_earlier_day(archive):
    series = PriceSeries(archive)
    for day in ("2026-12-29", "2026-12-30"):
        archive.store(cardmarket(day, {i: {"trend": 1.0} for i in range(64)}))
    series.catch_up()
    next(Path(archive.directory).glob("series/cardmarket/*/05.gz")).write_bytes(b"x")
    archive.store(cardmarket("2026-12-31", {i: {"trend": 2.0} for i in range(64)}))
    assert series.catch_up() == 1
    assert [d.prices["trend"] for d in series.read("cardmarket", 5)] == [1.0, 1.0, 2.0]
