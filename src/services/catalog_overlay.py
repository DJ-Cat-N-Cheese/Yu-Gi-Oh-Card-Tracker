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
* set-wide rules in the order they were made (``set_rules``): prefix renames
  and set deletions.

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
                        {"op": "delete", "prefix": "XYZ", "at": "..."}],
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
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from src.core.file_locks import lock_for
from src.core.models import ApiCard, ApiCardSet
from src.core.utils import generate_variant_id

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
OVERLAY_FILENAME = "overlay.json"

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


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def empty_overlay() -> Dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "updated_at": None, "languages": {}}


def empty_language() -> Dict[str, Any]:
    return {"migrated_at": None, "set_rules": [], "cards": {}}


# --------------------------------------------------------------------------- validation


def validate_overlay(doc: Any) -> Dict[str, Any]:
    """Check an overlay document (e.g. from a backup) and return a normalized copy."""
    if not isinstance(doc, Mapping):
        raise OverlayError("Overlay must be a JSON object")
    version = doc.get("schema_version")
    if version != SCHEMA_VERSION:
        raise OverlayError(f"Unsupported overlay schema_version {version!r} (expected {SCHEMA_VERSION})")
    languages = doc.get("languages")
    if not isinstance(languages, Mapping):
        raise OverlayError("Overlay 'languages' must be an object")
    out = empty_overlay()
    out["updated_at"] = doc.get("updated_at")
    for lang, lang_doc in languages.items():
        if not isinstance(lang, str) or not lang.isalnum() or len(lang) > 8:
            raise OverlayError(f"Invalid language {lang!r}")
        if not isinstance(lang_doc, Mapping):
            raise OverlayError(f"Language {lang!r} must be an object")
        norm = empty_language()
        norm["migrated_at"] = lang_doc.get("migrated_at")
        rules = lang_doc.get("set_rules") or []
        if not isinstance(rules, list):
            raise OverlayError("'set_rules' must be a list")
        for rule in rules:
            if not isinstance(rule, Mapping) or rule.get("op") not in ("rename", "delete"):
                raise OverlayError(f"Invalid set rule {rule!r}")
            if rule["op"] == "rename" and not (_nonempty_str(rule.get("old")) and _nonempty_str(rule.get("new"))):
                raise OverlayError(f"Rename rule needs 'old' and 'new': {rule!r}")
            if rule["op"] == "delete" and not _nonempty_str(rule.get("prefix")):
                raise OverlayError(f"Delete rule needs 'prefix': {rule!r}")
            norm["set_rules"].append(dict(rule))
        cards = lang_doc.get("cards") or {}
        if not isinstance(cards, Mapping):
            raise OverlayError("'cards' must be an object")
        for cid, entry in cards.items():
            try:
                int(cid)
            except (TypeError, ValueError):
                raise OverlayError(f"Card key {cid!r} is not a card id") from None
            if not isinstance(entry, Mapping):
                raise OverlayError(f"Card {cid} entry must be an object")
            fields = entry.get("fields") or {}
            if not isinstance(fields, Mapping) or any(k not in EDITABLE_CARD_FIELDS for k in fields):
                raise OverlayError(f"Card {cid}: invalid 'fields'")
            card = entry.get("card")
            if card is not None:
                if not isinstance(card, Mapping):
                    raise OverlayError(f"Card {cid}: 'card' must be an object")
                try:
                    ApiCard(**{**card, "card_sets": []})
                except Exception as exc:
                    raise OverlayError(f"Card {cid}: invalid 'card': {exc}") from None
            variants = entry.get("variants") or {}
            if not isinstance(variants, Mapping):
                raise OverlayError(f"Card {cid}: 'variants' must be an object")
            for vid, op in variants.items():
                if not isinstance(op, Mapping) or op.get("op") not in ("add", "edit", "delete"):
                    raise OverlayError(f"Card {cid} variant {vid}: invalid operation")
                if op["op"] == "add":
                    try:
                        ApiCardSet(**(op.get("data") or {}))
                    except Exception as exc:
                        raise OverlayError(f"Card {cid} variant {vid}: invalid 'data': {exc}") from None
                if op["op"] == "edit" and any(k not in EDITABLE_VARIANT_FIELDS for k in (op.get("data") or {})):
                    raise OverlayError(f"Card {cid} variant {vid}: invalid edit fields")
            norm["cards"][str(int(cid))] = copy.deepcopy(dict(entry))
        out["languages"][lang] = norm
    return out


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


# --------------------------------------------------------------------------- store


class OverlayStore:
    """Reads and writes ``overlay.json`` under its file lock and records each change."""

    def __init__(self, path_provider):
        # ``path_provider`` returns the current file path (tests patch ``ygo_api.DB_DIR``).
        self._path_provider = path_provider

    @property
    def path(self) -> str:
        return self._path_provider()

    def lock(self):
        return lock_for(self.path)

    def load(self) -> Dict[str, Any]:
        path = self.path
        if not os.path.exists(path):
            return empty_overlay()
        with open(path, "r", encoding="utf-8") as handle:
            doc = json.load(handle)
        return validate_overlay(doc)

    def exists(self) -> bool:
        return os.path.exists(self.path)

    def language(self, language: str) -> Dict[str, Any]:
        return self.load()["languages"].get(language) or empty_language()

    def save(self, doc: Dict[str, Any], *, summary: Optional[str] = None,
             action: Optional[str] = None) -> None:
        """Write ``doc`` atomically and record what changed (caller holds :meth:`lock`)."""
        from src.core import audit_snapshots

        path = self.path
        before = audit_snapshots.read_json_document(path)
        doc["schema_version"] = SCHEMA_VERSION
        doc["updated_at"] = utc_now()
        _atomic_write_json(path, doc)
        try:
            record_overlay_change(before, doc, summary=summary, action=action)
        except Exception as exc:  # auditing must never fail a completed save
            logger.error("Failed to audit catalog overlay save: %s", exc)

    def update(self, language: str, mutate, *, summary: Optional[str] = None) -> Dict[str, Any]:
        """Load, change one language with ``mutate(lang_doc)`` and save, under the lock."""
        with self.lock():
            doc = self.load()
            lang_doc = doc["languages"].setdefault(language, empty_language())
            mutate(lang_doc)
            _prune_language(lang_doc)
            self.save(doc, summary=summary)
            return lang_doc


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
                          action: Optional[str] = None) -> None:
    """One history entry per changed language: which cards / rules changed."""
    from src.core import audit_snapshots

    before_langs = (before or {}).get("languages") or {} if isinstance(before, Mapping) else {}
    after_langs = (after or {}).get("languages") or {} if isinstance(after, Mapping) else {}
    for lang in sorted(set(before_langs) | set(after_langs)):
        old = before_langs.get(lang)
        new = after_langs.get(lang)
        if old == new:
            continue
        audit_snapshots.record_document_change(
            "catalog_overlay", lang, _overlay_view(old), _overlay_view(new), depth=2,
            summary=summary or f"Catalog overlay ({lang}) updated",
            action=action,
        )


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
    return {"set_code": variant.set_code, "set_rarity": variant.set_rarity, "card_image_id": variant.image_id}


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


def record_variant_add(lang_doc: Dict[str, Any], card_id: int, variant: ApiCardSet) -> None:
    entry = _card_entry(lang_doc, card_id)
    entry.pop("deleted", None)
    entry.setdefault("variants", {})[variant.variant_id] = {"op": "add", "data": variant_dump(variant)}


def record_variant_edit(lang_doc: Dict[str, Any], card_id: int, original: ApiCardSet,
                        updated: ApiCardSet) -> None:
    """Record ``original`` → ``updated`` (same variant_id) as an add or edit."""
    entry = _card_entry(lang_doc, card_id)
    variants = entry.setdefault("variants", {})
    vid = updated.variant_id
    existing = variants.get(vid)
    if existing and existing.get("op") == "add":
        existing["data"] = variant_dump(updated)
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

    def code(self, code: Optional[str]) -> Optional[str]:
        if not code or not self.rules:
            return code
        prefix = _prefix(code)
        mapped = self.prefix(prefix)
        if mapped is None:
            return None
        return code if mapped == prefix else _with_prefix(code, mapped)


def _identity_key(code: Any, rarity: Any, image_id: Any) -> Tuple[str, str, str]:
    return (
        str(code or "").strip().upper(),
        str(rarity or "").strip().lower(),
        "" if image_id is None else str(image_id),
    )


def _variant_key(variant: ApiCardSet) -> Tuple[str, str, str]:
    return _identity_key(variant.set_code, variant.set_rarity, variant.image_id)


def _match_keys(match: Optional[Mapping[str, Any]], rules: _RuleMapper) -> Set[Tuple[str, str, str]]:
    if not match:
        return set()
    code = match.get("set_code")
    rarity = match.get("set_rarity")
    image_id = match.get("card_image_id", match.get("image_id"))
    keys = {_identity_key(code, rarity, image_id)}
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
) -> Tuple[List[ApiCard], Dict[str, int]]:
    """Apply one language's overlay to ``cards`` (modified in place where possible).

    ``preferred_ids`` are variant ids that existed locally before a refresh;
    when a rename or edit makes two variants identical, the one whose id
    collections already use is kept. Returns ``(cards, stats)``.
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
    for cid_str, entry in overlay_cards.items():
        cid = int(cid_str)
        if entry.get("deleted"):
            if cid in by_id:
                deleted_cards.add(cid)
            continue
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
            continue
        for key, value in (entry.get("fields") or {}).items():
            if getattr(card, _MODEL_ATTR.get(key, key)) != value:
                _set_field(card, key, value)
                stats["fields"] += 1

        variants_ops: Mapping[str, Mapping[str, Any]] = entry.get("variants") or {}
        if not variants_ops:
            continue
        touched.add(cid)
        had_variants = bool(card.card_sets) or inserted
        sets = list(card.card_sets)
        # Deletions
        for vid, op in variants_ops.items():
            if op.get("op") != "delete":
                continue
            keys = _match_keys(op.get("match"), rules)
            before = len(sets)
            sets = [s for s in sets if s.variant_id != vid and _variant_key(s) not in keys]
            stats["variants_deleted"] += before - len(sets)
        # Edits
        for vid, op in variants_ops.items():
            if op.get("op") != "edit":
                continue
            data = op.get("data") or {}
            targets = [s for s in sets if s.variant_id == vid]
            if not targets:
                keys = _match_keys(op.get("match"), rules)
                targets = [s for s in sets if _variant_key(s) in keys]
            for variant in targets:
                changed = False
                for key, value in data.items():
                    if key == "set_code":
                        value = rules.code(value) or value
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
            if op.get("op") != "add" or vid in present:
                continue
            data = dict(op.get("data") or {})
            data["variant_id"] = vid
            variant = ApiCardSet(**data)
            mapped = rules.code(variant.set_code)
            if mapped is None:
                continue
            variant.set_code = mapped
            sets.append(variant)
            present.add(vid)
            stats["variants_added"] += 1
        card.card_sets = sets
        if had_variants and not sets:
            emptied.add(cid)

    # 3. No duplicates: one variant per id and per (code, rarity, image).
    for cid in touched:
        card = by_id.get(cid)
        if card is None or not card.card_sets:
            continue
        deduped = _dedupe(card.card_sets, preferred)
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


def _dedupe(variants: List[ApiCardSet], preferred: Set[str]) -> List[ApiCardSet]:
    if len(variants) < 2:
        return variants
    best_by_key: Dict[Tuple[str, str, str], int] = {}
    seen_ids: Dict[str, int] = {}
    keep = [True] * len(variants)
    for index, variant in enumerate(variants):
        vid = variant.variant_id
        if vid and vid in seen_ids:
            keep[index] = False
            continue
        key = _variant_key(variant)
        other = best_by_key.get(key)
        if other is None:
            best_by_key[key] = index
            if vid:
                seen_ids[vid] = index
            continue
        # Same printing twice: keep the one collections already reference.
        if vid in preferred and variants[other].variant_id not in preferred:
            keep[other] = False
            best_by_key[key] = index
            if vid:
                seen_ids[vid] = index
        else:
            keep[index] = False
    return [v for v, k in zip(variants, keep) if k]


# --------------------------------------------------------------------------- migration


def derive_overlay_from_local(local_cards: List[ApiCard], api_cards: List[ApiCard],
                              existing: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Best-effort overlay for a database edited before overlays existed.

    Derived (from comparing the local file with a fresh download):

    * cards only in the local file → custom cards with all their variants;
    * variants whose id is a random (non-derived) id → locally added variants;
    * variants whose id is the derived id of an API printing but whose code,
      rarity or image differ → edits (this is how a prefix rename or a variant
      edit looks).

    Not derived (see docs/Catalog.md): card text edits (indistinguishable from
    an upstream errata), variant and card deletions (indistinguishable from
    printings new upstream) and prefix renames as rules (they become per-variant
    edits, so cards added upstream to the old prefix later are not renamed).

    Variants that the ``existing`` overlay's set rules already explain (a rename
    made after the upgrade but before the first refresh) are not derived again.
    """
    rules = _RuleMapper((existing or {}).get("set_rules") or [])
    lang_doc = empty_language()
    api_by_id = {c.id: c for c in api_cards}
    for local in local_cards:
        api_card = api_by_id.get(local.id)
        if api_card is None:
            if not local.card_sets:
                continue
            record_custom_card(lang_doc, local)
            for variant in local.card_sets:
                if variant.variant_id:
                    record_variant_add(lang_doc, local.id, variant)
            continue
        api_default_img = api_card.card_images[0].id if api_card.card_images else None
        api_by_vid: Dict[str, ApiCardSet] = {}
        api_keys: Set[Tuple[str, str, str]] = set()
        for s in api_card.card_sets:
            image_id = s.image_id if s.image_id is not None else api_default_img
            vid = generate_variant_id(api_card.id, s.set_code, s.set_rarity, image_id)
            api_by_vid[vid] = s.model_copy(update={"image_id": image_id, "variant_id": vid})
            api_keys.add(_identity_key(s.set_code, s.set_rarity, image_id))
            mapped = rules.code(s.set_code)
            if mapped and mapped != s.set_code:
                api_keys.add(_identity_key(mapped, s.set_rarity, image_id))
        for variant in local.card_sets:
            vid = variant.variant_id
            if not vid or _variant_key(variant) in api_keys:
                continue
            original = api_by_vid.get(vid)
            if original is not None:
                record_variant_edit(lang_doc, local.id, original, variant)
            elif generate_variant_id(local.id, variant.set_code, variant.set_rarity, variant.image_id) != vid:
                record_variant_add(lang_doc, local.id, variant)
            # else: a derived id for a printing the API no longer lists; the
            # refresh keeps such variants anyway.
    _prune_language(lang_doc)
    return lang_doc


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
                  "set_renames": 0, "set_deletes": 0}
        for entry in (lang_doc.get("cards") or {}).values():
            counts["cards_with_field_edits"] += 1 if entry.get("fields") else 0
            counts["custom_cards"] += 1 if entry.get("card") is not None else 0
            counts["deleted_cards"] += 1 if entry.get("deleted") else 0
            for op in (entry.get("variants") or {}).values():
                counts[{"add": "variant_adds", "edit": "variant_edits", "delete": "variant_deletes"}[op["op"]]] += 1
        for rule in lang_doc.get("set_rules") or []:
            counts["set_renames" if rule["op"] == "rename" else "set_deletes"] += 1
        counts["migrated_at"] = lang_doc.get("migrated_at")
        out[lang] = counts
    return out
