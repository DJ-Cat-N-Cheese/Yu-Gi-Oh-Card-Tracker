"""Price history with provenance: every price point keeps its source, currency and date.

Storage: ``data/prices/price_history.json`` (``schema_version`` 1)::

    {"schema_version": 1,
     "migrated_from": {"daily_card_pricing.json": {...stats}, ...},
     "series": {"<series key>": {
         "subject": {"kind": "variant", "card_id": "89631139", "variant_id": "..."},
         "source": "cardmarket-priceguide", "currency": "EUR", "price_type": "trend",
         "condition": null, "language": null, "first_edition": null,
         "points": [{"t": "2026-05-09", "p": 1.23}, ...]}}}

A *series* is one subject (variant, card, set product or sealed product) priced
by one source in one currency and price type, optionally narrowed to a
condition/language/edition. Points carry ``t`` (observed date or ISO datetime),
``p`` (price) and optional ``url``, ``flag`` (``"outlier"``) and ``x`` (extra
fields kept verbatim, e.g. a Cardmarket offer's seller).

Legacy files ``data/prices/daily_card_pricing.json`` and
``cardmarket_offers_pricing.json`` are imported once, losslessly, the first time
the store is loaded; they are left on disk untouched as a backup.
:meth:`PriceHistoryStore.legacy_daily_view` and :meth:`legacy_offers_view`
rebuild their exact shape for the existing price UI.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src.core.audit import audit
from src.core.file_locks import lock_for

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
PRICES_DIR = os.path.join("data", "prices")
STORE_PATH = os.path.join(PRICES_DIR, "price_history.json")
LEGACY_DAILY_PATH = os.path.join(PRICES_DIR, "daily_card_pricing.json")
LEGACY_OFFERS_PATH = os.path.join(PRICES_DIR, "cardmarket_offers_pricing.json")

# Legacy ``daily_card_pricing.json`` mixed Cardmarket chart/price-guide prices with
# YGOPRODeck set prices under one "cardmarket" key; the origin of each value can no
# longer be told apart, so it keeps one honest label.
LEGACY_DAILY_SOURCE = "legacy-daily"
SOURCES = frozenset({
    LEGACY_DAILY_SOURCE,
    "cardmarket-chart",        # Cardmarket product page price chart
    "cardmarket-priceguide",   # Cardmarket price guide export
    "cardmarket-offer",        # individual Cardmarket offers
    "cardmarket-purchase",     # what the owner paid on Cardmarket
    "purchase",                # what the owner paid elsewhere
    "ygoprodeck-cardmarket",   # YGOPRODeck card_prices.cardmarket_price (card level, EUR)
    "ygoprodeck-tcgplayer",    # YGOPRODeck card_prices.tcgplayer_price (card level, USD)
    "ygoprodeck-setprice",     # YGOPRODeck card_sets.set_price (per printing, USD)
    "manual",
})
AGENT_SOURCE = re.compile(r"^agent:[A-Za-z0-9][A-Za-z0-9 ._@-]{0,63}$")
PRODUCT_ID = re.compile(r"^sp-[A-Za-z0-9]{1,62}$")
PRICE_TYPES = frozenset({"low", "trend", "avg", "avg1", "avg7", "avg30", "market", "mid", "high", "sold", "offer", "purchase"})
CURRENCIES = frozenset({"EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD", "SEK", "NOK", "DKK", "PLN", "CZK"})
SUBJECT_KINDS = frozenset({"variant", "card", "set", "product"})
MAX_PRICE = 1_000_000.0
OUTLIER_FACTOR = 5.0
# Sources whose EUR points feed the legacy "cardmarket" view used by the existing UI.
# Market sources for the existing value screens, lowest to highest priority on the same date
# (offers rank below all of them). "agent:*" stands for every agent source.
MARKET_VIEW_SOURCES = (LEGACY_DAILY_SOURCE, "ygoprodeck-cardmarket", "agent:*", "manual", "cardmarket-chart",
                       "cardmarket-priceguide")
PURCHASE_SOURCES = frozenset({"cardmarket-purchase", "purchase"})
OfferDay = Tuple[str, str, str, List[Dict[str, Any]]]  # card id, printing id, date, offers
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


class PriceValidationError(ValueError):
    """A price point was rejected; ``str(error)`` says why."""


def valid_source(source: str) -> bool:
    return isinstance(source, str) and (source in SOURCES or bool(AGENT_SOURCE.match(source)))


def _norm_opt(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_subject(subject: Dict[str, Any]) -> Dict[str, str]:
    """Validate and normalise a subject: variant, card, set (+product) or sealed product."""
    if not isinstance(subject, dict):
        raise PriceValidationError("subject must be an object")
    kind = subject.get("kind")
    if kind not in SUBJECT_KINDS:
        raise PriceValidationError(f"subject.kind must be one of {sorted(SUBJECT_KINDS)}")
    if kind == "variant":
        card_id, variant_id = _norm_opt(subject.get("card_id")), _norm_opt(subject.get("variant_id"))
        if not card_id or not variant_id:
            raise PriceValidationError("variant subject needs card_id and variant_id")
        return {"kind": kind, "card_id": card_id, "variant_id": variant_id}
    if kind == "card":
        card_id = _norm_opt(subject.get("card_id"))
        if not card_id:
            raise PriceValidationError("card subject needs card_id")
        return {"kind": kind, "card_id": card_id}
    if kind == "set":
        set_code = _norm_opt(subject.get("set_code"))
        if not set_code:
            raise PriceValidationError("set subject needs set_code")
        product = _norm_opt(subject.get("product")) or "set"  # e.g. booster-box, booster-pack
        return {"kind": kind, "set_code": set_code.upper(), "product": product.lower()}
    name = _norm_opt(subject.get("name"))
    if not name:
        raise PriceValidationError("product subject needs name")
    product_id = _norm_opt(subject.get("product"))
    if product_id and PRODUCT_ID.match(product_id):  # one of the ledger: its price stays when it gets another name
        return {"kind": kind, "name": name, "product": product_id}
    return {"kind": kind, "name": name}


def subject_key(subject: Dict[str, str]) -> str:
    kind = subject["kind"]
    if kind == "variant":
        return f"variant:{subject['card_id']}:{subject['variant_id']}"
    if kind == "card":
        return f"card:{subject['card_id']}"
    if kind == "set":
        return f"set:{subject['set_code']}:{subject['product']}"
    return f"product:{(subject.get('product') or subject['name']).lower()}"


def series_key(subject: Dict[str, str], source: str, currency: str, price_type: str,
               condition: Optional[str] = None, language: Optional[str] = None,
               first_edition: Optional[bool] = None) -> str:
    edition = "" if first_edition is None else ("1st" if first_edition else "unl")
    return "|".join([subject_key(subject), source, currency, price_type, condition or "", language or "", edition])


def _parse_observed(value: Any, *, today: Optional[date] = None) -> str:
    """Accept YYYY-MM-DD, DD.MM.YYYY or an ISO datetime; reject dates in the future."""
    if isinstance(value, datetime):
        text = value.astimezone(timezone.utc).isoformat(timespec="seconds") if value.tzinfo else value.isoformat(timespec="seconds")
    elif isinstance(value, date):
        text = value.isoformat()
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        m_eu = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", text)
        if m_eu:
            text = f"{m_eu.group(3)}-{m_eu.group(2)}-{m_eu.group(1)}"
    else:
        raise PriceValidationError("observed_at is required (YYYY-MM-DD or ISO datetime)")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00")) if "T" in text else datetime.fromisoformat(text[:10])
    except ValueError:
        raise PriceValidationError(f"observed_at {text!r} is not a valid date") from None
    if parsed.date() > (today or date.today()) + timedelta(days=1):
        raise PriceValidationError("observed_at is in the future")
    return text if "T" in text else text[:10]


def _validate_price(value: Any) -> float:
    try:
        price = float(value)
    except (TypeError, ValueError):
        raise PriceValidationError("price must be a number") from None
    if not math.isfinite(price) or price <= 0:
        raise PriceValidationError("price must be a positive number")
    if price > MAX_PRICE:
        raise PriceValidationError(f"price must be at most {MAX_PRICE:g}")
    return round(price, 4)


def normalize_point(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate one incoming point (API/agent/importer shape) into a series key + point."""
    if not isinstance(raw, dict):
        raise PriceValidationError("point must be an object")
    subject = normalize_subject(raw.get("subject") or {})
    source = raw.get("source")
    if not valid_source(source):
        raise PriceValidationError("source must be a known source or 'agent:<name>'")
    currency = str(raw.get("currency") or "").upper()
    if currency not in CURRENCIES:
        raise PriceValidationError(f"currency must be one of {sorted(CURRENCIES)}")
    price_type = str(raw.get("price_type") or "trend").lower()
    if price_type not in PRICE_TYPES:
        raise PriceValidationError(f"price_type must be one of {sorted(PRICE_TYPES)}")
    first_edition = raw.get("first_edition")
    if first_edition is not None and not isinstance(first_edition, bool):
        raise PriceValidationError("first_edition must be true, false or null")
    url = _norm_opt(raw.get("source_url") or raw.get("url"))
    if url and not re.match(r"^https?://", url):
        raise PriceValidationError("source_url must be an http(s) URL")
    extra = raw.get("extra")
    if extra is not None and not isinstance(extra, dict):
        raise PriceValidationError("extra must be an object")
    point: Dict[str, Any] = {"t": _parse_observed(raw.get("observed_at")), "p": _validate_price(raw.get("price"))}
    if url:
        point["url"] = url
    if extra:
        point["x"] = extra
    return {
        "subject": subject,
        "source": source,
        "currency": currency,
        "price_type": price_type,
        "condition": _norm_opt(raw.get("condition")),
        "language": (_norm_opt(raw.get("language")) or "").upper() or None,
        "first_edition": first_edition,
        "point": point,
    }


class PriceHistoryStore:
    """Thread-safe JSON-backed price history; see the module docstring for the format."""

    def __init__(self, path: str = STORE_PATH, legacy_daily_path: str = LEGACY_DAILY_PATH,
                 legacy_offers_path: str = LEGACY_OFFERS_PATH) -> None:
        self.path = path
        self.legacy_daily_path = legacy_daily_path
        self.legacy_offers_path = legacy_offers_path
        self._lock = threading.RLock()
        self._doc: Optional[Dict[str, Any]] = None
        self._mtime: Optional[int] = None
        self._listeners: List[Any] = []
        self.printing_ids: Any = None  # a ``PrintingIds``; without the catalog every id stands for itself

    # ------------------------------------------------------------------ storage
    def add_listener(self, callback: Any) -> None:
        """``callback()`` runs after every change (used to refresh legacy views)."""
        self._listeners.append(callback)

    def printing(self, card_id: Any, variant_id: str) -> str:
        """The catalog's id of a printing that is recorded, or asked for, under this one."""
        return self.printing_ids.of(card_id, variant_id) if self.printing_ids else variant_id

    def names_stamp(self) -> Any:
        """Changes when :meth:`printing` can give another answer."""
        return self.printing_ids.stamp() if self.printing_ids else None

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Price history listener failed: %s", exc)

    def _file_mtime(self) -> Optional[int]:
        try:
            return os.stat(self.path).st_mtime_ns
        except OSError:
            return None

    def _load(self) -> Dict[str, Any]:
        if self._doc is not None:
            if self._mtime == self._file_mtime():
                return self._doc
            # Another process (CLI, second server) changed the file: re-read it.
            self._doc = None
            self._notify()
        with lock_for(self.path):
            doc: Optional[Dict[str, Any]] = None
            existed = os.path.exists(self.path)
            if existed:
                with open(self.path, "r", encoding="utf-8") as handle:
                    doc = json.load(handle)
                if not isinstance(doc, dict) or not isinstance(doc.get("series"), dict):
                    raise ValueError(f"{self.path} is not a price history file")
                if doc.get("schema_version", 0) > SCHEMA_VERSION:
                    raise ValueError(f"{self.path} has a newer schema_version than this OpenYuGi supports")
                doc.setdefault("migrated_from", {})
            else:
                doc = {"schema_version": SCHEMA_VERSION, "migrated_from": {}, "series": {}}
            before = {k: dict(v) for k, v in doc["migrated_from"].items()}
            if self._migrate_legacy(doc):
                self._write(doc)
                audit.record(
                    "price", "price_history", "update" if existed else "create",
                    before=before if existed else None,
                    after={name: stats for name, stats in doc["migrated_from"].items()},
                    summary="Imported legacy price files into price history",
                    source="system",
                )
            self._doc = doc
            self._mtime = self._file_mtime()
        return doc

    def _write(self, doc: Dict[str, Any]) -> None:
        self._doc = None  # ``doc`` was changed already: if it cannot be written, the next look reads the file again
        directory = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".openyugi-price-history-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            self._doc, self._mtime = doc, self._file_mtime()
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def reload(self) -> None:
        with self._lock:
            self._doc = None
            self._load()
        self._notify()

    # ---------------------------------------------------------------- migration
    @staticmethod
    def _read_legacy(path: str) -> Optional[Dict[str, Any]]:
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError(f"Legacy price file {path} is not a JSON object")
        return data

    @staticmethod
    def _legacy_daily_series(daily: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        doc: Dict[str, Any] = {"series": {}}
        count = 0
        for card_id, variants in daily.items():
            for variant_id, buckets in (variants or {}).items():
                subject = {"kind": "variant", "card_id": str(card_id), "variant_id": str(variant_id)}
                for bucket, dates in (buckets or {}).items():
                    # Only "cardmarket" exists today; any other bucket keeps its name.
                    source = LEGACY_DAILY_SOURCE if bucket == "cardmarket" else f"{LEGACY_DAILY_SOURCE}:{bucket}"
                    key = series_key(subject, source, "EUR", "trend")
                    series = PriceHistoryStore._ensure_series(doc, key, subject, source, "EUR", "trend")
                    series["legacy_bucket"] = bucket
                    for day, price in (dates or {}).items():
                        series["points"].append({"t": str(day), "p": price})
                        count += 1
        return doc, count

    @staticmethod
    def _legacy_offer_series(offers: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        doc: Dict[str, Any] = {"series": {}}
        count = 0
        for card_id, variants in offers.items():
            for variant_id, buckets in (variants or {}).items():
                subject = {"kind": "variant", "card_id": str(card_id), "variant_id": str(variant_id)}
                for bucket, dates in (buckets or {}).items():
                    source = "cardmarket-offer" if bucket == "cardmarket" else f"cardmarket-offer:{bucket}"
                    key = series_key(subject, source, "EUR", "offer")
                    series = PriceHistoryStore._ensure_series(doc, key, subject, source, "EUR", "offer")
                    series["legacy_bucket"] = bucket
                    for day, snapshot in (dates or {}).items():
                        offer_list = (snapshot or {}).get("offers", []) if isinstance(snapshot, dict) else []
                        extra_keys = {k: v for k, v in (snapshot or {}).items() if k != "offers"} if isinstance(snapshot, dict) else {}
                        if not offer_list:
                            # Keep empty snapshots too, so the round trip is exact.
                            series["points"].append({"t": str(day), "p": None, "x": {"empty_snapshot": True, **extra_keys}})
                            continue
                        for index, offer in enumerate(offer_list):
                            point = {"t": str(day), "p": offer.get("price") if isinstance(offer, dict) else None,
                                     "x": {"offer": offer, "i": index}}
                            if extra_keys and index == 0:
                                point["x"]["snapshot"] = extra_keys
                            series["points"].append(point)
                            count += 1
        return doc, count

    @staticmethod
    def _point_identity(point: Dict[str, Any]) -> Tuple[Any, ...]:
        extra = point.get("x") or {}
        return (point.get("t"), extra.get("i"), bool(extra.get("empty_snapshot")))

    def _migrate_legacy(self, doc: Dict[str, Any]) -> bool:
        """Import legacy files that are new or changed since the last import (tracked by hash).

        Idempotent: a point already in the store (same series and date, for offers
        the same date and position) is left as it is, so re-running adds nothing
        and values written since are never overwritten. A broken legacy file is
        logged and skipped (and retried on the next start).
        """
        changed = False
        for path, builder, unit in ((self.legacy_daily_path, self._legacy_daily_series, "points"),
                                    (self.legacy_offers_path, self._legacy_offer_series, "offers")):
            if not os.path.exists(path):
                continue
            name = os.path.basename(path)
            try:
                with open(path, "rb") as handle:
                    raw = handle.read()
                digest = hashlib.sha256(raw).hexdigest()
                if (doc["migrated_from"].get(name) or {}).get("sha256") == digest:
                    continue
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                incoming, total = builder(data)
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                logger.error("Skipping legacy price file %s: %s", path, exc)
                continue
            added = 0
            for key, series in incoming["series"].items():
                target = doc["series"].get(key)
                if target is None:
                    doc["series"][key] = series
                    added += len(series["points"])
                    continue
                present = {self._point_identity(p) for p in target["points"]}
                for point in series["points"]:
                    if self._point_identity(point) not in present:
                        target["points"].append(point)
                        added += 1
            doc["migrated_from"][name] = {unit: total, "added": added, "sha256": digest,
                                          "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            changed = True
        return changed

    @staticmethod
    def _ensure_series(doc: Dict[str, Any], key: str, subject: Dict[str, str], source: str, currency: str,
                       price_type: str, condition: Optional[str] = None, language: Optional[str] = None,
                       first_edition: Optional[bool] = None) -> Dict[str, Any]:
        series = doc["series"].get(key)
        if series is None:
            series = doc["series"][key] = {
                "subject": subject, "source": source, "currency": currency, "price_type": price_type,
                "condition": condition, "language": language, "first_edition": first_edition, "points": [],
            }
        return series

    # ------------------------------------------------------------------ writing
    def add_points(self, raw_points: Iterable[Dict[str, Any]], *, summary: Optional[str] = None,
                   replace_same_day: bool = True, offers: Iterable[OfferDay] = (),
                   remember: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
        """Validate and store points. Invalid points are rejected individually.

        Returns ``{"accepted": n, "unchanged": n, "rejected": [{"index", "error"}], "outliers": [index]}``.
        A series holds one value per timestamp (like the legacy files): a point for
        an existing ``t`` replaces it when ``replace_same_day``, otherwise it is
        left alone. ``offers`` are snapshots as :meth:`set_offers` takes them, saved in the same write.
        ``remember`` gets what :meth:`take_back` needs, before anything is written.
        """
        accepted, unchanged, rejected, outliers = 0, 0, [], []
        changed_subjects: Dict[str, int] = {}
        before_values: Dict[str, Any] = {}
        after_values: Dict[str, Any] = {}
        changes: Dict[str, Any] = {}

        def note(key: str, series: Dict[str, Any], t: str, before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> None:
            if remember is None:
                return
            about = changes.setdefault(key, {"series": {k: v for k, v in series.items() if k != "points"}, "times": {}})
            about["times"].setdefault(t, [before, None])[1] = after  # twice in one import: the first before counts

        with self._lock, lock_for(self.path):
            doc = self._load()
            for index, raw in enumerate(raw_points):
                try:
                    item = normalize_point(raw)
                except PriceValidationError as error:
                    rejected.append({"index": index, "error": str(error)})
                    continue
                key = series_key(item["subject"], item["source"], item["currency"], item["price_type"],
                                 item["condition"], item["language"], item["first_edition"])
                series = self._ensure_series(doc, key, item["subject"], item["source"], item["currency"],
                                             item["price_type"], item["condition"], item["language"], item["first_edition"])
                point = item["point"]
                reference = self._neighbour_price(series["points"], point["t"])
                if reference and (point["p"] > reference * OUTLIER_FACTOR or point["p"] < reference / OUTLIER_FACTOR):
                    point["flag"] = "outlier"
                    outliers.append(index)
                existing = next((i for i, p in enumerate(series["points"]) if self._same_place(p, point, item["price_type"])), None)
                change_key = f"{key}@{point['t']}"
                if existing is not None:
                    if not replace_same_day or series["points"][existing] == point:
                        unchanged += 1
                        continue
                    if len(before_values) < 200:
                        before_values[change_key] = series["points"][existing].get("p")
                    note(key, series, point["t"], [series["points"][existing]], [point])
                    series["points"][existing] = point
                else:
                    note(key, series, point["t"], [], [point])
                    series["points"].append(point)
                    if len(before_values) < 200:
                        before_values[change_key] = None
                if len(after_values) < 200:
                    after_values[change_key] = point["p"]
                accepted += 1
                skey = subject_key(item["subject"])
                changed_subjects[skey] = changed_subjects.get(skey, 0) + 1
            for card_id, variant_id, observed, snapshot in offers:
                key, series, day, old, new = self._offer_day(doc, card_id, variant_id, observed, snapshot)
                if old == new or (old and not replace_same_day):
                    unchanged += len(new)
                    continue
                note(key, series, day, old, new)
                series["points"] = [p for p in series["points"] if p.get("t") != day] + new
                if len(before_values) < 200:
                    before_values[f"{key}@{day}"], after_values[f"{key}@{day}"] = f"{len(old)} offers", f"{len(new)} offers"
                accepted += len(new)
                skey = subject_key(series["subject"])
                changed_subjects[skey] = changed_subjects.get(skey, 0) + len(new)
            if accepted:
                if remember is not None:
                    try:
                        remember(changes)
                    except BaseException:
                        self._doc = None  # ``doc`` was changed already
                        raise
                self._write(doc)
                audit.record(
                    "price", next(iter(changed_subjects)) if len(changed_subjects) == 1 else "price_history",
                    "update",
                    before=before_values,
                    after=after_values,
                    summary=summary or f"Recorded {accepted} price point(s)",
                    metadata={"points": accepted, "subjects": len(changed_subjects), "outliers": len(outliers),
                              "truncated": accepted > len(after_values)},
                )
        if accepted:
            self._notify()
        return {"accepted": accepted, "unchanged": unchanged, "rejected": rejected, "outliers": outliers}

    def take_back(self, changes: Dict[str, Any], *, summary: str) -> Dict[str, int]:
        """Undo what ``remember`` of :meth:`add_points` got. A time whose prices were changed again since stays as it is.
        Safe to repeat. Returns ``{"back": times put back, "kept": times that stay}``."""
        back = kept = 0
        changed = False
        with self._lock, lock_for(self.path):
            doc = self._load()
            for key, about in changes.items():
                series = doc["series"].get(key)
                for t, (before, after) in about["times"].items():
                    now = [p for p in series["points"] if p.get("t") == t] if series else None
                    if now == after:
                        series["points"] = [p for p in series["points"] if p.get("t") != t] + before
                        changed = True
                    if now in (before, after):  # ``before``: an earlier try got this far
                        back += 1
                    else:
                        kept += 1
            if changed:
                self._write(doc)
                audit.record("price", "price_history", "undo", summary=summary, metadata={"put_back": back, "kept": kept})
        if changed:
            self._notify()
        return {"back": back, "kept": kept}

    def holds(self, changes: Dict[str, Any]) -> bool:
        """Whether the write that ``remember`` was called for has happened."""
        with self._lock:
            stored = self._load()["series"]
            return any([p for p in (stored.get(key) or {"points": []})["points"] if p.get("t") == t] == after
                       for key, about in changes.items() for t, (_, after) in about["times"].items())

    @staticmethod
    def _same_place(one: Dict[str, Any], other: Dict[str, Any], price_type: str) -> bool:
        """A series has one price per time. What was paid is no such price: every line of every purchase keeps its own."""
        def place(point: Dict[str, Any]) -> Tuple[Any, ...]:
            extra = point.get("x") or {}
            return (point.get("t"), *((extra.get("order_id"), extra.get("line")) if price_type == "purchase" else ()))

        return place(one) == place(other)

    @staticmethod
    def _neighbour_price(points: List[Dict[str, Any]], t: str) -> Optional[float]:
        """Price of the nearest earlier point (else the nearest later one), for the outlier check."""
        earlier: Optional[Tuple[str, float]] = None
        later: Optional[Tuple[str, float]] = None
        for p in points:
            try:
                price = float(p.get("p"))
            except (TypeError, ValueError):
                continue
            if price <= 0 or p.get("t") == t:
                continue
            if p["t"] < t and (earlier is None or p["t"] > earlier[0]):
                earlier = (p["t"], price)
            elif p["t"] > t and (later is None or p["t"] < later[0]):
                later = (p["t"], price)
        chosen = earlier or later
        return chosen[1] if chosen else None

    def remove_order_points(self, order_id: str, *, reason: str = "Order deleted") -> int:
        """Remove the purchase price points recorded for one order (``extra.order_id``)."""
        removed = 0
        with self._lock, lock_for(self.path):
            doc = self._load()
            for series in doc["series"].values():
                if series["price_type"] != "purchase":
                    continue
                keep = [p for p in series["points"] if (p.get("x") or {}).get("order_id") != order_id]
                removed += len(series["points"]) - len(keep)
                series["points"] = keep
            if removed:
                self._write(doc)
                audit.record("price", f"order:{order_id}", "delete", before={"purchase_points": removed},
                             after={"purchase_points": 0}, summary=f"{reason}: removed {removed} purchase price point(s)")
        if removed:
            self._notify()
        return removed

    def order_points(self, order_id: str) -> List[Dict[str, Any]]:
        """The purchase price points of one order, as :meth:`restore_points` takes them."""
        with self._lock:
            return [{"series": {**{k: v for k, v in series.items() if k != "points"}}, "point": dict(point)}
                    for series in self._load()["series"].values() if series["price_type"] == "purchase"
                    for point in series["points"] if (point.get("x") or {}).get("order_id") == order_id]

    def restore_points(self, saved: Iterable[Dict[str, Any]], *, summary: str) -> int:
        """Put removed points back as they were; safe to repeat. Where a series holds one value per time, a point
        recorded there since stays. Returns how many could not come back for that reason."""
        restored = taken = 0
        with self._lock, lock_for(self.path):
            doc = self._load()
            for one in saved:
                about, point = one["series"], dict(one["point"])
                names = ("subject", "source", "currency", "price_type", "condition", "language", "first_edition")
                values = [about.get(name) for name in names]
                series = self._ensure_series(doc, series_key(*values), *values)
                now = next((p for p in series["points"] if self._same_place(p, point, series["price_type"])), None)
                if now is None:
                    series["points"].append(point)
                    restored += 1
                elif now != point:
                    taken += 1
            if restored:
                self._write(doc)
                audit.record("price", "price_history", "update", before={"purchase_points": 0}, after={"purchase_points": restored}, summary=summary)
        if restored:
            self._notify()
        return taken

    @classmethod
    def _offer_day(cls, doc: Dict[str, Any], card_id: str, variant_id: str, observed: str, offers: List[Dict[str, Any]],
                   source: str = "cardmarket-offer", currency: str = "EUR") -> Tuple[str, Dict[str, Any], str, List[Dict[str, Any]], List[Dict[str, Any]]]:
        """The series of a snapshot, its key and day, and the points of that day: those there and those to come."""
        subject = normalize_subject({"kind": "variant", "card_id": card_id, "variant_id": variant_id})
        day = _parse_observed(observed)
        key = series_key(subject, source, currency, "offer")
        series = cls._ensure_series(doc, key, subject, source, currency, "offer")
        series.setdefault("legacy_bucket", "cardmarket")
        return (key, series, day, [p for p in series["points"] if p.get("t") == day],
                [{"t": day, "p": offer.get("price"), "x": {"offer": offer, "i": index}} for index, offer in enumerate(offers)])

    def set_offers(self, card_id: str, variant_id: str, observed: str, offers: List[Dict[str, Any]],
                   *, source: str = "cardmarket-offer", currency: str = "EUR") -> int:
        """Replace the offer snapshot of one variant for one date (legacy behaviour)."""
        with self._lock, lock_for(self.path):
            doc = self._load()
            _, series, day, old, new = self._offer_day(doc, card_id, variant_id, observed, offers, source, currency)
            series["points"] = [p for p in series["points"] if p.get("t") != day] + new
            self._write(doc)
            audit.record("price", subject_key(series["subject"]), "update",
                         before={"date": day, "offers": len(old)}, after={"date": day, "offers": len(offers)},
                         summary=f"Recorded {len(offers)} Cardmarket offer(s)")
        self._notify()
        return len(offers)

    # ------------------------------------------------------------------ corrected printings
    def follow_printings(self, moved: Callable[[Any, Any], Any], remember: Callable[[Dict[str, Any]], None]) -> None:
        """Prices of printings whose name was corrected go to the new one (``moved(card_id, variant_id)``). A date that
        already has a price there keeps it. ``remember`` gets the old series before anything is written."""
        with self._lock, lock_for(self.path):
            doc = copy.deepcopy(self._load())
            kept: Dict[str, Any] = {}
            for key, series in list(doc["series"].items()):
                subject = series["subject"]
                move = moved(subject["card_id"], subject["variant_id"]) if subject["kind"] == "variant" else None
                if move is None:
                    continue
                named = {**subject, "card_id": str(move.home), "variant_id": move.new_id}
                new_key = series_key(named, series["source"], series["currency"], series["price_type"], series.get("condition"),
                                     series.get("language"), series.get("first_edition"))
                target = doc["series"].get(new_key)
                there = {self._named_point(p) for p in target["points"]} if target else set()
                added = [p for p in series["points"] if self._named_point(p) not in there]
                kept[key] = {"series": series, "to": new_key, "added": added, "new": target is None}
                if target is None:
                    doc["series"][new_key] = {**series, "subject": named}
                else:
                    target["points"].extend(added)
                del doc["series"][key]
            if not kept:
                return
            remember(copy.deepcopy(kept))
            self._write(doc)
            self._doc = doc
        self._notify()

    @classmethod
    def _named_point(cls, point: Dict[str, Any]) -> Tuple[Any, ...]:
        return (*cls._point_identity(point), (point.get("x") or {}).get("order_id"), (point.get("x") or {}).get("line"))

    def printings_back(self, kept: Dict[str, Any]) -> None:
        """Undo :meth:`follow_printings`. Prices recorded since stay where they are."""
        with self._lock, lock_for(self.path):
            doc, changed = copy.deepcopy(self._load()), False
            for key, old in kept.items():
                target = doc["series"].get(old["to"])
                if key in doc["series"] or target is None:
                    continue
                target["points"] = [p for p in target["points"] if p not in old["added"]]
                doc["series"][key], changed = old["series"], True
            for name in {old["to"] for old in kept.values() if old["new"]}:
                if name in doc["series"] and not doc["series"][name]["points"]:
                    del doc["series"][name]
            if not changed:
                return
            self._write(doc)
            self._doc = doc
        self._notify()

    # ------------------------------------------------------------------ reading
    def series(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return self._load()["series"]

    def query(self, *, card_id: Optional[str] = None, variant_id: Optional[str] = None,
              set_code: Optional[str] = None, product: Optional[str] = None, kind: Optional[str] = None,
              source: Optional[str] = None, currency: Optional[str] = None, price_type: Optional[str] = None,
              since: Optional[str] = None, until: Optional[str] = None, include_legacy_offers: bool = True,
              limit: int = 1000) -> List[Dict[str, Any]]:
        """Matching series, each with its points filtered to [since, until] and sorted by date."""
        out: List[Dict[str, Any]] = []
        asked = self.printing(card_id, variant_id) if card_id and variant_id else None
        with self._lock:
            for key, series in self._load()["series"].items():
                subject = series["subject"]
                if subject["kind"] == "variant":
                    same = self.printing(subject["card_id"], subject["variant_id"])
                    if same != subject["variant_id"] or same == asked:
                        subject = {**subject, "variant_id": variant_id if variant_id and same == asked else same}
                if kind and subject["kind"] != kind:
                    continue
                if card_id and subject.get("card_id") != str(card_id):
                    continue
                if variant_id and subject.get("variant_id") != variant_id:
                    continue
                if set_code and subject.get("set_code") != set_code.upper():
                    continue
                if product and product.lower() not in (str(subject.get(n) or "").lower() for n in ("product", "name")):
                    continue
                if source and series["source"] != source:
                    continue
                if currency and series["currency"] != currency.upper():
                    continue
                if price_type and series["price_type"] != price_type:
                    continue
                if not include_legacy_offers and series["price_type"] == "offer":
                    continue
                points = [p for p in series["points"] if p.get("p") is not None
                          and (not since or p["t"] >= since) and (not until or p["t"][:10] <= until)]
                if not points:
                    continue
                points.sort(key=lambda p: p["t"])
                meta = {**{k: v for k, v in series.items() if k not in ("points", "legacy_bucket")}, "subject": subject}
                out.append({"key": key, **meta, "points": points[-limit:]})
        return out

    def latest(self, **filters: Any) -> List[Dict[str, Any]]:
        """The newest point of every matching series."""
        return [{**{k: v for k, v in s.items() if k != "points"}, "point": s["points"][-1]}
                for s in self.query(**filters)]

    # ------------------------------------------------------------- legacy views
    @staticmethod
    def _market_rank(source: str, price_type: str) -> Optional[int]:
        """Rank of a series in the market view (higher wins on the same date); None: not a market price."""
        if price_type == "purchase" or source in PURCHASE_SOURCES:
            return None
        if price_type == "offer":
            return 0 if source.startswith("cardmarket-offer") else None
        if source.startswith("agent:"):
            return MARKET_VIEW_SOURCES.index("agent:*") + 1
        if source in MARKET_VIEW_SOURCES:
            return MARKET_VIEW_SOURCES.index(source) + 1
        return None

    def market_view(self) -> Tuple[Dict[str, Dict[str, Dict[str, Dict[str, float]]]], Dict[Tuple[str, str], Dict[str, Any]]]:
        """The legacy-shaped EUR market view plus, per printing, the date and source of its newest value.

        D1: every printing-level EUR market price feeds the existing screens:
        legacy daily values, Cardmarket chart and price guide, manual and agent
        (``agent:*``) points, and the lowest Cardmarket offer of a day (only where
        no other source has that day). Card-level prices (YGOPRODeck's Cardmarket
        price) are not part of it; see :meth:`card_market_view` (D4 fallback).
        Purchase prices and non-EUR prices never do. Same date: the higher
        ranked source in :data:`MARKET_VIEW_SOURCES` wins. Migrated legacy
        buckets other than "cardmarket" keep their own bucket name.
        """
        view: Dict[str, Dict[str, Dict[str, Dict[str, float]]]] = {}
        winners: Dict[Tuple[str, str, str, str], int] = {}
        meta: Dict[Tuple[str, str], Dict[str, Any]] = {}
        with self._lock:
            candidates = []
            for series in self._load()["series"].values():
                subject = series["subject"]
                if subject["kind"] != "variant" or series["currency"] != "EUR":
                    continue
                source = series["source"]
                if source.startswith(LEGACY_DAILY_SOURCE + ":"):
                    candidates.append((1, series, series.get("legacy_bucket") or source.split(":", 1)[1]))
                    continue
                rank = self._market_rank(source, series["price_type"])
                if rank is not None:
                    candidates.append((rank, series, "cardmarket"))
            for rank, series, bucket in candidates:
                subject = series["subject"]
                card_id = subject["card_id"]
                variant_id = self.printing(card_id, subject["variant_id"])
                is_offer = series["price_type"] == "offer"
                per_day: Dict[str, float] = {}
                for point in series["points"]:
                    price = point.get("p")
                    if price is None:
                        continue
                    day = point["t"] if series["source"] == LEGACY_DAILY_SOURCE or "T" not in point["t"] else point["t"][:10]
                    if is_offer:
                        try:
                            price = float(price)
                        except (TypeError, ValueError):
                            continue
                        if day in per_day and per_day[day] <= price:
                            continue
                    per_day[day] = price
                target = view.setdefault(card_id, {}).setdefault(variant_id, {}).setdefault(bucket, {})
                for day, price in per_day.items():
                    slot = (card_id, variant_id, bucket, day)
                    if slot in winners and winners[slot] > rank:
                        continue
                    winners[slot] = rank
                    target[day] = price
                    if bucket == "cardmarket":
                        current = meta.get((card_id, variant_id))
                        if current is None or day > current["date"] or (day == current["date"] and rank >= current["rank"]):
                            meta[(card_id, variant_id)] = {"date": day, "source": series["source"], "rank": rank,
                                                           "price": price}
        return view, meta

    def card_market_view(self) -> Dict[str, Dict[str, Any]]:
        """Per card id, the newest card-level EUR market point (D4 fallback for printings).

        ``{card_id: {"date", "source", "price", "card_level": True}}``. Same sources and
        rules as :meth:`market_view` (never purchase prices, never non-EUR).
        """
        out: Dict[str, Dict[str, Any]] = {}
        with self._lock:
            for series in self._load()["series"].values():
                subject = series["subject"]
                if subject["kind"] != "card" or series["currency"] != "EUR" or series["price_type"] == "offer":
                    continue
                rank = self._market_rank(series["source"], series["price_type"])
                if rank is None:
                    continue
                for point in series["points"]:
                    if point.get("p") is None:
                        continue
                    day = point["t"][:10]
                    current = out.get(subject["card_id"])
                    if current is None or day > current["date"] or (day == current["date"] and rank >= current["rank"]):
                        out[subject["card_id"]] = {"date": day, "source": series["source"], "rank": rank,
                                                   "price": point["p"], "card_level": True}
        return out

    def legacy_daily_view(self) -> Dict[str, Dict[str, Dict[str, Dict[str, float]]]]:
        """``{card_id: {variant_id: {"cardmarket": {date: price}}}}`` for the existing UI (see :meth:`market_view`)."""
        return self.market_view()[0]

    def legacy_offers_view(self) -> Dict[str, Any]:
        """``{card_id: {variant_id: {"cardmarket": {date: {"offers": [...]}}}}}``."""
        view: Dict[str, Any] = {}
        with self._lock:
            for series in self._load()["series"].values():
                if series["price_type"] != "offer" or series["subject"]["kind"] != "variant":
                    continue
                subject = series["subject"]
                bucket = series.get("legacy_bucket") or "cardmarket"
                dates = view.setdefault(subject["card_id"], {}).setdefault(subject["variant_id"], {}).setdefault(bucket, {})
                for point in sorted(series["points"], key=lambda p: (p["t"], (p.get("x") or {}).get("i", 0))):
                    extra = point.get("x") or {}
                    snapshot = dates.setdefault(point["t"], {"offers": []})
                    if extra.get("empty_snapshot"):
                        snapshot.update({k: v for k, v in extra.items() if k != "empty_snapshot"})
                        continue
                    if "snapshot" in extra:
                        snapshot.update(extra["snapshot"])
                    if "offer" in extra:
                        snapshot["offers"].append(extra["offer"])
        return view


price_history = PriceHistoryStore()
