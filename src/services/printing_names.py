"""What a set code or rarity that was corrected by hand in the card catalog is called where it is shown (#687).

Copies, waiting scans and purchases belong to their printing by its id, so nothing of theirs is rewritten: the new name
is looked up when they are read, for exactly the id that was corrected. A copy in another language keeps its own text.
The corrections are those of the overlay (``data/db/overlay.json``); taking one back there takes it back here."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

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
    was_rarity: Optional[str] = None


class Unclear(ValueError):
    """A code can mean more than one printing: nothing is guessed."""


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
    ready, stamp = _ready(), _stamp()
    if ready is not None:
        return ready
    try:  # read as it is, without the store: names are asked for while other files are locked
        with open(stamp[0], encoding="utf-8") as handle:
            languages = dict(json.load(handle)["languages"])
    except (OSError, ValueError, KeyError, TypeError) as exc:  # a damaged file is asked about on the page Card catalog
        logger.warning("The corrections of the card catalog cannot be read: %s", exc)
        _kept = stamp, Index({}, [])  # asked again when the file changes
        return _kept[1]
    found = Index({}, [])
    for language, document in sorted(languages.items(), key=lambda one: one[0] != "en"):
        found.renames.extend((language, rule["old"], rule["new"]) for rule in document.get("set_rules", ()) if rule["op"] == "rename")
        for card_id, entry in document.get("cards", {}).items():
            for variant_id, op in (entry.get("variants") or {}).items():
                data, match = op.get("data") or {}, op.get("match") or {}
                # Only what was really corrected: an added printing counts once its code or rarity was changed after that.
                if (op["op"] == "edit" or op["op"] == "add" and op.get("renamed")) and ("set_code" in data or "set_rarity" in data):
                    found.printings.setdefault(variant_id, Corrected(
                        int(card_id), match.get("set_code"), data.get("set_code"), data.get("set_rarity"), match.get("set_rarity")))
    _kept = stamp, found
    return found


def version() -> str:
    """Changes with the corrections; empty while there are none."""
    return str(hash(_kept[0]) & 0xFFFFFFFF) if index() else ""


def _language(code: str) -> str:
    return (language_of_code(code) or "EN").upper()


def _earlier(prefix: str, language: str, renames: List[Tuple[str, str, str]]) -> List[str]:
    """The prefixes that a set with this one can have had before, itself first."""
    found = [prefix]
    for one in found:
        found.extend(old for of, old, new in renames if new == one and of.upper() == language and old not in found)
    return found


def shown(card_id: Optional[int], variant_id: Optional[str], code: str, rarity: str, image_id: Optional[int] = None,
          found: Optional[Index] = None) -> Tuple[str, str]:
    """What the stored ``code`` and ``rarity`` of this printing are shown as."""
    found = index() if found is None else found
    if not found or not variant_id:
        return code, rarity
    name, kind = code, rarity
    prefix, _, rest = code.partition("-")
    if card_id is not None and rest and found.renames:
        # The printing of the card database has an id made of the code it had first; a copy may have been added under any
        # of the codes it had since.
        ids = {generate_variant_id(card_id, f"{one}-{rest}", rarity, image)
               for one in _earlier(prefix, _language(code), found.renames) for image in (image_id, None)}
        if variant_id in ids:
            for language, old, new in found.renames:
                if name.partition("-")[0] == old and _language(name) == language.upper():
                    name = f"{new}-{rest}"
    mine = found.printings.get(variant_id)
    if mine is not None and card_id in (None, mine.card_id):
        if mine.code and name and _language(name) in {_language(mine.code), _language(mine.was_code or mine.code)}:
            name = mine.code
        if mine.rarity and rarities.key(mine.rarity) != rarities.key(rarity):
            kind = mine.rarity
    return name, kind


def _fits(code: str, rarity: str, wanted_code: Optional[str], wanted_rarity: Optional[str]) -> bool:
    return ((wanted_code is None or code.upper() == wanted_code.upper())
            and (wanted_rarity is None or rarities.key(rarity) == rarities.key(wanted_rarity)))


def _shows(card_id: int, variant: Any, code: Optional[str], rarity: Optional[str]) -> bool:
    return _fits(*shown(card_id, variant.variant_id, variant.set_code, variant.rarity, variant.image_id), code, rarity)


def _renamed(card_id: int, variant: Any) -> bool:
    return shown(card_id, variant.variant_id, variant.set_code, variant.rarity, variant.image_id) != (variant.set_code, variant.rarity)


def corrected(card_id: int, variants: Iterable[Any]) -> bool:
    """Whether a correction shows one of these owned printings differently from how it is stored."""
    return bool(index()) and any(_renamed(card_id, one) for one in variants)


def is_named(card_id: int, variant: Any, code: str, rarity: Optional[str] = None) -> bool:
    """Whether a printing of a collection has this code (and rarity), as it is stored or as it is shown."""
    return _fits(variant.set_code, variant.rarity, code, rarity) or _shows(card_id, variant, code, rarity)


def meant(card_id: int, variants: Iterable[Any], code: Optional[str], rarity: Optional[str], image_id: Optional[int] = None) -> List[Any]:
    """Of the owned printings of a card those that this code means: those that show it; only if none does, those that
    store it. More than one is not clear."""
    pool = [one for one in variants if image_id is None or one.image_id in (None, image_id)]
    found = ([one for one in pool if _shows(card_id, one, code, rarity)]
             or [one for one in pool if _fits(one.set_code, one.rarity, code, rarity)])
    return [one for one in found if one.image_id == image_id] or found


def unclear(code: Optional[str], rarity: Optional[str], variants: Iterable[Any]) -> Unclear:
    named = " or ".join(f"{one.variant_id} (stored as {one.set_code}, {one.rarity}, image_id {one.image_id or 'none'})" for one in variants)
    return Unclear(f"{' '.join(filter(None, (code, rarity and f'({rarity})')))} can be more than one printing of the collection, "
                   f"so nothing was changed. Send variant_id to say which one: {named}")


def _catalog_id(card_id: int, code: str, rarity: str, image_id: Optional[int]) -> Optional[str]:
    """The id of the one printing that the card database has under this code now."""
    from src.services.ygo_api import ygo_service

    card = ygo_service.get_card(card_id)
    ids = {one.variant_id for one in (card.card_sets if card else ())
           if _fits(one.set_code, one.set_rarity, code, rarity) and (image_id is None or one.image_id in (None, image_id))}
    return ids.pop() if len(ids) == 1 else None


def meant_id(card_id: int, variants: List[Any], code: str, rarity: str, image_id: Optional[int]) -> Optional[str]:
    """The id of the printing meant by these details, owned or new, where a correction has a say in it. ``None``: none
    has, so go on as without corrections. Raises :class:`Unclear`."""
    found = index()
    if not found:
        return None
    of_catalog = _catalog_id(card_id, code, rarity, image_id)
    if of_catalog not in found.printings and not corrected(card_id, variants):
        return None
    owned = meant(card_id, variants, code, rarity, image_id)
    showing = [one for one in owned if _shows(card_id, one, code, rarity)]
    if len(showing) > 1:
        if not any(_renamed(card_id, one) for one in showing):
            return None
        raise unclear(code, rarity, showing)
    if showing:
        return showing[0].variant_id
    if of_catalog:
        return of_catalog
    if len(owned) > 1:
        raise unclear(code, rarity, owned)
    return owned[0].variant_id if owned else None


def stored(card_id: int, variant_id: str, code: str, rarity: str, image_id: Optional[int] = None) -> Tuple[str, str]:
    """What is written for a ``code`` and ``rarity`` that a page sends back as it was shown: the names under which the
    printing was first stored, so that taking the correction back leaves nothing of it behind."""
    found = index()
    if not found or not variant_id:
        return code, rarity
    mine = found.printings.get(variant_id)
    if mine is not None and card_id == mine.card_id:
        if mine.code and mine.was_code and code.upper() == mine.code.upper():
            code = mine.was_code
        if mine.rarity and mine.was_rarity and rarities.key(rarity) == rarities.key(mine.rarity):
            rarity = mine.was_rarity
    prefix, _, rest = code.partition("-")
    if rest and found.renames:
        for one in _earlier(prefix, _language(code), found.renames)[1:]:
            if variant_id in {generate_variant_id(card_id, f"{one}-{rest}", rarity, image) for image in (image_id, None)}:
                code = f"{one}-{rest}"
    return code, rarity


def _reworded(label: Optional[str], old: str, new: str) -> Optional[str]:
    return " ".join(new if word == old else word for word in label.split(" ")) if label else label


def stored_item(item: Any, label: Optional[str]) -> Tuple[Any, Optional[str]]:
    """A card as the ledger is to write it (``ItemRef``), and the words of its line: see :func:`stored`."""
    info = item.info if item is not None and item.kind == "card" else {}
    code = info.get("set_code")
    if not code or not info.get("variant_id") or not isinstance(info.get("card_id"), int):
        return item, label
    written, rarity = stored(info["card_id"], info["variant_id"], code, info.get("rarity") or "", info.get("image_id"))
    if (written, rarity) == (code, info.get("rarity") or ""):
        return item, label
    item = item.model_copy(update={"info": {**info, "set_code": written, "rarity": rarity}, "label": _reworded(item.label, code, written)})
    return item, _reworded(label, code, written)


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
        if variant_id is None and "variant_id" in node and card_id is not None and isinstance(code, str) and isinstance(rarity, str):
            variant_id = generate_variant_id(card_id, code, rarity, node.get("image_id"))  # as it would be saved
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
                headers = dict(message["headers"])
                # A download is a file as it is stored.
                if found and b"content-disposition" not in headers and headers.get(b"content-type", b"").startswith(b"application/json"):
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
