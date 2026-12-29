"""What a set code or rarity that was corrected by hand in the card catalog is called where it is shown (#687).

Copies, waiting scans and purchases belong to their printing by its id, so nothing of theirs is rewritten: the new name
is looked up when they are read, for exactly the id that was corrected. A copy in another language keeps its own text.
The corrections are those of the overlay (``data/db/overlay.json``); taking one back there takes it back here."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.core import rarities
from src.core.utils import generate_variant_id, language_of_code
from src.services.async_utils import io_bound

logger = logging.getLogger(__name__)


class Corrected(NamedTuple):
    card_id: int
    was_code: Optional[str]  # as the source of the catalog has it; None for an added printing
    code: Optional[str]
    rarity: Optional[str]


class Index(NamedTuple):
    printings: Dict[str, Corrected]
    renames: List[Tuple[str, str, str]]  # language, old prefix, new prefix

    def __bool__(self) -> bool:
        return bool(self.printings or self.renames)


_kept: Tuple[Any, Index] = (None, Index({}, []))


def _stamp() -> Optional[Tuple[str, int, int]]:
    from src.services.ygo_api import overlay_path

    try:
        stat = os.stat(overlay_path())
    except OSError:
        return None
    return overlay_path(), stat.st_mtime_ns, stat.st_size


def _ready() -> Optional[Index]:
    """The index, if nothing has to be read for it."""
    stamp = _stamp()
    if stamp is None:
        return Index({}, [])
    return _kept[1] if _kept[0] == stamp else None


def index() -> Index:
    """Kept until the overlay file changes."""
    global _kept
    from src.services.ygo_api import ygo_service

    ready, stamp = _ready(), _stamp()
    if ready is not None:
        return ready
    try:
        languages = ygo_service.overlay.load()["languages"]
    except (OSError, ValueError) as exc:  # a damaged file is asked about on the page Card catalog
        logger.warning("The corrections of the card catalog cannot be read: %s", exc)
        _kept = stamp, Index({}, [])  # asked again when the file changes
        return _kept[1]
    found = Index({}, [])
    for language, document in sorted(languages.items(), key=lambda one: one[0] != "en"):
        found.renames.extend((language, rule["old"], rule["new"]) for rule in document.get("set_rules", ()) if rule["op"] == "rename")
        for card_id, entry in document.get("cards", {}).items():
            for variant_id, op in (entry.get("variants") or {}).items():
                data, match = op.get("data") or {}, op.get("match") or {}
                if op["op"] != "delete" and ("set_code" in data or "set_rarity" in data):
                    found.printings.setdefault(variant_id, Corrected(int(card_id), match.get("set_code"), data.get("set_code"), data.get("set_rarity")))
    _kept = stamp, found
    return found


def version() -> str:
    """Changes with the corrections; empty while there are none."""
    return str(hash(_kept[0]) & 0xFFFFFFFF) if index() else ""


def _language(code: str) -> str:
    return (language_of_code(code) or "EN").upper()


def shown(card_id: Optional[int], variant_id: Optional[str], code: str, rarity: str, image_id: Optional[int] = None,
          found: Optional[Index] = None) -> Tuple[str, str]:
    """What the stored ``code`` and ``rarity`` of this printing are shown as."""
    found = index() if found is None else found
    if not found or not variant_id:
        return code, rarity
    name, kind = code, rarity
    for language, old, new in found.renames:
        prefix, _, rest = name.partition("-")
        # Exactly the printing of the card database: its id is made of the code it had there.
        if (card_id is not None and rest and prefix == old and _language(name) == language.upper()
                and variant_id in {generate_variant_id(card_id, code, rarity, image) for image in (image_id, None)}):
            name = f"{new}-{rest}"
    mine = found.printings.get(variant_id)
    if mine is not None and card_id in (None, mine.card_id):
        if mine.code and name and _language(name) in {_language(mine.code), _language(mine.was_code or mine.code)}:
            name = mine.code
        if mine.rarity and rarities.key(mine.rarity) != rarities.key(rarity):
            kind = mine.rarity
    return name, kind


def is_named(card_id: int, variant: Any, code: str, rarity: Optional[str] = None) -> bool:
    """Whether a printing of a collection is meant by this code (and rarity), as it is stored or as it is shown."""
    names = ((variant.set_code, variant.rarity), shown(card_id, variant.variant_id, variant.set_code, variant.rarity, variant.image_id))
    return any(own.upper() == code.upper() and (rarity is None or rarities.key(kind) == rarities.key(rarity)) for own, kind in names)


def owned_id(card: Any, card_id: int, set_code: str, rarity: str, image_id: Optional[int]) -> Optional[str]:
    """The id of the printing that the collection's ``card`` shows under these details, if exactly one does."""
    if card is None or not index():
        return None
    fits = [v.variant_id for v in card.variants
            if (image_id is None or v.image_id in (None, image_id)) and is_named(card_id, v, set_code, rarity)]
    return fits[0] if len(fits) == 1 else None


def former_code(card_id: int, variant_id: str, code: str, rarity: str, image_id: Optional[int]) -> Optional[str]:
    """The stored code, if another one is shown: the search finds the copy under both."""
    return code if shown(card_id, variant_id, code, rarity, image_id)[0] != code else None


def _rewrite(node: Any, card_id: Optional[int], found: Index) -> bool:
    return _walk(node, card_id, found)[0]


def _walk(node: Any, card_id: Optional[int], found: Index) -> Tuple[bool, Dict[str, str]]:
    """Whether anything below ``node`` changed, and the codes that ``node`` itself is about."""
    changed, renamed = False, {}
    if isinstance(node, dict):
        card_id = node["card_id"] if type(node.get("card_id")) is int else card_id
        for name, value in node.items():
            below, codes = _walk(value, card_id, found)
            changed = changed or below
            if name in ("item", "info"):
                renamed.update(codes)
        key = "rarity" if isinstance(node.get("rarity"), str) else "set_rarity"
        variant_id, code, rarity = node.get("variant_id"), node.get("set_code"), node.get(key)
        if isinstance(variant_id, str) and isinstance(code, str):
            new, kind = shown(card_id, variant_id, code, rarity if isinstance(rarity, str) else "", node.get("image_id"), found)
            if new != code:
                node["set_code"], renamed[code], changed = new, new, True
            if isinstance(rarity, str) and kind != rarity:
                node[key], changed = kind, True
        # A purchase names its printing in words as well, beside what says which one it is.
        if isinstance(node.get("label"), str):
            for old, new in renamed.items():
                if old in node["label"].split():
                    node["label"], changed = " ".join(new if word == old else word for word in node["label"].split(" ")), True
    elif isinstance(node, list):
        for value in node:
            changed = _walk(value, card_id, found)[0] or changed
    return changed, renamed


def _changed(content: bytes, found: Index) -> Optional[bytes]:
    """The JSON ``content`` with the corrected names, if it names a corrected printing."""
    if b'"variant_id"' not in content:
        return None
    document = json.loads(content)
    if not _rewrite(document, None, found):
        return None
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()


def shown_data(data: Any) -> Any:
    """``data`` as it is told to pages, with the corrected names; ``data`` itself stays as it is."""
    found = index()
    if not found:
        return data
    changed = _changed(json.dumps(data, ensure_ascii=False, default=str).encode(), found)
    return data if changed is None else json.loads(changed)


# These routes answer with the catalog itself (which is corrected already), a record of the past, or a file as it is stored.
_AS_STORED_AREAS = {"db", "catalog", "history", "backup", "updates"}
_AS_STORED = {("app", "catalog"), ("prices", "history"), ("scan", "session", "export")}
_AS_STORED_OF_ONE = {("collections", "compact"), ("collections", "export"), ("collections", "changelog"), ("decks", "export")}
# Above this, an answer is rewritten beside the event loop.
_LARGE = 64 * 1024


def _shows_names(path: str) -> bool:
    """Decided by the route: a collection or a storage may be called anything."""
    if not path.startswith("/api/v1/"):
        return False
    parts = tuple(path[len("/api/v1/"):].split("/"))
    return not (parts[0] in _AS_STORED_AREAS or parts[:2] in _AS_STORED or parts[:3] in _AS_STORED
                or len(parts) == 3 and (parts[0], parts[2]) in _AS_STORED_OF_ONE)


class ShownNames:
    """Gives the JSON answers of the API the corrected codes, without touching anything that is stored. It works on
    what is not compressed yet. Without corrections every message passes as it is."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _shows_names(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        held: Optional[Message] = None
        found, mark = Index({}, []), ""
        body = bytearray()

        async def rewrite(message: Message) -> None:
            nonlocal held, found, mark
            if message["type"] == "http.response.start":
                ready = _ready()
                found = await io_bound(index) if ready is None else ready
                if found and dict(message["headers"]).get(b"content-type", b"").startswith(b"application/json"):
                    held, mark = message, version()
                    return
            elif held is not None:
                if message["type"] == "http.response.body":
                    body.extend(message.get("body", b""))
                    if not message.get("more_body"):
                        await finish(held)
                    return
                await send(held)  # a file that is sent by its path, say: not for us
                held = None
            await send(message)

        async def finish(start: Message) -> None:
            content = bytes(body)
            changed = await io_bound(_changed, content, found) if len(content) > _LARGE else _changed(content, found)
            headers = [(name, value) for name, value in start["headers"] if name != b"content-length"]
            if changed is not None:
                content = changed
                # Another answer needs another tag; what a change is compared with stands before the mark.
                headers = [(name, value[:-1] + f'~{mark}"'.encode() if name == b"etag" else value) for name, value in headers]
            await send({**start, "headers": [*headers, (b"content-length", str(len(content)).encode())]})
            await send({"type": "http.response.body", "body": content})

        await self.app(scope, receive, rewrite)
