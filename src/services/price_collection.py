"""Collects every published price once a day: ``data/prices/raw/<source>/<date>.json.gz``.

These files are the record that later steps (combined price, charts) are built from. They hold prices of all
products, owned or not, because a day that was not collected cannot be fetched again later. A day's file is
written once, checked, and never changed by a later day. One column per value, all in the source's currency:

    {"schema_version": 1, "source": "cardmarket", "date": "2026-12-21", "currency": "EUR",
     "published_at": ..., "fetched_at": ..., "columns": {"product": [...], "low": [...], "trend": [...]}}

* **Cardmarket** publishes a price guide file every night. It is private to this installation: the app never
  passes it on.
* **TCGCSV** mirrors TCGplayer's prices in USD, one small file per set.
* **Exchange rates** are the European Central Bank's reference rates (source: ECB); see ``exchange_rates.py``.
"""

from __future__ import annotations

import glob
import gzip
import json
import logging
import math
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services import exchange_rates
from src.services.offload import heavy, io_bound
from src.services.sources import (BUSY_BACKOFF, MAX_SHRINK, SAME_SIZE, SMALLER_DAYS, Checked, SourceClient, SourceError, iso,
                                  parse_iso, read_json, read_original, write_atomic)
from src.services.update_scheduler import Job

logger = logging.getLogger(__name__)

PRICES_DIR = os.path.join("data", "prices")
SCHEMA_VERSION = 1

CARDMARKET = "https://downloads.s3.cardmarket.com/productCatalog/"
CARDMARKET_GUIDE = CARDMARKET + "priceGuide/price_guide_3.json"
CARDMARKET_PRODUCTS = {"cardmarket_singles": CARDMARKET + "productList/products_singles_3.json",
                       "cardmarket_sealed": CARDMARKET + "productList/products_nonsingles_3.json"}
TCGCSV = "https://tcgcsv.com/"

# Published name -> column. The "foil" values are kept although their meaning for this game is unclear.
GUIDE_COLUMNS = {"avg": "avg", "low": "low", "trend": "trend", "avg1": "avg1", "avg7": "avg7", "avg30": "avg30",
                 "avg-foil": "avg_foil", "low-foil": "low_foil", "trend-foil": "trend_foil",
                 "avg1-foil": "avg1_foil", "avg7-foil": "avg7_foil", "avg30-foil": "avg30_foil"}
TCG_COLUMNS = {"lowPrice": "low", "midPrice": "mid", "highPrice": "high", "marketPrice": "market",
               "directLowPrice": "direct_low"}
# The guide appears at about 02:47. A new one is asked for 25 hours and 15 minutes after the last (about
# 04:00, plus up to 45 minutes that differ per installation), and then every hour until it is there, so that a
# late file does not cost a day.
NEXT_GUIDE = timedelta(hours=25, minutes=15)
ASK_AGAIN = timedelta(hours=1)
MISSING_GROUPS = 0.05  # more sets without an answer than this: the day is not complete
SAVE_EVERY = 50  # sets between two saves of an unfinished day

Progress = Callable[[str], None]


def _price(value: Any) -> Optional[float]:
    """A usable price, or None. Never raises, never zero or negative."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 4) if math.isfinite(value) and value > 0 else None


def usable_prices(columns: Dict[str, List[Any]]) -> int:
    """How many rows have a price that can be used later."""
    known = [columns[name] for name in ("trend", "avg", "low", "market", "mid") if name in columns]
    return sum(1 for row in zip(*known) if any(row))


def no_prices(columns: Dict[str, List[Any]]) -> Optional[str]:
    """Why a day is no good whatever its size: hardly any price. True for every source."""
    rows, priced = len(columns["product"]), usable_prices(columns)
    return f"only {priced} of {rows} products have a price" if not priced or priced < rows * 0.5 else None


def folder_size(folder: str) -> int:
    size = 0
    for root, _, names in os.walk(folder):
        for name in names:
            try:
                size += os.path.getsize(os.path.join(root, name))
            except OSError:  # replaced in this moment
                pass
    return size


class PriceArchive:
    """The daily files on disk."""

    def __init__(self, directory: Optional[str] = None):
        self._directory = directory

    @property
    def directory(self) -> str:
        return self._directory or PRICES_DIR

    def path(self, source: str, day: str) -> str:
        return os.path.join(self.directory, "raw", source, f"{day}.json.gz")

    @property
    def rates_path(self) -> str:
        return self.exchange.path

    @property
    def exchange(self) -> exchange_rates.ExchangeRates:
        return exchange_rates.ExchangeRates(self.directory)

    @property
    def fetched_path(self) -> str:
        return os.path.join(self.directory, "archive.json")

    def fetched(self) -> Dict[str, Optional[str]]:
        """TCGplayer days that came from TCGCSV's archive (``price_archive_import``), one per week, with the reason if
        the file could not be used."""
        return (read_original(self.fetched_path) or {}).get("days") or {}

    def first_own_day(self, source: str) -> Optional[str]:
        """The first day this installation collected itself."""
        older = self.fetched() if source == "tcgplayer" else {}
        return min((day for day in self.collected(source) if day not in older), default=None)

    def days(self, source: str) -> List[str]:
        try:
            names = os.listdir(os.path.join(self.directory, "raw", source))
        except OSError:
            return []
        return sorted(n[:10] for n in names if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json\.gz", n))

    def thinned(self, source: str) -> Dict[str, int]:
        """Days whose file was removed after its values were checked in the series, with the size it had."""
        found: Dict[str, int] = {}
        for path in glob.glob(os.path.join(glob.escape(self.directory), "series", source, "*", "thinned.json")):
            found.update(read_json(path) or {})
        return found

    def collected(self, source: str) -> List[str]:
        """Every day there are prices of, with or without a daily file."""
        return sorted({*self.days(source), *self.thinned(source)})

    def removable(self, before: str) -> Dict[str, List[str]]:
        """Daily files that thinning may remove: of the months before the month of ``before`` all but the first."""
        found: Dict[str, List[str]] = {}
        for source in ("cardmarket", "tcgplayer"):
            days = [d for d in self.days(source) if d[:7] < before[:7]]
            found[source] = [d for i, d in enumerate(days) if i and days[i - 1][:7] == d[:7]]
        return found

    def read(self, source: str, day: str) -> Optional[Dict[str, Any]]:
        return self._read(self.path(source, day))

    @staticmethod
    def _read(path: str) -> Optional[Dict[str, Any]]:
        try:
            with gzip.open(path, "rb") as handle:
                value = json.loads(handle.read())
            return value if isinstance(value, dict) else None
        except FileNotFoundError:
            return None
        except (OSError, EOFError, ValueError) as exc:
            logger.error("Price file %s is damaged: %s", path, exc)
            return None

    @staticmethod
    def write_file(path: str, document: Dict[str, Any]) -> None:
        body = json.dumps(document, separators=(",", ":")).encode("utf-8")
        write_atomic(path, gzip.compress(body, 9, mtime=0))
        with gzip.open(path, "rb") as handle:
            if handle.read() != body:
                raise OSError(f"{path} could not be written completely")

    def store(self, document: Dict[str, Any]) -> bool:
        """Write a day. False if this day is there already, from the same or a later publication."""
        source, day = document["source"], document["date"]
        problem = no_prices(document["columns"])
        if problem:
            raise ValueError(f"{source} {day}: {problem}")
        path = self.path(source, day)
        with lock_for(path):
            old = self._read(path)
            if day in self.thinned(source) and not os.path.exists(path):
                return False  # it was complete when its file was removed
            if old and str(old.get("published_at") or "") >= str(document["published_at"]):
                return False
            if old and len(old["columns"]["product"]) * (1 - MAX_SHRINK) > len(document["columns"]["product"]):
                return False  # a second, smaller file of the same day replaces nothing
            self.write_file(path, document)
            count = len(document["columns"]["product"])
            audit.record("price", f"raw/{source}/{day}", "update" if old else "create",
                         before={"prices": len(old["columns"]["product"])} if old else None, after={"prices": count},
                         summary=f"Collected {count} {document['currency']} prices of {day} ({source})")
        return True

    def rates(self) -> Dict[str, float]:
        """USD per EUR by day."""
        return self.exchange.series("USD")

    def rate(self, day: str, max_age: int = 7) -> Optional[Tuple[str, float]]:
        """The rate of a day, else the last one before it (weekends), but none older than ``max_age`` days."""
        rates = self.rates()
        earliest = (date.fromisoformat(day) - timedelta(days=max_age)).isoformat()
        known = [d for d in rates if earliest <= d <= day]
        return (max(known), rates[max(known)]) if known else None

    def summary(self, source: str) -> Dict[str, Any]:
        """Collected days, and the days missing between the first and the last or refused since."""
        days, thinned, missing = self.collected(source), self.thinned(source), []
        own = self.first_own_day(source)  # nobody misses the days between two weeks of the archive
        if own:
            have, day, last = set(days), date.fromisoformat(own), date.fromisoformat(days[-1])
            while day < last:
                if day.isoformat() not in have:
                    missing.append(day.isoformat())
                day += timedelta(days=1)
        missing = sorted({*missing, *(d for d in self._refused_days(source) if d not in days)})
        files = self.days(source)
        return {"source": source, "days": len(days), "first_day": days[0] if days else None,
                "last_day": days[-1] if days else None, "missing_days": missing,
                "thinned_days": len(set(thinned) - set(files)), "bytes": sum(os.path.getsize(self.path(source, d)) for d in files),
                "chart_bytes": folder_size(os.path.join(self.directory, "series", source))}

    @property
    def refused(self) -> str:
        return os.path.join(self.directory, "raw", "refused")

    def _refused_days(self, source: str) -> List[str]:
        try:
            names = os.listdir(self.refused)
        except OSError:
            return []
        found = (re.fullmatch(rf"{source}-(\d{{4}}-\d{{2}}-\d{{2}})(?:\.json)?\.gz", name) for name in names)
        return [match.group(1) for match in found if match]


# --------------------------------------------------------------------------- Cardmarket


def _in_the_future(published: datetime, moment: datetime) -> bool:
    return published - moment > timedelta(days=1)


def _check_guide(value: Any, moment: datetime) -> Checked:
    rows, published = value["priceGuides"], parse_iso(value["createdAt"])
    if not published:
        return Checked(0, "the file has no publication time")
    if _in_the_future(published, moment):
        return Checked(0, f"its publication time {value['createdAt']} is in the future")
    ids = [r["idProduct"] for r in rows]
    if not all(type(i) is int for i in ids) or len(set(ids)) != len(ids):
        return Checked(0, "product ids are missing or doubled")
    priced = sum(1 for r in rows if _price(r.get("trend")) or _price(r.get("low")) or _price(r.get("avg")))
    if priced < len(rows) * 0.5 or not rows:
        return Checked(0, f"only {priced} of {len(rows)} products have a price")
    return Checked(len(rows), day=value["createdAt"][:10])


def _check_products(value: Any) -> Checked:
    rows = value["products"]
    good = [r for r in rows if type(r["idProduct"]) is int and r["name"]]
    return Checked(len(good), None if good else "no products")


def guide_document(guide: Dict[str, Any], fetched_at: str) -> Dict[str, Any]:
    rows = sorted(guide["priceGuides"], key=lambda r: r["idProduct"])
    columns: Dict[str, List[Any]] = {"product": [r["idProduct"] for r in rows]}
    for name, column in GUIDE_COLUMNS.items():
        columns[column] = [_price(r.get(name)) for r in rows]
    return {"schema_version": SCHEMA_VERSION, "source": "cardmarket", "currency": "EUR",
            "date": guide["createdAt"][:10], "published_at": iso(parse_iso(guide["createdAt"])),
            "fetched_at": fetched_at, "columns": columns}


class PriceCollection:
    def __init__(self, client: SourceClient, archive: Optional[PriceArchive] = None, after_rates: Optional[Callable[[], int]] = None):
        """``after_rates``: what waits for new exchange rates; returns how much it filled in."""
        self.after_rates = after_rates
        self.client, self.archive = client, archive or PriceArchive()

    def cardmarket_due(self, moment: datetime, last_check: Optional[datetime]) -> bool:
        if last_check is None:
            return True
        entry = (self.client.store.status().get("cardmarket") or {}).get("documents", {}).get("cardmarket_guide") or {}
        published = parse_iso(entry.get("published_at"))
        return (published is None or moment - published >= NEXT_GUIDE + self.client.store.spread()) and moment - last_check >= ASK_AGAIN

    async def cardmarket(self, progress: Progress = lambda _: None) -> Dict[str, Any]:
        """Tonight's price guide first, because it cannot be fetched later; the product lists only when it is new."""
        progress("price guide")
        name, day, stored = "cardmarket_guide", None, False
        guide = await self.client.download(name, CARDMARKET_GUIDE, check=lambda value: _check_guide(value, self.client.clock()),
                                           accept_smaller=True, on_refused=self._keep_aside)
        if guide is None:
            guide = await io_bound(self._lost_day)
            if guide is not None:
                await heavy(self.archive.store, guide_document(guide, iso(self.client.clock())))
        else:
            document = await heavy(guide_document, guide, iso(self.client.clock()))
            day, facts = document["date"], self.client.held(name)
            if facts.get("smaller_than"):
                document["smaller_than"] = facts["smaller_than"]
            stored = await heavy(self.archive.store, document)
            await self.client.keep(name, published_at=document["published_at"])
            if facts.get("smaller_than"):
                await heavy(self._recover, "cardmarket", facts["smaller_days"], facts["count"], facts["smaller_than"])
            del document
        guide, problems = None, []  # frees the memory before the next large file
        for product_list, url in CARDMARKET_PRODUCTS.items():
            if day is None and os.path.exists(self.client.store.document_path(product_list)):
                continue
            progress(product_list.replace("_", " "))
            try:
                if await self.client.download(product_list, url, check=_check_products, accept_smaller=True) is not None:
                    await self.client.keep(product_list)
            except SourceError as exc:  # the lists can wait a day; tomorrow's prices must not
                problems.append(str(exc))
        return {"day": day, "new": stored, "problems": problems}

    def _lost_day(self) -> Optional[Dict[str, Any]]:
        """The last download, if its day is missing in the archive (deleted, or not in a restored backup)."""
        guide = self.client.store.read("cardmarket_guide")
        return guide if guide and not os.path.exists(self.archive.path("cardmarket", guide["createdAt"][:10])) else None

    def _keep_aside(self, body: bytes) -> None:
        """A guide that looks wrong is not used, but it is not lost either: its day cannot be fetched again."""
        day = self.client.clock().date().isoformat()
        write_atomic(os.path.join(self.archive.refused, f"cardmarket-{day}.gz"), gzip.compress(body, 9, mtime=0))

    def _recover(self, source: str, days: List[str], count: int, before: int) -> None:
        """The smaller size is believed now: the days that were refused only because of it become normal days."""
        try:
            names = sorted(n for n in os.listdir(self.archive.refused) if n.startswith(f"{source}-") and n.endswith(".gz"))
        except OSError:
            return
        for name in names:
            path = os.path.join(self.archive.refused, name)
            document = self.archive._read(path)
            try:
                if document and source == "cardmarket":
                    document = None if _check_guide(document, self.client.clock()).problem else guide_document(
                        document, iso(self.client.clock()))
                if (document and document["date"] in days
                        and abs(len(document["columns"]["product"]) - count) <= count * SAME_SIZE):
                    self.archive.store({**document, "smaller_than": before})
                    _remove(path)
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                logger.warning("The refused price file %s cannot be used: %s", name, exc)

    # TCGplayer via TCGCSV ------------------------------------------------

    async def tcgplayer(self, progress: Progress = lambda _: None) -> Dict[str, Any]:
        """All sets of one day. TCGCSV updates once a day; an unfinished day continues where it stopped."""
        text = (await self.client.get(TCGCSV + "last-updated.txt")).body.decode("ascii", "replace").strip()
        published = _parse_stamp(text)
        if published is None:
            raise SourceError("tcgcsv", "the time of the last update has another format")
        if _in_the_future(published, self.client.clock()):
            raise SourceError("tcgcsv", f"the time of the last update ({text}) is in the future")
        day, stamp = published.date().isoformat(), iso(published)
        old = await heavy(self.archive.read, "tcgplayer", day)
        if old and old.get("published_at") == stamp:
            await self.client.succeeded("tcgcsv")
            return {"day": day, "new": False}
        groups = await self.client.download("tcgcsv_groups", TCGCSV + "tcgplayer/2/groups", check=_check_groups)
        if groups is not None:
            await self.client.keep("tcgcsv_groups")
        else:
            groups = await io_bound(self.client.store.read, "tcgcsv_groups")
        ids = sorted(g["groupId"] for g in groups["results"])
        partial_path = os.path.join(self.archive.directory, "raw", "tcgplayer.partial.json.gz")
        partial = await io_bound(self.archive._read, partial_path) or {}
        if partial.get("published_at") != stamp:
            partial = {"published_at": stamp, "groups": {}, "failed": []}
        waiting = [g for g in ids if str(g) not in partial["groups"]]
        partial["failed"] = []
        try:
            for n, group in enumerate(waiting, 1):
                rows = await self._group_prices(group)
                if rows is None:
                    partial["failed"].append(group)
                else:
                    partial["groups"][str(group)] = rows
                progress(f"{len(ids) - len(waiting) + n} of {len(ids)} sets")
                if n % SAVE_EVERY == 0:
                    await io_bound(self.archive.write_file, partial_path, partial)
        finally:
            try:
                await io_bound(self.archive.write_file, partial_path, partial)
            except OSError as exc:  # must not hide an error or a stop
                logger.warning("The unfinished TCGplayer day could not be saved: %s", exc)
        if len(partial["failed"]) > len(ids) * MISSING_GROUPS:
            raise SourceError("tcgcsv", f"{len(partial['failed'])} of {len(ids)} sets have no readable prices")
        document = await heavy(tcg_document, partial, day, iso(self.client.clock()))
        aside = os.path.join(self.archive.refused, f"tcgplayer-{day}.json.gz")
        problem = await io_bound(no_prices, document["columns"])
        if problem:  # never a day, however often it comes; the sets are asked again
            await heavy(self.archive.write_file, aside, document)
            await io_bound(_remove, partial_path)
            raise SourceError("tcgcsv", problem, self.client.clock() + timedelta(seconds=BUSY_BACKOFF))
        before, count = await heavy(self._last_count, "tcgplayer", day), len(document["columns"]["product"])
        days: List[str] = []
        if before and count < before * (1 - MAX_SHRINK):
            days = await io_bound(self.client.store.smaller, "tcgcsv", "tcgplayer_prices", count, before, day)
            if len(days) < SMALLER_DAYS:
                await heavy(self.archive.write_file, aside, document)
                raise SourceError("tcgcsv", f"only {count} prices, the last day had {before}",
                                  self.client.clock() + timedelta(seconds=BUSY_BACKOFF))
            document["smaller_than"] = before
        stored = await heavy(self.archive.store, document)
        await io_bound(_remove, partial_path)
        if days:
            await heavy(self._recover, "tcgplayer", days, count, before)
        await io_bound(self.client.store.normal_again, "tcgcsv", "tcgplayer_prices")
        await self.client.succeeded("tcgcsv")
        return {"day": day, "new": stored, "sets": len(partial["groups"]), "without_prices": partial["failed"]}

    async def _group_prices(self, group: int) -> Optional[List[List[Any]]]:
        response = await self.client.get(f"{TCGCSV}tcgplayer/2/{int(group)}/prices", missing_ok=True)
        if response.status == 404:
            return None
        try:
            return [[int(r["productId"]), str(r["subTypeName"]), *(_price(r.get(name)) for name in TCG_COLUMNS)]
                    for r in json.loads(response.body)["results"]]
        except (ValueError, KeyError, TypeError):
            return None

    def _last_count(self, source: str, before: str) -> int:
        days = [d for d in self.archive.days(source) if d < before]
        document = self.archive.read(source, days[-1]) if days else None
        return len(document["columns"]["product"]) if document else 0

    # rates ---------------------------------------------------------------

    async def rates(self, progress: Progress = lambda _: None) -> Dict[str, Any]:
        """The last 90 days in one small file, so an app that was off for a while has no gap, and once every day since
        1999, so that an old order gets the rate of its day."""
        store = self.archive.exchange
        found = await self._read_rates(exchange_rates.ECB_RATES, exchange_rates.read_recent)
        known = (await io_bound(store.table)).days
        gap = bool(known) and known[-1] < min(found)
        new = await io_bound(store.keep, found)
        if gap or not (await io_bound(store.table)).complete:
            progress("Every day since 1999")
            try:
                new += await io_bound(store.keep, await self._read_rates(exchange_rates.ECB_ALL, exchange_rates.read_all), True)
            except SourceError as exc:  # the next run tries again
                logger.warning("The older exchange rates could not be fetched: %s", exc)
        await self.client.succeeded("ecb")
        filled = await io_bound(self.after_rates) if self.after_rates else 0
        return {"new_days": new, "last_day": max(found), "filled": filled}

    async def _read_rates(self, address: str, read: Callable[[bytes], exchange_rates.Published]) -> exchange_rates.Published:
        body = (await self.client.get(address)).body
        try:
            return await io_bound(read, body)
        except ValueError as exc:
            raise SourceError("ecb", str(exc)) from exc

    def jobs(self) -> List[Job]:
        """Most urgent first."""
        return [
            Job("prices_cardmarket", "Cardmarket prices", "cardmarket", timedelta(days=1), self.cardmarket, self.cardmarket_due),
            Job("exchange_rates", "Exchange rates", "ecb", timedelta(hours=20), self.rates),
            # TCGCSV updates around 20:00 UTC; a check that finds nothing new is one tiny request.
            Job("prices_tcgplayer", "TCGplayer prices", "tcgcsv", timedelta(hours=6), self.tcgplayer),
        ]


def _parse_stamp(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return parse_iso(text)


def _check_groups(value: Any) -> Checked:
    ids = [g["groupId"] for g in value["results"]]
    return Checked(len(ids), None if ids and all(type(i) is int for i in ids) else "no sets")


def tcg_document(partial: Dict[str, Any], day: str, fetched_at: str) -> Dict[str, Any]:
    rows = sorted((row for group in partial["groups"].values() for row in group), key=lambda r: (r[0], r[1]))
    columns = {"product": [r[0] for r in rows], "edition": [r[1] for r in rows]}
    for n, column in enumerate(TCG_COLUMNS.values(), 2):
        columns[column] = [r[n] for r in rows]
    return {"schema_version": SCHEMA_VERSION, "source": "tcgplayer", "currency": "USD", "date": day,
            "published_at": partial["published_at"], "fetched_at": fetched_at,
            "sets_without_prices": partial["failed"], "columns": columns}


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
