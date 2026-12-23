"""A pasted Cardmarket order: comments of the seller and articles that are no cards."""

import pytest

from src.services.cardmarket_parser import CardmarketParser, parse_order_meta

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


# The layout of the PDFs a buyer downloads. Every name, address, number and price is invented.
PURCHASE = """Purchase #1900000001
Arrived 09.11.2026 12:10
Seller - Turmspringer-Karten
Erika Beispiel
c/o Beispiel GmbH 5
Musterweg 12a
00000 Musterstadt
Germany
Buyer - sammler00
Max Mustermann
Musterstr. 3
00000 Beispielhausen
Germany
Unpaid: 03.11.2026 14:02         Paid: 04.11.2026 09:15             Sent: 06.11.2026 17:30             Arrived: 09.11.2026 12:10
Contents 6 articles
Article Value 12,15 EUR
Shipping 1,45 EUR
Trustee service fee 0,20 EUR
Total 13,80 EUR
Shipping Method Standard Letter
Trustee Service Yes
Tracking Code LX000000000DE
Yugioh Singles:
2 Test Dragon 001 EN NM TDE UR First Edition - Check out my other cards 3,00 EUR
1 Test Mage (V.2 - Common) 002 KO NM TDE-KR C First Edition 0,10 EUR
1 Lonely Knight 004 EN EX TLK-25TH R 1,05 EUR
Yugioh Boosters:
2 Test Defenders Booster EN TDE sealed 2,50 EUR
"""


def test_the_head_of_a_downloaded_purchase():
    text, had = CardmarketParser.without_addresses(PURCHASE)
    meta = parse_order_meta(text)
    assert had and (meta.order_id, meta.seller, meta.tracking) == ("1900000001", "Turmspringer-Karten", "LX000000000DE")
    assert meta.step_texts == {"ordered": "03.11.2026 14:02", "paid": "04.11.2026 09:15", "sent": "06.11.2026 17:30", "arrived": "09.11.2026 12:10"}
    lines = CardmarketParser.parse_order(text)
    assert [line.kind for line in lines if line.kind != "text"] == ["card", "card", "card", "sealed"]
    assert [line.text for line in lines if line.kind == "text"] == ["Shipping Method Standard Letter", "Trustee Service Yes"]


def test_nobodys_name_or_address_stays():
    text, _ = CardmarketParser.without_addresses(PURCHASE)
    for private in ("Erika", "Muster", "Beispiel", "00000 ", "sammler00", "Germany"):
        assert private not in text
    assert text.splitlines()[2:5] == ["Seller - Turmspringer-Karten", *PURCHASE.splitlines()[13:15]]
    plain = "Seller: Shop\n1 Test Dragon 001 EN NM TDE UR 3,00 EUR"
    assert CardmarketParser.without_addresses(plain) == (plain, False)  # nothing was there to leave out


def test_what_has_not_happened_has_no_moment():
    waiting = PURCHASE.replace("Arrived: 09.11.2026 12:10", "Not yet arrived").replace("Arrived 09", "Sent 09")
    assert set(parse_order_meta(waiting).step_texts) == {"ordered", "paid", "sent"}
    assert set(parse_order_meta("Unbezahlt: 03.11.2026 14:02 Bezahlt: 04.11.2026 Versandt: 05.11.2026 Angekommen: 08.11.2026").step_texts) == {
        "ordered", "paid", "sent", "arrived"}


@pytest.mark.parametrize("seller, buyer", [("Vendeur - ", "Acheteur - "), ("Vendedor: ", "Comprador: "), ("Venditore - ", "Acquirente - "), ("Seller\n", "Buyer\n")])
def test_no_address_stays_in_other_wordings(seller, buyer):
    text, had = CardmarketParser.without_addresses(PURCHASE.replace("Seller - ", seller).replace("Buyer - ", buyer))
    assert had and parse_order_meta(text).seller == "Turmspringer-Karten"
    assert not any(word in text for word in ("Beispiel", "Muster", "Germany", "sammler00", "00000 "))
    assert len([line for line in CardmarketParser.parse_order(text) if line.kind != "text"]) == 4


def test_no_address_stays_if_both_stand_side_by_side_or_are_long():
    head, tail = PURCHASE.split("Seller - ")[0], PURCHASE[PURCHASE.index("Unpaid:"):]
    text, _ = CardmarketParser.without_addresses(f"{head}Seller - Turmspringer-Karten Buyer - sammler00\n" + "Erika Beispiel Max Mustermann\n" * 14 + tail)
    assert parse_order_meta(text).seller == "Turmspringer-Karten" and "sammler00" not in text and "Muster" not in text
    assert parse_order_meta(text).step_texts["arrived"] == "09.11.2026 12:10"
