"""Fictional data for the browser tests: catalog, prices, pictures and one collection.

``DEMO_CARDS`` in the environment sets the size of the catalog; the speed measurement uses the size of the real one.
"""

import json
import random
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw

FIRST = ("Azure", "Amber", "Silent", "Crimson", "Hollow", "Emerald", "Frozen", "Gilded", "Ashen", "Velvet", "Iron", "Lunar")
SECOND = ("Dragon", "Knight", "Wizard", "Golem", "Serpent", "Falcon", "Guardian", "Oracle", "Beast", "Spirit")
LONG_NAME = "The Forgotten Sky Temple Archfiend-Synchro-Fusion-Pendulum-Dragon Summoned by the Unbreakable Lantern Spirit"
RARITIES = ("Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare", "Starlight Rare")
SETS = [{"set_name": f"Demo Set {number}", "set_code": f"DS{number:02}", "num_of_cards": 100, "tcg_date": f"20{number:02}-03-0{number % 9 + 1}"}
        for number in range(10, 26)]
PICTURES = 12
RATES = {"GBP": 0.8, "CHF": 0.9, "JPY": 160.0, "SEK": 11.0, "CZK": 25.0, "PLN": 4.0, "DKK": 7.5, "NOK": 12.0, "HUF": 400.0, "CAD": 1.6}
UNUSUAL = {3: {"language": "DE"}, 5: {"condition": "Good"}, 6: {"first_edition": True}, 8: {"language": "DE", "condition": "Played"}, 9: {"language": "JP"}}


def _card(number: int) -> dict:
    name = LONG_NAME if number == 1 else f"{FIRST[number % 12]} {SECOND[number // 12 % 10]} {number}"
    kind = ("Effect Monster", "Normal Monster", "Spell Card", "Trap Card")[number % 4]
    monster = number % 4 < 2
    card = {"id": 1000 + number, "name": name, "type": kind, "frameType": "effect", "desc": f"Fictional text of card {number}.",
            "race": ("Dragon", "Warrior", "Continuous", "Counter")[number % 4],
            "card_images": [{"id": 1000 + number, "image_url": "", "image_url_small": ""}],
            "card_sets": [{"set_name": chosen["set_name"], "set_code": f"{chosen['set_code']}-EN{number % 1000:03}",
                           "set_rarity": RARITIES[(number + step) % 6], "set_price": "0", "variant_id": f"v{number}-{step}"}
                          for step in range(3) for chosen in [SETS[(number + step * 5) % len(SETS)]]]}
    if monster:
        card |= {"atk": number % 30 * 100, "def": number % 25 * 100, "level": number % 12 + 1, "attribute": ("DARK", "LIGHT", "FIRE")[number % 3],
                 "archetype": "Lantern" if number % 5 == 0 else None}
    return card


def _picture(path: Path, number: int) -> None:
    """About as many bytes as a real card picture: a plain drawing would load too fast to measure anything."""
    chance = random.Random(number)
    colour = tuple(chance.randrange(40, 200) for _ in range(3))
    picture = Image.effect_noise((268, 391), 28).convert("RGB")
    picture = Image.blend(picture, Image.new("RGB", picture.size, colour), 0.72)
    draw = ImageDraw.Draw(picture)
    draw.rectangle((8, 8, 259, 382), outline=(230, 220, 200), width=5)
    draw.rectangle((28, 60, 239, 270), outline=(20, 20, 30), width=3)
    picture.save(path, quality=80)


def _card_back(path: Path) -> None:
    """An invented one. Without it the app fetches the real one, which belongs neither into a test nor into a guide."""
    picture = Image.new("RGB", (536, 782), (48, 36, 84))
    draw = ImageDraw.Draw(picture)
    for ring in range(9, 0, -1):
        draw.ellipse((268 - ring * 28, 391 - ring * 38, 268 + ring * 28, 391 + ring * 38), fill=(92, 70, 150) if ring % 2 else (62, 47, 108))
    draw.rounded_rectangle((10, 10, 525, 771), 22, outline=(244, 236, 214), width=12)
    picture.save(path, quality=82)


def write_demo_data(data: Path, cards: int) -> None:
    for folder in ("db", "collections", "prices", "images", "img"):
        (data / folder).mkdir(parents=True, exist_ok=True)
    catalog = [_card(number) for number in range(1, cards + 1)]

    def write(name: str, content: object) -> None:
        (data / name).write_text(json.dumps(content), encoding="utf-8")

    write("db/card_db.json", catalog)
    write("db/sets.json", {item["set_code"]: {"name": item["set_name"], "code": item["set_code"], "date": item["tcg_date"], "count": 100, "image": None} for item in SETS})
    write("prices/daily_card_pricing.json", {
        str(card["id"]): {printing["variant_id"]: {"cardmarket": {"2026-01-02": round(0.15 + (card["id"] * 37 % 900) / 20, 2)}} for printing in card["card_sets"][:2]}
        for card in catalog[:2000]})
    write("collections/Demo.json", {
        "name": "Demo", "storage_definitions": [{"name": "Blue Binder", "type": "Binder"}],
        "cards": [{"card_id": card["id"], "name": card["name"], "variants": [{
            "variant_id": printing["variant_id"], "set_code": printing["set_code"], "rarity": printing["set_rarity"], "image_id": card["id"],
            "entries": [{"quantity": card["id"] % 3 + 1, "storage_location": "Blue Binder" if card["id"] % 2 else None, **UNUSUAL.get(card["id"] % 10, {})}]}]}
            for card in catalog[:150] for printing in card["card_sets"][:1]]})
    write("preferences.json", {"collection": "Demo.json"})
    # Invented, and without the dollar: the tests of purchases enter its rate themselves.
    start = date(2026, 10, 1)
    days = [day.isoformat() for number in range((date.today() - start).days + 1) if (day := start + timedelta(days=number)).weekday() < 5]
    write("prices/rates.json", {"schema_version": 2, "complete": True, "days": days, "per_eur": {name: [value] * len(days) for name, value in RATES.items()}})
    _card_back(data / "img" / "card_back.jpg")
    for number in range(1, PICTURES + 1):
        _picture(data / "images" / f"{1000 + number}.jpg", number)
    # The rest shares these pictures. A card without one shows its name, which the tests also need: every 40th.
    for number in range(PICTURES + 1, cards + 1):
        if number % 40:
            (data / "images" / f"{1000 + number}.jpg").symlink_to(f"{1000 + number % PICTURES + 1}.jpg")
