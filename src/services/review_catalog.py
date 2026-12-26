"""Read-only printing suggestions for a single focused scan."""

import re

from src.core import rarities
from src.core.utils import normalize_card_name
from src.services.scanner.finish_evidence import current_printings
from src.services.scanner.localized import MODERN, PRINT, language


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

    frozen = current_printings(finish, cache) if cid and cid == finish.get("card_id") else ()
    saved_codes = {p["set_code"] for p in frozen}
    rows = {}
    art = {}
    set_names = {}
    # Failed raw OCR guesses must not hide an identified card's catalog.
    # An explicit set code or a localized physical code stays binding.
    if cid and codes and not physical and not local:
        available = saved_codes | {(p.set_code or "").strip().upper()
                                   for card in cards for p in card.card_sets or ()}
        if codes.isdisjoint(available):
            codes.clear()

    def add(owner, name, code, rarity, image, variant, source, set_name=""):
        if not code or (codes and code not in codes) or rarities.is_junk(rarity) and rarity != "Unknown":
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
        if not cid and not any((p.set_code or "").strip().upper() in codes
                               for p in card.card_sets or ()):
            continue
        images = art.setdefault(card.id, set())
        images.update(img.id for img in getattr(card, "card_images", ()) or ())
        for printing in card.card_sets or ():
            if printing.image_id:
                images.add(printing.image_id)
            code = (printing.set_code or "").strip().upper()
            if getattr(printing, "set_name", ""):
                set_names.setdefault((card.id, code), printing.set_name)
            # Keep frozen tuples authoritative for their artwork. Additional
            # artwork reported since capture is a separate manual choice.
            alternate = (not local and printing.image_id and printing.variant_id
                         and any(p["set_code"] == code and p["rarity"] == printing.set_rarity and p["image_id"] for p in frozen)
                         and not any(p["set_code"] == code and p["rarity"] == printing.set_rarity
                                     and p["image_id"] == printing.image_id for p in frozen))
            if code not in saved_codes or alternate:
                add(card.id, card.name, code, printing.set_rarity or "Unknown",
                    printing.image_id, printing.variant_id, "catalog", getattr(printing, "set_name", "") or "")

    # A translated heading and a literal full code may survive even when a
    # secondary crop disagrees. Offer only comparison rows, never an English
    # variant ID or an inferred physical code. Keep legacy numbering separate.
    if (not rows and cid and cards and local and not physical and len(codes) <= 1
            and "title" in (hybrid.get("signals") or ())):
        # Show modern comparison codes only when the translated heading
        # and language agree. Never invent legacy, unmarked or special codes.
        region = next((k for k, v in MODERN.items() if v == locale and v != "EN"), None)
        if region and local.get("title_language") == locale:
            references = {}
            for card in cards:
                for p in card.card_sets or ():
                    parsed = PRINT.fullmatch((p.set_code or "").strip().upper())
                    if parsed and parsed[2] == "EN" and len(parsed[3]) == 3:
                        token = f"{parsed[1]}-{region}{parsed[3]}"
                        if not codes or token in codes:
                            references.setdefault(token, []).append((card, p))
            blocked = {p.set_code for group in groups for c in group if c.id != cid
                       for p in c.card_sets or () if p.set_code in references}
            for token, candidates in references.items():
                if token in blocked:
                    continue
                for card, p in candidates:
                    add(cid, card.name, token, p.set_rarity or "Unknown",
                        None, None, "reference", getattr(p, "set_name", "") or "")
    for row in rows.values():
        owner = row["card_id"]
        images = art.get(owner, ())
        row["display_image_id"] = row["image_id"] or (next(iter(images)) if len(images) == 1 else None)
        row["set_name"] = row["set_name"] or set_names.get((owner, row["set_code"]), "")
    suggested = finish.get("suggested") or ()
    return sorted(rows.values(), key=lambda p: (
        p["set_code"], p["rarity"] not in suggested, p["rarity"], p["card_id"],
        p["image_id"] or 0, p["variant_id"] or ""))


def review_options(item, cache):
    """Offer conflicting identities as separate, explicit manual corrections.

    Never join an observed name to a different card's saved printing. Each
    owner gets its own catalog query, using saved rows only for their owner.
    """
    rows = review_printings(item, cache)
    hybrid = item.raw_metadata.get("hybrid") or {}
    if not item.card_id or not hybrid or hybrid.get("localized"):
        return rows
    codes = {c.strip().upper() for c in [item.set_code, *(hybrid.get("codes") or ())]
             if isinstance(c, str) and c.strip()}
    if rows and not hybrid.get("conflict") and codes <= {r["set_code"] for r in rows}:
        return rows

    title = normalize_card_name(item.name)
    owners = {}
    for group in cache.values():
        for card in group:
            if (card.id == item.card_id or
                    (title and title != "unknowncard" and normalize_card_name(card.name) == title) or
                    any((s.set_code or "").strip().upper() in codes for s in card.card_sets or ())):
                owners.setdefault(card.id, card.name)
    if len(owners) < 2:
        return rows

    options = []
    for cid, name in owners.items():
        # A conflicting title may not have the same set code. Offer its
        # printings alongside the separate exact code match.
        query = item.model_copy(update={"card_id": cid, "name": name, "set_code": None,
                                        "raw_metadata": {"hybrid": dict(hybrid, codes=list(codes))}})
        for row in review_printings(query, cache):
            options.append(dict(row, manual_identity=True))
    return sorted(options, key=lambda row: row["set_code"] not in codes)


def recommended_index(item, rows):
    """Suggest one whole tuple for human review, never break ties by list order."""
    if not rows:
        return None
    hybrid = item.raw_metadata.get("hybrid") or {}
    finish = hybrid.get("finish") or {}
    codes = {c.strip().upper() for c in hybrid.get("codes") or () if isinstance(c, str) and c.strip()}
    # Preserve alternate identities for explicit correction, but a corroborated
    # foreground reading can preselect its own row for human confirmation.
    literal = hybrid.get("ranked_print")
    if any(row.get("manual_identity") for row in rows) and not (hybrid.get("catalog_print_hint") or (
            hybrid.get("ranked_print_auto") and literal and literal in codes
            and any(row["card_id"] == item.card_id and row["set_code"] == literal for row in rows))):
        return None
    hint = hybrid.get("catalog_print_hint") if not item.set_code and not hybrid.get("localized") else None
    if not codes and any(r.get("provenance") == "reference" for r in rows):
        return None
    confirmed = hybrid.get("confirmed_code") or item.set_code
    choices = hybrid.get("choices") or ()
    leading_title = normalize_card_name(choices[0]) if choices else ""

    # Never edit the set prefix or language marker. Only a three-digit
    # collector number can supply a weak O/0 hint for an identified title.
    numeric = {c[:-3] + c[-3:].replace("O", "0") for c in codes
               if re.fullmatch(r"[A-Z0-9]{2,6}-(?:EN|DE|FR|IT|SP|PT)[0-9O]{3}", c)}
    regions = {language(c) for c in codes | numeric} - {None}
    if item.language not in (None, "Unknown", "EN") or (
            item.language == "EN" and item.field_confidences.get("language", 0) > 0):
        regions.add(item.language)

    def rank(row):
        code = row["set_code"]
        owner = row["card_id"]
        similar = owner == item.card_id and code in numeric
        finish_match = (finish.get("card_id") == owner and finish.get("set_code") == code
                        and row["rarity"] in (finish.get("suggested") or ()))
        return (owner == item.card_id, code == confirmed, code in codes, similar, code == hint,
                bool(leading_title and normalize_card_name(row["name"]) == leading_title),
                finish_match)

    scores = [rank(row) for row in rows]
    best = max(scores)
    if scores.count(best) != 1:
        return None
    index = scores.index(best)
    selected = rows[index]
    if regions and regions != {selected["language_hint"]}:
        return None
    if codes and selected["set_code"] not in (codes | numeric | {confirmed, hint}):
        # A conflicting, unmatched code may indicate a different language
        # or printing. Keep the title options visible for a manual choice.
        return None
    return index


def recommended_edition(item, row):
    """Never infer Unlimited from the queue's default first_edition=False."""
    if (row and item.card_id == row["card_id"] and item.set_code == row["set_code"]
            and item.field_confidences.get("edition", 0) > 0
            and item.edition in ("1st Edition", "Unlimited")
            and item.first_edition == (item.edition == "1st Edition")):
        return item.edition
    return None
