import unittest
from unittest.mock import AsyncMock, patch
import os
import json
import asyncio
import tempfile
from src.services.ygo_api import YugiohService, SETS_FILE

class TestYugiohServiceIO(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.service = YugiohService()
        self.test_file = os.path.join(self.temp_dir.name, "test_io.json")
        # Data matching the expected structure of sets.json (new format)
        self.data = {
            "SET1": {"name": "Test Set", "code": "SET1", "image": "img", "date": "2023", "count": 10}
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_read_write_json_file(self):
        # Test Save
        self.service._save_json_file(self.test_file, self.data)
        self.assertTrue(os.path.exists(self.test_file))

        # Verify content with standard json to ensure compatibility
        with open(self.test_file, 'r', encoding='utf-8') as f:
            loaded_std = json.load(f)
        self.assertEqual(loaded_std, self.data)

        # Test Read using service method
        loaded_service = self.service._read_json_file(self.test_file)
        self.assertEqual(loaded_service, self.data)

    def test_fetch_all_sets_io_bound(self):
        # Mock run.io_bound to verify it's called
        with patch('src.services.ygo_api.run.io_bound', new_callable=AsyncMock) as mock_io_bound:
            mock_io_bound.return_value = self.data

            safe_sets_file = os.path.join(self.temp_dir.name, "test_sets.json")
            with patch('src.services.ygo_api.SETS_FILE', safe_sets_file):
                self.service._save_json_file(safe_sets_file, self.data)

                # Since fetch_all_sets is async, we need to run it
                asyncio.run(self.service.fetch_all_sets(force_refresh=False))

            # Verify io_bound was called
            mock_io_bound.assert_called()

    def test_orjson_usage(self):
        # Check if HAS_ORJSON matches imports
        try:
            import orjson
            has_orjson_env = True
        except ImportError:
            has_orjson_env = False

        from src.services.ygo_api import HAS_ORJSON
        self.assertEqual(HAS_ORJSON, has_orjson_env)

    def test_read_json_file_async_uses_aiofiles(self):
        import src.services.ygo_api as ygo_api_module
        self.assertTrue(ygo_api_module.HAS_AIOFILES)
        self.service._save_json_file(self.test_file, self.data)

        with patch('src.services.ygo_api.aiofiles.open', wraps=ygo_api_module.aiofiles.open) as spy_open:
            loaded = asyncio.run(self.service._read_json_file_async(self.test_file))

        self.assertEqual(loaded, self.data)
        spy_open.assert_called_once_with(self.test_file, 'rb')

    def test_save_json_file_is_atomic_and_cleans_temp_files_on_error(self):
        # Write valid baseline data first
        self.service._save_json_file(self.test_file, self.data)

        for use_orjson in (True, False):
            with patch('src.services.ygo_api.HAS_ORJSON', use_orjson):
                with self.assertRaises(TypeError):
                    self.service._save_json_file(self.test_file, {"bad": object()})

            # Original file must remain intact and no temp files leaked
            self.assertEqual(self.service._read_json_file(self.test_file), self.data)
            leftovers = [f for f in os.listdir(self.temp_dir.name) if f.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_fetch_card_database_falls_back_when_io_bound_raises_runtime_error(self):
        from unittest.mock import MagicMock
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "data": [
                {
                    "id": 46986414,
                    "name": "Dark Magician",
                    "type": "Normal Monster",
                    "frameType": "normal",
                    "desc": "The ultimate wizard.",
                    "race": "Spellcaster",
                    "card_sets": [
                        {
                            "set_name": "Legend of Blue Eyes",
                            "set_code": "LOB-EN005",
                            "set_rarity": "Ultra Rare",
                            "set_price": "10.00",
                        }
                    ],
                    "card_images": [
                        {
                            "id": 46986414,
                            "image_url": "https://example.com/dm.jpg",
                            "image_url_small": "https://example.com/dm_s.jpg",
                        }
                    ],
                }
            ]
        }

        with patch('src.services.ygo_api.DB_DIR', self.temp_dir.name), \
             patch('src.services.ygo_api.run.io_bound', side_effect=RuntimeError("No NiceGUI loop")), \
             patch('src.services.ygo_api.requests.get', return_value=fake_response):
            count = asyncio.run(self.service.fetch_card_database("en"))

        self.assertEqual(count, 1)
        self.assertEqual(self.service.get_card(46986414).name, "Dark Magician")
        # Reload from disk via get_database_counts using aiofiles async read
        fresh_service = YugiohService()
        with patch('src.services.ygo_api.DB_DIR', self.temp_dir.name), \
             patch('src.services.ygo_api.run.io_bound', side_effect=RuntimeError("No NiceGUI loop")):
            unique, variants = asyncio.run(fresh_service.get_database_counts("en"))
        self.assertEqual((unique, variants), (1, 1))

if __name__ == "__main__":
    unittest.main()
