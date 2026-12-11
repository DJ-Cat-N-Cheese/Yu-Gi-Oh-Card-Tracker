
import unittest
import sys
import os

# Ensure src is in path
sys.path.append(os.getcwd())

from src.services.ygo_api import YugiohService
from src.core.models import ApiCard, ApiCardSet, ApiCardImage

class TestIssueReproduction(unittest.TestCase):
    def test_merge_drops_local_cards(self):
        service = YugiohService()

        # 1. Setup Local Data with a Custom Card
        custom_card = ApiCard(
            id=999999999,
            name="Custom Dark Magician",
            type="Normal Monster",
            frameType="normal",
            desc="A custom card.",
            race="Spellcaster",
            atk=2500,
            def_=2100,
            card_images=[
                ApiCardImage(id=12345, image_url="http://example.com/1.jpg", image_url_small="http://example.com/1s.jpg")
            ],
            card_sets=[
                ApiCardSet(
                    set_name="Custom Set",
                    set_code="CUST-EN001",
                    set_rarity="Common",
                    set_price="0.00"
                )
            ]
        )

        # 2. Setup API Data (Official Card only)
        official_card = ApiCard(
            id=46986414,
            name="Dark Magician",
            type="Normal Monster",
            frameType="normal",
            desc="The ultimate wizard.",
            race="Spellcaster",
            atk=2500,
            def_=2100,
            card_images=[
                ApiCardImage(id=46986414, image_url="http://example.com/dm.jpg", image_url_small="http://example.com/dms.jpg")
            ],
            card_sets=[
                ApiCardSet(
                    set_name="Legend of Blue Eyes",
                    set_code="LOB-EN005",
                    set_rarity="Ultra Rare",
                    set_price="100.00"
                )
            ]
        )

        local_cards = [custom_card, official_card]
        api_cards = [official_card] # Custom card is missing from API

        # 3. Perform Merge
        merged = service._merge_database_data(local_cards, api_cards)

        # 4. Assertions
        merged_ids = [c.id for c in merged]

        print(f"Merged IDs: {merged_ids}")

        # In the fixed state, the custom card (999999999) should be PRESENT.
        self.assertIn(999999999, merged_ids, "Custom card should be preserved after update")
        self.assertIn(46986414, merged_ids)

        # Custom card's set must also have normalized image_id and variant_id
        merged_custom = next(c for c in merged if c.id == 999999999)
        self.assertEqual(merged_custom.card_sets[0].image_id, 12345)
        self.assertTrue(bool(merged_custom.card_sets[0].variant_id))

    def test_merge_single_pass_normalizes_empty_ids_preserves_alt_arts_and_orphans(self):
        service = YugiohService()

        local_card = ApiCard(
            id=46986414,
            name="Dark Magician",
            type="Normal Monster",
            frameType="normal",
            desc="Old text",
            race="Spellcaster",
            card_images=[
                ApiCardImage(id=46986414, image_url="http://example.com/1.jpg", image_url_small="http://example.com/1s.jpg"),
                ApiCardImage(id=46986415, image_url="http://example.com/2.jpg", image_url_small="http://example.com/2s.jpg"),
            ],
            card_sets=[
                # Missing image_id and empty variant_id
                ApiCardSet(variant_id="", set_name="Legend", set_code="LOB-EN005", set_rarity="Ultra Rare", set_price="50.00", image_id=None),
                # Duplicate of the above with None variant_id (should deduplicate cleanly)
                ApiCardSet(variant_id=None, set_name="Legend", set_code="LOB-EN005", set_rarity="Ultra Rare", set_price="50.00", image_id=None),
                # Distinct alt-art in same set+rarity (must be preserved)
                ApiCardSet(variant_id="", set_name="Legend", set_code="LOB-EN005", set_rarity="Ultra Rare", set_price="50.00", image_id=46986415),
                # Orphan custom variant not in API, with empty variant_id
                ApiCardSet(variant_id="", set_name="Custom Promo", set_code="CUST-EN001", set_rarity="Secret Rare", set_price="5.00", image_id=None),
            ],
        )

        api_card = ApiCard(
            id=46986414,
            name="Dark Magician",
            type="Normal Monster",
            frameType="normal",
            desc="Updated API text",
            race="Spellcaster",
            card_images=[
                ApiCardImage(id=46986414, image_url="http://example.com/1.jpg", image_url_small="http://example.com/1s.jpg"),
                ApiCardImage(id=46986415, image_url="http://example.com/2.jpg", image_url_small="http://example.com/2s.jpg"),
            ],
            card_sets=[
                ApiCardSet(set_name="Legend", set_code="LOB-EN005", set_rarity="Ultra Rare", set_price="125.00"),
                ApiCardSet(set_name="Starter Deck", set_code="SDY-006", set_rarity="Ultra Rare", set_price="20.00"),
            ],
        )

        merged = service._merge_database_data([local_card], [api_card])
        self.assertEqual(len(merged), 1)
        card = merged[0]
        self.assertEqual(card.desc, "Updated API text")

        # Expected sets: LOB default art (price updated), LOB alt art (price updated), SDY new API set, CUST orphan
        self.assertEqual(len(card.card_sets), 4)
        lob_sets = [s for s in card.card_sets if s.set_code == "LOB-EN005"]
        self.assertEqual(len(lob_sets), 2)
        self.assertEqual({s.image_id for s in lob_sets}, {46986414, 46986415})
        self.assertTrue(all(s.set_price == "125.00" for s in lob_sets))

        sdy_sets = [s for s in card.card_sets if s.set_code == "SDY-006"]
        self.assertEqual(len(sdy_sets), 1)
        self.assertEqual(sdy_sets[0].image_id, 46986414)

        orphan_sets = [s for s in card.card_sets if s.set_code == "CUST-EN001"]
        self.assertEqual(len(orphan_sets), 1)
        self.assertEqual(orphan_sets[0].image_id, 46986414)

        # Every set must have a non-empty unique variant_id
        variant_ids = [s.variant_id for s in card.card_sets]
        self.assertTrue(all(variant_ids))
        self.assertEqual(len(set(variant_ids)), 4)

if __name__ == '__main__':
    unittest.main()
