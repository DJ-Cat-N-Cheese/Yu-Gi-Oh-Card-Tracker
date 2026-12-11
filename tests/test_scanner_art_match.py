import unittest
from unittest.mock import MagicMock, patch, mock_open
import numpy as np
import os
import sys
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
        manager = ScannerManager()
        manager.scanner = MagicMock()

        # Mock extract to return a vector
        manager.scanner.extract_yolo_features.return_value = np.array([0.1, 0.2])

        # Mock filesystem
        with patch.object(scanner_manager_module.ScannerManager, 'get_debug_snapshot', return_value={}), \
             patch('os.listdir', return_value=['img1.jpg', 'img2.png', 'other.txt']), \
             patch('os.path.exists', return_value=True), \
             patch.object(scanner_manager_module, 'cv2') as mock_cv2, \
             patch('builtins.open', mock_open()) as mocked_file, \
             patch('pickle.load', side_effect=Exception("No cache")), \
             patch('pickle.dump') as mock_dump:
             mock_cv2.imread.return_value = np.zeros((10,10,3))

             # Force empty index to trigger build
             manager.art_index = {}

             manager._build_art_index()

             # Verify results
             self.assertIn('img1.jpg', manager.art_index)
             self.assertIn('img2.png', manager.art_index)
             self.assertNotIn('other.txt', manager.art_index)
             self.assertEqual(len(manager.art_index), 2)

             # Verify dump called
             mock_dump.assert_called()

if __name__ == '__main__':
    unittest.main()
