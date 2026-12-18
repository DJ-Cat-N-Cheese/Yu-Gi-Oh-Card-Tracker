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

import json
import logging
import math
import os
import re
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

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
PRICE_TYPES = frozenset({"low", "trend", "avg", "avg1", "avg7", "avg30", "market", "mid", "high", "sold", "offer", "purchase"})
CURRENCIES = frozenset({"EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD", "SEK", "NOK", "DKK", "PLN", "CZK"})
SUBJECT_KINDS = frozenset({"variant", "card", "set", "product"})
MAX_PRICE = 1_000_000.0
OUTLIER_FACTOR = 5.0
# Sources whose EUR points feed the legacy "cardmarket" view used by the existing UI.
MARKET_VIEW_SOURCES = (LEGACY_DAILY_SOURCE, "cardmarket-chart", "cardmarket-priceguide", "ygoprodeck-cardmarket", "manual")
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
    return {"kind": kind, "name": name}


def subject_key(subject: Dict[str, str]) -> str:
    kind = subject["kind"]
    if kind == "variant":
        return f"variant:{subject['card_id']}:{subject['variant_id']}"
    if kind == "card":
        return f"card:{subject['card_id']}"
    if kind == "set":
        return f"set:{subject['set_code']}:{subject['product']}"
    return f"product:{subject['name'].lower()}"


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

    # ------------------------------------------------------------------ storage
    def add_listener(self, callback: Any) -> None:
        """``callback()`` runs after every change (used to refresh legacy views)."""
        self._listeners.append(callback)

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
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as handle:
                    doc = json.load(handle)
                if not isinstance(doc, dict) or not isinstance(doc.get("series"), dict):
                    raise ValueError(f"{self.path} is not a price history file")
                if doc.get("schema_version", 0) > SCHEMA_VERSION:
                    raise ValueError(f"{self.path} has a newer schema_version than this OpenYuGi supports")
            else:
                doc = {"schema_version": SCHEMA_VERSION, "migrated_from": {}, "series": {}}
                migrated = self._migrate_legacy(doc)
                if migrated:
                    self._write(doc)
                    audit.record(
                        "price", "price_history", "create",
                        after={name: stats for name, stats in doc["migrated_from"].items()},
                        summary="Imported legacy price files into price history",
                        source="system",
                    )
            self._doc = doc
            self._mtime = self._file_mtime()
        return doc

    def _write(self, doc: Dict[str, Any]) -> None:
        directory = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".openyugi-price-history-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            self._mtime = self._file_mtime()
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

    def _migrate_legacy(self, doc: Dict[str, Any]) -> bool:
        """Import the legacy files into ``doc`` without dropping any value."""
        migrated = False
        daily = self._read_legacy(self.legacy_daily_path)
        if daily is not None:
            count = 0
            for card_id, variants in daily.items():
                for variant_id, buckets in (variants or {}).items():
                    subject = {"kind": "variant", "card_id": str(card_id), "variant_id": str(variant_id)}
                    for bucket, dates in (buckets or {}).items():
                        # Only "cardmarket" exists today; any other bucket keeps its name.
                        source = LEGACY_DAILY_SOURCE if bucket == "cardmarket" else f"{LEGACY_DAILY_SOURCE}:{bucket}"
                        key = series_key(subject, source, "EUR", "trend")
                        series = self._ensure_series(doc, key, subject, source, "EUR", "trend")
                        series["legacy_bucket"] = bucket
                        for day, price in (dates or {}).items():
                            series["points"].append({"t": str(day), "p": price})
                            count += 1
            doc["migrated_from"][os.path.basename(self.legacy_daily_path)] = {"points": count}
            migrated = True
        offers = self._read_legacy(self.legacy_offers_path)
        if offers is not None:
            count = 0
            for card_id, variants in offers.items():
                for variant_id, buckets in (variants or {}).items():
                    subject = {"kind": "variant", "card_id": str(card_id), "variant_id": str(variant_id)}
                    for bucket, dates in (buckets or {}).items():
                        source = "cardmarket-offer" if bucket == "cardmarket" else f"cardmarket-offer:{bucket}"
                        key = series_key(subject, source, "EUR", "offer")
                        series = self._ensure_series(doc, key, subject, source, "EUR", "offer")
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
            doc["migrated_from"][os.path.basename(self.legacy_offers_path)] = {"offers": count}
            migrated = True
        return migrated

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
                   replace_same_day: bool = True) -> Dict[str, Any]:
        """Validate and store points. Invalid points are rejected individually.

        Returns ``{"accepted": n, "unchanged": n, "rejected": [{"index", "error"}], "outliers": [index]}``.
        A series holds one value per timestamp (like the legacy files): a point for
        an existing ``t`` replaces it when ``replace_same_day``, otherwise it is
        left alone. Offers use :meth:`set_offers` instead.
        """
        accepted, unchanged, rejected, outliers = 0, 0, [], []
        changed_subjects: Dict[str, int] = {}
        before_values: Dict[str, Any] = {}
        after_values: Dict[str, Any] = {}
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
                previous = [p for p in series["points"] if p.get("p") and p.get("t") != point["t"]]
                if previous:
                    last = max(previous, key=lambda p: p["t"])["p"]
                    if point["p"] > last * OUTLIER_FACTOR or point["p"] < last / OUTLIER_FACTOR:
                        point["flag"] = "outlier"
                        outliers.append(index)
                existing = next((i for i, p in enumerate(series["points"]) if p.get("t") == point["t"]), None)
                change_key = f"{key}@{point['t']}"
                if existing is not None:
                    if not replace_same_day or series["points"][existing] == point:
                        unchanged += 1
                        continue
                    if len(before_values) < 200:
                        before_values[change_key] = series["points"][existing].get("p")
                    series["points"][existing] = point
                else:
                    series["points"].append(point)
                    if len(before_values) < 200:
                        before_values[change_key] = None
                if len(after_values) < 200:
                    after_values[change_key] = point["p"]
                accepted += 1
                skey = subject_key(item["subject"])
                changed_subjects[skey] = changed_subjects.get(skey, 0) + 1
            if accepted:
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

    def set_offers(self, card_id: str, variant_id: str, observed: str, offers: List[Dict[str, Any]],
                   *, source: str = "cardmarket-offer", currency: str = "EUR") -> int:
        """Replace the offer snapshot of one variant for one date (legacy behaviour)."""
        subject = normalize_subject({"kind": "variant", "card_id": card_id, "variant_id": variant_id})
        day = _parse_observed(observed)
        with self._lock, lock_for(self.path):
            doc = self._load()
            key = series_key(subject, source, currency, "offer")
            series = self._ensure_series(doc, key, subject, source, currency, "offer")
            series.setdefault("legacy_bucket", "cardmarket")
            previous = sum(1 for p in series["points"] if p.get("t") == day)
            series["points"] = [p for p in series["points"] if p.get("t") != day]
            for index, offer in enumerate(offers):
                series["points"].append({"t": day, "p": offer.get("price"), "x": {"offer": offer, "i": index}})
            self._write(doc)
            audit.record("price", subject_key(subject), "update",
                         before={"date": day, "offers": previous}, after={"date": day, "offers": len(offers)},
                         summary=f"Recorded {len(offers)} Cardmarket offer(s)")
        self._notify()
        return len(offers)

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
        with self._lock:
            for key, series in self._load()["series"].items():
                subject = series["subject"]
                if kind and subject["kind"] != kind:
                    continue
                if card_id and subject.get("card_id") != str(card_id):
                    continue
                if variant_id and subject.get("variant_id") != variant_id:
                    continue
                if set_code and subject.get("set_code") != set_code.upper():
                    continue
                if product and (subject.get("product") or subject.get("name", "")).lower() != product.lower():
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
                meta = {k: v for k, v in series.items() if k not in ("points", "legacy_bucket")}
                out.append({"key": key, **meta, "points": points[-limit:]})
        return out

    def latest(self, **filters: Any) -> List[Dict[str, Any]]:
        """The newest point of every matching series."""
        return [{**{k: v for k, v in s.items() if k != "points"}, "point": s["points"][-1]}
                for s in self.query(**filters)]

    # ------------------------------------------------------------- legacy views
    def legacy_daily_view(self) -> Dict[str, Dict[str, Dict[str, Dict[str, float]]]]:
        """``{card_id: {variant_id: {"cardmarket": {date: price}}}}`` for the existing UI.

        Built from EUR market sources (legacy, Cardmarket chart/price guide,
        YGOPRODeck's Cardmarket price, manual). When several sources have a value
        for the same date, the later one in :data:`MARKET_VIEW_SOURCES` wins.
        Migrated non-"cardmarket" legacy buckets keep their own bucket name.
        """
        view: Dict[str, Dict[str, Dict[str, Dict[str, float]]]] = {}
        rank = {source: i for i, source in enumerate(MARKET_VIEW_SOURCES)}
        with self._lock:
            candidates = []
            for series in self._load()["series"].values():
                subject = series["subject"]
                if subject["kind"] != "variant" or series["currency"] != "EUR" or series["price_type"] == "offer":
                    continue
                if series["condition"] or series["language"] or series["first_edition"] is not None:
                    continue
                source = series["source"]
                if source in rank:
                    candidates.append((rank[source], series, "cardmarket"))
                elif source.startswith(LEGACY_DAILY_SOURCE + ":"):
                    candidates.append((-1, series, series.get("legacy_bucket") or source.split(":", 1)[1]))
            for _, series, bucket in sorted(candidates, key=lambda c: c[0]):
                subject = series["subject"]
                target = view.setdefault(subject["card_id"], {}).setdefault(subject["variant_id"], {}).setdefault(bucket, {})
                for point in series["points"]:
                    if point.get("p") is not None:
                        target[point["t"]] = point["p"]
        return view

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
