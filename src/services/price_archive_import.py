"""US prices from before this installation: one day per week since February 2024, from the archive of TCGCSV.

Runs once, as soon as the first own day is there, and never fetches a file a second time: the archive costs its
owner a lot of traffic, and he asks for exactly that. A day becomes an ordinary daily file. ``data/prices/archive.json``
lists the days that were fetched, with the reason if a file could not be used. An interrupted run goes on where it was.

Unpacking needs the package py7zr (LGPL 2.1 or later). Without it this job does not exist; nothing else changes.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services.offload import heavy, io_bound
from src.services.price_collection import TCG_COLUMNS, TCGCSV, PriceArchive, PriceCollection, _price, tcg_document
from src.services.sources import SourceClient, SourceError, iso, write_json
from src.services.update_scheduler import Job

logger = logging.getLogger(__name__)

FIRST = date(2024, 2, 8)  # nothing is older
STEP = timedelta(days=7)
PAUSE = 5.0  # seconds between two files
FEWEST = 20_000  # prices; the first day has 51,000
FREE = 2 * 1024 ** 3  # with less than this on the disk, nothing is fetched
MAX_SECONDS = 300.0
ECB_ALL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"  # 0.6 MB, every day since 1999
READ_ARCHIVE = "--read-price-archive"
_CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "price_archive_child.py")


class Unusable(ValueError):
    """This file is no day of prices."""


def can_unpack() -> bool:
    return importlib.util.find_spec("py7zr") is not None


def unpack(body: bytes) -> Dict[str, List[Dict[str, Any]]]:
    """The price rows of every Yu-Gi-Oh! set."""
    command = [sys.executable, READ_ARCHIVE] if getattr(sys, "frozen", False) else [sys.executable, "-I", _CHILD]
    try:
        done = subprocess.run(command, input=body, capture_output=True, timeout=MAX_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise Unusable("unpacking took too long") from None
    if done.returncode:
        logger.warning("A price archive could not be unpacked: %s", done.stderr[-500:].decode("utf-8", "replace"))
        raise Unusable("it could not be unpacked")
    return json.loads(done.stdout)


def day_document(day: str, sets: Dict[str, List[Dict[str, Any]]], fetched_at: str) -> Dict[str, Any]:
    try:
        rows = {number: [[int(r["productId"]), str(r["subTypeName"]), *(_price(r.get(name)) for name in TCG_COLUMNS)] for r in found]
                for number, found in sets.items()}
    except (KeyError, TypeError, ValueError):
        raise Unusable("it has another form") from None
    count = sum(map(len, rows.values()))
    if count < FEWEST:
        raise Unusable(f"it has only {count} prices")
    # The start of the day: whatever was published on it is newer.
    return tcg_document({"groups": rows, "failed": [], "published_at": f"{day}T00:00:00Z"}, day, fetched_at)


def rates_in(body: bytes) -> Dict[str, float]:
    with zipfile.ZipFile(io.BytesIO(body)) as archive, archive.open(archive.namelist()[0]) as file:
        rows = csv.DictReader(io.TextIOWrapper(file, encoding="utf-8"))
        found = {row["Date"]: _price(float(row["USD"])) for row in rows 
                 if row["Date"] >= (FIRST - STEP).isoformat() and row["USD"] != "N/A"}
    return {day: rate for day, rate in found.items() if rate and 0.2 < rate < 5}


class PriceArchiveImport:
    def __init__(self, client: SourceClient, collection: PriceCollection, free: Optional[Callable[[], int]] = None):
        self.client, self.collection = client, collection
        self.archive: PriceArchive = collection.archive
        self.free = free or (lambda: shutil.disk_usage(self.archive.directory).free)

    def left(self) -> List[str]:
        """The days that are still to be fetched, the newest first: they are looked at most."""
        fetched, own = self.archive.fetched(), self.archive.first_own_day("tcgplayer")
        if own is None:
            return []
        days, day = [], FIRST
        while day.isoformat() < own:
            if day.isoformat() not in fetched:
                days.append(day.isoformat())
            day += STEP
        return days[::-1]

    def _note(self, day: str, problem: Optional[str]) -> None:
        with lock_for(self.archive.fetched_path):
            write_json(self.archive.fetched_path, {"schema_version": 1, "days": {**self.archive.fetched(), day: problem}})

    def due(self, _moment: datetime, last: Optional[datetime]) -> bool:
        return (last is None or _moment - last >= timedelta(days=1)) and bool(self.left())

    async def run(self, progress: Callable[[str], None] = lambda _: None) -> Dict[str, Any]:
        days, stored, unusable = await io_bound(self.left), 0, 0
        with audit.batch("Older US prices"):
            for number, day in enumerate(days):
                if await io_bound(self.free) < FREE:
                    return {"stored": stored, "left": len(days) - number, "note": "Less than 2 GB are free on the disk"}
                progress(f"{number + 1} of {len(days)} weeks")
                if number:
                    await self.client.sleep(PAUSE)
                answer = await self.client.get(f"{TCGCSV}archive/tcgplayer/prices-{day}.ppmd.7z", missing_ok=True)
                problem = "there is no file of this day" if answer.status == 404 else None
                try:
                    if problem is None:
                        sets = await io_bound(unpack, answer.body)
                        document = await heavy(day_document, day, sets, iso(self.client.clock()))
                        stored += await heavy(self.archive.store, document)
                except Unusable as exc:
                    problem = str(exc)
                unusable += problem is not None
                await io_bound(self._note, day, problem)
                await self.client.succeeded("tcgcsv")
            older = await self._rates()
        return {"stored": stored, "unusable": unusable, "left": 0, "rates": older}

    async def _rates(self) -> int:
        """The exchange rates of the same days; the daily job only has the last 90. Without them the prices stay in dollars."""
        known = await io_bound(self.archive.rates)
        first = min(await io_bound(self.archive.collected, "tcgplayer"), default=None)
        if first is None or known and min(known) <= first:
            return 0
        try:
            found = await io_bound(rates_in, (await self.client.get(ECB_ALL)).body)
        except SourceError as exc:
            logger.warning("The older exchange rates could not be fetched: %s", exc)
            return 0
        except (ValueError, KeyError, IndexError, zipfile.BadZipFile) as exc:
            logger.warning("The older exchange rates have another form: %s", exc)
            return 0
        return await io_bound(self.archive.exchange.keep, {day: {"USD": rate} for day, rate in found.items()})

    def jobs(self) -> List[Job]:
        if not can_unpack():
            return []
        return [Job("prices_older", "Older US prices", "tcgcsv", timedelta(days=1), self.run, self.due, also=("ecb",))]
