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

if __name__ == "__main__":
    unittest.main()
