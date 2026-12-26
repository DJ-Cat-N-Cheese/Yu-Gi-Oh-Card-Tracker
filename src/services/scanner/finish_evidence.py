"""Which rarities the catalog has for a printing, for the questions about scanned cards."""

from src.core import rarities


def concrete_rarity(label):
    """Whether it can be printed on a card: neither a placeholder nor a slip of a source such as ``2``."""
    return str(label or "").strip().lower() not in {"", "unknown", "none", "?", "tbd", "new"} and not rarities.is_junk(label)


def catalog_rows(cache, cid, code):
    """Match the actual card and language-specific code across loaded catalogs."""
    return {(card.id, variant.set_rarity, variant.image_id, variant.variant_id)
            for cards in list(cache.values()) for card in cards if card.id == cid
            for variant in card.card_sets or () if variant.set_code.strip().upper() == code}


def current_printings(finish, cache):
    """Fill saved placeholders only for an unchanged, unambiguous variant and artwork.

    Never mutate the saved evidence or reinterpret a concrete finish.
    """
    cid = finish.get("card_id")
    rows = []
    for row in finish.get("printings", ()):
        image, variant = row.get("image_id"), row.get("variant_id")
        if cid and image and variant and not concrete_rarity(row.get("rarity")):
            matches = {rarity for _, rarity, art, vid in catalog_rows(cache, cid, row["set_code"])
                       if (art, vid) == (image, variant) and concrete_rarity(rarity)}
            if len(matches) == 1:
                row = dict(row, rarity=next(iter(matches)))
        rows.append(row)
    return rows


def for_code(finish, cid, code):
    """Project a stored surface observation only onto the explicit exact printing group."""
    if not finish or finish["card_id"] != cid or not code:
        return None
    if finish["set_code"]:
        return finish if finish["set_code"] == code else None
    rows = [row for row in finish["printings"] if row["set_code"] == code]
    labels = {row["rarity"] for row in rows if concrete_rarity(row["rarity"])}
    if len(labels) < 2 or not all(concrete_rarity(row["rarity"]) for row in rows):
        return None
    hint = finish["surface"]
    return dict(card_id=cid, set_code=code, printings=rows, reason=hint["reason"],
                signals=hint["signals"], suggested=[r for r in hint["suggested"] if r in labels])
