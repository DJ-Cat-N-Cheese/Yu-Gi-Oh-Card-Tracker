"""Compact snapshots and diff-to-audit helpers for OpenYuGi's file-based data.

Persistence code calls these around each write so the audit log gets a
before/after of exactly what changed, without storing whole files.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from src.core.audit import audit, diff_mappings, flatten_document
from src.core.stack_cost import Cost, cost_fields, cost_from

_ENTRY_DEFAULTS = {
    "condition": "Near Mint",
    "language": "EN",
    "first_edition": False,
    "storage_location": None,
    "storage_position": None,
}


# --------------------------------------------------------------------------- collections


def _entry_key(card_id: Any, variant_id: Any, entry: Mapping[str, Any]) -> str:
    return "|".join(
        str(part if part is not None else "")
        for part in (
            card_id,
            variant_id,
            entry.get("condition"),
            entry.get("language"),
            "1st" if entry.get("first_edition") else "unl",
            entry.get("storage_location"),
            entry.get("storage_position"),
        )
    )


def collection_snapshot(collection: Any) -> Dict[str, Any]:
    """Return ``{"meta", "entries", "storage"}`` for a Collection model or its dumped dict."""
    if hasattr(collection, "model_dump") and not isinstance(collection, Mapping):
        return _collection_snapshot_from_model(collection)
    return _collection_snapshot_from_dict(collection or {})


def _collection_snapshot_from_model(collection: Any) -> Dict[str, Any]:
    entries = entry_rows(collection.cards)
    storage = {s.name: s.model_dump(mode="json") for s in collection.storage_definitions}
    meta = {"name": collection.name, "description": collection.description}
    return {"meta": meta, "entries": entries, "storage": storage}


def entry_rows(cards: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """The stacks of ``cards`` as flat rows, keyed by what makes a stack unique."""
    entries: Dict[str, Dict[str, Any]] = {}
    for card in cards:
        for variant in card.variants:
            for entry in variant.entries:
                row = {
                    "card_id": card.card_id,
                    "name": card.name,
                    "variant_id": variant.variant_id,
                    "set_code": variant.set_code,
                    "rarity": variant.rarity,
                    "image_id": variant.image_id,
                    "condition": entry.condition,
                    "language": entry.language,
                    "first_edition": entry.first_edition,
                    "storage_location": entry.storage_location,
                    "storage_position": entry.storage_position,
                    "quantity": entry.quantity,
                    "purchase_price": entry.purchase_price,
                    "market_value": entry.market_value,
                    "purchase_date": entry.purchase_date,
                }
                if entry.priced_quantity is not None:
                    row["priced_quantity"] = entry.priced_quantity
                if entry.scanned_at:
                    row["scanned_at"] = entry.scanned_at
                _add_entry(entries, _entry_key(card.card_id, variant.variant_id, row), row)
    return entries


def row_cost(row: Optional[Mapping[str, Any]]) -> Cost:
    """Known cost of a stack row (see ``src.core.stack_cost``)."""
    row = row or {}
    return cost_from(row.get("quantity") or 0, row.get("purchase_price"), row.get("priced_quantity"))


def set_row_cost(row: Dict[str, Any], cost: Cost) -> None:
    price, priced = cost_fields(row.get("quantity") or 0, cost)
    row["purchase_price"] = price if price is not None else (None if row.get("purchase_price") else row.get("purchase_price"))
    row.pop("priced_quantity", None)
    if priced is not None:
        row["priced_quantity"] = priced


def _collection_snapshot_from_dict(data: Mapping[str, Any]) -> Dict[str, Any]:
    # Mirrors _collection_snapshot_from_model using the models' defaults.
    from src.core.models import Collection

    return _collection_snapshot_from_model(Collection(**data))


def _add_entry(entries: Dict[str, Dict[str, Any]], key: str, row: Dict[str, Any]) -> None:
    if key in entries:
        # The same stack listed twice in a file: copies and known cost add up.
        merged = dict(entries[key])
        a, b = row_cost(merged), row_cost(row)
        merged["quantity"] = (merged.get("quantity") or 0) + (row.get("quantity") or 0)
        set_row_cost(merged, Cost(a.priced + b.priced, a.total + b.total))
        entries[key] = merged
    else:
        entries[key] = row


def _describe_entry(row: Mapping[str, Any]) -> str:
    where = f" @ {row['storage_location']}" if row.get("storage_location") else ""
    return f"{row.get('name')} ({row.get('set_code')}, {row.get('rarity')}){where}"


def _collection_card_summary(before: Mapping[str, Any], after: Mapping[str, Any], limit: int = 3) -> str:
    parts: List[str] = []
    keys = sorted(set(before) | set(after))
    for key in keys:
        old = before.get(key) or {}
        new = after.get(key) or {}
        delta = (new.get("quantity") or 0) - (old.get("quantity") or 0)
        row = new or old
        if delta:
            parts.append(f"{'+' if delta > 0 else ''}{delta} {_describe_entry(row)}")
        else:
            parts.append(f"edited {_describe_entry(row)}")
    if len(parts) > limit:
        return "; ".join(parts[:limit]) + f"; and {len(parts) - limit} more"
    return "; ".join(parts)


def record_collection_change(
    filename: str,
    old: Optional[Dict[str, Any]],
    new: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Record create/update/delete of a collection plus its storage definitions."""
    written: List[Dict[str, Any]] = []
    empty = {"meta": {}, "entries": {}, "storage": {}}
    old_s = old or empty
    new_s = new or empty

    def _rec(*args, **kwargs):
        entry = audit.record(*args, **kwargs)
        if entry:
            written.append(entry)

    with audit.batch():
        name = (new_s["meta"] or old_s["meta"]).get("name") or filename
        if old is None or new is None:
            before_entries, after_entries, stats = diff_mappings(old_s["entries"], new_s["entries"])
            totals = {
                "entries": len((new_s if new is not None else old_s)["entries"]),
                "quantity": sum((r.get("quantity") or 0) for r in (new_s if new is not None else old_s)["entries"].values()),
            }
            if old is None:
                full = _full_collection(new_s) if stats["truncated"] else None
                _rec("collection", filename, "create", before=None,
                     after={"meta": new_s["meta"], "cards": after_entries, "storage": sorted(new_s["storage"])},
                     summary=f"Created collection {name}",
                     metadata={"stats": stats, "totals": totals},
                     full_diff={"before": None, "after": full} if full else None)
            else:
                # A delete always keeps everything needed to rebuild the collection.
                _rec("collection", filename, "delete",
                     before={"meta": old_s["meta"], "cards": before_entries, "storage": sorted(old_s["storage"])},
                     after=None, summary=f"Deleted collection {name}",
                     metadata={"stats": stats, "totals": totals},
                     full_diff={"before": _full_collection(old_s), "after": None})
            return written

        meta_before, meta_after, _ = diff_mappings(old_s["meta"], new_s["meta"])
        if meta_before or meta_after:
            action = "rename" if "name" in meta_before and meta_before.get("name") != meta_after.get("name") else "update"
            _rec("collection", filename, action, before=meta_before, after=meta_after,
                 summary=f"Updated collection details of {name}")

        sb, sa, _ = diff_mappings(old_s["storage"], new_s["storage"])
        for storage_name in sorted(set(sb) | set(sa)):
            if storage_name not in sb:
                action, verb = "create", "Added"
            elif storage_name not in sa:
                action, verb = "delete", "Removed"
            else:
                action, verb = "update", "Updated"
            _rec("storage", f"{filename}/{storage_name}", action,
                 before=sb.get(storage_name), after=sa.get(storage_name),
                 summary=f"{verb} storage {storage_name} in {name}")

        eb, ea, stats = diff_mappings(old_s["entries"], new_s["entries"])
        if eb or ea:
            delta = sum((r.get("quantity") or 0) for r in new_s["entries"].values()) - sum(
                (r.get("quantity") or 0) for r in old_s["entries"].values()
            )
            action = "update"
            if _is_pure_move(eb, ea):
                action = "move"
            full = None
            if stats["truncated"]:
                fb, fa, _ = diff_mappings(old_s["entries"], new_s["entries"], max_items=UNLIMITED)
                full = {"before": {"cards": fb}, "after": {"cards": fa}}
            _rec("collection", filename, action, before={"cards": eb}, after={"cards": ea},
                 summary=f"{name}: {_collection_card_summary(eb, ea)}",
                 metadata={"stats": stats, "quantity_delta": delta}, full_diff=full)
    return written


UNLIMITED = 1 << 62


def _full_collection(snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    return {"meta": snapshot["meta"], "cards": snapshot["entries"], "storage": snapshot["storage"]}


def collection_from_full(full: Mapping[str, Any]) -> Any:
    """Rebuild a Collection from a full snapshot stored with a history entry."""
    from src.core.models import (
        Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition,
    )

    cards: Dict[Any, CollectionCard] = {}
    variants: Dict[Any, CollectionVariant] = {}
    for row in full.get("cards", {}).values():
        card = cards.get(row["card_id"])
        if card is None:
            card = cards[row["card_id"]] = CollectionCard(card_id=row["card_id"], name=row["name"], variants=[])
        vkey = (row["card_id"], row["variant_id"])
        variant = variants.get(vkey)
        if variant is None:
            variant = variants[vkey] = CollectionVariant(
                variant_id=row["variant_id"], set_code=row["set_code"], rarity=row["rarity"],
                image_id=row.get("image_id"), entries=[],
            )
            card.variants.append(variant)
        variant.entries.append(CollectionEntry(**{
            k: row[k] for k in ("condition", "language", "first_edition", "storage_location", "storage_position",
                                "quantity", "purchase_price", "priced_quantity", "market_value", "purchase_date", "scanned_at") if k in row
        }))
    meta = full.get("meta") or {}
    return Collection(
        name=meta.get("name") or "Restored",
        description=meta.get("description") or "",
        cards=list(cards.values()),
        storage_definitions=[StorageDefinition(**d) for d in (full.get("storage") or {}).values()],
    )


def _is_pure_move(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """True when the change only relocates copies between storage spots."""
    if not before or not after:
        return False

    def _by_identity(rows: Mapping[str, Any]) -> Counter:
        counter: Counter = Counter()
        for row in rows.values():
            counter[(row.get("card_id"), row.get("variant_id"), row.get("condition"),
                     row.get("language"), row.get("first_edition"))] += row.get("quantity") or 0
        return counter

    old_locations = {(r.get("storage_location"), r.get("storage_position")) for r in before.values()}
    new_locations = {(r.get("storage_location"), r.get("storage_position")) for r in after.values()}
    return _by_identity(before) == _by_identity(after) and old_locations != new_locations


# --------------------------------------------------------------------------- decks


def read_ydk_sections(filepath: str) -> Optional[Dict[str, List[int]]]:
    """Parse a .ydk file into ``{"main", "extra", "side"}`` id lists (None if missing)."""
    if not os.path.exists(filepath):
        return None
    sections: Dict[str, List[int]] = {"main": [], "extra": [], "side": []}
    current = "main"
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                lowered = line.lower()
                if line.startswith("#") or line.startswith("!"):
                    if "extra" in lowered:
                        current = "extra"
                    elif "side" in lowered:
                        current = "side"
                    elif "main" in lowered:
                        current = "main"
                    continue
                if line.isdigit():
                    sections[current].append(int(line))
    except OSError:
        return None
    return sections


def deck_sections(deck: Any) -> Dict[str, List[int]]:
    return {"main": list(deck.main), "extra": list(deck.extra), "side": list(deck.side)}


def _deck_delta_summary(before: Optional[Mapping[str, List[int]]], after: Mapping[str, List[int]]) -> str:
    parts = []
    for section in ("main", "extra", "side"):
        old = Counter((before or {}).get(section, []))
        new = Counter(after.get(section, []))
        added = sum((new - old).values())
        removed = sum((old - new).values())
        if added or removed:
            parts.append(f"{section} +{added}/-{removed}")
    return ", ".join(parts) or "no card changes"


def record_deck_save(deck_id: str, before: Optional[Dict[str, List[int]]], after: Dict[str, List[int]],
                     *, action: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if before == after:
        return None
    resolved = action or ("create" if before is None else "update")
    verb = {"create": "Created", "import": "Imported"}.get(resolved, "Saved")
    return audit.record("deck", deck_id, resolved, before=before, after=after,
                        summary=f"{verb} deck {deck_id} ({_deck_delta_summary(before, after)})")


def deck_entity_id(group: str, filename: str) -> str:
    return f"{group}/{filename}"


# --------------------------------------------------------------------------- generic documents


def read_json_document(path: str) -> Any:
    """Read a JSON file for a before-image; ``None`` if missing or unreadable."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
        try:
            import orjson  # type: ignore[import-not-found]

            return orjson.loads(raw)
        except ImportError:
            return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def record_document_change(
    entity_type: str,
    entity_id: str,
    before_doc: Any,
    after_doc: Any,
    *,
    depth: int = 2,
    summary: Optional[str] = None,
    action: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Record what changed between two JSON documents, flattened to ``depth`` levels."""
    before_flat = flatten_document(before_doc, depth) if before_doc is not None else {}
    after_flat = flatten_document(after_doc, depth) if after_doc is not None else {}
    changed_before, changed_after, stats = diff_mappings(before_flat, after_flat)
    if not changed_before and not changed_after:
        return None
    resolved = action or ("create" if before_doc is None else "delete" if after_doc is None else "update")
    full = None
    if stats["truncated"] or resolved == "delete":
        fb, fa, _ = diff_mappings(before_flat, after_flat, max_items=UNLIMITED)
        full = {"before": fb or None, "after": fa or None}
    if summary is None:
        changed_keys = sorted(set(changed_before) | set(changed_after))
        shown = ", ".join(changed_keys[:3]) + (f" and {len(changed_keys) - 3} more" if len(changed_keys) > 3 else "")
        summary = f"{resolved.capitalize()} {entity_type} {entity_id}: {shown}"
    meta = {"stats": stats}
    if metadata:
        meta.update(metadata)
    return audit.record(entity_type, entity_id, resolved, before=changed_before or None,
                        after=changed_after or None, summary=summary, metadata=meta, full_diff=full)


# --------------------------------------------------------------------------- catalog

PER_CARD_ENTRY_LIMIT = 20
CATALOG_DETAIL_LIMIT = 50
CATALOG_ID_LIMIT = 2000
PRICE_ID_LIMIT = 200


def _cards_by_id(raw_cards: Optional[Iterable[Mapping[str, Any]]]) -> Dict[str, Mapping[str, Any]]:
    out: Dict[str, Mapping[str, Any]] = {}
    for card in raw_cards or []:
        if isinstance(card, Mapping) and "id" in card:
            out[str(card["id"])] = card
    return out


# Price fields change on every refresh; prices have their own history, so the
# catalog history only counts these changes (and lists the card ids).
CARD_PRICE_FIELDS = frozenset({"card_prices"})
VARIANT_PRICE_FIELDS = frozenset({"set_price"})


def _variant_map(card: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    out: Dict[str, Mapping[str, Any]] = {}
    for index, variant in enumerate(card.get("card_sets") or []):
        if not isinstance(variant, Mapping):
            continue
        key = variant.get("variant_id") or "|".join(
            str(variant.get(k) or "") for k in ("set_code", "set_rarity", "card_image_id")
        ) or f"#{index}"
        out.setdefault(str(key), variant)
    return out


def _variant_label(variant: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: variant.get(k) for k in ("set_code", "set_rarity", "card_image_id")}


def compact_card_diff(old: Mapping[str, Any], new: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], bool]:
    """Field-level diff of one card record.

    Returns ``(before, after, price_changed)``: changed card fields, and under
    ``card_sets`` the added, removed and changed variants keyed by variant id
    (changed variants list only their changed fields). Price fields are left
    out and reported through ``price_changed``.
    """
    before: Dict[str, Any] = {}
    after: Dict[str, Any] = {}
    price_changed = False
    for key in sorted(set(old) | set(new)):
        if key == "card_sets":
            continue
        if old.get(key) == new.get(key) and (key in old) == (key in new):
            continue
        if key in CARD_PRICE_FIELDS:
            price_changed = True
            continue
        if key in old:
            before[key] = old.get(key)
        if key in new:
            after[key] = new.get(key)
    old_v = _variant_map(old)
    new_v = _variant_map(new)
    vb: Dict[str, Any] = {}
    va: Dict[str, Any] = {}
    for vid in sorted(set(old_v) | set(new_v)):
        ov, nv = old_v.get(vid), new_v.get(vid)
        if ov == nv:
            continue
        if ov is None:
            va[vid] = dict(nv)
            continue
        if nv is None:
            vb[vid] = dict(ov)
            continue
        fb = {}
        fa = {}
        for key in sorted(set(ov) | set(nv)):
            if ov.get(key) == nv.get(key):
                continue
            if key in VARIANT_PRICE_FIELDS:
                price_changed = True
                continue
            fb[key] = ov.get(key)
            fa[key] = nv.get(key)
        if fb or fa:
            vb[vid] = {**_variant_label(ov), **fb}
            va[vid] = {**_variant_label(nv), **fa}
    if vb or va:
        before["card_sets"] = vb
        after["card_sets"] = va
    return before, after, price_changed


def _without_prices(card: Mapping[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in card.items() if k not in CARD_PRICE_FIELDS}
    if isinstance(out.get("card_sets"), list):
        out["card_sets"] = [
            {k: v for k, v in s.items() if k not in VARIANT_PRICE_FIELDS} if isinstance(s, Mapping) else s
            for s in out["card_sets"]
        ]
    return out


def record_catalog_change(language: str, before_raw: Any, after_raw: Any) -> List[Dict[str, Any]]:
    """Record catalog (card database) changes: one entry per card for small edits,
    one summarising entry for bulk changes such as a database refresh.

    Bulk entries keep a compact diff in their blob (changed fields, added,
    removed and changed variants; removed cards in full) instead of whole card
    records. Price-only changes are counted, not stored (see #574 for price history).
    """
    before = _cards_by_id(before_raw)
    after = _cards_by_id(after_raw)
    added = [cid for cid in after if cid not in before]
    removed = [cid for cid in before if cid not in after]
    candidates = [cid for cid in after if cid in before and before[cid] != after[cid]]

    diffs: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    price_only: List[str] = []
    price_changed_ids: List[str] = []
    for cid in candidates:
        fb, fa, price_changed = compact_card_diff(before[cid], after[cid])
        if price_changed:
            price_changed_ids.append(cid)
        if fb or fa:
            diffs[cid] = (fb, fa)
        else:
            price_only.append(cid)
    changed = list(diffs)
    total = len(added) + len(removed) + len(changed)
    if not total and not price_only:
        return []

    written: List[Dict[str, Any]] = []
    with audit.batch():
        if total <= PER_CARD_ENTRY_LIMIT and len(price_only) <= PER_CARD_ENTRY_LIMIT:
            for cid in changed:
                fb, fa = diffs[cid]
                name = after[cid].get("name")
                entry = audit.record("card", cid, "update", before=fb, after=fa,
                                     summary=f"Edited card {name}: {', '.join(sorted(set(fb) | set(fa)))}",
                                     metadata={"language": language})
                if entry:
                    written.append(entry)
            for cid in price_only:
                entry = audit.record("card", cid, "update", before=None, after=None,
                                     summary=f"Updated prices of card {after[cid].get('name')}",
                                     metadata={"language": language, "price_only": True})
                if entry:
                    written.append(entry)
            for cid in added:
                entry = audit.record("card", cid, "create", before=None, after=_without_prices(after[cid]),
                                     summary=f"Added card {after[cid].get('name')}", metadata={"language": language})
                if entry:
                    written.append(entry)
            for cid in removed:
                entry = audit.record("card", cid, "delete", before=dict(before[cid]), after=None,
                                     summary=f"Removed card {before[cid].get('name')}", metadata={"language": language})
                if entry:
                    written.append(entry)
            return written

        detail_before: Dict[str, Any] = {}
        detail_after: Dict[str, Any] = {}
        for cid in (changed + added + removed)[:CATALOG_DETAIL_LIMIT]:
            if cid in diffs:
                detail_before[cid], detail_after[cid] = diffs[cid]
            elif cid in after:
                detail_after[cid] = {"name": after[cid].get("name")}
            else:
                detail_before[cid] = {"name": before[cid].get("name")}
        variant_counts = {"added": 0, "removed": 0, "changed": 0}
        for fb, fa in diffs.values():
            vb, va = fb.get("card_sets") or {}, fa.get("card_sets") or {}
            variant_counts["added"] += len(set(va) - set(vb))
            variant_counts["removed"] += len(set(vb) - set(va))
            variant_counts["changed"] += len(set(va) & set(vb))
        is_create = before_raw is None
        full_diff = None
        if not is_create:
            # Removed cards are kept whole so they can be restored; added cards
            # without prices; changed cards as field-level diffs.
            full_before = {cid: diffs[cid][0] for cid in changed}
            full_before.update({cid: dict(before[cid]) for cid in removed})
            full_after = {cid: diffs[cid][1] for cid in changed}
            full_after.update({cid: _without_prices(after[cid]) for cid in added})
            full_diff = {"before": full_before or None, "after": full_after or None}
        entry = audit.record(
            "catalog", f"card_db/{language}", "create" if is_create else "bulk_update",
            before=detail_before, after=detail_after,
            summary=(f"Catalog ({language}): {len(changed)} changed, {len(added)} added, {len(removed)} removed"
                     + (f", prices of {len(price_changed_ids)} cards updated" if price_changed_ids else "")),
            metadata={
                "stats": {"changed": len(changed), "added": len(added), "removed": len(removed),
                          "price_only": len(price_only), "price_changed": len(price_changed_ids),
                          "variants": variant_counts,
                          "truncated": int(total > CATALOG_DETAIL_LIMIT)},
                "changed_ids": changed[:CATALOG_ID_LIMIT],
                "added_ids": added[:CATALOG_ID_LIMIT],
                "removed_ids": removed[:CATALOG_ID_LIMIT],
                "price_changed_ids": price_changed_ids[:PRICE_ID_LIMIT],
            },
            full_diff=full_diff,
        )
        if entry:
            written.append(entry)
    return written


def record_set_list_change(before: Any, after: Any) -> List[Dict[str, Any]]:
    """Record ``sets.json`` changes: per set for small edits, one entry otherwise."""
    before_map = before if isinstance(before, Mapping) else {}
    after_map = after if isinstance(after, Mapping) else {}
    codes = sorted(c for c in set(before_map) | set(after_map) if before_map.get(c) != after_map.get(c))
    if not codes:
        return []
    written: List[Dict[str, Any]] = []
    with audit.batch():
        if len(codes) <= PER_CARD_ENTRY_LIMIT:
            for code in codes:
                old, new = before_map.get(code), after_map.get(code)
                name = (new or old or {}).get("name") if isinstance(new or old, Mapping) else None
                entry = record_document_change(
                    "catalog_set", code, old, new, depth=1,
                    summary=f"{'Added' if old is None else 'Removed' if new is None else 'Updated'} set {code}"
                            + (f" ({name})" if name else ""),
                )
                if entry:
                    written.append(entry)
        else:
            entry = record_document_change(
                "catalog_sets", "sets", before_map if before is not None else None, after_map, depth=1,
                summary=f"Set list: {len(codes)} sets changed",
                action="bulk_update" if before is not None else "create",
            )
            if entry:
                written.append(entry)
    return written
