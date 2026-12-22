"""Prices from files, from an address, or from the card database, on a person's request.

Everything is read first and saved in one write, so an import is there completely or not at all. What it changed is kept
beside the price history (``imports/``, the last :data:`KEEP` imports), and :func:`take_back` puts it back. A price that
changed again since stays, and the import can be taken back again later. Links to pages of Cardmarket that a file names go
into the card database, where they were always kept; they stay.
"""

from __future__ import annotations

import copy
import csv
import gzip
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from src.core.audit import audit
from src.core.utils import generate_variant_id
from src.services import price_page, price_words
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


class Unclear(Refused):
    """Something in the files can be understood in two ways, so a person has to say it: the ``currency`` or the ``day``."""

    def __init__(self, about: str, message: str) -> None:
        super().__init__(message)
        self.about = about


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


@contextmanager
def _collecting(ygo_service: Any) -> Iterator[Any]:
    service = copy.copy(pricing.pricing_service)
    service.history = _Collector()
    service.printings_of = _Printings(ygo_service)
    with price_page.PageReader() as reader:
        service.parse_cardmarket_html = reader.parse
        yield service


class _Printings:
    """Which printing a product number of Cardmarket is, as the nightly update has worked it out."""

    def __init__(self, ygo_service: Any) -> None:
        self._ygo_service = ygo_service
        self._known: Optional[Dict[int, List[Any]]] = None

    def __call__(self, product: Any) -> List[Tuple[str, str]]:
        if self._known is None:
            from src.services.updates import price_book  # it needs half the app, and few files need it

            self._known = price_book.printings_by_product(self._ygo_service._cards_cache.get("en") or [])
        found = self._known.get(int(product), []) if str(product).isdecimal() and len(str(product)) < 16 else []
        return [(str(ref.card_id), ref.variant_id or generate_variant_id(ref.card_id, ref.set_code, ref.rarity, ref.image_id)) for ref in found]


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
                 daily: bool = True, offers: bool = True, currency: Optional[str] = None, origin: str = "",
                 address: str = "") -> Dict[str, Any]:
    """Cardmarket price guides (JSON, CSV), with or without the product list, and saved product pages (HTML).

    ``currency``: what a person said about prices that do not name one. ``address``: where the one file came from."""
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
        return [_read_file(service, file, ygo_service, catalog, day, daily, offers, currency, address) for file in rest]

    name = origin or (rest[0].name if len(rest) == 1 else f"{len(rest)} files")
    return _import(name, read, overwrite, ygo_service)


def _read_file(service: Any, file: PriceFile, ygo_service: Any, catalog: Any, day: Optional[str], daily: bool,
               offers: bool, currency: Optional[str], address: str) -> Dict[str, Any]:
    result = {"name": file.name, "prices": 0, "left_out": 0, "left_out_rows": [], "problem": None, "unclear": None, "link": None}
    if not file.name.lower().endswith(KINDS):
        return {**result, "problem": f"Use a file of one of these kinds: {', '.join(KINDS[:3])}"}
    history = service.history
    before = len(history.points) + sum(len(one[3]) for one in history.offers)
    try:
        read = PricingSyncHelper.import_local_file(service, file.content, file.name, ygo_service, products_catalog=catalog,
                                                   snapshot_date=day, save_daily=daily, save_offers=offers, currency=currency)
    except price_page.Unreadable as error:
        return {**result, "problem": str(error)}
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError, csv.Error) as error:  # any content can be in a file
        logger.warning("The price file could not be read: %s", type(error).__name__)
        return {**result, "problem": "This is not a price file OpenYuGi knows."}
    prices = len(history.points) + sum(len(one[3]) for one in history.offers) - before
    if read.unknown_currency:
        result["unclear"] = "currency", "The file does not say in which currency its prices are." + (f" Its columns: {', '.join(read.columns)}." if read.columns else "")
    elif read.unknown_day:
        result["unclear"] = "day", f"It is not clear which day “{read.unknown_day}” in the file is. Enter the date."
    link = cardmarket_link(read.page["url"] or address) if read.page else None
    if link:
        result["link"] = read.page["card_id"], read.page["variant_id"], link
    problem = read.errors[0] if read.errors else None
    if problem and problem.startswith("Could not uniquely"):
        problem = "The printing on this page is not clear."
    if not problem and not prices and not read.unmatched:
        problem = "It has no offers." if offers and not daily else "It has no prices."
    return {**result, "prices": prices, "left_out": 0 if problem else read.unmatched,
            "left_out_rows": [_row(row) for row in read.unmatched_rows], "problem": problem}


def _row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"row": row.get("row"), **{key: str(row.get(key) or "")[:200] for key in ("name", "set_code", "rarity")},
            "reason": price_words.plain(str(row.get("reason") or ""))[:200]}


def cardmarket_link(address: Any) -> Optional[str]:
    """The address of a product page at Cardmarket, or nothing: any file could name any other."""
    try:
        parts = urlsplit(str(address or "")[:500])
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == "cardmarket.com" or host.endswith(".cardmarket.com")) or port or parts.username:
        return None
    return f"https://{host}{parts.path}" + (f"?{parts.query}" if parts.query else "")


def import_card_prices(cards: List[Any], ygo_service: Any, *, day: Optional[str] = None, overwrite: bool = True) -> Dict[str, Any]:
    """The prices of YGOPRODeck that came with the card database, for ``day``."""
    day = checked_day(day)

    def read(service: Any) -> List[Dict[str, Any]]:
        PricingSyncHelper.sync_from_ygoprodeck(service, ygo_service, snapshot_date=day, cards=cards, overwrite=overwrite)
        prices = len(service.history.points)
        return [{"name": "YGOPRODeck", "prices": prices, "left_out": 0, "left_out_rows": [],
                 "problem": None if prices else "The card database has no prices."}]

    return _import("YGOPRODeck", read, overwrite, ygo_service)


def save_page(content: bytes, card_id: str, variant_id: str) -> int:
    """The prices and offers of a Cardmarket page whose printing is known. How many are new."""
    history = _Collector()
    try:
        with price_page.PageReader() as reader:
            page = reader.parse(price_words.decode(content))
    except price_page.Unreadable as error:
        raise Refused(str(error)) from None
    service = copy.copy(pricing.pricing_service)
    service.history = history
    service.save_pricing_data(card_id, variant_id, date.today().isoformat(), page, save_daily=True, save_offers=True)
    if not history.points and not history.offers:
        raise Refused("There are no prices on this page.")
    summary = "Prices from a Cardmarket page"
    with audit.batch(summary, source="import"):
        return pricing.pricing_service.history.add_points(history.points, offers=history.offers, summary=summary)["accepted"]


def _import(name: str, read: Callable[[Any], List[Dict[str, Any]]], overwrite: bool, ygo_service: Any) -> Dict[str, Any]:
    if not _one_at_a_time.acquire(blocking=False):
        raise Busy("Another import of prices is running. Try again in a moment.")
    try:
        with _collecting(ygo_service) as service:
            try:
                files = read(service)
            except ValueError:
                raise Refused("The list of products could not be read.") from None
        for file in files:
            unclear = file.pop("unclear", None)
            if unclear:
                raise Unclear(*unclear)
        links = [link for file in files if (link := file.pop("link", None))]
        left_out = sum(file["left_out"] for file in files)
        rows = [{"file": file["name"], **row} for file in files for row in file.pop("left_out_rows")][:MAX_ROWS]
        points, offers = service.history.points, service.history.offers
        if not points and not offers:
            nothing = "None of its prices belongs to a card in the card database."
            reasons = {row["file"]: row["reason"] for row in reversed(rows)}  # the first one of each file
            problems = [file["problem"] or (reasons[file["name"]] + "." if file["name"] in reasons else nothing) for file in files]
            raise Refused(problems[0] if len(files) == 1 else " ".join(f"{file['name']}: {problem}" for file, problem in zip(files[:10], problems)))
        import_id = uuid.uuid4().hex
        with audit.batch(f"Prices from {name}", source="import", correlation_id=import_id):
            result = pricing.pricing_service.history.add_points(
                points, offers=offers, replace_same_day=overwrite, summary=f"Prices from {name}",
                remember=lambda changes: _keep(import_id, name, changes))
        for rejected in result["rejected"]:
            card_id = points[rejected["index"]]["subject"].get("card_id") or 0
            card = ygo_service.lookup_card_by_id_or_image(int(card_id)) if len(rows) < MAX_ROWS else None
            rows = [*rows, {"file": name, "row": None, "name": getattr(card, "name", None) or str(card_id), "set_code": "", "rarity": "",
                            "reason": price_words.plain(rejected["error"])}][:MAX_ROWS]
        done = result["accepted"] > 0
        if done:
            _finish(import_id, result["accepted"])
        return {"id": import_id if done else None, "saved": result["accepted"], "unchanged": result["unchanged"],
                "left_out": left_out + len(result["rejected"]), "left_out_rows": rows, "files": files, "links": links}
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
    if not result["kept"]:  # else a later import may be taken back first, and then the rest of this one
        about["undone_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _write_about({**about, "finished": True})
    return {**about, "kept": result["kept"]}
