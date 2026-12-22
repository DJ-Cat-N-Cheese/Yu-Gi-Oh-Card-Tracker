from src.core.rarities import RARITIES

# Both follow from the rarity table (src/core/rarities.py); change that one.
RARITY_RANKING = [r.name for r in RARITIES]
RARITY_ABBREVIATIONS = {r.name: r.short for r in RARITIES}

# Card Conditions
CARD_CONDITIONS = [
    "Mint",
    "Near Mint",
    "Excellent",
    "Good",
    "Light Played",
    "Played",
    "Poor",
    "Damaged"
]

CONDITION_ABBREVIATIONS = {
    "Mint": "MT",
    "Near Mint": "NM",
    "Excellent": "EX",
    "Good": "GD",
    "Light Played": "LP",
    "Played": "PL",
    "Poor": "PO",
    "Damaged": "DM"
}
