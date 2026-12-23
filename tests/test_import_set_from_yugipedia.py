import os
import tempfile
import unittest
from unittest.mock import MagicMock, AsyncMock, patch
from src.services.ygo_api import YugiohService
from src.core.models import ApiCard, ApiCardSet, ApiCardImage

class TestImportSetFromYugipedia(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.sets_file = os.path.join(self.temp_dir.name, "sets.json")
        self.sets_file_patcher = patch('src.services.ygo_api.SETS_FILE', self.sets_file)
        self.sets_file_patcher.start()

        self.service = YugiohService()
        self.service.save_card_database = AsyncMock()
        self.service.fetch_all_sets = AsyncMock()
        # Mock image manager and yugipedia service so tests stay offline and deterministic
        self.patcher = patch('src.services.ygo_api.image_manager')
        self.mock_image_manager = self.patcher.start()
        keeper = patch('src.services.set_pictures.keep_imported', new_callable=AsyncMock)
        self.keep_picture = keeper.start()
        self.addCleanup(keeper.stop)

        self.yugipedia_patcher = patch('src.services.ygo_api.yugipedia_service')
        self.mock_yugipedia_service = self.yugipedia_patcher.start()
        self.mock_yugipedia_service.get_card_data_by_name = AsyncMock(return_value=None)

    def tearDown(self):
        self.yugipedia_patcher.stop()
        self.patcher.stop()
        self.sets_file_patcher.stop()
        self.temp_dir.cleanup()

    async def test_import_set_success(self):
        # Setup existing cards
        existing_card = ApiCard(
            id=1,
            name="Test Card",
            type="Normal Monster",
            frameType="normal",
            desc="Desc",
            race="Warrior",
            card_sets=[],
            card_images=[ApiCardImage(id=1, image_url="url", image_url_small="url")]
        )
        self.service.load_card_database = AsyncMock(return_value=[existing_card])

        set_data = {
            "name": "New Set",
            "code": "NEW",
            "image_url": "http://image.url",
            "cards": [
                {
                    "set_code": "NEW-EN001",
                    "name": "Test Card",
                    "set_rarity": "Common"
                },
                {
                    "set_code": "NEW-EN002",
                    "name": "Missing Card",
                    "set_rarity": "Rare"
                }
            ]
        }

        success, msg = await self.service.import_set_from_yugipedia(set_data)

        self.assertTrue(success)
        self.assertIn("Imported 1 variants", msg)
        self.assertIn("1 cards failed to resolve", msg)

        # Verify card updated
        self.assertEqual(len(existing_card.card_sets), 1)
        self.assertEqual(existing_card.card_sets[0].set_code, "NEW-EN001")
        self.assertEqual(existing_card.card_sets[0].set_rarity, "Common")
        self.assertEqual(existing_card.card_sets[0].image_id, 1)

        # Verify set image updated
        (one, address), _ = self.keep_picture.call_args
        self.assertEqual((one["code"], one["name"], address), ("NEW", "New Set", "http://image.url"))
        self.service.save_card_database.assert_called_once()

    async def test_the_picture_belongs_to_the_imported_set_only(self):
        self.service.load_card_database = AsyncMock(return_value=[])
        self.service._save_json_file = MagicMock()
        big = {"id": "NEW~big", "name": "Big", "code": "NEW", "count": 90, "primary": True, "names": []}
        small = {"id": "NEW~small", "name": "Small", "code": "NEW", "count": 3, "primary": False, "names": ["Small Set"]}
        self.service._set_registry = {one["id"]: one for one in (big, small)}
        self.service._all_sets, self.service._sets_cache = [big, small], {"NEW": dict(big)}
        for name, saved in (("Small Set", "NEW~small"), ("Big", "NEW~big"), ("Unlisted", None)):
            self.keep_picture.reset_mock()
            success, message = await self.service.import_set_from_yugipedia(
                {"name": name, "code": "NEW", "image_url": "http://image.url", "cards": [{"set_code": "NEW-EN001", "name": "Missing", "set_rarity": "Rare"}]})
            calls = [call.args[0]["id"] for call in self.keep_picture.call_args_list]
            self.assertEqual(calls, [saved] if saved else [], (success, message))

    async def test_import_set_duplicate(self):
        # Setup existing card with variant
        existing_card = ApiCard(
            id=1,
            name="Test Card",
            type="Normal Monster",
            frameType="normal",
            desc="Desc",
            race="Warrior",
            card_sets=[
                ApiCardSet(variant_id="v1", set_name="New Set", set_code="NEW-EN001", set_rarity="Common", set_price="0")
            ],
            card_images=[ApiCardImage(id=1, image_url="url", image_url_small="url")]
        )
        self.service.load_card_database = AsyncMock(return_value=[existing_card])

        set_data = {
            "name": "New Set",
            "cards": [
                {
                    "set_code": "NEW-EN001",
                    "name": "Test Card",
                    "set_rarity": "Common"
                }
            ]
        }

        success, msg = await self.service.import_set_from_yugipedia(set_data)

        # Should report no changes needed if only duplicates found
        self.assertTrue(success)
        self.assertIn("No changes needed", msg)
        self.assertEqual(len(existing_card.card_sets), 1) # Still 1

if __name__ == '__main__':
    unittest.main()
