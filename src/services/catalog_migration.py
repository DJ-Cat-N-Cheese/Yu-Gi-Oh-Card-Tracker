"""One-time migration of a card database edited before the catalog overlay existed.

The downloaded card database used to be edited in place. To keep those edits
across refreshes they must be moved into the overlay. Per language, the
migration compares the local ``card_db*.json`` with a fresh upstream download
and records every difference as an overlay operation:

* cards only in the local file -> custom cards (with their variants);
* card fields that differ -> field edits (marked for review: they may be
  upstream errata rather than local edits);
* variants with a random id -> added variants;
* variants whose id is the derived id of an upstream printing but whose code,
  rarity or image differ -> variant edits (prefix renames look like this);
* upstream printings or cards missing locally -> **possible deletions**, listed
  in the report only (decision D2). A missing printing is usually just newer
  than the local download, so nothing is hidden automatically; the owner
  applies, dismisses or undoes them (``YugiohService.resolve_possible_deletions``).

Before writing anything it keeps a one-time copy of the local file under
``data/db/pre_overlay/`` and writes a report there. See docs/Catalog.md.
"""

from __future__ import annotations

import json
import html
import os
import shutil
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from src.core.models import ApiCard, ApiCardSet
from src.core.utils import generate_variant_id
from src.services import catalog_overlay as co

REPORT_SCHEMA_VERSION = 2
DELETION_STATES = ("pending", "applied", "dismissed")
PRE_OVERLAY_DIRNAME = "pre_overlay"


def pre_overlay_dir(db_dir: str) -> str:
    return os.path.join(db_dir, PRE_OVERLAY_DIRNAME)


def report_path(db_dir: str, language: str) -> str:
    return os.path.join(pre_overlay_dir(db_dir), f"migration_report_{language}.json")


def keep_pre_migration_copy(db_file: str, db_dir: str) -> Optional[str]:
    """Copy ``db_file`` to ``pre_overlay/`` once (never overwritten). Returns the copy's path."""
    if not os.path.exists(db_file):
        return None
    target_dir = pre_overlay_dir(db_dir)
    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, os.path.basename(db_file))
    if not os.path.exists(target):
        tmp = target + ".tmp"
        shutil.copy2(db_file, tmp)
        os.replace(tmp, target)
    return target


# Link marker names older databases used, and the names upstream uses now.
_LINK_MARKERS = {"top-center": "top", "bottom-center": "bottom", "middle-left": "left", "middle-right": "right"}


def _normalized(field: str, value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(html.unescape(value).split())
    if field == "linkmarkers" and isinstance(value, list):
        return sorted(_LINK_MARKERS.get(str(v).strip().lower(), str(v).strip().lower()) for v in value)
    return value


def _absent(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _set_date(code: str, set_dates: Mapping[str, Optional[str]]) -> Optional[str]:
    date = set_dates.get(code.split("-", 1)[0])
    return date if isinstance(date, str) and date else None


def _normalized_upstream(card: ApiCard) -> List[ApiCardSet]:
    default_img = card.card_images[0].id if card.card_images else None
    out = []
    for s in card.card_sets:
        image_id = s.image_id if s.image_id is not None else default_img
        out.append(s.model_copy(update={
            "image_id": image_id,
            "variant_id": generate_variant_id(card.id, s.set_code, s.set_rarity, image_id),
        }))
    return out


def _variant_row(card: ApiCard, variant: ApiCardSet, **extra: Any) -> Dict[str, Any]:
    return {"card_id": card.id, "name": card.name, "variant_id": variant.variant_id,
            "set_code": variant.set_code, "set_rarity": variant.set_rarity,
            "card_image_id": variant.image_id, **extra}


def _printing(variant: ApiCardSet, set_dates: Mapping[str, Optional[str]]) -> Dict[str, Any]:
    return {"variant_id": variant.variant_id, "set_name": variant.set_name, "set_code": variant.set_code,
            "set_rarity": variant.set_rarity, "set_rarity_code": variant.set_rarity_code,
            "card_image_id": variant.image_id, "set_date": _set_date(variant.set_code, set_dates)}


def printing_variant(printing: Mapping[str, Any]) -> ApiCardSet:
    """The ``ApiCardSet`` a possible-deletion row describes."""
    return ApiCardSet(set_name=printing.get("set_name") or "", set_code=printing["set_code"],
                      set_rarity=printing["set_rarity"], set_rarity_code=printing.get("set_rarity_code"),
                      image_id=printing.get("card_image_id"), variant_id=printing["variant_id"])


def derive(local_cards: List[ApiCard], upstream_cards: List[ApiCard],
           set_dates: Mapping[str, Optional[str]],
           existing: Optional[Mapping[str, Any]] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Return ``(derived language overlay, report items)`` for one language."""
    rules = co._RuleMapper((existing or {}).get("set_rules") or [])
    lang_doc = co.empty_language()
    items: Dict[str, List[Dict[str, Any]]] = {
        "custom_cards": [], "field_edits": [], "variant_adds": [], "variant_edits": [],
        "possible_deletions": [], "missing_locally": [],
    }
    cleared: Dict[str, Any] = {}
    known = [_set_date(s.set_code, set_dates) for c in local_cards for s in c.card_sets if s.set_code]
    known = [d for d in known if d]
    local_latest = max(known) if known else None
    possible = items["possible_deletions"]

    upstream_by_id = {c.id: c for c in upstream_cards}
    local_ids = set()
    for local in local_cards:
        local_ids.add(local.id)
        upstream = upstream_by_id.get(local.id)
        if upstream is None:
            if not local.card_sets:
                continue
            co.record_custom_card(lang_doc, local)
            for variant in local.card_sets:
                if variant.variant_id:
                    co.record_variant_add(lang_doc, local.id, variant)
            items["custom_cards"].append({"card_id": local.id, "name": local.name,
                                          "variants": len(local.card_sets)})
            continue

        local_dump = local.model_dump(mode="json", by_alias=True)
        upstream_dump = upstream.model_dump(mode="json", by_alias=True)
        # A value missing locally (null, empty) is absence, not an edit (#620 R1-01); values
        # equal after normalising (whitespace, HTML entities, old link marker names) are
        # the same value (R2-01).
        changed = {}
        for k in co.EDITABLE_CARD_FIELDS:
            mine, theirs = local_dump.get(k), upstream_dump.get(k)
            if _absent(mine):
                if mine is not None and not _absent(theirs):
                    cleared[k] = {"local": mine, "upstream": theirs}
                continue
            if _normalized(k, mine) != _normalized(k, theirs):
                changed[k] = mine
        if cleared:
            # Emptied locally, maybe on purpose: not kept, listed so the owner can see it (R2-02).
            items["missing_locally"].append({"card_id": local.id, "name": local.name, "fields": dict(cleared)})
            cleared.clear()
        if changed:
            co.record_card_fields(lang_doc, local.id, changed)
            items["field_edits"].append({
                "card_id": local.id, "name": local.name, "review": True,
                "fields": {k: {"local": changed[k], "upstream": upstream_dump.get(k)} for k in changed},
            })

        normalized = _normalized_upstream(upstream)
        upstream_by_vid = {s.variant_id: s for s in normalized}
        upstream_keys = set()
        for s in normalized:
            upstream_keys.add(co._variant_key(s))
            mapped = rules.code(s.set_code)
            if mapped and mapped != s.set_code:
                upstream_keys.add(co._identity_key(mapped, s.set_rarity, s.image_id))
        local_vids = {s.variant_id for s in local.card_sets if s.variant_id}
        # A local printing without an art id shows the card's default art (as a refresh
        # merges it), so it matches the upstream printing with that art (#620 R1-02).
        # Any other art id is kept as it is: art versions are real local data.
        default_art = local.card_images[0].id if local.card_images else (
            upstream.card_images[0].id if upstream.card_images else None)

        def key_of(variant: ApiCardSet) -> Tuple[str, str, str]:
            image_id = variant.image_id if variant.image_id is not None else default_art
            return co._identity_key(variant.set_code, variant.set_rarity, image_id, variant.set_name)

        local_keys = {key_of(s) for s in local.card_sets}

        for variant in local.card_sets:
            vid = variant.variant_id
            if not vid or key_of(variant) in upstream_keys:
                continue
            original = upstream_by_vid.get(vid)
            if original is not None:
                co.record_variant_edit(lang_doc, local.id, original, variant)
                items["variant_edits"].append(_variant_row(local, variant, original={
                    "set_code": original.set_code, "set_rarity": original.set_rarity,
                    "card_image_id": original.image_id}))
            elif generate_variant_id(local.id, variant.set_code, variant.set_rarity, variant.image_id) != vid:
                co.record_variant_add(lang_doc, local.id, variant)
                items["variant_adds"].append(_variant_row(local, variant))

        for s in normalized:
            if s.variant_id in local_vids or co._variant_key(s) in local_keys:
                continue
            mapped = rules.code(s.set_code)
            if mapped and co._identity_key(mapped, s.set_rarity, s.image_id) in local_keys:
                continue
            possible.append({"id": f"v:{local.id}:{s.variant_id}", "kind": "variant", "card_id": local.id,
                             "name": local.name, "state": "pending",
                             "reason": "Printing in the upstream database but not in the local file",
                             **_printing(s, set_dates)})

    for upstream in upstream_cards:
        if upstream.id in local_ids:
            continue
        normalized = _normalized_upstream(upstream)
        if not normalized:
            continue
        printings = [_printing(s, set_dates) for s in normalized]
        # The card record lets an undo put the card back at once.
        possible.append({"id": f"c:{upstream.id}", "kind": "card", "card_id": upstream.id,
                         "name": upstream.name, "state": "pending",
                         "reason": "Card in the upstream database but not in the local file",
                         "set_dates": sorted({p["set_date"] for p in printings if p["set_date"]}),
                         "printings": printings, "card": co.card_dump_without_sets(upstream)})
    co._prune_language(lang_doc)
    return lang_doc, {"local_latest_set_date": local_latest, "items": items}


def build_report(language: str, derived_items: Mapping[str, Any], *, local_count: int, upstream_count: int,
                 copy_path: Optional[str], db_dir: str, merged_ops: int) -> Dict[str, Any]:
    items = derived_items["items"]
    counts = {kind: len(rows) for kind, rows in items.items()}
    review = counts["field_edits"] + counts["possible_deletions"]
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "language": language,
        "created_at": co.utc_now(),
        "local_cards": local_count,
        "upstream_cards": upstream_count,
        "local_latest_set_date": derived_items.get("local_latest_set_date"),
        "pre_migration_copy": os.path.relpath(copy_path, os.path.dirname(db_dir)) if copy_path else None,
        "overlay_operations_added": merged_ops,
        "counts": counts,
        "needs_review": review,
        "items": items,
    }


def write_report(path: str, report: Mapping[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def read_report(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def possible_deletions(report: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return list(((report or {}).get("items") or {}).get("possible_deletions") or [])


KEPT_KINDS = ("field_edits", "custom_cards", "variant_adds", "variant_edits", "missing_locally", "variant_deletes", "card_deletes")


def kept_edits(report: Optional[Mapping[str, Any]], lang_doc: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The rows of the report for people, without the possible deletions. ``is_kept``: the own values still hold."""
    cards = (lang_doc or {}).get("cards") or {}
    rows = []
    for kind in KEPT_KINDS:
        for row in ((report or {}).get("items") or {}).get(kind) or []:
            now = (cards.get(str(row["card_id"])) or {}).get("fields") or {}
            fields = [{"field": key, "mine": value.get("local"), "source": value.get("upstream")}
                      for key, value in (row.get("fields") or {}).items()]
            rows.append({"kind": kind, "card_id": row["card_id"], "name": row.get("name"), "set_code": row.get("set_code"),
                         "set_rarity": row.get("set_rarity"), "fields": fields,
                         "is_kept": kind != "field_edits" or any(one["field"] in now for one in fields)})
    return rows


def pending_review(report: Optional[Mapping[str, Any]], lang_doc: Mapping[str, Any]) -> Dict[str, int]:
    """Items still to review: kept text edits that are still in the overlay, and possible
    deletions neither applied nor dismissed."""
    if not report:
        return {"field_edits": 0, "possible_deletions": 0, "total": 0}
    cards = lang_doc.get("cards") or {}
    fields = 0
    for row in (report.get("items") or {}).get("field_edits") or []:
        kept = (cards.get(str(row.get("card_id"))) or {}).get("fields") or {}
        if any(key in kept for key in row.get("fields") or {}):
            fields += 1
    deletions = sum(1 for row in possible_deletions(report) if row.get("state", "pending") == "pending")
    return {"field_edits": fields, "possible_deletions": deletions, "total": fields + deletions}
