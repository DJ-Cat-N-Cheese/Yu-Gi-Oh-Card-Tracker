"""A pasted Cardmarket order: comments of the seller and articles that are no cards."""

from src.services.cardmarket_parser import CardmarketParser

ORDER = """
Start of file garbage...
Yugioh Singles:
1 Two-Pronged Attack (V.2 - Common) 034 EN PO SDK C Check out my other Cards/10.11.20 0,02 EUR
1 Blue-Eyes White Dragon 001 EN NM LOB UTR First Edition 123,45 EUR

Yugioh Promo Products:
1 Legendary Collection Kaiba (2025 Reprint) EN LC06 YT: Example - OVP - Sealed 15,69 EUR
Sleeves:
1 50 Yu-Gi-Oh Cardback Sleeves EN YGPR OVP - Ready to ship/Lieferbar 2,68 EUR
Dice:
1 Legendary Duelists: Season 2: "Cyber Harpie Lady" Die EN LDS2 new/neu 0,19 EUR
"""


def test_a_comment_does_not_hide_a_card_and_only_cards_are_cards():
    assert [row.name for row in CardmarketParser.parse_text(ORDER)] == ["Two-Pronged Attack", "Blue-Eyes White Dragon"]
