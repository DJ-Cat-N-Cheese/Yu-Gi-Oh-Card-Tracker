"""The catalog, prices and collections in the compact form the browser keeps (``src/api/models_app.py``).

The catalog is built once per version. A version is a hash of the content, so an unchanged catalog keeps its
version over a restart and the browser loads nothing again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Generic, Iterable, List, Optional, Tuple, TypeVar

from src.core import vocabulary
from src.core.models import ApiCard, Collection
from src.services import ygo_api
from src.services.async_utils import io_bound
from src.services.pricing_service import PricingService

logger = logging.getLogger(__name__)

SERVER_ID = uuid.uuid4().hex
TEXT_LANGUAGES = ("en", "de", "fr", "it", "pt")
PRICE_STATES = ("none", "normal", "low", "offer_only")
SET_LIST_RETRY_SECONDS = 600

T = TypeVar("T")


class Words(Generic[T]):
    """Numbers words in the order they are first seen."""

    def __init__(self, known: Iterable[T] = ()) -> None:
        self._index: Dict[T, int] = {}
        for word in known:
            self.number(word)

    def number(self, word: T) -> int:
        return self._index.setdefault(word, len(self._index))

    def number_or_none(self, word: Optional[T]) -> Optional[int]:
        return self.number(word) if word else None

    @property
    def list(self) -> List[T]:
        return list(self._index)


@dataclass(frozen=True)
class CatalogData:
    version: str
    cards: bytes
    printings: bytes
    card_ids: Tuple[int, ...]
    variants: Tuple[Tuple[int, Optional[str]], ...]  # (card id, variant id) of every printing, in order


@dataclass(frozen=True)
class PriceData:
    version: str
    body: bytes


@dataclass
class _Kept(Generic[T]):
    stamp: Any = None
    value: Optional[T] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def to_json(content: Dict[str, Any]) -> bytes:
    return json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()


def _versioned(content: Dict[str, Any]) -> str:
    return hashlib.sha256(to_json(content)).hexdigest()[:16]


def _changed_at(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def catalog_columns(cards: List[ApiCard]) -> Dict[str, Any]:
    types, races, attributes, archetypes = Words[str](), Words[str](), Words[str](), Words[str]()
    category_sets, arrow_sets = Words[Tuple[str, ...]](), Words[Tuple[str, ...]]()
    columns: Dict[str, List[Any]] = {name: [] for name in (
        "id", "name", "type", "categories", "race", "attribute", "archetype", "level", "link", "arrows", "scale",
        "attack", "defense", "images")}
    for card in cards:
        monster = vocabulary.card_kind(card.type) in ("monster", "token")
        categories = tuple(term["id"] for term in vocabulary.MONSTER_CATEGORIES
                           if monster and card.matches_category(term["id"]))
        images = list(dict.fromkeys([card.get_best_image_id(), *(image.id for image in card.card_images)]))
        row = {
            "id": card.id, "name": card.name, "type": types.number(card.type),
            "categories": category_sets.number(categories), "race": races.number_or_none(card.race),
            "attribute": attributes.number_or_none(card.attribute),
            "archetype": archetypes.number_or_none(card.archetype), "level": card.level, "link": card.linkval,
            "arrows": arrow_sets.number_or_none(tuple(card.linkmarkers or ())),
            "scale": card.scale, "attack": card.atk, "defense": card.def_, "images": images,
        }
        for name, value in row.items():
            columns[name].append(value)
    return {
        "types": types.list, "kinds": [vocabulary.card_kind(name) for name in types.list],
        "category_sets": [list(names) for names in category_sets.list],
        "arrow_sets": [list(names) for names in arrow_sets.list], "races": races.list,
        "attributes": attributes.list, "archetypes": archetypes.list, **columns,
    }


def printing_columns(cards: List[ApiCard], set_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    known = {str(entry.get("code", "")).upper(): entry for entry in set_list if isinstance(entry, dict)}
    sets, rarities = Words[Tuple[str, str]](), Words[str]()
    columns: Dict[str, List[Any]] = {name: [] for name in ("card", "set", "code", "rarity", "image")}
    for position, card in enumerate(cards):
        for printing in card.card_sets:
            code = printing.set_code.strip()
            columns["card"].append(position)
            columns["set"].append(sets.number((code.split("-", 1)[0].upper(), printing.set_name)))
            columns["code"].append(code)
            columns["rarity"].append(rarities.number(printing.set_rarity))
            columns["image"].append(printing.image_id)

    def described(code: str, name: str) -> Dict[str, Any]:
        entry = known.get(code) or {}
        day = entry.get("date") or None
        return {"code": code, "name": name, "released": day if entry.get("name") == name else None,
                "code_released": day}

    return {"sets": [described(*names) for names in sets.list], "rarities": rarities.list, **columns}


def build_catalog(cards: List[ApiCard], set_list: List[Dict[str, Any]]) -> CatalogData:
    columns, printings = catalog_columns(cards), printing_columns(cards, set_list)
    version = _versioned({"cards": columns, "printings": printings, "texts": [card.desc for card in cards]})
    return CatalogData(
        version=version, cards=to_json({"version": version, **columns}),
        printings=to_json({"version": version, **printings}), card_ids=tuple(card.id for card in cards),
        variants=tuple((card.id, printing.variant_id) for card in cards for printing in card.card_sets))


def _cents(price: Any) -> Optional[int]:
    try:
        return round(float(price) * 100) or None
    except (TypeError, ValueError, OverflowError):
        return None


def build_prices(catalog: CatalogData, pricing: PricingService) -> PriceData:
    """One price per printing. A price that is only known for the card, not for this printing, is ``low``."""
    dates = Words[str]()
    columns: Dict[str, List[Any]] = {name: [] for name in ("cents", "state", "low", "high", "date")}
    for card_id, variant_id in catalog.variants:
        info = pricing.market_price_info(card_id, variant_id) or {}
        cents = _cents(info.get("price"))
        state = ("none" if cents is None else "low" if info.get("card_level")
                 else "offer_only" if info.get("source") == "cardmarket-offer" else "normal")
        columns["cents"].append(cents)
        columns["state"].append(PRICE_STATES.index(state))
        columns["low"].append(None)
        columns["high"].append(None)
        columns["date"].append(dates.number(str(info["date"])[:10]) if cents is not None else None)
    content = {"catalog": catalog.version, "currency": "EUR", "states": list(PRICE_STATES), "dates": dates.list, **columns}
    version = _versioned(content)
    return PriceData(version, to_json({"version": version, **content}))


def collection_columns(filename: str, collection: Collection, revision: str) -> Dict[str, Any]:
    rarities, languages = Words[str](), Words[str]()
    conditions = Words[str](term["id"] for term in vocabulary.conditions())
    storages = Words[str](storage.name for storage in collection.storage_definitions)
    columns: Dict[str, List[Any]] = {name: [] for name in (
        "card_id", "variant_id", "set_code", "rarity", "image_id", "quantity", "condition", "language",
        "first_edition", "storage", "position", "paid_cents", "bought", "added")}
    for card in collection.cards:
        for variant in card.variants:
            for entry in variant.entries:
                row = {
                    "card_id": card.card_id, "variant_id": variant.variant_id, "set_code": variant.set_code,
                    "rarity": rarities.number(variant.rarity),
                    "image_id": variant.image_id, "quantity": entry.quantity,
                    "condition": conditions.number(entry.condition),
                    "language": languages.number(entry.language), "first_edition": entry.first_edition,
                    "storage": storages.number_or_none(entry.storage_location), "position": entry.storage_position,
                    "paid_cents": _cents(entry.purchase_price), "bought": entry.purchase_date,
                    "added": entry.scanned_at,
                }
                for name, value in row.items():
                    columns[name].append(value)
    defined = {storage.name: storage for storage in collection.storage_definitions}
    return {
        "file": filename, "name": collection.name, "revision": revision, "rarities": rarities.list,
        "conditions": conditions.list, "languages": languages.list,
        "storages": [{"name": name, "type": defined[name].type if name in defined else "",
                      "set_code": defined[name].set_code if name in defined else None} for name in storages.list],
        "names": {card.card_id: card.name for card in collection.cards}, "entries": columns,
    }


class AppData:
    """Keeps the built forms until their source changes."""

    def __init__(self, ygo_service: Any, pricing: Any) -> None:
        self._ygo, self._pricing = ygo_service, pricing
        self._catalog: _Kept[CatalogData] = _Kept()
        self._prices: _Kept[PriceData] = _Kept()
        self._set_list_failed_at: Optional[float] = None

    async def catalog(self) -> CatalogData:
        cards = await self._ygo.load_card_database("en")
        async with self._catalog.lock:
            stamp = (id(cards), len(cards), _changed_at(self._ygo._get_db_file("en")),
                     _changed_at(ygo_api.overlay_path()), _changed_at(ygo_api.SETS_FILE))
            if self._catalog.value is None or self._catalog.stamp != stamp or self._set_list_is_due():
                set_list = await self._set_list()
                self._catalog.value = await io_bound(build_catalog, cards, set_list)
                self._catalog.stamp = stamp
            return self._catalog.value

    def _set_list_is_due(self) -> bool:
        failed_at = self._set_list_failed_at
        return failed_at is not None and time.monotonic() - failed_at >= SET_LIST_RETRY_SECONDS

    async def _set_list(self) -> List[Dict[str, Any]]:
        """The release days. Without them the catalog is complete except for the days."""
        if self._set_list_failed_at is not None and not self._set_list_is_due():
            return []
        try:
            set_list = await self._ygo.get_all_sets_info()
        except Exception as error:  # requests, JSON, disk: all mean "no list now"
            logger.warning("The list of sets could not be loaded: %s", error)
            self._set_list_failed_at = time.monotonic()
            return []
        self._set_list_failed_at = None
        return set_list

    async def prices(self) -> PriceData:
        catalog = await self.catalog()
        async with self._prices.lock:
            stamp = (catalog.version, _changed_at(self._pricing.history.path))
            if self._prices.value is None or self._prices.stamp != stamp:
                self._prices.value = await io_bound(build_prices, catalog, self._pricing)
                self._prices.stamp = stamp
            return self._prices.value

    def text_languages(self) -> List[str]:
        return [name for name in TEXT_LANGUAGES if os.path.exists(self._ygo._get_db_file(name))]

    async def texts(self, catalog: CatalogData, language: str) -> bytes:
        cards = {card.id: card for card in await self._ygo.load_card_database(language)}
        found = [cards.get(card_id) for card_id in catalog.card_ids]
        return await io_bound(to_json, {
            "version": catalog.version, "language": language,
            "name": [card.name if card else None for card in found],
            "text": [card.desc if card else None for card in found]})
