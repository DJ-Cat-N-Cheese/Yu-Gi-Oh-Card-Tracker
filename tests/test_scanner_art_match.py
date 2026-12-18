import unittest
from unittest.mock import MagicMock, patch
import numpy as np
import os
import pickle
import sys
import json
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
from src.services.scanner import art_index as art_store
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

    def _build(self, manager, names, vectors):
        """Runs the real _build_art_index over fake image files (cv2 and listdir stubbed)."""
        real_exists = os.path.exists
        manager.scanner.extract_yolo_features.side_effect = list(vectors)
        with patch.object(scanner_manager_module, 'cv2') as mock_cv2, \
             patch('os.listdir', return_value=list(names)), \
             patch('os.path.exists', side_effect=lambda p: p == 'data/images' or real_exists(p)):
            mock_cv2.imread.return_value = np.zeros((10, 10, 3))
            manager._build_art_index()

    def test_manager_build_index(self):
        with tempfile.TemporaryDirectory() as debug_dir:
            manager = ScannerManager()
            manager.debug_dir = debug_dir
            manager.scanner = MagicMock()
            self._build(manager, ['img2.png', 'img1.jpg', 'other.txt'],
                        [np.array([0.1, 0.2], dtype=np.float32), np.array([0.3, 0.4], dtype=np.float32)])

            index = manager.art_index
            self.assertEqual(index.filenames, ['img1.jpg', 'img2.png'])  # sorted, non-images skipped
            np.testing.assert_allclose(index.vector('img1.jpg'), np.array([0.1, 0.2]) / np.hypot(0.1, 0.2), rtol=1e-6)
            files = sorted(os.listdir(debug_dir))
            self.assertEqual(len(files), 2, files)  # art_index.json + one .npy, no temp files left
            self.assertEqual(files[0], 'art_index-' + files[0][len('art_index-'):])
            self.assertEqual(files[1], art_store.META_NAME)
            with open(os.path.join(debug_dir, art_store.META_NAME)) as f:
                meta = json.load(f)
            self.assertEqual((meta['schema_version'], meta['count'], meta['dim']), (1, 2, 2))

            # A fresh manager opens the index from disk without extracting anything
            reloaded = ScannerManager()
            reloaded.debug_dir = debug_dir
            reloaded.scanner = MagicMock()
            self.assertIsNotNone(reloaded.ensure_art_index())
            reloaded.scanner.extract_yolo_features.assert_not_called()
            self.assertEqual(reloaded.art_index.filenames, ['img1.jpg', 'img2.png'])
            np.testing.assert_array_equal(reloaded.art_index.vector('img2.png'), index.vector('img2.png'))

            # A forced rebuild replaces the vector file and removes the old one
            self._build_forced(reloaded, ['img1.jpg'], [np.array([1.0, 0.0], dtype=np.float32)])
            self.assertEqual(reloaded.art_index.filenames, ['img1.jpg'])
            self.assertEqual(len(os.listdir(debug_dir)), 2)

    def _build_forced(self, manager, names, vectors):
        real_exists = os.path.exists
        manager.scanner.extract_yolo_features.side_effect = list(vectors)
        with patch.object(scanner_manager_module, 'cv2') as mock_cv2, \
             patch('os.listdir', return_value=list(names)), \
             patch('os.path.exists', side_effect=lambda p: p == 'data/images' or real_exists(p)):
            mock_cv2.imread.return_value = np.zeros((10, 10, 3))
            manager._build_art_index(force=True)

    def test_art_index_never_loads_pickles_or_the_legacy_caches(self):
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            sentinel = Path(tmpdir) / "pwned.txt"

            class _Exploit:
                def __reduce__(self):
                    return (Path.write_text, (sentinel, "pwned"))

            # Legacy in-RAM caches (.pkl and .npz) are never read, only rebuilt from images
            with open(os.path.join(tmpdir, "art_index_yolo.pkl"), "wb") as f:
                pickle.dump({"evil.jpg": _Exploit()}, f)
            np.savez(os.path.join(tmpdir, "art_index_yolo.npz"), filenames=np.array(["evil.jpg"]),
                     vectors=np.array([_Exploit()], dtype=object))
            manager = ScannerManager()
            manager.debug_dir = tmpdir
            manager.scanner = MagicMock()
            self.assertIsNone(art_store.ArtIndex.open(tmpdir))
            self._build(manager, ['card.jpg'], [np.array([1.0, 2.0], dtype=np.float32)])
            self.assertFalse(sentinel.exists())
            self.assertEqual(manager.art_index.filenames, ['card.jpg'])
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "art_index_yolo.npz")))  # replaced

            # A vector file holding a pickled object array is refused from its header
            meta_path = os.path.join(tmpdir, art_store.META_NAME)
            with open(meta_path) as f:
                meta = json.load(f)
            np.save(os.path.join(tmpdir, meta['vectors']), np.array([[_Exploit()]], dtype=object),
                    allow_pickle=True)
            self.assertIsNone(art_store.ArtIndex.open(tmpdir))
            self.assertFalse(sentinel.exists())

            # A torn or mismatched index (count, schema) is ignored, never half-read
            meta.update(count=5)
            with open(meta_path, "w") as f:
                json.dump(meta, f)
            self.assertIsNone(art_store.ArtIndex.open(tmpdir))

    def test_writer_skips_empty_zero_duplicate_and_other_sized_vectors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            index = art_store.write_index(tmpdir, [
                ("a.jpg", np.array([3.0, 4.0])), ("b.jpg", np.array([1.0, 2.0, 3.0])), ("c.jpg", np.zeros(2)),
                ("d.jpg", None), ("a.jpg", np.array([1.0, 0.0])), ("e.jpg", np.array([0.0, 2.0])),
            ])
            self.assertEqual(index.filenames, ["a.jpg", "e.jpg"])
            np.testing.assert_allclose(index.vector("a.jpg"), [0.6, 0.8], rtol=1e-6)
            self.assertIsNone(art_store.write_index(tmpdir, []))  # nothing to commit


def _search_like_before_613(art_index, query_vec, top_k=5):
    """The pre-#613 in-RAM search (_rebuild_art_matrix + search_art_index), verbatim in effect."""
    names, vecs = [], []
    for fname, raw_vec in art_index.items():
        vec = np.asarray(raw_vec, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if vec.size == 0 or norm == 0.0:
            continue
        names.append(fname)
        vecs.append(vec / norm)
    matrix = np.vstack(vecs).astype(np.float32, copy=False)
    q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
    q = q / float(np.linalg.norm(q))
    scores = matrix @ q
    n = len(scores)
    k = min(max(1, top_k), n)
    if k < n:
        top_idx = np.argpartition(scores, -k)[-k:]
        top_idx = top_idx[np.argsort(scores[top_idx])[::-1]]
    else:
        top_idx = np.argsort(scores)[::-1]
    return [(float(scores[i]), names[int(i)]) for i in top_idx]


class TestDiskArtIndexMatchesTheInMemoryIndex(unittest.TestCase):
    def test_search_results_are_identical_to_the_in_ram_index(self):
        """#613: the memory-mapped index returns exactly what the in-RAM matrix returned."""
        rng = np.random.default_rng(613)
        n, dim = 3000, 1280
        vectors = rng.standard_normal((n, dim)).astype(np.float32) * rng.uniform(0.1, 9.0, (n, 1)).astype(np.float32)
        names = [f"{10_000_000 + i}.jpg" for i in range(n)]
        in_ram = dict(zip(names, vectors))
        queries = [vectors[i] + rng.normal(0, 0.3, dim).astype(np.float32) for i in (0, 1234, n - 1)]
        queries.append(rng.standard_normal(dim).astype(np.float32))

        with tempfile.TemporaryDirectory() as tmpdir:
            manager = ScannerManager()
            manager.debug_dir = tmpdir
            manager.art_index = art_store.write_index(tmpdir, zip(names, vectors))
            for block_bytes in (art_store.SEARCH_BLOCK_BYTES, dim * 4 * 7, dim * 4):  # several block sizes
                with patch.object(art_store, "SEARCH_BLOCK_BYTES", block_bytes):
                    for q in queries:
                        for k in (1, 5, 20):
                            got = manager.search_art_index(q, top_k=k)
                            want = _search_like_before_613(in_ram, q, top_k=k)
                            # Same cards in the same order; scores equal up to float32 rounding
                            # (BLAS may sum a block of rows in another order).
                            self.assertEqual([m["filename"] for m in got], [name for _, name in want])
                            np.testing.assert_allclose([m["score"] for m in got], [sc for sc, _ in want],
                                                       rtol=0, atol=1e-6)
            first = manager.search_art_index(queries[1], top_k=1)[0]
            self.assertEqual((first["filename"], first["image_id"], first["image_url"]),
                             ("10001234.jpg", 10001234, "/images/10001234.jpg"))

    def test_query_of_another_size_or_zero_matches_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            index = art_store.write_index(tmpdir, [("a.jpg", np.ones(4))])
            self.assertEqual(index.search(np.ones(3)), [])
            self.assertEqual(index.search(np.zeros(4)), [])
            self.assertEqual(index.search(None), [])


class _FakeLayer:
    def __init__(self):
        self.hooks = {}

    def register_forward_hook(self, fn):
        key = object()
        self.hooks[key] = fn
        layer = self
        return type("Handle", (), {"remove": lambda self_: layer.hooks.pop(key, None)})()

    def run(self, value):
        for fn in list(self.hooks.values()):
            fn(self, (value,), None)


class _FakeTensor:
    def __init__(self, values):
        self.values = np.asarray(values, dtype=np.float32)

    def flatten(self):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.values


class _FakeClassifier:
    """Like ultralytics: the first call builds a predictor holding its own copy of the network."""

    def __init__(self):
        self.model = MagicMock()
        self.model.model = [type("Head", (), {"linear": _FakeLayer()})()]
        self.predictor = None

    def __call__(self, image, verbose=False):
        if self.predictor is None:
            self.predictor = MagicMock()
            self.predictor.model.model.model = [type("Head", (), {"linear": _FakeLayer()})()]
            layer = self.model.model[-1].linear  # the first call still runs the original
        else:
            layer = self.predictor.model.model.model[-1].linear
        layer.run(_FakeTensor(np.asarray(image, dtype=np.float32).reshape(-1)))


class TestFeatureExtractionHook(unittest.TestCase):
    def test_features_come_from_every_call_not_only_the_first(self):
        """#613: the hook must follow the predictor's copy; it used to fire on the first call only."""
        scanner = CardScanner.__new__(CardScanner)
        model = _FakeClassifier()
        scanner.get_yolo_cls = lambda name='yolo26l-cls.pt': model
        for i in range(3):
            feat = scanner.extract_yolo_features(np.array([i, 1.0, 2.0]))
            self.assertIsNotNone(feat, f"call {i + 1} returned no features")
            np.testing.assert_array_equal(feat, [i, 1.0, 2.0])
        self.assertFalse(model.model.model[-1].linear.hooks)  # every hook removed again
        self.assertFalse(model.predictor.model.model.model[-1].linear.hooks)


class TestLazyModels(unittest.TestCase):
    def test_models_load_on_first_use_and_unload_when_idle(self):
        created = []

        class FakeCardScanner:
            def __init__(self):
                created.append(self)
                self.device = "cpu"

        with patch.object(scanner_manager_module, "CardScanner", FakeCardScanner), \
             patch.object(scanner_manager_module, "SCANNER_AVAILABLE", True), \
             patch.object(scanner_manager_module, "IDLE_UNLOAD_SECONDS", 0):
            manager = ScannerManager()
            self.assertEqual(created, [])  # building the manager loads nothing
            self.assertIsNone(manager.loaded_scanner)
            worker = __import__("copy").copy(manager)  # the scan API's per-scan view
            self.assertIs(worker.scanner, created[0])
            self.assertIs(manager.loaded_scanner, created[0])  # shared, loaded once
            self.assertIs(manager.scanner, created[0])
            with manager.inference_lock:  # never while a scan runs
                self.assertFalse(manager.release_models())
            self.assertTrue(manager.release_models())
            self.assertIsNone(manager.loaded_scanner)
            self.assertIs(manager.scanner, created[1])  # loads again on the next scan
            self.assertEqual(len(created), 2)

    def test_a_pipeline_that_fails_to_load_is_reported_once(self):
        def broken():
            raise OSError("libtorch missing")

        with patch.object(scanner_manager_module, "CardScanner", broken), \
             patch.object(scanner_manager_module, "SCANNER_AVAILABLE", True):
            manager = ScannerManager()
            self.assertIsNone(manager.scanner)
            self.assertIn("libtorch missing", manager.scanner_load_error)
            self.assertIsNone(manager.scanner)


if __name__ == '__main__':
    unittest.main()
