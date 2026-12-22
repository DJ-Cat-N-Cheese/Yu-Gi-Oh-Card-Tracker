"""Which pictures of a card exist, what each of them shows, and new artworks from the owner.

Two kinds of catalog pictures: most are neutral and look the same for every rarity (``render``). Some from
Yugipedia are photos or scans of one printed card (``real``); their file name says of which printing, and they are
offered for exactly that printing and no other.
"""

from __future__ import annotations

import io
import logging
import os
import random
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import unquote, urlsplit

from src.core.models import ApiCard, ApiCardSet
from src.core.rarities import RARITIES
from src.core.utils import extract_language_code
from src.services import image_sync
from src.services.image_manager import image_manager
from src.services.scanner.catalog_print import is_limited_edition_code

logger = logging.getLogger(__name__)

NORMAL_WIDTH = 421  # what the largest tile needs on a sharp screen
LARGE_WIDTH = 2000
SMALLEST_SIDE = 100
MOST_PIXELS = 40_000_000
OWN_IDS = range(100_000_000, 1_000_000_000)  # nine digits: longer than a passcode, shorter than an art of the sync

_PROXIES = {"OP", "DT", "PP"}  # official proxies and similar: drawn, not a printed card
_EDITIONS = {"1E": "first", "UE": "unlimited", "LE": "limited"}


class UnusablePicture(ValueError):
    """Says in one sentence what is wrong with a picture."""


# --------------------------------------------------------------------------- real pictures of a printing


@dataclass(frozen=True)
class PrintedCard:
    """What the name of a Yugipedia file says: ``DarkMagician-LOB-EN-UR-1E.png``."""

    prefix: str
    region: str
    rarity: str  # Yugipedia's short form
    edition: str


_RARITIES = {one.yugipedia_short for one in RARITIES}  # not `short`: that is the form on badges


def printed_card(filename: str) -> Optional[PrintedCard]:
    """``None`` for a proxy, and for every name that does not say all of it."""
    parts = filename.rsplit(".", 1)[0].split("-")
    if not 5 <= len(parts) <= 6 or _PROXIES & set(parts[1:]) or parts[4] not in _EDITIONS:
        return None
    if parts[3] not in _RARITIES:
        return None
    return PrintedCard(parts[1].upper(), parts[2].upper(), parts[3], _EDITIONS[parts[4]])


def _file_name(entry: Mapping[str, Any]) -> str:
    """The Yugipedia file behind an entry of the picture index. Smaller versions are called ``168px-Name.png``."""
    name = unquote(urlsplit(str(entry.get("page") or entry.get("url") or "")).path).rsplit("/", 1)[-1]
    name = name.removeprefix("File:")
    size, _, rest = name.partition("px-")
    return rest if rest and size.isdigit() else name


def _printed_cards() -> Dict[int, PrintedCard]:
    """Every stored picture that is a real one, by picture id."""
    found: Dict[int, PrintedCard] = {}
    for filename, entry in image_sync._index_images(image_sync.INDEX_FILE).items():
        if not isinstance(entry, dict) or entry.get("source") != "yugipedia":
            continue
        try:
            image_id, _ = image_sync.validate_image_filename(filename)
        except ValueError:
            continue
        printed = printed_card(_file_name(entry))
        if printed and image_manager.image_exists(image_id):
            found[image_id] = printed
    return found


def _printing_shown(printed: PrintedCard, printing: ApiCardSet) -> Optional[Dict[str, Any]]:
    """The exact printing on a real picture, if it is one of this line of the catalog."""
    code = image_sync.split_set_code(printing.set_code)
    if code is None or code[0] != printed.prefix:
        return None
    if image_sync.rarity_abbr(printing.set_rarity, None) != printed.rarity:
        return None
    set_code = printing.set_code.strip().upper()
    if code[1] != printed.region:
        # The catalog lists English codes. The same line in another language has the same number.
        prefix, rest = set_code.split("-", 1)
        if len(code[1]) != 2 or not rest.startswith(code[1]) or len(printed.region) != 2:
            return None
        set_code = f"{prefix}-{printed.region}{rest[2:]}"
    limited = is_limited_edition_code(set_code)
    if limited != (printed.edition == "limited"):
        return None
    return {"set_code": set_code, "rarity": printing.set_rarity, "language": extract_language_code(set_code),
            "first_edition": printed.edition == "first", "image_id": printing.image_id}


def real_pictures(cards: Iterable[ApiCard]) -> List[Dict[str, Any]]:
    """Every stored real picture of these cards with the exact printing it shows."""
    printed = _printed_cards()
    found = []
    if printed:
        for card in cards:
            for printing in card.card_sets:
                image_id = printing.image_id or card.get_best_image_id()
                shown = _printing_shown(printed[image_id], printing) if image_id in printed else None
                if shown:
                    found.append({"card_id": card.id, "picture_id": image_id, **shown})
    return found


def photos(cards: Iterable[ApiCard]) -> List[int]:
    """Every stored picture that shows one printed card, also if nobody knows which printing. It never stands in
    for another printing."""
    printed = _printed_cards()
    if not printed:
        return []
    named = {image.id for card in cards for image in card.card_images}
    named |= {printing.image_id for card in cards for printing in card.card_sets}
    return sorted(named & printed.keys())


def neutral_pictures(cards: Iterable[ApiCard]) -> List[Dict[str, int]]:
    """For cards whose main picture is such a photo: the picture that stands for the card instead, if it has one."""
    printed = _printed_cards()
    found = []
    for card in cards if printed else ():
        if card.get_best_image_id() in printed:
            neutral = next((image_id for image_id in _artworks(card) if image_id not in printed), None)
            if neutral is not None:
                found.append({"card_id": card.id, "picture_id": neutral})
    return found


def _artworks(card: ApiCard) -> List[int]:
    """The pictures of a card in the catalog, the main one first."""
    corrected = [row["picture_id"] for row in confirmed_artworks([card])]
    return list(dict.fromkeys([card.get_best_image_id(), *(image.id for image in card.card_images),
                               *(p.image_id for p in card.card_sets if p.image_id), *corrected]))


def confirmed_artworks(cards: Iterable[ApiCard]) -> List[Dict[str, Any]]:
    """Printings whose artwork the official card database corrects (#621), if that picture is here."""
    corrected = {(card_id, code, rarity, image_id) for card_id, code, rarity, image_id
                 in image_sync._index_data(image_sync.INDEX_FILE).get("_display", {})}
    found = []
    if corrected:
        for card in cards:
            for printing in card.card_sets:
                key = (card.id, printing.set_code, printing.set_rarity, printing.image_id)
                shown = image_sync.display_image_id(*key) if key in corrected else printing.image_id
                if shown != printing.image_id:
                    found.append({"card_id": card.id, "set_code": printing.set_code, "rarity": printing.set_rarity,
                                  "image_id": printing.image_id, "picture_id": shown})
    return found


def catalog_pictures(card: ApiCard) -> List[Dict[str, Any]]:
    """Every artwork of a card, the main one first, with where its picture comes from."""
    urls: Dict[int, Optional[str]] = {image.id: image.image_url for image in card.card_images}
    printed = _printed_cards()
    shows = {row["picture_id"]: {name: row[name] for name in ("set_code", "rarity", "language", "first_edition", "image_id")}
             for row in real_pictures([card])} if printed else {}
    found = []
    for image_id in _artworks(card):
        source = image_sync.attribution_for(image_id, high=True, fallback_url=urls.get(image_id)) or {}
        own = not source and image_id in OWN_IDS
        found.append({"picture_id": image_id, "source": "own" if own else source.get("source"),
                      "page": source.get("url"), "credit": source.get("attribution"),
                      "photo": image_id in printed, "shows": shows.get(image_id)})
    return found


# --------------------------------------------------------------------------- a new artwork


def check(data: bytes) -> None:
    """Raises ``UnusablePicture``."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP", "GIF"]) as picture:
            width, height = picture.size
    except Exception:  # Pillow has many ways to say no
        raise UnusablePicture("This is not a JPEG, PNG, WebP or GIF picture.") from None
    if width * height > MOST_PIXELS:
        raise UnusablePicture("The picture has more than 40 million pixels.")
    if min(width, height) < SMALLEST_SIDE:
        raise UnusablePicture(f"The picture is too small ({width} × {height} pixels).")
    if image_sync.image_info(data) is None:
        raise UnusablePicture("The picture is damaged.")


def prepare_artwork(normal: bytes, large: Optional[bytes]) -> Tuple[bytes, bytes]:
    """The two files the app keeps. Without a second picture the first serves both."""
    for data in (normal, large):
        if data is not None:
            check(data)
    return image_sync.to_jpeg(normal, NORMAL_WIDTH), image_sync.to_jpeg(large or normal, LARGE_WIDTH)


def store_artwork(cards: Iterable[ApiCard], normal: bytes, large: bytes) -> int:
    """Write both files under a new picture id."""
    used = {image.id for card in cards for image in card.card_images}
    used.update(printing.image_id for card in cards for printing in card.card_sets if printing.image_id)
    while True:
        image_id = random.choice(OWN_IDS)
        if image_id not in used and not any(image_manager.image_exists(image_id, high) for high in (False, True)):
            break
    try:
        image_sync.write_image(image_manager.images_dir, image_sync.image_filename(image_id, False), normal)
        image_sync.write_image(image_manager.images_dir, image_sync.image_filename(image_id, True), large)
    except BaseException:
        remove_artwork(image_id)
        raise
    return image_id


def is_noted(card_id: int, image_id: int) -> bool:
    """True if a local change of the catalog names this picture. Also if that cannot be read: a file too many does
    no harm, a printing without its picture does."""
    from src.services.ygo_api import ygo_service
    try:
        languages = (ygo_service.get_overlay().get("languages") or {}).values()
        return any((change.get("data") or {}).get("image_id") == image_id for language in languages
                   for change in (((language.get("cards") or {}).get(str(card_id)) or {}).get("variants") or {}).values())
    except Exception:
        logger.exception("The local changes of the catalog could not be read")
        return True


def remove_artwork(image_id: int) -> None:
    """Take back what :func:`store_artwork` wrote, when no printing got to use it."""
    for high in (False, True):
        try:
            os.remove(image_manager.get_local_path(image_id, high))
        except FileNotFoundError:
            pass
