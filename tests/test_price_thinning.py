"""Removing old daily price files: never before their prices are safe, never all of a month. Invented numbers."""

import json
import os
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.services import backup_service as bs, price_series
from src.services.offload import Stopped
from src.services.price_collection import PriceArchive
from src.services.price_series import PriceSeries, tcg_key
from src.services.price_thinning import PriceThinning
from src.services.sources import Unreadable
from tests.test_price_series import cardmarket, tcgplayer
from tests.test_sources import settings

IDS = range(1, 200)


def fill(archive, first="2026-01-28", count=40):
    rng = random.Random(first)
    for n in range(count):
        day = (date.fromisoformat(first) + timedelta(days=n)).isoformat()
        archive.store(cardmarket(day, {i: {"trend": round(rng.uniform(.02, 900), 2), "low": .5} for i in IDS}))
        archive.store(tcgplayer(day, [(i, "1st Edition", round(rng.uniform(1, 9), 2)) for i in IDS]))


def charts(series):
    return ([series.read("cardmarket", i) for i in IDS], [series.read("tcgplayer", tcg_key(i, "1st Edition")) for i in IDS])


@pytest.fixture
def series(tmp_path):
    archive = PriceArchive(str(tmp_path / "data" / "prices"))
    fill(archive)  # January 28 to March 8
    series = PriceSeries(archive)
    series.catch_up()
    return series


def test_one_file_a_month_stays_and_the_charts_do_not_change(series):
    archive, before = series.archive, charts(series)
    days, first = archive.days("cardmarket"), archive.summary("cardmarket")
    result = series.thin("2026-03-20")
    assert archive.days("cardmarket") == ["2026-01-28", "2026-02-01", *(d for d in days if d >= "2026-03")]
    assert result["removed"] == 2 * (3 + 27) and result["freed_bytes"] > 0 and not result["not_removed"]
    assert charts(series) == before
    after = archive.summary("cardmarket")
    assert after["thinned_days"] == 30 and after["bytes"] < first["bytes"]
    for name in ("days", "first_day", "last_day", "missing_days", "chart_bytes"):
        assert after[name] == first[name] or name == "chart_bytes", name  # removed days are not missing days
    assert series.catch_up() == 0 and series.thin("2026-03-20")["removed"] == 0
    assert archive.store(cardmarket("2026-02-10", {1: {"trend": 5.0}})) is False  # and nothing smaller takes their place


@pytest.mark.parametrize("harm", ["value", "shard", "raw", "days"])
def test_a_day_whose_prices_are_not_proven_in_the_series_stays(series, harm, monkeypatch):
    archive = series.archive
    month = Path(archive.directory, "series", "cardmarket", "2026-02")
    monkeypatch.setattr(series, "catch_up", lambda check=None: 0)  # as if it had not repaired this
    if harm == "value":
        document = archive.read("cardmarket", "2026-02-10")
        document["columns"]["trend"][5] += 1
        archive.write_file(archive.path("cardmarket", "2026-02-10"), document)
        stay = {"2026-02-10"}
    elif harm == "raw":
        Path(archive.path("cardmarket", "2026-02-10")).write_bytes(b"broken")
        stay = {"2026-02-10"}
    else:
        if harm == "shard":
            (month / "07.gz").write_bytes(b"broken")
        else:
            for path in month.iterdir():
                path.unlink()
        stay = {d for d in archive.days("cardmarket") if d[:7] == "2026-02"}
    result = series.thin("2026-03-20")
    assert stay <= set(archive.days("cardmarket")) and {f"cardmarket {d}" for d in stay} == set(result["not_removed"])


def test_a_file_that_changes_meanwhile_stays(series, monkeypatch):
    archive, real = series.archive, series._thinned

    def later(source, month):
        if (source, month) == ("cardmarket", "2026-02"):
            path = archive.path(source, "2026-02-10")
            os.utime(path, ns=(1, 1))
        return real(source, month)

    monkeypatch.setattr(series, "_thinned", later)
    series.thin("2026-03-20")
    assert archive.days("cardmarket")[1:3] == ["2026-02-01", "2026-02-10"]


def test_a_stop_in_the_middle_loses_nothing(series, monkeypatch):
    before, real, count = charts(series), os.remove, []

    def stop(path):
        count.append(path)
        if len(count) == 5:
            raise KeyboardInterrupt
        real(path)

    monkeypatch.setattr(os, "remove", stop)
    with pytest.raises(KeyboardInterrupt):
        series.thin("2026-03-20")
    monkeypatch.undo()
    fresh = PriceSeries(series.archive)
    assert charts(fresh) == before and fresh.archive.summary("cardmarket")["missing_days"] == []
    assert fresh.thin("2026-03-20")["removed"] == 60 - 4 and charts(fresh) == before


def test_damage_after_thinning_costs_one_part_and_not_the_month(series):
    series.thin("2026-03-20")
    path = Path(series.archive.directory, "series", "cardmarket", "2026-02", "07.gz")
    path.write_bytes(b"broken")
    assert len(series.read("cardmarket", 7, "2026-02-01", "2026-02-28")) == 0
    series.catch_up()
    assert [d.date for d in series.read("cardmarket", 7, "2026-02-01", "2026-02-28")] == ["2026-02-01"]  # its daily file
    assert len(series.read("cardmarket", 8, "2026-02-01", "2026-02-28")) == 28
    assert path.with_name("07.gz.damaged").exists() and "2026-02-10" in series.days("cardmarket")


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("thinned_in", ["bundle", "here", "both"])
def test_a_backup_brings_back_and_a_restore_keeps_thinned_days(series, tmp_path, mode, thinned_in):
    before, data, bundle = charts(series), tmp_path / "data", tmp_path / "b.zip"
    if thinned_in != "here":
        series.thin("2026-02-10")  # January only
    bs.export_bundle(str(bundle), str(data))
    if thinned_in != "bundle":
        series.thin("2026-03-20")
    if thinned_in == "bundle" and mode == "merge":  # another installation without January
        for path in Path(series.archive.directory).rglob("2026-01*"):
            if path.is_file():
                path.unlink()
        for source in ("cardmarket", "tcgplayer"):
            for path in Path(series.archive.directory, "series", source, "2026-01").iterdir():
                path.unlink()
    report = bs.restore_bundle(str(bundle), str(data), mode)
    fresh = PriceSeries(PriceArchive(str(data / "prices")))
    fresh.catch_up()
    assert charts(fresh) == before and (report["verified"] or mode == "merge")


def test_the_job_rests_until_the_owner_asks_for_it(series):
    chosen, moment = settings(), datetime(2026, 12, 22, tzinfo=timezone.utc)
    job = PriceThinning(series, chosen, lambda: date(2026, 12, 22))
    assert chosen.get()["thin_prices_after_days"] == 0 and not job.due(moment, None)
    for bad in (1, 89, -5):
        with pytest.raises(ValueError):
            chosen.update(thin_prices_after_days=bad)
    chosen.update(thin_prices_after_days=365)
    assert not job.due(moment, None)  # nothing that old
    chosen.update(thin_prices_after_days=300)  # before February 25: January
    assert job.due(moment, None) and not job.due(moment, moment - timedelta(hours=1))
    series.thin(job.before())
    assert not job.due(moment, None)
    assert settings({"updates": {"thin_prices_after_days": 3}}).get()["thin_prices_after_days"] == 0
    assert json.dumps(chosen.get())


def test_a_stop_notes_what_is_gone(series, monkeypatch):
    before, asked, entries = charts(series), [], []
    monkeypatch.setattr("src.services.price_series.audit.record", lambda *a, **k: entries.append(k))

    def check():
        asked.append(1)
        if len(series.archive.days("cardmarket")) < 35:
            raise Stopped

    with pytest.raises(Stopped):
        series.thin("2026-03-20", check)
    assert sum(len(e["before"]["days"]) for e in entries) == 6 and charts(series) == before
    assert series.thin("2026-03-20")["removed"] == 54 and charts(series) == before


@pytest.mark.parametrize("where", ["here", "there"])
@pytest.mark.parametrize("fault", ["unreadable", "damaged", "missing"])
def test_days_that_exist_only_once_are_never_written_over_after_a_read_error(series, tmp_path, monkeypatch, where, fault):
    """Joining two price histories, as a restore does."""
    series.thin("2026-03-20")
    other = PriceSeries(PriceArchive(str(tmp_path / "other")))
    fill(other.archive, "2026-02-01", 3)
    fill(other.archive, "2026-01-02", 20)
    other.catch_up()
    other.thin("2026-02-20")
    before = {p: p.read_bytes() for p in Path(series.archive.directory, "series").rglob("*.gz")}
    path = Path((series if where == "here" else other).archive.directory, "series", "cardmarket", "2026-01", "07.gz")
    if fault == "damaged":
        path.write_bytes(b"broken")
        before[path] = b"broken"
    elif fault == "missing":
        path.unlink()
        before.pop(path, None)
    else:
        real = price_series.gzip.open

        def broken(name, *args, **kwargs):
            if str(name) == str(path):
                raise OSError(24, "Too many open files")
            return real(name, *args, **kwargs)

        monkeypatch.setattr(price_series.gzip, "open", broken)
    problems = []
    added = series.take_over(other, problems)
    monkeypatch.undo()
    if fault == "missing" and where == "here":
        return  # a part that is not there cannot be lost
    assert [p[:28] for p in problems] == ["prices of 2026-01 (cardmarke"] and added > 0  # the other source is there
    assert "2026-01-05" not in series.archive.thinned("cardmarket")
    assert path.exists() == (fault != "missing") and all(before[p] == p.read_bytes() for p in before if p.name == "07.gz" and p == path)


def test_a_new_day_does_not_replace_a_part_that_cannot_be_read_now(series, monkeypatch):
    series.thin("2026-03-20")
    real = price_series.gzip.open

    def others():
        return [[day for day in chart if str(day.date) != "2026-02-27"] for part in charts(series) for chart in part]

    before = others()

    def broken(name, *args, **kwargs):
        if str(name).endswith("2026-02/07.gz"):
            raise OSError(24, "Too many open files")
        return real(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(price_series.gzip, "open", broken)
        with pytest.raises(Unreadable):
            series.add(cardmarket("2026-02-27", {1: {"trend": 5.0}}))
    assert others() == before


def test_a_restore_names_the_month_it_could_not_join(series, tmp_path):
    other = PriceSeries(PriceArchive(str(tmp_path / "other" / "prices")))
    fill(other.archive, "2026-01-02", 20)
    other.catch_up()
    other.thin("2026-02-20")
    Path(other.archive.directory, "series", "cardmarket", "2026-01", "07.gz").write_bytes(b"broken")
    report = {}
    assert bs._keep_price_series(str(tmp_path / "data"), str(tmp_path / "other"), report) > 0
    assert len(report["unreadable"]) == 1 and "2026-01 (cardmarket)" in report["unreadable"][0]
