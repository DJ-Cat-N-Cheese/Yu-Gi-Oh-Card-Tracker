"""Price history per product, fast to read: ``data/prices/series/<source>/<YYYY-MM>/<shard>.gz``.

Built from the daily files in ``data/prices/raw``; a missing or damaged part is built again from them. If the owner
lets old daily files be removed, the series is the only place of those days: ``thinned.json`` in the month lists them.
A chart needs one product over many days, a daily file has all products of one day; reading a year from daily files
would mean opening 365 of them. A shard holds 1/32 of the products for one month, one block per day::

    day of month (uint32), number of products n (uint32), n product keys, then n cents per metric (0 = no price)

All numbers are little-endian uint32; keys are sorted. TCGplayer has a price per edition, so its key is
``product * 16 + edition`` with the edition's place in ``EDITIONS``.
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import sys
from array import array
from bisect import bisect_left
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services.offload import Check, never
from src.services.price_collection import PriceArchive
from src.services.sources import Unreadable, read_json, read_original, write_atomic, write_json

logger = logging.getLogger(__name__)

SHARDS = 32
METRICS = {"cardmarket": ("trend", "avg", "low", "avg7", "avg30"), "tcgplayer": ("market", "low")}
EDITIONS = ("Unlimited", "1st Edition", "Limited", "Normal")
OTHER_EDITION = 15
MOST = 0xFFFFFFFF


def tcg_key(product: int, edition: str) -> int:
    return product * 16 + (EDITIONS.index(edition) if edition in EDITIONS else OTHER_EDITION)


@dataclass(frozen=True)
class Day:
    """One product on one day; prices in the source's currency, None when it had none."""

    date: str
    prices: Mapping[str, Optional[float]]


class DayTable(Mapping):
    """Product key -> prices of one day, read from a few arrays instead of 90,000 dictionaries."""

    def __init__(self, source: str):
        self.source, self.names = source, METRICS[source]
        self._shards: Dict[int, Tuple[array, int]] = {}

    def add(self, shard: int, numbers: array, count: int) -> None:
        self._shards[shard] = numbers, count

    def __getitem__(self, key: int) -> Dict[str, Optional[float]]:
        numbers, count = self._shards.get(_shard(self.source, key), (array("I"), 0))
        at = bisect_left(numbers, key, 0, count)
        if at == count or numbers[at] != key:
            raise KeyError(key)
        values = [numbers[at + count * (n + 1)] for n in range(len(self.names))]
        return {n: v / 100 if v else None for n, v in zip(self.names, values)}

    def __iter__(self) -> Iterator[int]:
        for numbers, count in self._shards.values():
            yield from numbers[:count]

    def __len__(self) -> int:
        return sum(count for _, count in self._shards.values())


def _shard(source: str, key: int) -> int:
    return key // 16 % SHARDS if source == "tcgplayer" else key % SHARDS


def _numbers(data: bytes) -> array:
    numbers = array("I")
    if numbers.itemsize != 4:  # pragma: no cover - no such platform is supported by Python 3.11 builds in use
        numbers = array("L")
    numbers.frombytes(data)
    if sys.byteorder == "big":  # pragma: no cover
        numbers.byteswap()
    return numbers


def _bytes(numbers: array) -> bytes:
    if sys.byteorder == "big":  # pragma: no cover
        numbers = array(numbers.typecode, numbers)
        numbers.byteswap()
    return numbers.tobytes()


def _blocks(numbers: array, metrics: int) -> Iterator[Tuple[int, int, int]]:
    """(day, start of the keys, number of products) of every block."""
    at = 0
    while at < len(numbers):
        day, count = numbers[at], numbers[at + 1]
        yield day, at + 2, count
        at += 2 + count * (1 + metrics)


class PriceSeries:
    def __init__(self, archive: PriceArchive):
        self.archive = archive

    def _month(self, source: str, month: str) -> str:
        return os.path.join(self.archive.directory, "series", source, month)

    @staticmethod
    def _read(path: str, only_copy: Optional[bool] = False) -> Optional[array]:
        """``only_copy``: this may hold days that nothing can build again, and is about to be written. A file that is
        there but cannot be read is an error then, never an empty one. None: only if it may be readable later."""
        try:
            with gzip.open(path, "rb") as handle:
                return _numbers(handle.read())
        except FileNotFoundError:
            return None
        except (OSError, EOFError, ValueError) as exc:
            if only_copy or only_copy is None and getattr(exc, "errno", None):
                raise Unreadable(f"{path} cannot be read ({exc}); nothing was changed") from exc
            logger.error("Price series %s is damaged and will be built again: %s", path, exc)
            try:
                os.remove(os.path.join(os.path.dirname(path), "days.json"))  # the next catch_up repairs it
            except OSError:
                pass
            return None

    # writing -------------------------------------------------------------

    def add(self, document: Mapping[str, Any]) -> None:
        """Put one daily file in, replacing the same day."""
        self._add_month(document["source"], document["date"][:7], [document])

    def _shards(self, document: Mapping[str, Any]) -> List[bytes]:
        """One day as one small block per shard. A parsed daily file needs about 20 times as much memory."""
        source, columns, day = document["source"], document["columns"], int(document["date"][8:])
        keys = columns["product"]
        if source == "tcgplayer":
            keys = [tcg_key(p, e) for p, e in zip(keys, columns["edition"])]
        rows: List[List[Tuple[int, int]]] = [[] for _ in range(SHARDS)]
        for row, key in enumerate(keys):
            rows[_shard(source, key)].append((key, row))
        blocks = []
        for part in rows:
            part.sort()
            block = array("I", [day, len(part), *(key for key, _ in part)])
            for name in METRICS[source]:
                column = columns.get(name)
                block.extend(_cents(column[row]) if column else 0 for _, row in part)
            blocks.append(_bytes(block))
        return blocks

    def _add_month(self, source: str, month: str, documents: Iterable[Optional[Mapping[str, Any]]],
                   check: Check = never) -> int:
        """``documents`` may be a generator: only one daily file is in memory at a time."""
        names, sizes, fresh = METRICS[source], {}, []
        for document in documents:
            check()
            if document:
                sizes[document["date"]] = self._size(source, document["date"])
                fresh.append((int(document["date"][8:]), self._shards(document)))
            document = None
        if not fresh:
            return 0
        folder = self._month(source, month)
        with lock_for(folder):
            for shard in range(SHARDS):
                check()  # the days are noted after the last part, so a half-done month is done again
                blocks: Dict[int, bytes] = {}
                path = os.path.join(folder, f"{shard:02d}.gz")
                old = self._read(path, None)
                if old is None and os.path.exists(path):  # damaged: this month comes from the daily files again
                    if self._thinned(source, month):
                        logger.error("%s is damaged and some of its daily files were removed; those days have a gap", path)
                        os.replace(path, f"{path}.damaged")
                    else:
                        os.remove(path)
                    self._repair(source, month, shard, set(sizes), blocks)
                if old is not None:
                    for day, start, count in _blocks(old, len(names)):
                        blocks[day] = _bytes(old[start - 2:start + count * (1 + len(names))])
                for day, shards in fresh:
                    blocks[day] = shards[shard]
                write_atomic(path, gzip.compress(b"".join(blocks[d] for d in sorted(blocks)), 6, mtime=0))
            known = read_json(os.path.join(folder, "days.json")) or {}
            write_json(os.path.join(folder, "days.json"), {**known, **sizes})  # last: a stop before this repeats the day
        return len(fresh)

    def _thinned(self, source: str, month: str) -> Dict[str, int]:
        return read_original(os.path.join(self._month(source, month), "thinned.json")) or {}

    def _days_blocks(self, source: str, month: str, shard: int, only_copy: bool = False) -> Dict[str, bytes]:
        """One shard as day -> its block."""
        numbers, metrics = self._read(os.path.join(self._month(source, month), f"{shard:02d}.gz"), only_copy), len(METRICS[source])
        return {f"{month}-{day:02d}": _bytes(numbers[start - 2:start + count * (1 + metrics)])
                for day, start, count in (_blocks(numbers, metrics) if numbers is not None else ())}

    def thin(self, before: str, check: Check = never) -> Dict[str, Any]:
        """Remove the daily files of all months before the month of ``before``, except one of each month. A file goes
        only after every price of it was read back from the series and found equal, and its day was noted."""
        self.catch_up(check)
        result: Dict[str, Any] = {"removed": 0, "freed_bytes": 0, "not_removed": []}
        for source in METRICS:
            days = [d for d in self.archive.days(source) if d[:7] < before[:7]]
            for month in sorted({d[:7] for d in days}):
                self._thin_month(source, month, [d for d in days if d[:7] == month], result, check)
        return result

    def _thin_month(self, source: str, month: str, days: Sequence[str], result: Dict[str, Any], check: Check) -> None:
        if len(days) < 2:
            return
        with lock_for(self._month(source, month)):
            stored: Dict[str, List[bytes]] = {}
            for shard in range(SHARDS):
                for day, block in self._days_blocks(source, month, shard).items():
                    stored.setdefault(day, []).append(hashlib.sha256(block).digest())
            good: Dict[str, os.stat_result] = {}
            for day in days:
                check()
                path = self.archive.path(source, day)
                facts, document = os.stat(path), self.archive.read(source, day)
                if document and document.get("date") == day and [
                        hashlib.sha256(b).digest() for b in self._shards(document)] == stored.get(day):
                    good[day] = facts
                else:
                    result["not_removed"].append(f"{source} {day}")
            removable = sorted(good)[1:]
            if not removable:
                return
            write_json(os.path.join(self._month(source, month), "thinned.json"),
                       {**self._thinned(source, month), **{d: good[d].st_size for d in removable}})  # before the first is removed
            removed: List[str] = []
            try:
                for day in removable:
                    check()
                    path = self.archive.path(source, day)
                    with lock_for(path):
                        facts = os.stat(path)
                        if (facts.st_mtime_ns, facts.st_size) == (good[day].st_mtime_ns, good[day].st_size):
                            os.remove(path)
                            removed.append(day)
            finally:  # what is gone is in the history, also after a stop
                if removed:
                    size = sum(good[d].st_size for d in removed)
                    result["removed"] += len(removed)
                    result["freed_bytes"] += size
                    audit.record("price", f"raw/{source}/{month}", "delete", before={"days": removed, "bytes": size},
                                 after={"kept": sorted(set(days) - set(removed))},
                                 summary=f"Removed {len(removed)} daily price files of {month} ({source}); their prices stay in the charts")

    def take_over(self, other: "PriceSeries", problems: Optional[List[str]] = None) -> int:
        """Add days that only the series of ``other`` has, because their daily files were removed. Returns how many.
        A month with a file that cannot be read stays as it is here and is named in ``problems``."""
        added = 0
        for source in METRICS:
            theirs = other.archive.thinned(source)
            wanted = set(theirs) - set(self.archive.days(source)) - set(self.days(source))
            for month in sorted({d[:7] for d in wanted}):
                new = {d: theirs[d] for d in wanted if d[:7] == month}
                try:
                    self._take_month(other, source, month, new)
                    added += len(new)
                except Unreadable as exc:
                    logger.error("Prices of %s (%s) were not taken over: %s", month, source, exc)
                    if problems is not None:
                        problems.append(f"prices of {month} ({source}): {exc}")
        return added

    def _take_month(self, other: "PriceSeries", source: str, month: str, new: Mapping[str, int]) -> None:
        folder = self._month(source, month)
        with lock_for(folder):
            for shard in range(SHARDS):
                found = {d: b for d, b in other._days_blocks(source, month, shard, True).items() if d in new}
                blocks = {**found, **self._days_blocks(source, month, shard, True)}
                if new.keys() - blocks.keys():
                    raise Unreadable(f"{shard:02d}.gz of {month} lacks days that should be in it; nothing was changed")
                write_atomic(os.path.join(folder, f"{shard:02d}.gz"),
                             gzip.compress(b"".join(blocks[d] for d in sorted(blocks)), 6, mtime=0))
            write_json(os.path.join(folder, "thinned.json"), {**self._thinned(source, month), **new})

    def _repair(self, source: str, month: str, shard: int, skip: Set[str], blocks: Dict[int, bytes]) -> None:
        for day in self.archive.days(source):
            if day[:7] == month and day not in skip:
                document = self.archive.read(source, day)
                if document:
                    blocks[int(day[8:])] = self._shards(document)[shard]

    def _size(self, source: str, day: str) -> int:
        try:
            return os.path.getsize(self.archive.path(source, day))
        except OSError:
            return 0

    def days(self, source: str) -> Dict[str, int]:
        """Days that are in the series, with the size of the daily file they came from."""
        found = self.archive.thinned(source)
        for month in self._months(source):
            found.update(read_json(os.path.join(self._month(source, month), "days.json")) or {})
        return found

    def catch_up(self, check: Check = never) -> int:
        """Put in every daily file that is missing here or was replaced by a later one. Returns how many.

        Days whose daily file is gone stay: after :meth:`thin` only the series has them."""
        added = 0
        for source in METRICS:
            known = self.days(source)
            missing = [d for d in self.archive.days(source) if known.get(d) != self._size(source, d)]
            for month in sorted({d[:7] for d in missing}):
                days = [d for d in missing if d[:7] == month]
                added += self._add_month(source, month, (self.archive.read(source, d) for d in days), check)
        return added

    # reading -------------------------------------------------------------

    def _months(self, source: str) -> List[str]:
        try:
            names = os.listdir(os.path.join(self.archive.directory, "series", source))
        except OSError:
            return []
        return sorted(n for n in names if re.fullmatch(r"\d{4}-\d{2}", n))

    def read(self, source: str, key: int, since: Optional[str] = None, until: Optional[str] = None) -> List[Day]:
        """All days of one product, oldest first. Days without this product are left out, never filled in."""
        return self.read_many(source, [key], since, until)[key]

    def read_many(self, source: str, keys: Sequence[int], since: Optional[str] = None,
                  until: Optional[str] = None) -> Dict[int, List[Day]]:
        """Several products, for example all editions; each file is opened once."""
        names = METRICS[source]
        found: Dict[int, List[Day]] = {key: [] for key in keys}
        by_shard: Dict[int, List[int]] = {}
        for key in found:
            by_shard.setdefault(_shard(source, key), []).append(key)
        for month in self._months(source):
            if (since and month < since[:7]) or (until and month > until[:7]):
                continue
            for shard, wanted in by_shard.items():
                numbers = self._read(os.path.join(self._month(source, month), f"{shard:02d}.gz"))
                for day, start, count in _blocks(numbers, len(names)) if numbers is not None else ():
                    stamp = f"{month}-{day:02d}"
                    if (since and stamp < since) or (until and stamp > until):
                        continue
                    for key in wanted:
                        at = bisect_left(numbers, key, start, start + count)
                        if at < start + count and numbers[at] == key:
                            values = [numbers[at + count * (n + 1)] for n in range(len(names))]
                            if any(values):
                                found[key].append(Day(stamp, {n: v / 100 if v else None for n, v in zip(names, values)}))
        return found

    def table(self, source: str, day: str) -> "DayTable":
        """Every product of one day, compact."""
        table, metrics = DayTable(source), len(METRICS[source])
        for shard in range(SHARDS):
            numbers = self._read(os.path.join(self._month(source, day[:7]), f"{shard:02d}.gz"))
            for number, start, count in _blocks(numbers, metrics) if numbers is not None else ():
                if number == int(day[8:]):
                    table.add(shard, numbers[start:start + count * (1 + metrics)], count)
        return table

    def trends_since(self, keys: Sequence[int], since: str) -> Dict[int, List[float]]:
        """Cardmarket trends of many products, each shard opened once."""
        by_shard: Dict[int, List[int]] = {}
        for key in keys:
            by_shard.setdefault(key % SHARDS, []).append(key)
        found: Dict[int, List[float]] = {}
        for month in self._months("cardmarket"):
            if month < since[:7]:
                continue
            for shard, wanted in by_shard.items():
                numbers = self._read(os.path.join(self._month("cardmarket", month), f"{shard:02d}.gz"))
                for day, start, count in _blocks(numbers, len(METRICS["cardmarket"])) if numbers is not None else ():
                    if f"{month}-{day:02d}" < since:
                        continue
                    for key in wanted:
                        at = bisect_left(numbers, key, start, start + count)
                        if at < start + count and numbers[at] == key and numbers[at + count]:
                            found.setdefault(key, []).append(numbers[at + count] / 100)
        return found

    def revision(self) -> str:
        """Changes whenever a day is added."""
        parts = []
        for source in METRICS:
            for month in self._months(source):
                try:
                    parts.append(f"{source}{month}{os.stat(os.path.join(self._month(source, month), 'days.json')).st_mtime_ns:x}")
                except OSError:
                    pass
        return hashlib.sha256("-".join(parts).encode()).hexdigest()[:16]


def _cents(price: Optional[float]) -> int:
    return min(MOST, max(1, round(price * 100))) if price and price > 0 else 0

