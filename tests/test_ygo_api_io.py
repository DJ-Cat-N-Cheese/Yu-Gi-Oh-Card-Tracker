import unittest
from unittest.mock import patch
import os
import json
import asyncio
import tempfile
import threading
from src.services import ygo_api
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

    def test_fetch_all_sets_parses_the_file_off_the_event_loop(self):
        threads = []
        parse = ygo_api._parse_json_bytes

        def parsing(raw):
            threads.append(threading.current_thread())
            return parse(raw)

        safe_sets_file = os.path.join(self.temp_dir.name, "test_sets.json")
        with patch('src.services.ygo_api.SETS_FILE', safe_sets_file), \
             patch.object(ygo_api, '_parse_json_bytes', side_effect=parsing):
            self.service._save_json_file(safe_sets_file, self.data)
            asyncio.run(self.service.fetch_all_sets(force_refresh=False))
        for code, entry in self.data.items():  # the names and ids are added when it is loaded
            self.assertEqual({**self.service._sets_cache[code], **entry}, self.service._sets_cache[code])
        self.assertTrue(threads)
        self.assertNotIn(threading.main_thread(), threads)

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

    def test_fetch_card_database_saves_and_reloads(self):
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
             patch('src.services.ygo_api.requests.get', return_value=fake_response):
            count = asyncio.run(self.service.fetch_card_database("en"))

        self.assertEqual(count, 1)
        self.assertEqual(self.service.get_card(46986414).name, "Dark Magician")
        # Reload from disk via get_database_counts using aiofiles async read
        fresh_service = YugiohService()
        with patch('src.services.ygo_api.DB_DIR', self.temp_dir.name):
            unique, variants = asyncio.run(fresh_service.get_database_counts("en"))
        self.assertEqual((unique, variants), (1, 1))

if __name__ == "__main__":
    unittest.main()
