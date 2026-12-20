"""Local, additive artwork reports. Never change an existing collection variant."""
from io import BytesIO
from pathlib import Path
import hashlib

LIMIT = 5 * 1024 * 1024


def prepare_reference(data):
    from PIL import Image, ImageOps

    if len(data) > LIMIT:
        raise ValueError("Choose a JPEG or PNG up to 5 MB.")
    with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as source:
        if source.width * source.height > 12000000 or min(source.size) < 120:
            raise ValueError("Choose a card image between 120 pixels and 12 megapixels.")
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((840, 1220))
        out = BytesIO()
        image.save(out, format="JPEG", quality=94)
        return out.getvalue()


def store_reference(data, manager):
    # Outside the eight-digit card ID range. Never overwrite another image.
    image_id = 10**10 + int.from_bytes(hashlib.sha256(data).digest()[:5], "big")
    path = Path(manager.get_local_path(image_id))
    try:
        with path.open("xb") as file:
            file.write(data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError("Reference ID collision. Choose another image.")
    return image_id


def source_card(cache, row):
    if not row or row.get("provenance") == "reference":
        return None
    for card in cache.get("en", ()):
        if card.id == row["card_id"] and any(
                (p.set_code, p.set_rarity, p.image_id, p.variant_id)
                == (row["set_code"], row["rarity"], row["image_id"], row["variant_id"])
                for p in card.card_sets or ()):
            return card
    return None


def artworks(card):
    return sorted({im.id for im in getattr(card, 'card_images', ()) or ()}
                  | {p.image_id for p in card.card_sets or () if p.image_id})


async def add_reference(service, row, image_id, *, upload=None):
    """Add an alternate catalog tuple. Leave the existing artwork selectable."""
    from src.services.image_manager import image_manager

    card = source_card(service._cards_cache, row)
    if not card:
        raise ValueError("The printing changed. Select it again.")
    if upload is not None:
        image_id = await service._run_off_loop(store_reference, upload, image_manager)
    elif image_id not in artworks(card):
        raise ValueError("Choose artwork belonging to this card.")
    await service.add_card_variant(card.id, row["set_name"], row["set_code"], row["rarity"],
                                   image_id=image_id, language="en")
    return image_id
