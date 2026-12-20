"""Read-only printing suggestions for a single focused scan."""

from src.core.utils import normalize_card_name
from src.services.scanner.localized import language


def review_printings(item, cache):
    """Match exact physical codes or list the identified card's loaded printings.

    A catalog's UI language is no indication of the physical print language.
    Keep the scanner's saved tuples together, just as _check_finish_choice does.
    """
    hybrid = item.raw_metadata.get("hybrid") or {}
    local = hybrid.get("localized") or {}
    finish = hybrid.get("finish") or {}
    physical = local.get("physical_code") or item.set_code
    codes = {code.strip().upper() for code in ([physical] if physical else hybrid.get("codes") or [])
             if isinstance(code, str) and code.strip()}
    locale = local.get("language")
    if not locale or locale == "Unknown":
        locale = local.get("title_language") or item.language
    if local and not codes and locale in (None, "Unknown", "EN"):
        # Unresolved localization must never fall back to English title rows.
        return []
    groups = list(cache.values())
    cid = item.card_id
    key = normalize_card_name(item.name)
    if key == "unknowncard":
        key = ""
    if not cid and not key and not codes:
        return []

    # Use a cheap ID lookup on the common path. Check title-only scans
    # and disagreements against exact aliases across loaded languages.
    cards = [c for group in groups for c in group if c.id == cid] if cid else []
    if key and not any(normalize_card_name(c.name) == key for c in cards):
        owners = {c.id for group in groups for c in group if normalize_card_name(c.name) == key}
        if cid and owners and cid not in owners:
            return []
        if not cid and owners:
            if len(owners) != 1:
                return []
            cid = owners.pop()
            cards = [c for group in groups for c in group if c.id == cid]
    if not cid and not codes:
        return []

    frozen = finish.get("printings", ()) if cid and cid == finish.get("card_id") else ()
    saved_codes = {p["set_code"] for p in frozen}
    rows = {}

    def add(owner, name, code, rarity, image, variant, source, set_name=""):
        if not code or (codes and code not in codes):
            return
        hint = language(code)
        if locale and locale not in ("EN", "Unknown") and hint != locale:
            return
        key = owner, code, rarity, image, variant
        rows.setdefault(key, dict(card_id=owner, name=name, set_code=code, set_name=set_name,
                                  rarity=rarity, image_id=image, variant_id=variant,
                                  language_hint=hint, provenance=source))

    for row in frozen:
        code = row["set_code"]
        comparison = local.get("reference_code") not in (None, code)
        add(cid, cards[0].name if cards else item.name, code, row["rarity"], row["image_id"],
            None if comparison else row["variant_id"], "reference" if comparison else "saved")

    candidates = cards if cid else (c for group in groups for c in group)
    for card in candidates:
        for printing in card.card_sets or ():
            code = (printing.set_code or "").strip().upper()
            if code not in saved_codes:
                add(card.id, card.name, code, printing.set_rarity or "Unknown",
                    printing.image_id, printing.variant_id, "catalog", getattr(printing, "set_name", "") or "")

    suggested = finish.get("suggested") or ()
    return sorted(rows.values(), key=lambda p: (
        p["set_code"], p["rarity"] not in suggested, p["rarity"], p["card_id"],
        p["image_id"] or 0, p["variant_id"] or ""))
