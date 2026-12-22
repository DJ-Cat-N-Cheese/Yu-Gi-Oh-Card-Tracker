"""What one euro was worth in other currencies, by day. One place for everything that converts money.

* ``rates.json``: every reference rate of the European Central Bank since 1999 (source: ECB), fetched by the job
  ``exchange_rates``. A value far from those before it is refused, and a later file corrects an earlier one.
* ``rates-by-hand.json``: rates that somebody entered, also for currencies the ECB does not have. A rate by hand wins
  over that of the ECB, and no download touches it.

The ECB publishes no rate on weekends and holidays: then the last day before counts, and the answer names that day.
Rates are kept as published, units of the currency for one euro; the ledger wants the opposite, see :attr:`Rate.eur`.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import os
import re
import threading
import zipfile
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Any, Dict, Iterable, List, Literal, Mapping, NamedTuple, Optional, Tuple

from src.core.audit import audit
from src.core.file_locks import lock_for
from src.services.ledger.money import BASE_CURRENCY
from src.services.sources import Unreadable, iso, now, read_json, read_original, write_json

logger = logging.getLogger(__name__)

ECB_RATES = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
ECB_ALL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"  # 0.6 MB, every day since 1999
FIRST_DAY = "1999-01-01"  # the euro is not older
WEEKEND = 7  # days; the longest break of the ECB has four
STALE = 31  # days that the newest rate is used when no newer one could be fetched, or that one by hand counts
MOST_CSV = 50 * 1024 * 1024
RANGE = (1e-6, 1e8)
# How many times the last rate a new one can be. The largest true step from one day to the next since 1999 was 1.7 (lira,
# February 2001); after a pause of nine years it was 2.3 (krona, 2018).
STEP, STEP_AFTER_A_YEAR = 2, 10
_CURRENCY = re.compile(r"[A-Z]{3}")
_TYPED = re.compile(r"[0-9]{1,8}(?:\.[0-9]{1,8})?")

Published = Dict[str, Dict[str, float]]  # day -> currency -> units for one euro
Origin = Literal["ecb", "hand"]


@dataclass(frozen=True)
class Rate:
    currency: str
    day: str  # of the rate; it can be before the day asked for
    per_eur: str
    source: Origin

    @property
    def eur(self) -> str:
        """Euro for one unit, as the ledger keeps it."""
        return plain((1 / Decimal(self.per_eur)).quantize(Decimal(1).scaleb(-12)))


class HandChange(NamedTuple):
    was: Optional[str]
    now: Optional[str]


class RateChanged(ValueError):
    """Somebody changed this rate since."""


def plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def is_close(one: str, other: str) -> bool:
    """The same rate, but for the rounding of a page that shows six digits."""
    return math.isclose(float(one), float(other), rel_tol=2e-6)


def check_currency(currency: str) -> str:
    code = currency.strip().upper()
    if not _CURRENCY.fullmatch(code) or code == BASE_CURRENCY:
        raise ValueError(f"{currency[:20]!r} is not another currency, such as USD")
    return code


def check_day(day: str) -> str:
    value = date.fromisoformat(day).isoformat()
    if not FIRST_DAY <= value <= (now().date() + timedelta(days=1)).isoformat():
        raise ValueError("Choose a day from 1999 until today")
    return value


def check_rate(per_eur: Any) -> str:
    text = str(per_eur).strip()
    if not _TYPED.fullmatch(text) or not RANGE[0] <= float(text) <= RANGE[1]:
        raise ValueError(f"{text[:40]!r} is not a rate such as 1.08")
    return plain(Decimal(text))


# --------------------------------------------------------------------------- the files of the ECB


def _number(text: Optional[str]) -> Optional[float]:
    try:
        value = float(Decimal(text or ""))
    except InvalidOperation:
        return None
    return value if RANGE[0] <= value <= RANGE[1] else None  # not for "N/A" either


def _looks_right(found: Published) -> bool:
    """The dollar has been between 0.82 and 1.60 since 1999."""
    dollars = [rates["USD"] for rates in found.values() if "USD" in rates]
    return bool(dollars) and all(0.2 < one < 5 for one in dollars)


def _is_day(day: str) -> bool:
    try:
        return FIRST_DAY <= date.fromisoformat(day).isoformat() <= (now().date() + timedelta(days=1)).isoformat()
    except ValueError:
        return False


def _believed(known: Mapping[str, float], found: Mapping[str, float]) -> Tuple[Dict[str, float], List[str]]:
    """The rates of one currency after a new file, and the days on which that file was not believed.

    From day to day each rate has to be near the one before. The new file counts before the stored rates, so that it
    corrects a wrong one. Where nothing older can decide, and the two contradict each other on most days, the stored
    ones stay if they have at least half of the days."""
    first = min(found)
    before = sorted(day for day in known if day < first)[-5:]
    both = [day for day in found if day in known]
    apart = sum(not _near(found[day], known[day], STEP) for day in both)
    if not before and apart * 2 > len(both) and len(both) * 2 >= len(found):
        return dict(known), sorted(found)
    result, refused = dict(known), []
    start = [known[day] for day in before] or [found[day] for day in sorted(found)[:9]]
    last, last_day = median(start), before[-1] if before else first
    for day in sorted({*found, *(day for day in known if day >= first)}):
        most = STEP if (date.fromisoformat(day) - date.fromisoformat(last_day)).days <= 366 else STEP_AFTER_A_YEAR
        value = next((rate for rate in (found.get(day), known.get(day)) if rate is not None and _near(rate, last, most)), None)
        if day in found and value != found[day]:
            refused.append(day)
        if value is None:
            result.pop(day, None)
        else:
            result[day], last, last_day = value, value, day
    return result, refused


def _near(one: float, other: float, most: float) -> bool:
    return other / most <= one <= other * most


def read_recent(body: bytes) -> Published:
    """The XML with the last 90 days. ValueError: it has another form."""
    found: Published = {}
    for day, block in re.findall(r"<Cube\s+time=['\"](\d{4}-\d{2}-\d{2})['\"]\s*>(.*?)</Cube>", body.decode("utf-8", "replace"), re.S):
        pairs = re.findall(r"currency=['\"]([A-Z]{3})['\"]\s+rate=['\"]([0-9.]+)['\"]", block)
        if _is_day(day):
            found[day] = {currency: value for currency, text in pairs if (value := _number(text))}
    if not _looks_right(found):
        raise ValueError("the rates have another format")
    return found


def read_all(body: bytes) -> Published:
    """The ZIP with one CSV: a day in each row, a currency in each column."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            info = archive.infolist()[0]
            if info.file_size > MOST_CSV:
                raise ValueError("the rates are much larger than expected")
            rows = csv.DictReader(io.StringIO(archive.read(info).decode("utf-8")))
            found = {row["Date"]: {name: value for name, text in row.items()
                                   if name and _CURRENCY.fullmatch(name) and (value := _number(text))}
                     for row in rows if _is_day(row["Date"] or "")}
    except (zipfile.BadZipFile, KeyError, IndexError, UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("the rates have another format") from exc
    if not _looks_right(found):
        raise ValueError("the rates have another format")
    return found


# --------------------------------------------------------------------------- the store


class _Table:
    """The rates of the ECB in memory: days in order, and one row of numbers for each currency."""

    def __init__(self, document: Any = None) -> None:
        document = document if isinstance(document, dict) else {}
        self.complete = document.get("complete") is True  # the days since 1999 were fetched
        if "days" in document:
            self.days: List[str] = document["days"]
            self.columns = {name: array("d", (math.nan if one is None else one for one in values))
                            for name, values in document["per_eur"].items()}
        else:  # as an earlier version wrote it: dollars only
            dollars = document.get("usd_per_eur") or {}
            self.days = sorted(dollars)
            self.columns = {"USD": array("d", (dollars[day] for day in self.days))} if dollars else {}
        if any(len(column) != len(self.days) for column in self.columns.values()):
            raise ValueError("the days and rates do not fit together")

    def last(self, currency: str, day: str) -> Optional[Tuple[str, float]]:
        """The newest rate until ``day``."""
        column = self.columns.get(currency)
        if column is None:
            return None
        for place in range(bisect_right(self.days, day) - 1, -1, -1):
            if not math.isnan(column[place]):
                return self.days[place], column[place]
        return None

    def of(self, currency: str) -> Dict[str, float]:
        return {day: value for day, value in zip(self.days, self.columns.get(currency, ())) if not math.isnan(value)}


def _write_table(path: str, days: Mapping[str, Mapping[str, float]], complete: bool) -> None:
    order = sorted(days)
    names = sorted({name for rates in days.values() for name in rates})
    write_json(path, {"schema_version": 2, "source": "European Central Bank", "complete": complete, "days": order,
                      "per_eur": {name: [days[day].get(name) for day in order] for name in names}}, compact=True)


def merged(*documents: Any) -> Optional[Dict[str, Any]]:
    """The days of several ``rates.json`` in one; where two have the same, the later one counts. For restoring a backup."""
    days: Published = {}
    complete = False
    for document in documents:
        try:
            table = _Table(document)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        complete = complete or table.complete
        for name in table.columns:
            for day, value in table.of(name).items():
                days.setdefault(day, {})[name] = value
    if not days:
        return None
    order = sorted(days)
    return {"schema_version": 2, "source": "European Central Bank", "complete": complete, "days": order, "per_eur": {
        name: [days[day].get(name) for day in order] for name in sorted({n for rates in days.values() for n in rates})}}


_cache: Dict[str, Tuple[Any, Any]] = {}
_cache_lock = threading.Lock()


def _version(path: str) -> Optional[Tuple[int, int, int]]:
    try:
        stat = os.stat(path)
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except OSError:
        return None


def _cached(path: str, read: Any) -> Any:
    path = os.path.abspath(path)
    version = _version(path)
    with _cache_lock:
        known = _cache.get(path)
        if known is None or known[0] != version:
            if len(_cache) > 8:  # tests and backups look into other folders
                _cache.clear()
            known = _cache[path] = (version, read(path))
        return known[1]


def _read_table(path: str) -> _Table:
    try:
        return _Table(read_json(path))
    except (ValueError, TypeError, KeyError, AttributeError):
        return _Table()  # damaged: it is fetched again


class ExchangeRates:
    def __init__(self, directory: Optional[str] = None) -> None:
        self._directory = directory

    @property
    def directory(self) -> str:
        from src.services.price_history import PRICES_DIR

        return self._directory or PRICES_DIR

    @property
    def path(self) -> str:
        return os.path.join(self.directory, "rates.json")

    @property
    def hand_path(self) -> str:
        return os.path.join(self.directory, "rates-by-hand.json")

    # reading -------------------------------------------------------------

    def version(self) -> Tuple[Any, Any]:
        """Another one after every change, also by another process: for what is kept in memory."""
        return _version(self.path), _version(self.hand_path)

    def table(self) -> _Table:
        return _cached(self.path, _read_table)

    def by_hand(self) -> Dict[str, Dict[str, str]]:
        """Currency -> day -> units for one euro. ``Unreadable``: the file is damaged."""
        return _cached(self.hand_path, lambda path: (read_original(path) or {}).get("rates") or {})

    def find(self, currency: str, day: str) -> Optional[Rate]:
        """The rate of a day: that by hand, else that of the ECB, else the last one before. ``None``: not known, also while
        the rates by hand cannot be read, because then nobody knows whether one of them would count."""
        try:
            typed = self.by_hand().get(currency) or {}
        except Unreadable:
            return None
        until = date.fromisoformat(day)
        found: List[Tuple[str, bool, str]] = []
        if published := self.of_ecb(currency, day):
            found.append((published.day, False, published.per_eur))
        before = max((one for one in typed if one <= day), default=None)
        if before and (until - date.fromisoformat(before)).days <= STALE:
            found.append((before, True, typed[before]))
        if not found:
            return None
        newest, hand, per_eur = max(found)
        return Rate(currency, newest, per_eur, "hand" if hand else "ecb")

    def of_ecb(self, currency: str, day: str) -> Optional[Rate]:
        """The rate of a day, those by hand left aside."""
        table = self.table()
        last = table.last(currency, day)
        if not last:
            return None
        age = (date.fromisoformat(day) - date.fromisoformat(last[0])).days
        if age > (STALE if last[0] == table.days[-1] else WEEKEND):
            return None
        return Rate(currency, last[0], plain(Decimal(repr(last[1]))), "ecb")

    def series(self, currency: str) -> Dict[str, float]:
        """Every day with a rate."""
        days = self.table().of(currency)
        try:
            days.update({day: float(value) for day, value in (self.by_hand().get(currency) or {}).items()})
        except Unreadable:
            pass
        return days

    def currencies(self) -> List[str]:
        """Those with a rate today."""
        today = now().date().isoformat()
        try:
            names = {*self.table().columns, *self.by_hand()}
        except Unreadable:
            return []
        return sorted(name for name in names if self.find(name, today))

    # the ECB -------------------------------------------------------------

    def keep(self, found: Published, complete: bool = False) -> int:
        """Add the days of a file and correct those that are known; what cannot be true is left out. ``complete``: it has
        every day since 1999. Without that, a file that starts after the last known day leaves a gap, which is noted until
        the complete one is stored. Returns how many days are new."""
        with lock_for(self.path):
            table = self.table()
            before: Published = {day: {} for day in table.days}
            days: Published = {day: {} for day in sorted({*before, *found})}
            for name in sorted({*table.columns, *(name for rates in found.values() for name in rates)}):
                known, more = table.of(name), {day: rates[name] for day, rates in found.items() if name in rates}
                for day, value in known.items():
                    before[day][name] = value
                values, refused = _believed(known, more) if more else (known, [])
                if refused:
                    logger.warning("Exchange rates of %s that cannot be true were not used: %s", name, ", ".join(refused[:5]) + (" ..." if len(refused) > 5 else ""))
                for day, value in values.items():
                    days[day][name] = value
            days = {day: rates for day, rates in days.items() if rates or day in before}
            new = {day: rates for day, rates in days.items() if day not in before}
            corrected = {day: {name: value for name, value in rates.items() if before[day].get(name, value) != value} for day, rates in days.items() if day in before}
            corrected = {day: rates for day, rates in corrected.items() if rates}
            has_all = complete or (table.complete and not (table.days and table.days[-1] < min(found, default="")))
            if days != before or has_all != table.complete:
                _write_table(self.path, days, has_all)
                if corrected:
                    audit.record("price", "rates", "update", before={day: {name: before[day][name] for name in rates} for day, rates in list(corrected.items())[:5]},
                                 after=dict(list(corrected.items())[:5]),
                                 summary=f"Corrected the exchange rates of {len(corrected)} {'day' if len(corrected) == 1 else 'days'} (source: ECB)")
                if new:
                    audit.record("price", "rates", "update" if table.days else "create", after=new if len(new) < 5 else {"days": len(new)},
                                 summary=f"Collected the exchange rates of {len(new)} {'day' if len(new) == 1 else 'days'} (source: ECB)")
        return len(new)

    # by hand -------------------------------------------------------------

    def set_by_hand(self, currency: str, day: str, per_eur: Any, *, expected: Any = ..., action: Optional[str] = None) -> HandChange:
        """Enter or change a rate; ``None`` takes it away, so that the ECB counts again. With ``expected`` only if it is
        still that one (:class:`RateChanged`). The history gets an entry."""
        currency, day = check_currency(currency), check_day(day)
        value = None if per_eur is None else check_rate(per_eur)
        with lock_for(self.hand_path):
            document = read_original(self.hand_path) or {"schema_version": 1, "rates": {}}
            rates = document["rates"]
            was = (rates.get(currency) or {}).get(day)
            if expected is not ... and was != expected:
                raise RateChanged("this rate was changed since")
            if was == value:
                return HandChange(was, value)
            if value is None:
                del rates[currency][day]
                if not rates[currency]:
                    del rates[currency]
            else:
                rates.setdefault(currency, {})[day] = value
            document["updated_at"] = iso(now())
            write_json(self.hand_path, document)
            words = f"{value} {currency} for 1 €" if value else "by hand removed"
            audit.record("exchange_rate", f"{currency}/{day}", action or ("create" if was is None else "update" if value else "delete"),
                         before=None if was is None else {"per_eur": was}, after=None if value is None else {"per_eur": value},
                         summary=f"{'Undo: e' if action == 'undo' else 'E'}xchange rate of {day}: {words}")
        return HandChange(was, value)


def lines_by_hand(rates: ExchangeRates) -> List[Dict[str, Any]]:
    """Newest first, with the rate of the ECB that would count instead."""
    entries: Iterable[Tuple[str, str, str]] = ((day, currency, value) for currency, days in rates.by_hand().items() for day, value in days.items())
    return [{"currency": currency, "day": day, "per_eur": value, "ecb": published.per_eur if (published := rates.of_ecb(currency, day)) else None}
            for day, currency, value in sorted(entries, reverse=True)]


exchange_rates = ExchangeRates()
