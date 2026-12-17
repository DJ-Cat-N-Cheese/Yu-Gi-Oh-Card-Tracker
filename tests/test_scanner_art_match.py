import unittest
from unittest.mock import MagicMock, patch
import numpy as np
import os
import pickle
import sys
import tempfile
from tests.mock_imports import import_with_module_mocks

# Ensure src in path
sys.path.append(os.getcwd())

_SCANNER_MOCKS = {
    'cv2': MagicMock(),
    'torch': MagicMock(),
    'ultralytics': MagicMock(),
    'langdetect': MagicMock(),
    'easyocr': MagicMock(),
    'keras_ocr': MagicMock(),
    'doctr': MagicMock(),
    'doctr.io': MagicMock(),
    'doctr.models': MagicMock(),
    'mmocr': MagicMock(),
    'mmocr.apis': MagicMock(),
}

scanner_pipeline = import_with_module_mocks(
    'src.services.scanner.pipeline',
    _SCANNER_MOCKS,
    purge=('src.services.scanner',),
)
scanner_manager_module = import_with_module_mocks(
    'src.services.scanner.manager',
    {**_SCANNER_MOCKS, 'src.services.scanner.pipeline': scanner_pipeline},
    purge=('src.services.scanner',),
)

CardScanner = scanner_pipeline.CardScanner
ScannerManager = scanner_manager_module.ScannerManager
from src.services.scanner.models import ScanDebugReport

class TestScannerArtMatch(unittest.TestCase):
    def setUp(self):
        scanner_pipeline.np = np
        self.yolo_patcher = patch.object(scanner_pipeline, 'YOLO', create=True)
        self.MockYOLO = self.yolo_patcher.start()

    def tearDown(self):
        self.yolo_patcher.stop()

    def test_calculate_similarity(self):
        scanner = CardScanner()
        v1 = np.array([1.0, 0.0, 0.0])
        v2 = np.array([1.0, 0.0, 0.0])
        self.assertAlmostEqual(scanner.calculate_similarity(v1, v2), 1.0)

        v3 = np.array([0.0, 1.0, 0.0])
        self.assertAlmostEqual(scanner.calculate_similarity(v1, v3), 0.0)

        v4 = np.array([-1.0, 0.0, 0.0])
        self.assertAlmostEqual(scanner.calculate_similarity(v1, v4), -1.0)

    def test_extract_features_calls_yolo(self):
        scanner = CardScanner()
        img = np.zeros((100, 100, 3), dtype=np.uint8)

        # Just verify it attempts to load model and run inference
        # Since we mock YOLO, the hook logic won't trigger, so it returns None
        res = scanner.extract_yolo_features(img, model_name='yolo26n-cls.pt')

        self.MockYOLO.assert_called_with('yolo26n-cls.pt')
        # Check if called
        self.MockYOLO.return_value.assert_called()

    def test_manager_build_index(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            img_dir = os.path.join(tmpdir, "images")
            debug_dir = os.path.join(tmpdir, "debug")
            os.makedirs(img_dir, exist_ok=True)
            os.makedirs(debug_dir, exist_ok=True)
            for name in ("img1.jpg", "img2.png", "other.txt"):
                with open(os.path.join(img_dir, name), "wb") as f:
                    f.write(b"dummy")

            manager = ScannerManager()
            manager.debug_dir = debug_dir
            manager.scanner = MagicMock()
            manager.scanner.extract_yolo_features.side_effect = [
                np.array([0.1, 0.2], dtype=np.float32),
                np.array([0.3, 0.4], dtype=np.float32),
            ]

            with patch.object(scanner_manager_module, 'cv2') as mock_cv2, \
                 patch('os.listdir', return_value=['img1.jpg', 'img2.png', 'other.txt']), \
                 patch('os.path.exists', side_effect=lambda p: p == 'data/images' or os.path.isfile(p)):
                mock_cv2.imread.return_value = np.zeros((10, 10, 3))
                manager.art_index = {}
                manager._build_art_index()

            self.assertIn('img1.jpg', manager.art_index)
            self.assertIn('img2.png', manager.art_index)
            self.assertNotIn('other.txt', manager.art_index)
            self.assertEqual(len(manager.art_index), 2)

            npz_path = os.path.join(debug_dir, "art_index_yolo.npz")
            self.assertTrue(os.path.exists(npz_path))
            # Verify no leftover temp files
            self.assertEqual(os.listdir(debug_dir), ["art_index_yolo.npz"])

            # Verify a fresh manager reloads from safe .npz without re-extracting
            reloaded = ScannerManager()
            reloaded.debug_dir = debug_dir
            reloaded.scanner = MagicMock()
            reloaded._build_art_index()
            reloaded.scanner.extract_yolo_features.assert_not_called()
            self.assertEqual(set(reloaded.art_index.keys()), {'img1.jpg', 'img2.png'})
            np.testing.assert_allclose(reloaded.art_index['img1.jpg'], manager.art_index['img1.jpg'])
            np.testing.assert_allclose(reloaded.art_index['img2.png'], manager.art_index['img2.png'])

    def test_art_index_cache_rejects_pickled_payload_and_ignores_legacy_pkl(self):
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            sentinel = Path(tmpdir) / "pwned.txt"

            class _Exploit:
                def __reduce__(self):
                    return (Path.write_text, (sentinel, "pwned"))

            manager = ScannerManager()
            manager.debug_dir = tmpdir
            manager.scanner = MagicMock()

            # 1. Crafted .npz containing a pickled object array must NOT execute
            malicious_npz = os.path.join(tmpdir, "art_index_yolo.npz")
            np.savez(
                malicious_npz,
                filenames=np.array(["evil.jpg"], dtype="U"),
                vectors=np.array([_Exploit()], dtype=object),
            )
            loaded = manager._load_art_index_cache(malicious_npz)
            self.assertEqual(loaded, {})
            self.assertFalse(sentinel.exists())

            # 2. Legacy .pkl containing a pickled payload must NOT be loaded or executed
            os.remove(malicious_npz)
            legacy_pkl = os.path.join(tmpdir, "art_index_yolo.pkl")
            with open(legacy_pkl, "wb") as f:
                pickle.dump({"evil.jpg": _Exploit()}, f)

            with patch('os.path.exists', side_effect=lambda p: p == legacy_pkl):
                manager.art_index = {}
                manager._build_art_index()

            self.assertFalse(sentinel.exists())
            self.assertEqual(manager.art_index, {})

    def test_art_index_cache_handles_heterogeneous_shapes_and_rejects_object_dtype(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manager = ScannerManager()
            cache_path = os.path.join(tmpdir, "art_index_yolo.npz")
            mixed = {
                "a.jpg": np.array([1.0, 2.0], dtype=np.float32),
                "b.jpg": np.array([3.0, 4.0, 5.0], dtype=np.float32),
            }
            manager._save_art_index_cache(cache_path, mixed)
            reloaded = manager._load_art_index_cache(cache_path)
            self.assertEqual(set(reloaded.keys()), {"a.jpg", "b.jpg"})
            np.testing.assert_allclose(reloaded["a.jpg"], mixed["a.jpg"])
            np.testing.assert_allclose(reloaded["b.jpg"], mixed["b.jpg"])

            with self.assertRaises(ValueError):
                manager._save_art_index_cache(
                    cache_path,
                    {"bad.jpg": np.array([{"unsafe": 1}], dtype=object)},
                )

if __name__ == '__main__':
    unittest.main()
