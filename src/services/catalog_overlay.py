"""Catalog overlay: local card database edits that survive every refresh.

The downloaded card database (``data/db/card_db*.json``) is a cache that a
refresh rebuilds from YGOPRODeck. Everything the owner changed locally is kept
separately in ``data/db/overlay.json`` and applied on top of the database on
every load and refresh:

* card field edits (``fields``), custom cards (``card``) and card deletions
  (``deleted``),
* variant adds, edits and deletions keyed by ``variant_id`` (``variants``);
  edits and deletions also remember the variant's original identity
  (``match``: set code, rarity, image id) so they find the variant again after a
  refresh assigns it anew,
* set-wide rules in the order they were made (``set_rules``): prefix renames,
  set deletions and corrections of a set (name, day, picture). A correction
  names one set, by prefix and name, because several can share a prefix.

Applying the overlay is idempotent: applying it to a database that already
contains the edits changes nothing. See ``docs/Catalog.md``.

File format (``schema_version`` 1)::

    {
      "schema_version": 1,
      "updated_at": "2026-12-18T10:00:00.000Z",
      "languages": {
        "en": {
          "migrated_at": "...",            # one-time migration done (or skipped)
          "set_rules": [{"op": "rename", "old": "LOB", "new": "LOB2", "at": "..."},
                        {"op": "delete", "prefix": "XYZ", "at": "..."},
                        {"op": "edit", "prefix": "LOB", "name": "...", "id": "LOB~...",
                         "data": {"name": "...", "date": "2002-03-08", "picture": "....jpg"}, "at": "..."}],
          "cards": {
            "89631139": {
              "fields": {"desc": "..."},
              "card": {...},                # locally added card (without card_sets)
              "deleted": true,              # card removed locally
              "variants": {
                "<variant_id>": {"op": "add", "data": {...}},
                "<variant_id>": {"op": "edit", "match": {...}, "data": {...changed fields}},
                "<variant_id>": {"op": "delete", "match": {...}}
              }
            }
          }
        }
      }
    }
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from src.core.file_locks import lock_for
from src.core.models import ApiCard, ApiCardSet
from src.core.utils import generate_variant_id
from src.services.catalog_corrections import verified_ultra
from src.services.catalog_sets import name_key

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
OVERLAY_FILENAME = "overlay.json"
KEPT_DAMAGED = re.compile(r"overlay\.damaged-[0-9-]{22}\.json")
FORMER_GOOD = re.compile(r"overlay\.last-good-[0-9-]{22}(?:-external)?\.json")
FORMER_KEPT = 5
EARLIER_KEPT = 200

# Card fields an overlay may override. Images, sets and prices are not text
# edits: variants have their own operations and prices come from the sources.
EDITABLE_CARD_FIELDS = (
    "name", "type", "frameType", "desc", "typeline", "race", "atk", "def", "level",
    "scale", "linkval", "linkmarkers", "attribute", "archetype",
)
# Variant fields an edit may change (``card_image_id`` is the stored alias of image_id).
EDITABLE_VARIANT_FIELDS = (
    "set_name", "set_code", "set_rarity", "set_rarity_code", "set_price", "card_image_id", "cardmarket_url",
)
_MODEL_ATTR = {"def": "def_", "card_image_id": "image_id"}


class OverlayError(ValueError):
    """The overlay document is invalid (wrong schema or shape)."""


class OverlayDamaged(OverlayError):
    """``overlay.json`` cannot be used as it is. The text is for the page that offers the last good copy."""


class OverlayLost(OverlayDamaged):
    """``overlay.json`` can be read, but lacks changes that its last good copy has, and OpenYuGi has not taken them away.
    Another device, a change by hand or damage: only a person can tell."""

    def __init__(self, lost: int, doc: Dict[str, Any]):
        super().__init__(f"{lost} of your own changes {'is' if lost == 1 else 'are'} missing")
        self.lost, self.doc = lost, doc


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def empty_overlay() -> Dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "updated_at": None, "languages": {}}


def empty_language() -> Dict[str, Any]:
    return {"migrated_at": None, "set_rules": [], "cards": {}}


# --------------------------------------------------------------------------- validation


_CARD_STUB = {"id": 1, "name": "x", "type": "x", "frameType": "x", "desc": ""}
_VARIANT_STUB = {"set_name": "x", "set_code": "x", "set_rarity": "x"}
_KEYS = frozenset({"schema_version", "updated_at", "languages", "written"})
_SET_PICTURE = re.compile(r"[0-9a-f]{24}\.jpg")
_LANGUAGE_KEYS = frozenset({"migrated_at", "migration", "set_rules", "cards"})
_CARD_ENTRY_KEYS = frozenset({"fields", "card", "deleted", "variants"})
_MIGRATION_STATES = ("pending", "deferred", "done", "failed")


def validate_overlay(doc: Any) -> Dict[str, Any]:
    """Check an overlay document (e.g. from a backup) and return a normalized copy.

    Strict: every value must have the shape and type :func:`apply_overlay` uses,
    so a document that validates can always be applied.
    """
    if not isinstance(doc, Mapping):
        raise OverlayError("Overlay must be a JSON object")
    version = doc.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise OverlayError(f"Unsupported overlay schema_version {version!r} (expected {SCHEMA_VERSION})")
    _known(doc, _KEYS, "Overlay")
    languages = doc.get("languages")
    if not isinstance(languages, Mapping):
        raise OverlayError("Overlay 'languages' must be an object")
    out = empty_overlay()
    out["updated_at"] = doc.get("updated_at") if isinstance(doc.get("updated_at"), str) else None
    for lang, lang_doc in languages.items():
        if not isinstance(lang, str) or not lang.isalnum() or len(lang) > 8:
            raise OverlayError(f"Invalid language {lang!r}")
        if not isinstance(lang_doc, Mapping):
            raise OverlayError(f"Language {lang!r} must be an object")
        out["languages"][lang] = _validate_language(lang, lang_doc)
    return out


def _known(value: Mapping[str, Any], keys: frozenset, where: str) -> None:
    """A misspelt key would hide everything under it."""
    unknown = sorted(str(key) for key in set(value) - keys)
    if unknown:
        raise OverlayError(f"{where}: unknown keys {unknown}")


def _validate_language(lang: str, lang_doc: Mapping[str, Any]) -> Dict[str, Any]:
    _known(lang_doc, _LANGUAGE_KEYS, f"Language {lang!r}")
    norm = empty_language()
    migrated_at = lang_doc.get("migrated_at")
    if migrated_at is not None and not isinstance(migrated_at, str):
        raise OverlayError(f"{lang}: 'migrated_at' must be a string or null")
    norm["migrated_at"] = migrated_at
    migration = lang_doc.get("migration")
    if migration is not None:
        if not isinstance(migration, Mapping) or migration.get("status") not in _MIGRATION_STATES:
            raise OverlayError(f"{lang}: invalid 'migration' status")
        norm["migration"] = copy.deepcopy(dict(migration))
    rules = lang_doc.get("set_rules", [])
    if not isinstance(rules, list):
        raise OverlayError("'set_rules' must be a list")
    for rule in rules:
        if not isinstance(rule, Mapping) or rule.get("op") not in ("rename", "delete", "edit"):
            raise OverlayError(f"Invalid set rule {rule!r}")
        if rule["op"] == "rename" and not (_prefix_str(rule.get("old")) and _prefix_str(rule.get("new"))):
            raise OverlayError(f"Rename rule needs set prefixes 'old' and 'new': {rule!r}")
        if rule["op"] == "delete" and not _prefix_str(rule.get("prefix")):
            raise OverlayError(f"Delete rule needs a set prefix 'prefix': {rule!r}")
        if rule["op"] == "edit" and not _is_set_edit(rule):
            raise OverlayError(f"Edit rule needs a set prefix 'prefix', the 'name' of the set and 'data': {rule!r}")
        norm["set_rules"].append(dict(rule))
    cards = lang_doc.get("cards", {})
    if not isinstance(cards, Mapping):
        raise OverlayError("'cards' must be an object")
    for cid, entry in cards.items():
        try:
            card_id = int(cid)
        except (TypeError, ValueError):
            raise OverlayError(f"Card key {cid!r} is not a card id") from None
        if not isinstance(entry, Mapping):
            raise OverlayError(f"Card {cid} entry must be an object")
        _known(entry, _CARD_ENTRY_KEYS, f"Card {cid}")
        if "deleted" in entry and not isinstance(entry["deleted"], bool):
            raise OverlayError(f"Card {cid}: 'deleted' must be true or false")
        fields = entry.get("fields", {})
        if not isinstance(fields, Mapping) or any(k not in EDITABLE_CARD_FIELDS for k in fields):
            raise OverlayError(f"Card {cid}: invalid 'fields'")
        if fields:
            _check_model(ApiCard, {**_CARD_STUB, **fields}, fields, f"Card {cid}: invalid 'fields'")
        card = entry.get("card")
        if card is not None:
            if not isinstance(card, Mapping):
                raise OverlayError(f"Card {cid}: 'card' must be an object")
            try:
                parsed = ApiCard(**{**card, "card_sets": []})
            except Exception as exc:
                raise OverlayError(f"Card {cid}: invalid 'card': {exc}") from None
            if parsed.id != card_id:
                raise OverlayError(f"Card {cid}: 'card.id' differs from its key")
        variants = entry.get("variants", {})
        if not isinstance(variants, Mapping):
            raise OverlayError(f"Card {cid}: 'variants' must be an object")
        for vid, op in variants.items():
            _validate_variant_op(cid, vid, op)
        norm["cards"][str(card_id)] = copy.deepcopy(dict(entry))
    return norm


def _validate_variant_op(cid: str, vid: Any, op: Any) -> None:
    where = f"Card {cid} variant {vid}"
    if not _nonempty_str(vid):
        raise OverlayError(f"Card {cid}: variant ids must be non-empty strings")
    if not isinstance(op, Mapping) or op.get("op") not in ("add", "edit", "delete"):
        raise OverlayError(f"{where}: invalid operation")
    data = op.get("data")
    if op["op"] == "add":
        if not isinstance(data, Mapping):
            raise OverlayError(f"{where}: 'data' must be an object")
        if not isinstance(op.get("origin", ""), str) or not isinstance(op.get("confirmed", False), bool):
            raise OverlayError(f"{where}: 'origin' must be text and 'confirmed' true or false")
        _check_model(ApiCardSet, data, data, f"{where}: invalid 'data'")
        if not _printing_named(data) or not _nonempty_str(data.get("set_rarity")):
            raise OverlayError(f"{where}: 'data' needs set_rarity and a set_code (or, for a "
                               "printing without a code, a set_name)")
        return
    if op["op"] == "edit":
        if not isinstance(data, Mapping) or any(k not in EDITABLE_VARIANT_FIELDS for k in data):
            raise OverlayError(f"{where}: invalid edit fields")
        _check_model(ApiCardSet, {**_VARIANT_STUB, **data}, data, f"{where}: invalid edit fields")
        if "set_rarity" in data and not _nonempty_str(data["set_rarity"]):
            raise OverlayError(f"{where}: 'set_rarity' must be a non-empty string")
        if "set_code" in data and not isinstance(data["set_code"], str):
            raise OverlayError(f"{where}: 'set_code' must be a string")
    match = op.get("match")
    if match is None and op["op"] == "edit":
        return
    if not isinstance(match, Mapping):
        raise OverlayError(f"{where}: 'match' must be an object")
    if not _printing_named(match) or not isinstance(match.get("set_rarity"), str):
        raise OverlayError(f"{where}: 'match' needs set_rarity and a set_code (or, for a "
                           "printing without a code, a set_name)")
    image_id = match.get("card_image_id", match.get("image_id"))
    if image_id is not None and type(image_id) is not int:
        raise OverlayError(f"{where}: 'match.card_image_id' must be an integer or null")


def _check_model(model: Any, payload: Mapping[str, Any], values: Mapping[str, Any], message: str) -> None:
    """Validate ``payload`` with ``model`` and require that ``values`` keep their JSON
    value (no silent coercion such as ``{"x": 1}`` or ``"12"`` into an int field)."""
    try:
        parsed = model(**payload)
    except Exception as exc:
        raise OverlayError(f"{message}: {exc}") from None
    dumped = parsed.model_dump(mode="json", by_alias=True)
    for key, value in values.items():
        if dumped.get(key) != value or type(dumped.get(key)) is not type(value):
            raise OverlayError(f"{message}: {key!r} has the wrong type")


def _prefix_str(value: Any) -> bool:
    return _nonempty_str(value) and "-" not in value


def _is_set_edit(rule: Mapping[str, Any]) -> bool:
    data = rule.get("data")
    if not (_prefix_str(rule.get("prefix")) and _nonempty_str(rule.get("name")) and isinstance(rule.get("id"), (str, type(None)))
            and isinstance(data, Mapping) and data and set(data) <= {"name", "date", "picture"}):
        return False
    day, picture = data.get("date"), data.get("picture")
    return (("name" not in data or _nonempty_str(data["name"])) and (day is None or isinstance(day, str) and bool(re.fullmatch(r"\d{4}-\d\d-\d\d", day)))
            and (picture is None or isinstance(picture, str) and bool(_SET_PICTURE.fullmatch(picture))))


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _printing_named(data: Mapping[str, Any]) -> bool:
    """A set code, or for printings without one (e.g. Stainless Steel promos) a set name."""
    code = data.get("set_code")
    if _nonempty_str(code):
        return True
    return isinstance(code, str) and _nonempty_str(data.get("set_name"))


# --------------------------------------------------------------------------- store


class OverlayStore:
    """Reads and writes ``overlay.json`` under its file lock and records each change."""

    def __init__(self, path_provider):
        # ``path_provider`` returns the current file path (tests patch ``ygo_api.DB_DIR``).
        self._path_provider = path_provider
        # Per language: the overlay the card database file was last saved against. Lets the next save
        # record in the history what the change did to the cards (#643).
        self.unsaved: Dict[str, Dict[str, Any]] = {}
        self._kept: Optional[Tuple[str, int, int]] = None  # the version of the file that has its copy

    @property
    def path(self) -> str:
        return self._path_provider()

    def lock(self):
        return lock_for(self.path)

    def load(self) -> Dict[str, Any]:
        """The document, empty if there never was one. ``OverlayDamaged``: it cannot be used as it is."""
        path = self.path
        try:
            stat = os.stat(path)
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
                doc = validate_overlay(raw)
        except FileNotFoundError:
            if _own(self._read_good()):
                with self.lock():
                    if not os.path.exists(path):
                        raise OverlayDamaged("The file is gone") from None
                return self.load()
            return empty_overlay()
        except UnicodeDecodeError:
            raise OverlayDamaged("It is not a text file") from None
        except json.JSONDecodeError as exc:
            raise OverlayDamaged("It is empty" if not exc.doc.strip() else
                                 f"It is not complete JSON (line {exc.lineno}, column {exc.colno})") from None
        except OverlayError as exc:
            raise OverlayDamaged(str(exc)) from None
        except RecursionError:
            raise OverlayDamaged("It is nested too deeply") from None
        self._keep_good(doc, (path, stat.st_mtime_ns, stat.st_size), raw.get("written"))
        return doc

    def _keep_good(self, doc: Dict[str, Any], version: Tuple[str, int, int], written: Any) -> None:
        """A file that came another way, for example with a backup, gets its copy when it is first read. If it lacks
        something that the copy has, a person decides (:meth:`put_good_back` or :meth:`keep_smaller`). Until then nothing
        can be saved, so the copy stays."""
        if version == self._kept:
            return
        with self.lock():
            try:
                stat = os.stat(self.path)
                if version != (self.path, stat.st_mtime_ns, stat.st_size):
                    return  # changed meanwhile; whoever did that has kept a copy
                # Never an earlier copy: it can have what was taken back since.
                good, info, digest = self._read_copy(self.last_good_path), self._read_info(), _digest(doc)
                old, new = _own(good), _own(doc)
                lost = old.keys() - new.keys()
                if good and lost and digest != info.get("wrote") and not (
                        _follows(written, digest, _digest(good)) or _is_recorded(digest, info.get("history")) or _is_told(lost, doc, good, info.get("history"))):
                    raise OverlayLost(len(lost), doc)
                if good != doc:
                    # Keep provenance with the validated copy, even if the app stops before writing the info file.
                    stamp = written.get("sum") if isinstance(written, Mapping) else None
                    if not lost and stamp != digest and digest != info.get("wrote"):
                        changed = [key for key, value in new.items() if old.get(key) != value]
                        if changed and (stamp or good and not _is_told(changed, doc, good, info.get("history"))):
                            written = {"external": digest}
                    self._write_good({**doc, "written": written} if written else doc, good)
                    self._write_info({"history": _last_entry(), "wrote": digest})
                elif "history" not in info or info.get("wrote") != digest:
                    self._write_info({"history": info["history"] if "history" in info else _last_entry(), "wrote": digest})
                self._kept = version
            except OSError as exc:
                logger.warning("Could not keep a copy of the catalog overlay: %s", exc)

    def _write_good(self, doc: Dict[str, Any], good: Optional[Dict[str, Any]]) -> Optional[str]:
        """The former copy stays under a name of its own, which is returned, if it has something that ``doc`` has not."""
        old, new, former = _own(good), _own(doc), None
        previous, external, keep = None, False, False
        if good:
            with open(self.last_good_path, "r", encoding="utf-8") as handle:
                previous = json.load(handle)
            written = previous.get("written")
            external = isinstance(written, Mapping) and written.get("external") == _digest(good)
            keep = old != new if external else any(new.get(key) != value for key, value in old.items())
            if external and not keep:
                doc = {**doc, "written": written}  # a save of the same edits does not erase their origin
        if keep:
            base, ext = os.path.splitext(self.last_good_path)
            suffix = "-external" if external else ""
            former = f"{base}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}{suffix}{ext}"
            _atomic_write_json(former, previous)
            same = [path for path in self._former() if path.endswith("-external.json") == external]
            for path in same[FORMER_KEPT:]:
                os.remove(path)
        _atomic_write_json(self.last_good_path, doc)
        return former and os.path.basename(former)

    def _former(self) -> List[str]:
        """Earlier good copies, the newest first."""
        folder = os.path.dirname(os.path.abspath(self.path))
        try:
            return [os.path.join(folder, name) for name in sorted(os.listdir(folder), reverse=True) if FORMER_GOOD.fullmatch(name)]
        except OSError:
            return []

    @property
    def _info_path(self) -> str:
        return f"{os.path.splitext(self.last_good_path)[0]}.info.json"

    def _read_info(self) -> Dict[str, Any]:
        """``history``: the id of the last history entry that is in the good copy. ``wrote``: the
        checksum of what OpenYuGi itself wrote last or is about to write, so what is missing in that is meant."""
        try:
            with open(self._info_path, "r", encoding="utf-8") as handle:
                info = json.load(handle)
            return info if isinstance(info, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_info(self, info: Dict[str, Any]) -> None:
        _atomic_write_json(self._info_path, info)

    def missing_in_good(self, doc: Mapping[str, Any]) -> int:
        """How many changes in the history came after the good copy ``doc``."""
        from src.core.audit import audit

        info, count = self._read_info(), 0
        if self._read_copy(self.last_good_path) is None:
            info = {}  # it says nothing about an earlier copy
        if "history" not in info:  # from an older version: its entry was written a moment after it
            at = doc.get("updated_at")
            since = datetime.fromisoformat(at.replace("Z", "+00:00")) + timedelta(seconds=2) if at else None
        for entry in audit.iter_entries():
            if entry.get("entity_type") != "catalog_overlay":
                continue
            if "history" in info:
                if entry["id"] == info["history"]:
                    break
            elif since is None or datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")) <= since:
                break
            count += 1
        return count

    def _read_good(self) -> Optional[Dict[str, Any]]:
        """The last good copy, or an earlier one if that is damaged itself."""
        return next((doc for doc in map(self._read_copy, (self.last_good_path, *self._former())) if doc is not None), None)

    @staticmethod
    def _read_copy(path: str) -> Optional[Dict[str, Any]]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return validate_overlay(json.load(handle))
        except Exception:
            return None

    def open_question(self) -> Optional[Dict[str, Any]]:
        """The good copy and what is noted about it, if it has own changes that the file has not: for a backup, so that the
        question of :meth:`load` is asked there too. Only looks; :meth:`load` decides from the same files."""
        doc = self._read_copy(self.path)
        last = self._read_copy(self.last_good_path)
        place = self.last_good_path if last is not None else None if doc is not None else next((p for p in self._former() if self._read_copy(p)), None)
        if place is None or not (doc is None and os.path.exists(self.path) or set(_own(self._read_copy(place))) - set(_own(doc))):
            return None
        with open(place, "r", encoding="utf-8") as handle:
            return {"good": json.load(handle), "info": self._read_info() if last is not None else {}}

    def take_question(self, question: Any) -> bool:
        """The other half of :meth:`open_question`, for a folder that is being restored. False: it cannot be used."""
        try:
            good, info = question["good"], question["info"]
            validate_overlay(good)
        except Exception as exc:
            logger.warning("The good copy of the own card changes in the backup cannot be used: %s", exc)
            return False
        self._write_info(info if isinstance(info, dict) else {})
        _atomic_write_json(self.last_good_path, good)
        return True

    def damage(self) -> Optional[str]:
        """What is wrong with the file, or None."""
        try:
            self.load()
            return None
        except Exception as exc:
            return _reason(exc)

    def good_copy(self) -> Optional[Dict[str, Any]]:
        """The document that :meth:`put_good_back` would use."""
        return self._read_good()

    def smaller(self) -> Optional[OverlayLost]:
        """Set if a person has to decide whether what is missing in the file is meant."""
        try:
            self.load()
        except OverlayLost as exc:
            return exc
        except (OverlayError, OSError):
            pass
        return None

    def keep_smaller(self, doc: Dict[str, Any]) -> Dict[str, str]:
        """What is missing in the file is meant. The copy that has it stays as a former one. Returns what
        :meth:`put_damaged_back` needs."""
        with self.lock():
            found = self.smaller()
            if found is None or found.doc != doc:
                raise LookupError("The file was changed meanwhile")
            good = self._read_copy(self.last_good_path)
            self._note_unsaved(good["languages"], doc["languages"])
            entry, digest = None, _digest(doc)
            try:
                entry = record_overlay_change(good, doc, summary="File with fewer own card changes kept as it is", digest=digest)
            except Exception as exc:  # as in save
                logger.error("Failed to audit the decision about the catalog overlay: %s", exc)
            former = self._write_good({**doc, "written": {"external": digest}}, good)
            self._write_info({"history": entry["id"] if entry else _last_entry(), "wrote": digest})
            return {"kept": former, "used_at": doc["updated_at"] or ""}

    def put_good_back(self) -> Dict[str, str]:
        """The last good copy takes the place of a damaged file, which is kept beside it. Returns what
        :meth:`put_damaged_back` needs."""
        with self.lock():
            doc = self._read_good()
            if self.damage() is None or doc is None:
                raise LookupError("The file with your own changes can be read" if doc else "There is no good copy")
            base, ext = os.path.splitext(self.path)
            kept = f"{base}.damaged-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}{ext}"
            if os.path.exists(self.path):
                shutil.copy2(self.path, kept)
            else:
                open(kept, "wb").close()
            waiting = dict(self.unsaved)
            self.save(doc, summary="Last good copy of the own card changes used", action="import")
            self.unsaved = waiting  # the cards show this copy already, so nothing about them changes
            return {"kept": os.path.basename(kept), "used_at": doc["updated_at"]}

    def put_damaged_back(self, kept: str, used_at: str) -> None:
        """Undo of :meth:`put_good_back` or :meth:`keep_smaller`, only while nothing was changed since."""
        path = os.path.join(os.path.dirname(self.path), kept)
        with self.lock():
            if not (KEPT_DAMAGED.fullmatch(kept) or FORMER_GOOD.fullmatch(kept)) or not os.path.isfile(path):
                raise LookupError("The earlier file is not there any more")
            if self.damage() is not None or (self.load()["updated_at"] or "") != used_at:
                raise ValueError("own changes were made since")
            if KEPT_DAMAGED.fullmatch(kept):
                os.replace(path, self.path)
            else:  # the question is asked again
                self._note_unsaved(self.load()["languages"], (self._read_copy(path) or empty_overlay())["languages"])
                self._write_info({"history": _last_entry()})
                os.replace(path, self.last_good_path)
                self._kept = None

    @property
    def last_good_path(self) -> str:
        """Copy of the last overlay written by OpenYuGi (used if ``overlay.json`` is damaged)."""
        base, ext = os.path.splitext(self.path)
        return f"{base}.last-good{ext}"

    def load_with_fallback(self) -> Tuple[Dict[str, Any], Optional[str]]:
        """``(document, error)``: the overlay, or the last good copy (with the error) when
        ``overlay.json`` cannot be read or validated. Never raises."""
        try:
            return self.load(), None
        except Exception as exc:
            return self._read_good() or empty_overlay(), _reason(exc)

    def exists(self) -> bool:
        return os.path.exists(self.path)

    def language(self, language: str) -> Dict[str, Any]:
        return self.load()["languages"].get(language) or empty_language()

    def save(self, doc: Dict[str, Any], *, summary: Optional[str] = None,
             action: Optional[str] = None, updated_at: Optional[str] = None) -> None:
        """Write ``doc`` atomically and record what changed (caller holds :meth:`lock`). ``updated_at``: for a change
        that every device with this folder makes in the same way, so that they write the same file."""
        from src.core import audit_snapshots

        path = self.path
        before = audit_snapshots.read_json_document(path)
        doc["schema_version"] = SCHEMA_VERSION
        doc["updated_at"] = updated_at or utc_now()
        digest = _digest(validate_overlay(doc))  # never write a document that cannot be loaded again
        good = self._read_copy(self.last_good_path)
        if set(_own(good)) - set(_own(doc)):
            self._write_info({**self._read_info(), "wrote": digest})
        doc = {**doc, "written": {"sum": digest, "after": self._earlier(before, good)}}
        _atomic_write_json(path, doc)
        old_languages = (before.get("languages") or {}) if isinstance(before, Mapping) else {}
        self._note_unsaved(old_languages, doc["languages"])
        entry = None
        try:
            entry = record_overlay_change(before, doc, summary=summary, action=action, digest=digest)
        except Exception as exc:  # auditing must never fail a completed save
            logger.error("Failed to audit catalog overlay save: %s", exc)
        try:
            self._write_good(doc, good)
            self._write_info({"history": entry["id"] if entry else _last_entry(), "wrote": digest})
        except OSError as exc:
            logger.warning("Could not keep a copy of the catalog overlay: %s", exc)

    def _earlier(self, before: Any, good: Optional[Dict[str, Any]]) -> List[str]:
        """The checksums of the files that a new one follows."""
        known = before.get("written") if isinstance(before, Mapping) else None
        earlier = known.get("after") if isinstance(known, Mapping) else None
        found = [one for one in earlier if isinstance(one, str)] if isinstance(earlier, list) else []
        try:
            found.append(_digest(validate_overlay(before)))
        except Exception:  # there was none, or it is damaged
            pass
        if good is not None:
            found.append(_digest(good))
        return list(dict.fromkeys(found))[-EARLIER_KEPT:]

    def _note_unsaved(self, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
        for lang in set(before) | set(after):
            if before.get(lang) != after.get(lang):
                self.unsaved.setdefault(lang, before.get(lang) or empty_language())

    def update(self, language: str, mutate, *, summary: Optional[str] = None) -> Dict[str, Any]:
        """Load, change one language with ``mutate(lang_doc)`` and save, under the lock."""
        with self.lock():
            doc = self.load()
            lang_doc = doc["languages"].setdefault(language, empty_language())
            mutate(lang_doc)
            _prune_language(lang_doc)
            self.save(doc, summary=summary)
            return lang_doc


def _reason(exc: Exception) -> str:
    return str(exc) if isinstance(exc, OverlayDamaged) else f"{type(exc).__name__}: {exc}"


def _own(doc: Optional[Mapping[str, Any]]) -> Dict[Tuple[str, ...], Any]:
    """Each single own change of a document: by language, card and field or printing; or set rule."""
    found: Dict[Tuple[str, ...], Any] = {}
    for lang, one in ((doc or {}).get("languages") or {}).items():
        for rule in one.get("set_rules") or []:  # the same one can be there twice; its time is no change
            name = json.dumps({**rule, "at": None}, sort_keys=True)
            found[(lang, "set", name, sum(key[:3] == (lang, "set", name) for key in found))] = True
        for cid, entry in (one.get("cards") or {}).items():
            for what, value in entry.items():
                if what in ("fields", "variants"):
                    found.update({(lang, cid, what, key): item for key, item in value.items()})
                elif value:
                    found[(lang, cid, what)] = value
    return found


def _digest(doc: Mapping[str, Any]) -> str:
    """Of the own changes in a validated document, however the file is laid out."""
    return hashlib.sha256(json.dumps(doc["languages"], sort_keys=True).encode("utf-8")).hexdigest()


def _is_recorded(digest: str, since: Optional[str]) -> bool:
    """Whether the history has an entry about this very file after ``since``: another device with the same folder wrote it."""
    from src.core.audit import audit

    found = False
    for entry in audit.iter_entries() if since else ():
        if entry["id"] == since:
            return found
        if entry.get("entity_type") == "catalog_overlay":
            found = found or (entry.get("metadata") or {}).get("file") == digest
    return False


def _follows(written: Any, digest: str, good: str) -> bool:
    """Whether OpenYuGi wrote this very file, here or on another device, starting from the good copy or from something
    later. A file that lost a part no longer has its own checksum; one that never knew the copy does not name it."""
    return isinstance(written, Mapping) and written.get("sum") == digest and isinstance(written.get("after"), list) and good in written["after"]


def _is_told(lost: Iterable[Tuple[str, ...]], doc: Mapping[str, Any], good: Mapping[str, Any], since: Optional[str]) -> bool:
    """Whether the history tells how each card that lacks something came to be as it is, for a version that writes no
    checksums. The newest entry about it counts, and only one that is later than the good copy."""
    from src.core.audit import audit

    def now(lang: str, place: str) -> Any:
        one = doc["languages"].get(lang) or {}
        return one.get("set_rules") or [] if place == "set_rules" else (one.get("cards") or {}).get(place.partition("/")[2])

    open_ = {(key[0], "set_rules" if key[1] == "set" else f"cards/{key[1]}") for key in lost}
    for entry in audit.iter_entries():
        if not open_ or entry["id"] == since or entry["timestamp"] <= (good.get("updated_at") or ""):
            break
        if entry.get("entity_type") != "catalog_overlay":
            continue
        before, after = entry.get("before") or {}, entry.get("after") or {}
        for lang, place in [one for one in open_ if one[0] == entry["entity_id"] and (one[1] in before or one[1] in after)]:
            if (after.get(place) or None) != (now(lang, place) or None):
                return False
            open_.discard((lang, place))
    return not open_


def _last_entry() -> Optional[str]:
    """The id of the newest history entry about own changes."""
    from src.core.audit import audit

    return next((entry["id"] for entry in audit.iter_entries() if entry.get("entity_type") == "catalog_overlay"), None)


def _atomic_write_json(path: str, data: Any) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".overlay-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def record_overlay_change(before: Any, after: Any, *, summary: Optional[str] = None,
                          action: Optional[str] = None, digest: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """One history entry per changed language: which cards / rules changed. Returns the last one. ``digest``: of the
    whole file after it."""
    from src.core import audit_snapshots

    before_langs = (before or {}).get("languages") or {} if isinstance(before, Mapping) else {}
    after_langs = (after or {}).get("languages") or {} if isinstance(after, Mapping) else {}
    last = None
    for lang in sorted(set(before_langs) | set(after_langs)):
        old = before_langs.get(lang)
        new = after_langs.get(lang)
        if old == new:
            continue
        last = audit_snapshots.record_document_change(
            "catalog_overlay", lang, _overlay_view(old), _overlay_view(new), depth=2,
            summary=summary or f"Catalog overlay ({lang}) updated",
            action=action, metadata={"file": digest} if digest else None,
        ) or last
    return last


def _overlay_view(lang_doc: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if lang_doc is None:
        return None
    return {
        "set_rules": list(lang_doc.get("set_rules") or []),
        "cards": dict(lang_doc.get("cards") or {}),
        "migrated_at": lang_doc.get("migrated_at"),
    }


def _prune_language(lang_doc: Dict[str, Any]) -> None:
    cards = lang_doc.get("cards") or {}
    for cid in list(cards):
        entry = cards[cid]
        for key in ("fields", "variants"):
            if key in entry and not entry[key]:
                del entry[key]
        if not entry.get("deleted"):
            entry.pop("deleted", None)
        if entry.get("card") is None:
            entry.pop("card", None)
        if not entry:
            del cards[cid]


# --------------------------------------------------------------------------- recording helpers


def variant_identity(variant: ApiCardSet) -> Dict[str, Any]:
    identity = {"set_code": variant.set_code, "set_rarity": variant.set_rarity, "card_image_id": variant.image_id}
    if not (variant.set_code or "").strip():
        identity["set_name"] = variant.set_name  # no code: the set name tells printings apart
    return identity


def variant_dump(variant: ApiCardSet) -> Dict[str, Any]:
    return variant.model_dump(mode="json", by_alias=True)


def card_dump_without_sets(card: ApiCard) -> Dict[str, Any]:
    data = card.model_dump(mode="json", by_alias=True)
    data.pop("card_sets", None)
    return data


def _card_entry(lang_doc: Dict[str, Any], card_id: int) -> Dict[str, Any]:
    return lang_doc.setdefault("cards", {}).setdefault(str(int(card_id)), {})


def record_card_fields(lang_doc: Dict[str, Any], card_id: int, fields: Mapping[str, Any]) -> None:
    entry = _card_entry(lang_doc, card_id)
    if entry.get("card") is not None:
        # A local card keeps its full record; fold the edit into it.
        entry["card"].update(fields)
        return
    entry.setdefault("fields", {}).update(fields)


def restore_card_fields(lang_doc: Dict[str, Any], card_id: int, values: Mapping[str, Any], corrected: Iterable[str]) -> None:
    """Take back an edit: ``values`` are those before it. Only what was ``corrected`` before stays a local edit."""
    entry = _card_entry(lang_doc, card_id)
    if entry.get("card") is not None:
        entry["card"].update(values)
        return
    fields = entry.setdefault("fields", {})
    for name, value in values.items():
        if name in corrected:
            fields[name] = value
        else:
            fields.pop(name, None)


def record_custom_card(lang_doc: Dict[str, Any], card: ApiCard) -> None:
    entry = _card_entry(lang_doc, card.id)
    entry.pop("deleted", None)
    entry.pop("fields", None)
    entry["card"] = card_dump_without_sets(card)


def record_card_delete(lang_doc: Dict[str, Any], card_id: int) -> None:
    lang_doc.setdefault("cards", {})[str(int(card_id))] = {"deleted": True}


def forget_local_card(lang_doc: Dict[str, Any], card_id: int) -> None:
    """A locally added card was removed: drop everything the overlay knows about it."""
    cards = lang_doc.get("cards") or {}
    entry = cards.get(str(int(card_id)))
    if entry and entry.get("card") is not None:
        del cards[str(int(card_id))]


def record_variant_add(lang_doc: Dict[str, Any], card_id: int, variant: ApiCardSet, origin: Optional[str] = None) -> None:
    """``origin``: where it came from if no source of the catalog knows it, for example ``scan``. It is then marked as
    not confirmed until somebody edits it."""
    entry = _card_entry(lang_doc, card_id)
    entry.pop("deleted", None)
    entry.setdefault("variants", {})[variant.variant_id] = {
        "op": "add", "data": variant_dump(variant), **({"origin": origin, "confirmed": False} if origin else {})}


def record_variant_edit(lang_doc: Dict[str, Any], card_id: int, original: ApiCardSet,
                        updated: ApiCardSet) -> None:
    """Record ``original`` → ``updated`` (same variant_id) as an add or edit."""
    entry = _card_entry(lang_doc, card_id)
    variants = entry.setdefault("variants", {})
    vid = updated.variant_id
    existing = variants.get(vid)
    if existing and existing.get("op") == "add":
        now = variant_dump(updated)
        if any(existing["data"].get(k) != now.get(k) for k in ("set_code", "set_rarity")):
            existing["renamed"] = True  # copies may carry what it was called before (#687)
        existing["data"] = now
        for mark in ("origin", "confirmed"):  # somebody looked at it and said how it is
            existing.pop(mark, None)
        return
    old_data = variant_dump(original)
    new_data = variant_dump(updated)
    changed = {k: new_data.get(k) for k in EDITABLE_VARIANT_FIELDS if old_data.get(k) != new_data.get(k)}
    if existing and existing.get("op") == "edit":
        existing.setdefault("data", {}).update(changed)
        return
    if not changed:
        return
    variants[vid] = {"op": "edit", "match": variant_identity(original), "data": changed}


def is_hiding(op: Mapping[str, Any]) -> bool:
    """A deletion that is in force. One with ``until`` (a printing removed because it was not out, #631) ends by itself
    on that day, and the printing is back. So does an own addition that is hidden until then (``hidden_until``)."""
    today = date.today().isoformat()
    if op.get("op") == "add":
        return (op.get("hidden_until") or "") > today
    return op.get("op") == "delete" and (op.get("until") or "9999") > today


def record_variant_delete(lang_doc: Dict[str, Any], card_id: int, variant: ApiCardSet) -> None:
    entry = _card_entry(lang_doc, card_id)
    variants = entry.setdefault("variants", {})
    existing = variants.get(variant.variant_id)
    if existing and existing.get("op") == "add":
        # A locally added variant just disappears; no tombstone needed.
        del variants[variant.variant_id]
        return
    match = existing.get("match") if existing and existing.get("op") == "edit" else None
    variants[variant.variant_id] = {"op": "delete", "match": match or variant_identity(variant)}


def record_prefix_rename(lang_doc: Dict[str, Any], old: str, new: str) -> None:
    lang_doc.setdefault("set_rules", []).append({"op": "rename", "old": old, "new": new, "at": utc_now()})
    # Explicit adds/edits that set a code with the old prefix follow the rename.
    for entry in (lang_doc.get("cards") or {}).values():
        for op in (entry.get("variants") or {}).values():
            data = op.get("data") or {}
            code = data.get("set_code")
            if op.get("op") in ("add", "edit") and isinstance(code, str) and _prefix(code) == old:
                data["set_code"] = _with_prefix(code, new)
                if op["op"] == "add":
                    op["renamed"] = True


def record_prefix_delete(lang_doc: Dict[str, Any], prefix: str) -> None:
    lang_doc.setdefault("set_rules", []).append({"op": "delete", "prefix": prefix, "at": utc_now()})
    for entry in (lang_doc.get("cards") or {}).values():
        variants = entry.get("variants") or {}
        for vid in list(variants):
            op = variants[vid]
            code = (op.get("data") or {}).get("set_code")
            if op.get("op") not in ("add", "edit") or not isinstance(code, str) or _prefix(code) != prefix:
                continue
            if op["op"] == "add":
                del variants[vid]
            else:
                # The edited printing is gone; its original must stay gone after a refresh.
                variants[vid] = {"op": "delete", "match": op.get("match")}


def record_set_edit(lang_doc: Dict[str, Any], prefix: str, name: str, set_id: Optional[str], data: Mapping[str, Any]) -> None:
    lang_doc.setdefault("set_rules", []).append({"op": "edit", "prefix": prefix, "name": name, "id": set_id, "data": dict(data), "at": utc_now()})
    # Explicit adds/edits that name the set follow it.
    for entry in (lang_doc.get("cards") or {}).values() if "name" in data else ():
        for op in (entry.get("variants") or {}).values():
            printing = op.get("data") or {}
            if op.get("op") in ("add", "edit") and name_key(printing.get("set_name")) == name_key(name) and _prefix(
                    printing.get("set_code") or (op.get("match") or {}).get("set_code") or "") == prefix:
                printing["set_name"] = data["name"]


def source_names(rules: Iterable[Mapping[str, Any]]) -> Dict[Tuple[str, str], str]:
    """(prefix, ``name_key`` of a corrected set) -> what the sources call it. Matching with other sites goes by that name."""
    names: Dict[Tuple[str, str], str] = {}
    for rule in rules:
        if rule["op"] == "rename":
            names = {(rule["new"] if prefix == rule["old"] else prefix, key): name for (prefix, key), name in names.items()}
        elif rule["op"] == "edit" and "name" in rule["data"]:
            source = names.pop((rule["prefix"], name_key(rule["name"])), rule["name"])
            names[rule["prefix"], name_key(rule["data"]["name"])] = source
    return names


def _prefix(code: str) -> str:
    return code.split("-", 1)[0]


def _with_prefix(code: str, prefix: str) -> str:
    parts = code.split("-")
    parts[0] = prefix
    return "-".join(parts)


# --------------------------------------------------------------------------- applying


class _RuleMapper:
    """Applies the ordered set rules to set codes (cached per prefix)."""

    def __init__(self, rules: Iterable[Mapping[str, Any]]):
        self.rules = list(rules)
        self._cache: Dict[str, Optional[str]] = {}
        self._names: Dict[Tuple[str, Optional[str]], Optional[str]] = {}

    def __bool__(self) -> bool:
        return bool(self.rules)

    def prefix(self, prefix: str) -> Optional[str]:
        """Final prefix after every rule, or ``None`` when a rule deletes it."""
        if prefix in self._cache:
            return self._cache[prefix]
        current: Optional[str] = prefix
        for rule in self.rules:
            if rule["op"] == "rename" and current == rule["old"]:
                current = rule["new"]
            elif rule["op"] == "delete" and current == rule["prefix"]:
                current = None
                break
        self._cache[prefix] = current
        return current

    def name(self, prefix: str, name: Optional[str]) -> Optional[str]:
        """The name of a set as somebody corrected it. ``prefix`` as it was before the rules."""
        key = (prefix, name)
        if key not in self._names:
            for rule in self.rules:
                if rule["op"] == "rename" and prefix == rule["old"]:
                    prefix = rule["new"]
                elif rule["op"] == "edit" and prefix == rule["prefix"] and "name" in rule["data"] and name_key(name) == name_key(rule["name"]):
                    name = rule["data"]["name"]
            self._names[key] = name
        return self._names[key]

    def code(self, code: Optional[str]) -> Optional[str]:
        if not code or not self.rules:
            return code
        prefix = _prefix(code)
        mapped = self.prefix(prefix)
        if mapped is None:
            return None
        return code if mapped == prefix else _with_prefix(code, mapped)


def _identity_key(code: Any, rarity: Any, image_id: Any, set_name: Any = None) -> Tuple[str, str, str]:
    """One printing of a card: set code, rarity and artwork. A printing without a code is
    keyed by its set name instead (``#`` never starts a code, so the two never meet)."""
    code = str(code or "").strip().upper()
    if not code:
        code = "#" + str(set_name or "").strip().upper()
    return (
        code,
        str(rarity or "").strip().lower(),
        "" if image_id is None else str(image_id),
    )


def _variant_key(variant: ApiCardSet) -> Tuple[str, str, str]:
    return _identity_key(variant.set_code, variant.set_rarity, variant.image_id, variant.set_name)


def _match_keys(cid: int, match: Optional[Mapping[str, Any]], rules: _RuleMapper) -> Set[Tuple[str, str, str]]:
    if not match:
        return set()
    code = match.get("set_code")
    rarity = match.get("set_rarity")
    image_id = match.get("card_image_id", match.get("image_id"))
    keys = {_identity_key(code, rarity, image_id, match.get("set_name"))}
    # Old edits and tombstones can still refer to the upstream placeholder.
    if rarity == "New" and verified_ultra(cid, code):
        keys.add(_identity_key(code, "Ultra Rare", image_id))
    mapped = rules.code(code)
    if mapped:
        keys.add(_identity_key(mapped, rarity, image_id))
    return keys


def _set_field(model: Any, key: str, value: Any) -> None:
    setattr(model, _MODEL_ATTR.get(key, key), value)


def apply_overlay(
    cards: List[ApiCard],
    lang_doc: Optional[Mapping[str, Any]],
    *,
    preferred_ids: Optional[Set[str]] = None,
    local_objects: Optional[Set[int]] = None,
) -> Tuple[List[ApiCard], Dict[str, int]]:
    """Apply one language's overlay to ``cards`` (modified in place where possible).

    ``preferred_ids`` are variant ids that existed locally before a refresh;
    when a rename or edit makes two variants identical, the one whose id
    collections already use is kept. ``local_objects`` are ``id()`` of variant
    objects from the local file: when the same printing appears twice, the
    local object wins, so fields such as ``cardmarket_url`` survive (the
    upstream copy only contributes its fresh price). An entry that cannot be
    applied is skipped and counted in ``stats["errors"]``. Returns ``(cards, stats)``; ``stats["error_cards"]`` names them.
    """
    stats = {"renamed": 0, "set_deleted": 0, "fields": 0, "variants_added": 0, "variants_edited": 0,
             "variants_deleted": 0, "cards_added": 0, "cards_deleted": 0, "duplicates_removed": 0}
    if not lang_doc:
        return cards, stats
    rules = _RuleMapper(lang_doc.get("set_rules") or [])
    overlay_cards: Mapping[str, Mapping[str, Any]] = lang_doc.get("cards") or {}
    if not rules and not overlay_cards:
        return cards, stats

    preferred: Set[str] = set(preferred_ids or ())
    for entry in overlay_cards.values():
        preferred.update((entry.get("variants") or {}).keys())

    touched: Set[int] = set()
    emptied: Set[int] = set()
    by_id: Dict[int, ApiCard] = {}
    for card in cards:
        by_id.setdefault(card.id, card)

    # 1. Set-wide rules (renames, deletions) in the order they were made.
    if rules:
        for card in cards:
            if not card.card_sets:
                continue
            changed = False
            kept: List[ApiCardSet] = []
            for variant in card.card_sets:
                mapped = rules.code(variant.set_code)
                if mapped is None:
                    stats["set_deleted"] += 1
                    changed = True
                    continue
                name = rules.name(_prefix(variant.set_code or ""), variant.set_name)
                if name is not None and name != variant.set_name:
                    variant.set_name = name
                    stats["renamed"] += 1
                    changed = True
                if mapped != variant.set_code:
                    variant.set_code = mapped
                    stats["renamed"] += 1
                    changed = True
                kept.append(variant)
            if changed:
                had = bool(card.card_sets)
                card.card_sets = kept
                touched.add(card.id)
                if had and not kept:
                    emptied.add(card.id)

    # 2. Per-card operations.
    deleted_cards: Set[int] = set()
    errors: List[str] = []

    def apply_entry(cid: int, entry: Mapping[str, Any]) -> None:
        if entry.get("deleted"):
            if cid in by_id:
                deleted_cards.add(cid)
            return
        card = by_id.get(cid)
        custom = entry.get("card")
        inserted = False
        if card is None and custom is not None:
            card = ApiCard(**{**custom, "card_sets": []})
            cards.append(card)
            by_id[cid] = card
            inserted = True
            stats["cards_added"] += 1
        elif card is not None and custom is not None:
            # Local card that also exists in the base: keep the local text.
            for key in EDITABLE_CARD_FIELDS:
                if key in custom:
                    value = custom[key]
                    if getattr(card, _MODEL_ATTR.get(key, key)) != value:
                        _set_field(card, key, value)
                        stats["fields"] += 1
        if card is None:
            return
        for key, value in (entry.get("fields") or {}).items():
            if getattr(card, _MODEL_ATTR.get(key, key)) != value:
                _set_field(card, key, value)
                stats["fields"] += 1

        variants_ops: Mapping[str, Mapping[str, Any]] = entry.get("variants") or {}
        if not variants_ops:
            return
        touched.add(cid)
        had_variants = bool(card.card_sets) or inserted
        sets = list(card.card_sets)
        # Deletions
        for vid, op in variants_ops.items():
            if not is_hiding(op):
                continue
            keys = _match_keys(cid, op.get("match"), rules)
            before = len(sets)
            sets = [s for s in sets if s.variant_id != vid and _variant_key(s) not in keys]
            stats["variants_deleted"] += before - len(sets)
        # Edits
        for vid, op in variants_ops.items():
            if op.get("op") != "edit":
                continue
            data = op.get("data") or {}
            targets = [s for s in sets if s.variant_id == vid]
            match = op.get("match") or {}
            # A corrected upstream copy can have a new ID alongside the
            # already-edited local copy. Apply the same edit before deduping.
            if not targets or (verified_ultra(cid, match.get("set_code"))
                               and match.get("set_rarity") in {"New", "Ultra Rare"}):
                keys = _match_keys(cid, match, rules)
                targets = [s for s in sets if s.variant_id == vid or _variant_key(s) in keys]
            for variant in targets:
                changed = False
                for key, value in data.items():
                    if getattr(variant, _MODEL_ATTR.get(key, key)) != value:
                        _set_field(variant, key, value)
                        changed = True
                if variant.variant_id != vid:
                    variant.variant_id = vid
                    changed = True
                if changed:
                    stats["variants_edited"] += 1
        # Adds
        present = {s.variant_id for s in sets}
        for vid, op in variants_ops.items():
            if op.get("op") != "add" or vid in present or is_hiding(op):
                continue
            data = dict(op.get("data") or {})
            data["variant_id"] = vid
            # The set code stands as recorded: a rename or set deletion rewrites the additions and edits that
            # exist at that moment (record_prefix_*), so a rule never reaches one that was made after it.
            sets.append(ApiCardSet(**data))
            present.add(vid)
            stats["variants_added"] += 1
        card.card_sets = sets
        if had_variants and not sets:
            emptied.add(cid)

    for cid_str, entry in overlay_cards.items():
        try:
            apply_entry(int(cid_str), entry)
        except Exception as exc:  # one bad entry must never break loading the catalog
            logger.error("Catalog overlay entry for card %s could not be applied: %s", cid_str, exc)
            errors.append(str(cid_str))

    if errors:
        stats["errors"] = len(errors)
        stats["error_cards"] = [int(cid) for cid in errors]

    # 3. No duplicates: one variant per id and per (code, rarity, image).
    for cid in touched:
        card = by_id.get(cid)
        if card is None or not card.card_sets:
            continue
        deduped = _dedupe(card.card_sets, preferred, local_objects)
        stats["duplicates_removed"] += len(card.card_sets) - len(deduped)
        card.card_sets = deduped

    # 4. Cards deleted locally, or whose variants were all deleted locally.
    remove = deleted_cards | {cid for cid in emptied if by_id.get(cid) is not None and not by_id[cid].card_sets}
    if remove:
        before = len(cards)
        cards[:] = [c for c in cards if c.id not in remove]
        stats["cards_deleted"] += before - len(cards)
    return cards, stats


def dedupe_variants(variants: List[ApiCardSet], preferred: Optional[Set[str]] = None) -> List[ApiCardSet]:
    """One variant per id and per (set code, rarity, image); the first one wins
    unless a later one's id is in ``preferred``."""
    return _dedupe(variants, set(preferred or ()))


def _dedupe(variants: List[ApiCardSet], preferred: Set[str],
            local_objects: Optional[Set[int]] = None) -> List[ApiCardSet]:
    if len(variants) < 2:
        return variants
    local = local_objects or set()

    def score(variant: ApiCardSet) -> Tuple[bool, bool]:
        return (variant.variant_id in preferred, id(variant) in local)

    kept: List[Optional[ApiCardSet]] = []
    slot_by_id: Dict[str, int] = {}
    slot_by_key: Dict[Tuple[str, str, str], int] = {}
    for variant in variants:
        vid = variant.variant_id
        key = _variant_key(variant)
        slot = slot_by_id.get(vid) if vid else None
        if slot is None:
            slot = slot_by_key.get(key)
        if slot is None:
            slot_by_key[key] = len(kept)
            if vid:
                slot_by_id[vid] = len(kept)
            kept.append(variant)
            continue
        current = kept[slot]
        winner, loser = (variant, current) if score(variant) > score(current) else (current, variant)
        if id(loser) not in local and id(winner) in local and loser.set_price is not None:
            winner.set_price = loser.set_price  # same printing: keep the fresh upstream price
        kept[slot] = winner
        slot_by_key[_variant_key(winner)] = slot
        if winner.variant_id:
            slot_by_id[winner.variant_id] = slot
    return [v for v in kept if v is not None]


# --------------------------------------------------------------------------- migration


def merge_derived(lang_doc: Dict[str, Any], derived: Mapping[str, Any]) -> int:
    """Add derived operations that the overlay does not already have; returns how many."""
    added = 0
    cards = lang_doc.setdefault("cards", {})
    for cid, entry in (derived.get("cards") or {}).items():
        target = cards.setdefault(cid, {})
        if target.get("deleted"):
            continue
        if "card" in entry and "card" not in target:
            target["card"] = entry["card"]
            added += 1
        if "card" not in target:
            for key, value in (entry.get("fields") or {}).items():
                fields = target.setdefault("fields", {})
                if key not in fields:
                    fields[key] = value
                    added += 1
        variants = target.setdefault("variants", {})
        for vid, op in (entry.get("variants") or {}).items():
            if vid not in variants:
                variants[vid] = op
                added += 1
    _prune_language(lang_doc)
    return added


def summarize(doc: Mapping[str, Any]) -> Dict[str, Any]:
    """Counts per language, for status endpoints and backups."""
    out: Dict[str, Any] = {}
    for lang, lang_doc in (doc.get("languages") or {}).items():
        counts = {"cards_with_field_edits": 0, "custom_cards": 0, "deleted_cards": 0,
                  "variant_adds": 0, "variant_edits": 0, "variant_deletes": 0,
                  "set_renames": 0, "set_deletes": 0, "set_edits": 0}
        for entry in (lang_doc.get("cards") or {}).values():
            counts["cards_with_field_edits"] += 1 if entry.get("fields") else 0
            counts["custom_cards"] += 1 if entry.get("card") is not None else 0
            counts["deleted_cards"] += 1 if entry.get("deleted") else 0
            for op in (entry.get("variants") or {}).values():
                counts[{"add": "variant_adds", "edit": "variant_edits", "delete": "variant_deletes"}[op["op"]]] += 1
        for rule in lang_doc.get("set_rules") or []:
            counts[{"rename": "set_renames", "delete": "set_deletes", "edit": "set_edits"}[rule["op"]]] += 1
        counts["migrated_at"] = lang_doc.get("migrated_at")
        counts["migration"] = (lang_doc.get("migration") or {}).get("status") or (
            "done" if lang_doc.get("migrated_at") else "pending")
        out[lang] = counts
    return out
