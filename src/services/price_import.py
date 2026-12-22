"""Prices from files, from an address, or from the card database, on a person's request.

Everything is read first and saved in one write, so an import is there completely or not at all. What it changed is kept
beside the price history (``imports/``, the last :data:`KEEP` imports), and :func:`take_back` puts it back. A price that
changed again since stays.
"""

from __future__ import annotations

import copy
import gzip
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence

from src.core.audit import audit
from src.services import pricing_service as pricing
from src.services.price_history import PriceValidationError, _parse_observed
from src.services.pricing_sync_helper import PricingSyncHelper

logger = logging.getLogger(__name__)

KEEP = 10
MAX_ROWS = 200
KINDS = (".json", ".csv", ".html", ".htm")
_ID = re.compile(r"[0-9a-f]{32}")
_one_at_a_time = threading.Lock()


class Refused(ValueError):
    """Nothing was imported; the text says why, for people."""


class Busy(RuntimeError):
    """Another import is running."""


class PriceFile(NamedTuple):
    name: str
    content: bytes


class _Collector:
    """In the place of the price history while files are read: it only takes down what they would save."""

    def __init__(self) -> None:
        self.points: List[Dict[str, Any]] = []
        self.offers: List[Any] = []

    def add_points(self, raw_points: Any, **_: Any) -> Dict[str, Any]:
        points = list(raw_points)
        self.points += points
        return {"accepted": len(points), "unchanged": 0, "rejected": [], "outliers": []}

    def set_offers(self, card_id: str, variant_id: str, observed: str, offers: List[Dict[str, Any]]) -> int:
        self.offers.append((card_id, variant_id, observed, offers))
        return len(offers)


def _collecting() -> Any:
    service = copy.copy(pricing.pricing_service)
    service.history = _Collector()
    return service


def checked_day(day: Optional[str]) -> Optional[str]:
    if day is None:
        return None
    try:
        return date.fromisoformat(_parse_observed(day)).isoformat()
    except (PriceValidationError, ValueError):
        raise Refused("Choose a day that is not in the future.") from None


def _is_product_list(file: PriceFile) -> bool:
    """Cardmarket has the names in one file and the prices in another. ``products`` stands near the start of the first."""
    head = file.content[:4096]
    return file.name.lower().endswith(".json") and b'"products"' in head and b'"priceGuides"' not in head


def import_files(files: Sequence[PriceFile], ygo_service: Any, *, day: Optional[str] = None, overwrite: bool = True,
                 daily: bool = True, offers: bool = True, origin: str = "") -> Dict[str, Any]:
    """Cardmarket price guides (JSON, CSV), with or without the product list, and saved product pages (HTML)."""
    if not daily and not offers:
        raise Refused("Choose prices, offers or both.")
    day = checked_day(day)
    products = [file for file in files if _is_product_list(file)]
    rest = [file for file in files if file not in products]
    if not rest:
        raise Refused("This is only the list of products. Add the price guide, too." if products else "Choose a file.")
    if len(products) > 1:
        raise Refused("Choose only one list of products.")

    def read(service: Any) -> List[Dict[str, Any]]:
        catalog = service._load_products_catalog(products[0].content) if products else None
        return [_read_file(service, file, ygo_service, catalog, day, daily, offers) for file in rest]

    name = origin or (rest[0].name if len(rest) == 1 else f"{len(rest)} files")
    return _import(name, read, overwrite)


def _read_file(service: Any, file: PriceFile, ygo_service: Any, catalog: Any, day: Optional[str], daily: bool,
               offers: bool) -> Dict[str, Any]:
    result = {"name": file.name, "prices": 0, "left_out": 0, "left_out_rows": [], "problem": None}
    if not file.name.lower().endswith(KINDS):
        return {**result, "problem": f"Use a file of one of these kinds: {', '.join(KINDS[:3])}"}
    history = service.history
    before = len(history.points) + sum(len(one[3]) for one in history.offers)
    try:
        read = PricingSyncHelper.import_local_file(service, file.content, file.name, ygo_service, products_catalog=catalog,
                                                   snapshot_date=day, save_daily=daily, save_offers=offers)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as error:  # any content can be in a file
        logger.warning("The price file could not be read: %s", type(error).__name__)
        return {**result, "problem": "This is not a price file OpenYuGi knows."}
    prices = len(history.points) + sum(len(one[3]) for one in history.offers) - before
    problem = read.errors[0] if read.errors else None
    if problem and problem.startswith("Could not uniquely"):
        problem = "The printing on this page is not clear."
    if not problem and not prices and not read.unmatched:
        problem = "It has no offers." if offers and not daily else "It has no prices."
    return {**result, "prices": prices, "left_out": 0 if problem else read.unmatched,
            "left_out_rows": [_row(row) for row in read.unmatched_rows], "problem": problem}


def _row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"row": row.get("row"), **{key: str(row.get(key) or "")[:200] for key in ("name", "set_code", "rarity", "reason")}}


def import_card_prices(cards: List[Any], ygo_service: Any, *, day: Optional[str] = None, overwrite: bool = True) -> Dict[str, Any]:
    """The prices of YGOPRODeck that came with the card database, for ``day``."""
    day = checked_day(day)

    def read(service: Any) -> List[Dict[str, Any]]:
        PricingSyncHelper.sync_from_ygoprodeck(service, ygo_service, snapshot_date=day, cards=cards, overwrite=overwrite)
        prices = len(service.history.points)
        return [{"name": "YGOPRODeck", "prices": prices, "left_out": 0, "left_out_rows": [],
                 "problem": None if prices else "The card database has no prices."}]

    return _import("YGOPRODeck", read, overwrite)


def _import(name: str, read: Callable[[Any], List[Dict[str, Any]]], overwrite: bool) -> Dict[str, Any]:
    if not _one_at_a_time.acquire(blocking=False):
        raise Busy("Another import of prices is running. Try again in a moment.")
    try:
        service = _collecting()
        try:
            files = read(service)
        except ValueError:
            raise Refused("The list of products could not be read.") from None
        left_out = sum(file["left_out"] for file in files)
        rows = [{"file": file["name"], **row} for file in files for row in file.pop("left_out_rows")][:MAX_ROWS]
        points, offers = service.history.points, service.history.offers
        if not points and not offers:
            nothing = "None of its prices belongs to a card in the card database."
            problems = [file["problem"] or nothing for file in files]
            raise Refused(problems[0] if len(files) == 1 else " ".join(f"{file['name']}: {problem}" for file, problem in zip(files[:10], problems)))
        import_id = uuid.uuid4().hex
        with audit.batch(f"Prices from {name}", source="import", correlation_id=import_id):
            result = pricing.pricing_service.history.add_points(
                points, offers=offers, replace_same_day=overwrite, summary=f"Prices from {name}",
                remember=lambda changes: _keep(import_id, name, changes))
        for rejected in result["rejected"]:
            subject = points[rejected["index"]]["subject"]
            rows = [*rows, {"file": name, "row": None, "name": str(subject.get("card_id") or ""), "set_code": "", "rarity": "",
                            "reason": rejected["error"]}][:MAX_ROWS]
        done = result["accepted"] > 0
        if done:
            _finish(import_id, result["accepted"])
        return {"id": import_id if done else None, "saved": result["accepted"], "unchanged": result["unchanged"],
                "left_out": left_out + len(result["rejected"]), "left_out_rows": rows, "files": files}
    finally:
        _one_at_a_time.release()


# --------------------------------------------------------------------------- what can be undone


def _folder() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(pricing.pricing_service.history.path)), "imports")


def _write(name: str, content: bytes) -> None:
    folder = _folder()
    os.makedirs(folder, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, os.path.join(folder, name))
    except BaseException:
        os.unlink(temporary)
        raise


def _write_about(about: Dict[str, Any]) -> None:
    _write(f"{about['id']}.json", json.dumps(about, ensure_ascii=False).encode())


def _changes(import_id: str) -> Dict[str, Any]:
    with gzip.open(os.path.join(_folder(), f"{import_id}.changes.json.gz"), "rt", encoding="utf-8") as handle:
        return json.load(handle)


def _keep(import_id: str, name: str, changes: Dict[str, Any]) -> None:
    """Before the prices are written. Until :func:`_finish` nobody knows whether they were."""
    _write(f"{import_id}.changes.json.gz", gzip.compress(json.dumps(changes, ensure_ascii=False).encode(), 5))
    _write_about({"id": import_id, "name": name, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                  "prices": sum(len(after) for one in changes.values() for _, after in one["times"].values()),
                  "undone_at": None, "finished": False})


def _finish(import_id: str, prices: int) -> None:
    try:
        about = _about(import_id)
        if about:
            _write_about({**about, "prices": prices, "finished": True})
        for old in _stored()[KEEP:]:
            _forget(old["id"])
    except OSError:  # the prices are saved; the next look finds that out by itself
        logger.warning("The note of a price import could not be finished", exc_info=True)


def _forget(import_id: str) -> None:
    for ending in (".json", ".changes.json.gz"):
        try:
            os.remove(os.path.join(_folder(), import_id + ending))
        except FileNotFoundError:
            pass


def _about(import_id: str) -> Optional[Dict[str, Any]]:
    if not _ID.fullmatch(import_id):
        return None
    try:
        with open(os.path.join(_folder(), f"{import_id}.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, ValueError):
        return None


def _stored() -> List[Dict[str, Any]]:
    try:
        names = os.listdir(_folder())
    except FileNotFoundError:
        return []
    found = [_about(name[:-5]) for name in names if name.endswith(".json")]
    return sorted((one for one in found if one), key=lambda one: one["at"], reverse=True)


def list_imports() -> List[Dict[str, Any]]:
    """The newest first. One that the end of the app cut short is there if its prices are."""
    imports = _stored()
    if any(not one["finished"] for one in imports) and _one_at_a_time.acquire(blocking=False):
        try:
            for one in imports:
                if one["finished"]:
                    continue
                try:
                    saved = pricing.pricing_service.history.holds(_changes(one["id"]))
                except (OSError, ValueError):
                    saved = False
                if saved:
                    _write_about({**one, "finished": True})
                else:
                    _forget(one["id"])
            imports = _stored()
        finally:
            _one_at_a_time.release()
    return [{key: one[key] for key in ("id", "name", "at", "prices", "undone_at")} for one in imports if one["finished"]]


def take_back(import_id: str) -> Optional[Dict[str, Any]]:
    """``None`` if this import is not known (any more). Safe to repeat."""
    about = next((one for one in list_imports() if one["id"] == import_id), None)
    if about is None:
        return None
    if about["undone_at"]:
        return {**about, "kept": 0}
    summary = f"Undone: prices from {about['name']}"
    with audit.batch(summary, source="import"):
        result = pricing.pricing_service.history.take_back(_changes(import_id), summary=summary)
    about["undone_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write_about({**about, "finished": True})
    return {**about, "kept": result["kept"]}
