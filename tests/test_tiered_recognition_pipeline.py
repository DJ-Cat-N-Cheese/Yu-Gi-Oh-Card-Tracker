import asyncio
import os
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from tests.mock_imports import import_with_module_mocks
from src.core.models import ApiCard, ApiCardImage, ApiCardSet
from src.core.utils import normalize_set_code_format_safe, normalize_card_name
from src.services.ygo_api import YugiohService
from src.services.scanner.models import CandidatePrinting, FallbackSuggestion, OCRResult, ScanResult
from src.services.scanner.fallback import DisabledFallbackRecognizer, FallbackRecognizer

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
select_compute_device = scanner_pipeline.select_compute_device
resolve_yolo_detect_model = scanner_pipeline.resolve_yolo_detect_model
ScannerManager = scanner_manager_module.ScannerManager

import pytest  # noqa: E402


class _ArtAgrees:
    """Art verification stand-in (#626): the artwork confirms the OCR's first candidate."""

    def verify(self, warped, cands):
        from src.services.scanner.verify import Verdict

        cid = cands[0][0]
        return Verdict(cid, cid, 0.9, 0.2, True)


@pytest.fixture(autouse=True)
def _art_verification_agrees(monkeypatch):
    monkeypatch.setattr(ScannerManager, "art_verifier", lambda self: _ArtAgrees())
parse_image_id_from_filename = scanner_manager_module.parse_image_id_from_filename


def _make_card(
    card_id: int,
    name: str,
    sets: list[tuple[str, str, int | None]],
    image_ids: list[int] | None = None,
    card_type: str = "Normal Monster",
) -> ApiCard:
    imgs = [
        ApiCardImage(
            id=iid,
            image_url=f"https://example.invalid/high/{iid}.jpg",
            image_url_small=f"https://example.invalid/small/{iid}.jpg",
        )
        for iid in (image_ids if image_ids is not None else [card_id])
    ]
    card_sets = [
        ApiCardSet(
            set_name="Test Set",
            set_code=code,
            set_rarity=rarity,
            image_id=img_id,
            variant_id=f"var-{card_id}-{code}-{rarity}-{img_id}",
        )
        for (code, rarity, img_id) in sets
    ]
    return ApiCard(
        id=card_id,
        name=name,
        type=card_type,
        frameType="normal",
        desc="Test description",
        card_sets=card_sets,
        card_images=imgs,
    )


def _make_synthetic_card_image(height: int = 219, width: int = 150) -> np.ndarray:
    """
    Creates a synthetic upright BGR card image matching Yu-Gi-Oh! layout asymmetry:
    dark/saturated upper artwork+title zone, bright low-saturation cream bottom description box.
    """
    img = np.zeros((height, width, 3), dtype=np.uint8)
    # Upper title + artwork zone: saturated dark blue/red (high saturation, low brightness)
    img[int(height * 0.05):int(height * 0.65), :] = (140, 30, 20)
    # Bottom cream description box: bright low-saturation cream
    img[int(height * 0.72):int(height * 0.95), int(width * 0.06):int(width * 0.94)] = (225, 232, 238)
    return img


# ---------------------------------------------------------------------------
# 1. O(1) Format-Safe Lookup Indexes & Alt-Art Download Fix
# ---------------------------------------------------------------------------

def test_format_safe_set_code_normalization_prevents_cross_format_collisions():
    # Same format class across languages match
    assert normalize_set_code_format_safe("LOB-EN001") == normalize_set_code_format_safe("LOB-DE001")
    assert normalize_set_code_format_safe("LOB-E001") == normalize_set_code_format_safe("LOB-G001")

    # Different format classes (2-letter vs 1-letter legacy vs 0-letter neutral) NEVER collide
    assert normalize_set_code_format_safe("LOB-EN001") != normalize_set_code_format_safe("LOB-E001")
    assert normalize_set_code_format_safe("LOB-EN001") != normalize_set_code_format_safe("LOB-001")
    assert normalize_set_code_format_safe("LOB-E001") != normalize_set_code_format_safe("LOB-001")


def test_ygo_api_o1_indexes_format_safe_alt_art_passcode_and_cross_language():
    service = YugiohService()
    en_bewd = _make_card(
        89631139,
        "Blue-Eyes White Dragon",
        sets=[
            ("LOB-EN001", "Ultra Rare", 89631139),
            ("LOB-E001", "Ultra Rare", 89631140),
            ("SDK-001", "Ultra Rare", 89631139),
        ],
        image_ids=[89631139, 89631140],
    )
    de_dm = _make_card(
        46986414,
        "Schwarzer Magier",
        sets=[("LOB-DE005", "Ultra Rare", 46986414)],
        image_ids=[46986414],
    )
    en_k = _make_card(
        1000001,
        "Känguru-Champion",
        sets=[("FET-EN036", "Rare", 1000001)],
        image_ids=[1000001],
    )

    service._cards_cache["en"] = [en_bewd, en_k]
    service._cards_cache["de"] = [de_dm]
    service._rebuild_card_lookups("en", service._cards_cache["en"])
    service._rebuild_card_lookups("de", service._cards_cache["de"])

    # Alt-art image_id resolves to base ApiCard
    assert service.get_card(89631140, "en") is en_bewd
    assert service.lookup_card_by_id_or_image(89631140, "en") is en_bewd

    # Exact set code O(1) lookup
    exact_hits = service.lookup_by_exact_set_code("lob-en001", "en")
    assert len(exact_hits) == 1
    assert exact_hits[0][0] is en_bewd
    assert exact_hits[0][1].set_code == "LOB-EN001"

    # Format-safe lookup: LOB-DE001 matches LOB-EN001 (2-letter), NOT LOB-E001 (1-letter)
    fmt_2_hits = service.lookup_by_format_safe_set_code("LOB-DE001", "en")
    assert [v.set_code for _, v in fmt_2_hits] == ["LOB-EN001"]

    # Format-safe lookup: LOB-G001 matches LOB-E001 (1-letter), NOT LOB-EN001 (2-letter)
    fmt_1_hits = service.lookup_by_format_safe_set_code("LOB-G001", "en")
    assert [v.set_code for _, v in fmt_1_hits] == ["LOB-E001"]

    # Passcode O(1) lookup (zero-padded 8-digit & int)
    assert service.lookup_by_passcode("01000001", "en") is en_k
    assert service.lookup_by_passcode(89631139, "en") is en_bewd

    # Normalized name O(1) lookup (accents/hyphens + cross-language fallback)
    assert service.lookup_by_normalized_name("Kanguru Champion", "en") is en_k
    assert service.lookup_by_normalized_name("Schwarzer Magier", "en", fallback_languages=True) is de_dm
    assert service.lookup_by_normalized_name("Schwarzer Magier", "en", fallback_languages=False) is None


# ---------------------------------------------------------------------------
# 2. Hardware Device Selector & Custom YOLO Model Hook
# ---------------------------------------------------------------------------

def test_select_compute_device_priority_and_safety():
    cuda_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)),
    )
    mps_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)),
    )
    cpu_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
    )
    broken_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: (_ for _ in ()).throw(RuntimeError("boom"))),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: (_ for _ in ()).throw(RuntimeError("boom")))),
    )

    assert select_compute_device(cuda_torch) == "cuda"
    assert select_compute_device(mps_torch) == "mps"
    assert select_compute_device(cpu_torch) == "cpu"
    assert select_compute_device(broken_torch) == "cpu"
    with patch.object(scanner_pipeline, "torch", None):
        assert select_compute_device(None) == "cpu"


def test_resolve_yolo_detect_model_custom_hook():
    with tempfile.TemporaryDirectory() as tmpdir:
        custom_path = os.path.join(tmpdir, "custom_card_model.pt")
        # Absent -> falls back cleanly
        assert resolve_yolo_detect_model("custom", custom_model_path=custom_path) == "yolov8l.pt"
        # Present -> selects custom model
        with open(custom_path, "wb") as f:
            f.write(b"weights")
        assert resolve_yolo_detect_model("custom", custom_model_path=custom_path) == custom_path
        assert resolve_yolo_detect_model("auto", custom_model_path=custom_path) == custom_path
        # Explicit other model is preserved
        assert resolve_yolo_detect_model("yolov8n-obb.pt", custom_model_path=custom_path) == "yolov8n-obb.pt"


# ---------------------------------------------------------------------------
# 3. Tier 0 Non-Card Rejection, 4-Way Orientation Check & No Debug Churn
# ---------------------------------------------------------------------------

def test_tier0_explicit_non_card_rejection_and_no_fallback_leak():
    scanner = CardScanner()
    scanner.find_card_contour = MagicMock(return_value=None)
    scanner.get_fallback_crop = MagicMock(side_effect=AssertionError("get_fallback_crop must not be called!"))

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    warped, meta = scanner.detect_and_orient_card(frame, prep_method="classic")

    assert warped is None
    assert meta["no_card_detected"] is True
    assert "no_card_contour" in meta["reason"]


def test_tier0_four_way_upright_orientation_check():
    scanner_pipeline.np = np
    scanner = CardScanner()
    upright = _make_synthetic_card_image()

    # 0 degrees -> stays upright (0)
    out_0, ang_0 = scanner.orient_upright_tier0(upright)
    assert ang_0 == 0
    assert out_0.shape == upright.shape

    # 180 degrees (upside-down) -> rotated back 180 degrees
    rot_180 = np.rot90(upright, k=2).copy()
    out_180, ang_180 = scanner.orient_upright_tier0(rot_180)
    assert ang_180 == 180
    assert scanner._layout_upright_score(out_180) > 50.0

    # 90 degrees CW (landscape) -> rotated back to portrait upright
    rot_90 = np.rot90(upright, k=-1).copy()
    out_90, ang_90 = scanner.orient_upright_tier0(rot_90)
    assert out_90.shape[0] > out_90.shape[1]
    assert ang_90 in (90, 270)
    assert scanner._layout_upright_score(out_90) > 50.0

    # 270 degrees CW (landscape other way) -> rotated back to portrait upright
    rot_270 = np.rot90(upright, k=1).copy()
    out_270, ang_270 = scanner.orient_upright_tier0(rot_270)
    assert out_270.shape[0] > out_270.shape[1]
    assert ang_270 in (90, 270)
    assert scanner._layout_upright_score(out_270) > 50.0


# ---------------------------------------------------------------------------
# 4. Vectorized NumPy Art NN + Filename Parsing Fix
# ---------------------------------------------------------------------------

def test_parse_image_id_from_filename_handles_suffixes():
    assert parse_image_id_from_filename("46986414.jpg") == 46986414
    assert parse_image_id_from_filename("46986414_high.jpg") == 46986414
    assert parse_image_id_from_filename("46986414_cropped.jpg") == 46986414
    assert parse_image_id_from_filename("/tmp/images/89631140_high.png") == 89631140
    assert parse_image_id_from_filename("not_a_card.jpg") is None
    assert parse_image_id_from_filename("") is None


def test_vectorized_numpy_art_nn_accuracy_and_latency(tmp_path):
    scanner_manager_module.np = np
    manager = ScannerManager()
    rng = np.random.default_rng(42)

    n_cards = 5000
    dim = 128
    vecs = rng.standard_normal((n_cards, dim)).astype(np.float32)
    from src.services.scanner import art_index as art_store

    index_dir = str(tmp_path)
    manager.art_index = art_store.write_index(index_dir, ((f"{100000 + i}_high.jpg", vecs[i]) for i in range(n_cards)))

    target_idx = 3456
    query = vecs[target_idx] + rng.normal(0, 0.01, size=dim).astype(np.float32)

    t0 = time.perf_counter()
    matches = manager.search_art_index(query, top_k=5)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert len(matches) == 5
    assert matches[0]["filename"] == f"{100000 + target_idx}_high.jpg"
    assert matches[0]["image_id"] == 100000 + target_idx
    assert matches[0]["score"] > 0.99
    assert elapsed_ms < 100.0, f"Vectorized 5k NN took {elapsed_ms:.2f}ms (expected <100ms)"


# ---------------------------------------------------------------------------
# 5. Calibrated Confidence, Multi-Rarity Guard, Off-Loop Matching & Tiered Cascade
# ---------------------------------------------------------------------------

def test_multi_rarity_guard_never_auto_accepts():
    service = YugiohService()
    ra02_card = _make_card(
        14558127,
        "Ash Blossom & Joyous Spring",
        sets=[
            ("RA02-EN001", "Super Rare", 14558127),
            ("RA02-EN001", "Ultra Rare", 14558127),
            ("RA02-EN001", "Secret Rare", 14558127),
            ("RA02-EN001", "Quarter Century Secret Rare", 14558127),
        ],
        image_ids=[14558127],
    )
    service._cards_cache["en"] = [ra02_card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    ocr = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="RA02-EN001 | Ash Blossom & Joyous Spring | 14558127",
        set_id="RA02-EN001",
        card_passcode="14558127",
        card_name="Ash Blossom & Joyous Spring",
        set_id_conf=98.0,
    )

    with patch.object(scanner_manager_module, "ygo_service", service):
        res = manager.find_best_match_sync(
            ocr,
            {"filename": "14558127_high.jpg", "score": 0.96},
            sharpness=250.0,
        )

    assert res["ambiguity"] is True
    assert res["auto_accept"] is False
    assert res["review_reason"] == "ambiguous_rarity"
    assert res["rarity_confidence"] == 0.0
    assert res["set_code_confidence"] >= 0.9
    assert res["card_confidence"] >= 0.9
    assert set(res["rarity_candidates"]) == {
        "Quarter Century Secret Rare",
        "Secret Rare",
        "Super Rare",
        "Ultra Rare",
    }


def test_single_rarity_high_confidence_auto_accepts_with_high_art_filename():
    service = YugiohService()
    card = _make_card(
        53129443,
        "Dark Hole",
        sets=[("LOB-EN052", "Super Rare", 53129443)],
        image_ids=[53129443],
        card_type="Spell Card",
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    ocr = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="LOB-EN052 | Dark Hole | 53129443",
        set_id="LOB-EN052",
        card_passcode="53129443",
        card_name="Dark Hole",
        set_id_conf=95.0,
    )

    with patch.object(scanner_manager_module, "ygo_service", service):
        res = manager.find_best_match_sync(
            ocr,
            {"filename": "53129443_cropped.jpg", "score": 0.92},
            sharpness=200.0,
        )

    assert res["auto_accept"] is True
    assert res["ambiguity"] is False
    assert res["review_reason"] is None
    assert res["rarity_confidence"] == 1.0
    assert res["art_confidence"] >= 0.90
    assert res["overall_confidence"] >= 0.85
    assert res["candidates"][0]["card_id"] == 53129443


def test_tiered_cascade_skips_tier2_on_tier1_resolve_and_escalates_on_low_conf():
    service = YugiohService()
    card = _make_card(
        53129443,
        "Dark Hole",
        sets=[("LOB-EN052", "Super Rare", 53129443)],
        image_ids=[53129443],
        card_type="Spell Card",
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    with tempfile.TemporaryDirectory() as tmpdir:
        manager = ScannerManager()
        manager.debug_dir = tmpdir
        manager.paused = False
        manager.scanner = MagicMock()
        manager.scanner._normalize_card_name = normalize_card_name
        manager.scanner.detect_rarity_visual.return_value = "Common (90%)"
        manager.scanner.detect_first_edition.return_value = False
        warped_img = _make_synthetic_card_image()
        manager.scanner.detect_and_orient_card.return_value = (
            warped_img,
            {"no_card_detected": False, "reason": None, "orientation_angle": 0, "sharpness": 200.0},
        )

        # Case 1: Tier 1 resolves cleanly -> exit_tier=1, Tier 2 NOT invoked, zero debug JPEGs written
        manager.scanner.ocr_scan_rois.return_value = OCRResult(
            engine="easyocr",
            scope="roi",
            raw_text="LOB-EN052 | Dark Hole | 53129443",
            set_id="LOB-EN052",
            card_passcode="53129443",
            card_name="Dark Hole",
            set_id_conf=96.0,
        )
        manager.scanner.ocr_scan_tier2.reset_mock()

        with patch.object(scanner_manager_module, "ygo_service", service):
            report_t1 = manager._process_scan(warped_img, {"tracks": ["easyocr"]})

        assert report_t1["exit_tier"] == 1
        assert report_t1["match_result"]["auto_accept"] is True
        manager.scanner.ocr_scan_tier2.assert_not_called()
        assert os.listdir(tmpdir) == []  # No debug JPEG churn when save_debug_images=False

        # Case 2: Tier 1 returns weak/empty OCR -> escalates to Tier 2 and recovers
        manager.scanner.ocr_scan_rois.return_value = OCRResult(
            engine="easyocr",
            scope="roi",
            raw_text="",
            set_id=None,
            set_id_conf=0.0,
        )
        manager.scanner.ocr_scan_tier2.return_value = [
            OCRResult(
                engine="easyocr",
                scope="roi_clahe",
                raw_text="LOB-EN052 | Dark Hole | 53129443",
                set_id="LOB-EN052",
                card_passcode="53129443",
                card_name="Dark Hole",
                set_id_conf=94.0,
            )
        ]

        with patch.object(scanner_manager_module, "ygo_service", service):
            report_t2 = manager._process_scan(warped_img, {"tracks": ["easyocr"]})

        assert report_t2["exit_tier"] == 2
        manager.scanner.ocr_scan_tier2.assert_called_once()
        assert report_t2["match_result"]["auto_accept"] is True


def test_tier3_fallback_recognizer_protocol_disabled_by_default_and_pluggable():
    manager = ScannerManager()
    assert isinstance(manager.fallback_recognizer, DisabledFallbackRecognizer)
    assert isinstance(manager.fallback_recognizer, FallbackRecognizer)
    assert manager.fallback_recognizer.is_local is True

    # Default disabled recognizer returns None
    res_default = ScanResult(auto_accept=False, review_reason="low_confidence")
    assert asyncio.run(manager.invoke_fallback_recognizer(res_default)) is None
    assert res_default.fallback_suggestion is None

    # Pluggable async adapter enriches unresolved result without auto-accepting
    class MockLocalVLM:
        name = "mock-mlx-vlm"
        is_local = True

        async def identify(self, warped_jpeg, candidates, roi_hints):
            return FallbackSuggestion(
                provider=self.name,
                card_name="Dark Magician",
                set_code="LOB-EN005",
                rarity="Ultra Rare",
                confidence=0.88,
                notes="mock local vlm",
            )

    adapter = MockLocalVLM()
    assert isinstance(adapter, FallbackRecognizer)
    manager.set_fallback_recognizer(adapter)

    unresolved = ScanResult(
        auto_accept=False,
        review_reason="low_confidence",
        candidates=[
            {
                "card_id": 46986414,
                "name": "Dark Magician",
                "set_code": "LOB-EN005",
                "rarity": "Ultra Rare",
                "score": 45.0,
            }
        ],
    )
    suggestion = asyncio.run(
        manager.invoke_fallback_recognizer(
            unresolved,
            ocr_res=OCRResult(engine="easyocr", raw_text="LOB-EN005", set_id="LOB-EN005"),
        )
    )
    assert suggestion is not None
    assert unresolved.fallback_suggestion["provider"] == "mock-mlx-vlm"
    assert unresolved.exit_tier == 3
    assert unresolved.auto_accept is False  # Tier 3 NEVER auto-accepts


def test_async_find_best_match_offloads_off_event_loop():
    service = YugiohService()
    card = _make_card(
        53129443,
        "Dark Hole",
        sets=[("LOB-EN052", "Super Rare", 53129443)],
        image_ids=[53129443],
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name
    ocr = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="LOB-EN052 | Dark Hole",
        set_id="LOB-EN052",
        card_name="Dark Hole",
        set_id_conf=92.0,
    )

    with patch.object(scanner_manager_module, "ygo_service", service), \
         patch.object(scanner_manager_module.asyncio, "to_thread", wraps=asyncio.to_thread) as mock_to_thread:
        res = asyncio.run(manager.find_best_match(ocr, None))

    mock_to_thread.assert_called_once()
    assert res["candidates"][0]["card_id"] == 53129443


# ---------------------------------------------------------------------------
# 6. Round 2 Review Fixes (R1-01 through R1-05)
# ---------------------------------------------------------------------------

def test_build_art_index_crops_full_card_to_roi_art_and_preserves_pre_cropped():
    """R1-01: _build_art_index normalizes full-card images to roi_art and preserves *_cropped.*."""
    with tempfile.TemporaryDirectory() as tmpdir:
        full_card = np.zeros((875, 600, 3), dtype=np.uint8)
        # Distinct marker inside roi_art=(50, 110, 500, 490)
        full_card[110:600, 50:550] = 77
        pre_cropped = np.full((300, 300, 3), 123, dtype=np.uint8)

        captured_inputs = {}
        manager = ScannerManager()
        manager.debug_dir = tmpdir
        manager.scanner = MagicMock()
        manager.scanner.width = 600
        manager.scanner.height = 875
        manager.scanner.roi_art = (50, 110, 500, 490)

        def _capture_feat(img):
            captured_inputs[len(captured_inputs)] = img
            return np.array([1.0, 0.0], dtype=np.float32)

        manager.scanner.extract_yolo_features.side_effect = _capture_feat

        with patch.object(scanner_manager_module, "cv2") as mock_cv2, \
             patch("os.listdir", return_value=["12345.jpg", "12345_cropped.jpg"]), \
             patch("os.path.exists", side_effect=lambda p: p == "data/images"):
            mock_cv2.imread.side_effect = [full_card, pre_cropped]
            mock_cv2.resize.side_effect = lambda im, dsize: im
            manager.art_index = {}
            manager._build_art_index()

        # Full-card image was cropped to roi_art (490, 500, 3)
        assert captured_inputs[0].shape == (490, 500, 3)
        assert int(captured_inputs[0][0, 0, 0]) == 77
        # Pre-cropped image was passed unchanged (300, 300, 3)
        assert captured_inputs[1].shape == (300, 300, 3)
        assert int(captured_inputs[1][0, 0, 0]) == 123


def test_unverified_scans_set_ambiguity_flag_for_ui_safety():
    """R1-02: Blurry, low-confidence, and Tier-3 fallback results never bypass UI confirmation."""
    service = YugiohService()
    card = _make_card(
        53129443,
        "Dark Hole",
        sets=[("LOB-EN052", "Super Rare", 53129443)],
        image_ids=[53129443],
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    # 1. Blurry scan with high OCR text -> auto_accept=False AND ambiguity=True
    ocr_strong = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="LOB-EN052 | Dark Hole | 53129443",
        set_id="LOB-EN052",
        card_passcode="53129443",
        card_name="Dark Hole",
        set_id_conf=96.0,
    )
    with patch.object(scanner_manager_module, "ygo_service", service):
        res_blur = manager.find_best_match_sync(ocr_strong, None, sharpness=10.0)
    assert res_blur["auto_accept"] is False
    assert res_blur["ambiguity"] is True
    assert res_blur["review_reason"] == "blur"

    # 2. Low-confidence single-candidate name-only scan -> auto_accept=False AND ambiguity=True
    ocr_name_only = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="Dark Hole",
        card_name="Dark Hole",
        set_id=None,
        set_id_conf=0.0,
    )
    with patch.object(scanner_manager_module, "ygo_service", service):
        res_low = manager.find_best_match_sync(ocr_name_only, None, sharpness=200.0)
    assert len(res_low["candidates"]) == 1
    assert res_low["auto_accept"] is False
    assert res_low["ambiguity"] is True
    assert res_low["review_reason"] == "low_confidence"

    # 3. Tier-3 fallback suggestion -> auto_accept=False AND ambiguity_flag=True
    class _MockVLM:
        name = "mock-vlm"
        is_local = True

        async def identify(self, warped_jpeg, candidates, roi_hints):
            return FallbackSuggestion(provider=self.name, card_name="Dark Hole", set_code="LOB-EN052", confidence=0.9)

    manager.set_fallback_recognizer(_MockVLM())
    scan_res = ScanResult(auto_accept=False, ambiguity_flag=False, review_reason="low_confidence")
    asyncio.run(manager.invoke_fallback_recognizer(scan_res))
    assert scan_res.auto_accept is False
    assert scan_res.ambiguity_flag is True


def test_tier0_rejects_full_frame_random_noise_with_real_cv2():
    """R1-03: Full-frame 1280x720 random noise is rejected at Tier 0 (no_card_detected=True)."""
    import pytest
    try:
        import cv2 as real_cv2
    except ImportError:
        pytest.skip("cv2 not installed in lightweight CI environment")

    rng = np.random.default_rng(12345)
    noise_frame = rng.integers(0, 256, size=(720, 1280, 3), dtype=np.uint8)

    with patch.object(scanner_pipeline, "cv2", real_cv2), \
         patch.object(scanner_pipeline, "np", np):
        scanner = CardScanner()
        warped, meta = scanner.detect_and_orient_card(noise_frame, prep_method="classic")

    assert warped is None
    assert meta["no_card_detected"] is True


def test_zero_sharpness_triggers_blur_review_and_none_when_cv2_missing():
    """R1-04: sharpness=0.0 triggers blur review; compute_sharpness returns None without cv2."""
    service = YugiohService()
    card = _make_card(
        53129443,
        "Dark Hole",
        sets=[("LOB-EN052", "Super Rare", 53129443)],
        image_ids=[53129443],
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    ocr = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="LOB-EN052 | Dark Hole | 53129443",
        set_id="LOB-EN052",
        card_passcode="53129443",
        card_name="Dark Hole",
        set_id_conf=96.0,
    )
    with patch.object(scanner_manager_module, "ygo_service", service):
        res = manager.find_best_match_sync(ocr, None, sharpness=0.0)

    assert res["auto_accept"] is False
    assert res["ambiguity"] is True
    assert res["review_reason"] == "blur"

    with patch.object(scanner_pipeline, "cv2", None):
        scanner = CardScanner()
        assert scanner.compute_sharpness(np.zeros((100, 100, 3), dtype=np.uint8)) is None


def test_worker_fast_path_populates_cached_image_path():
    """R1-05: _build_scan_result_from_match populates image_path when local cached image exists."""
    with tempfile.TemporaryDirectory() as tmpdir:
        cached_high = os.path.join(tmpdir, "53129443_high.jpg")
        with open(cached_high, "wb") as f:
            f.write(b"fake-jpg")

        manager = ScannerManager()
        ocr = OCRResult(engine="easyocr", scope="roi", raw_text="LOB-EN052", set_id="LOB-EN052", set_id_conf=95.0)
        match_res = {
            "ambiguity": False,
            "auto_accept": True,
            "card_confidence": 0.95,
            "set_code_confidence": 0.95,
            "rarity_confidence": 1.0,
            "art_confidence": 1.0,
            "overall_confidence": 0.96,
            "review_reason": None,
            "rarity_candidates": ["Super Rare"],
            "candidates": [
                {
                    "card_id": 53129443,
                    "name": "Dark Hole",
                    "set_code": "LOB-EN052",
                    "rarity": "Super Rare",
                    "score": 140.0,
                    "image_id": 53129443,
                    "variant_id": "v1",
                }
            ],
        }

        with patch.object(scanner_manager_module.image_manager, "images_dir", tmpdir):
            result = manager._build_scan_result_from_match(ocr_res=ocr, match_res=match_res)

        assert result.image_path == cached_high



def test_fuzzy_name_scores_lower_and_never_auto_accepts_alone():
    """#575 R1-03: an approximate name read counts less than an exact one and routes to review."""
    service = YugiohService()
    card = _make_card(53129443, "Dark Hole", sets=[("LOB-EN052", "Super Rare", 53129443)],
                      image_ids=[53129443], card_type="Spell Card")
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])
    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    def match(art=None, **fuzzy):
        ocr = OCRResult(engine="easyocr", scope="roi", raw_text="LOB-EN052 | Dark Hole", set_id="LOB-EN052",
                        card_name="Dark Hole", set_id_conf=95.0, **fuzzy)
        with patch.object(scanner_manager_module, "ygo_service", service):
            return manager.find_best_match_sync(ocr, art, sharpness=200.0)

    exact = match()
    fuzzy = match(card_name_fuzzy=True)
    close = match(card_name_fuzzy=True, card_name_alternatives=["Dark Hale"])
    assert fuzzy["candidates"][0]["score"] < exact["candidates"][0]["score"]
    assert fuzzy["ambiguity"] is True and fuzzy["auto_accept"] is False
    assert exact["auto_accept"] is True and exact["review_reason"] is None
    assert fuzzy["review_reason"] == "fuzzy_name"
    assert close["ambiguity"] is True and close["auto_accept"] is False and close["review_reason"] == "fuzzy_name"
    # Even with the artwork confirmed, another equally close real name keeps it in review.
    art = {"filename": "53129443_cropped.jpg", "score": 0.92}
    assert match(art, card_name_fuzzy=True, card_name_alternatives=["Dark Hale"])["review_reason"] == "fuzzy_name"


def test_conflicting_card_signals_cannot_confirm_printing():
    manager = ScannerManager()
    manager.scanner = CardScanner()
    card = _make_card(53129443, "Dark Hole", [("LOB-EN052", "Super Rare", 53129443)])
    read = OCRResult(engine="easyocr", raw_text="", set_id="LOB-EN052", set_id_conf=97)
    wrong_art = {"filename": "11111111.jpg", "score": 0.99}
    for ocr, art in [
        (read, wrong_art),
        (read.model_copy(update={"card_name": card.name}), wrong_art),
        (read.model_copy(update={"card_name": card.name, "card_passcode": "11111111"}), None),
    ]:
        match = manager.find_best_match_sync(ocr, art, cards_override=[card])
        assert not match["auto_accept"]
        assert match["review_reason"] == "conflicting_evidence"

    other = read.model_copy(update={"set_id": "LOB-EN053", "card_name": card.name})
    merged = manager._pick_best_ocr_from_list([read, other])
    assert not manager.find_best_match_sync(merged, None, cards_override=[card])["auto_accept"]
    fuzzy = OCRResult(engine="easyocr", raw_text="", card_name=card.name,
                      card_name_fuzzy=True, card_name_alternatives=["Dark Hale"])
    merged = manager._pick_best_ocr_from_list([read, fuzzy])
    assert merged.card_name_fuzzy and merged.card_name_alternatives == ["Dark Hale"]


def test_catalog_membership_does_not_inflate_ocr_confidence():
    scanner = CardScanner()
    scanner.valid_set_codes = {"LOB-EN052"}
    assert scanner._parse_set_id(["LOB-EN052"], [0.12]) == ("LOB-EN052", 0.12, "EN")


@pytest.mark.parametrize("mixed_burst", [False, True])
def test_geometric_confirmation_can_skip_expensive_second_ocr(tmp_path, monkeypatch, mixed_burst):
    monkeypatch.chdir(tmp_path)
    images = tmp_path / "data" / "images"
    images.mkdir(parents=True)
    (images / "53129443.jpg").touch()
    card = _make_card(53129443, "Dark Hole", [("LOB-EN052", "Super Rare", 53129443)])
    service = YugiohService()
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", [card])
    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name
    frame = np.zeros((875, 600, 3), dtype=np.uint8)
    manager.scanner.detect_and_orient_card.return_value = frame, {"sharpness": 200}
    manager.paused = False
    manager.scanner.ocr_scan_rois.return_value = OCRResult(
        engine="easyocr", raw_text="", set_id="LOB-EN052", set_id_conf=98)
    manager.scanner.match_artwork.return_value = ("53129443.jpg", 42)
    extras = None
    if mixed_burst:
        extras = [frame.copy(), frame.copy()]
        manager.scanner.detect_and_orient_card.side_effect = [
            (frame, {"sharpness": 200}),
            (extras[0], {"reason": "stack_outline"}),
            (extras[1], {"sharpness": 210}),
        ]
    with patch.object(scanner_manager_module, "ygo_service", service), patch.object(
        scanner_manager_module, "_align_burst_frame", side_effect=lambda _, other: other
    ) as align:
        report = manager._process_scan(frame, {"tracks": ["easyocr"]}, extra_frames=extras)
    if mixed_burst:
        assert report["frame_count"] == 2
        assert align.call_count == 1 and align.call_args.args[1] is extras[1]
    assert report["match_result"]["auto_accept"]
    assert report["art_match_yolo"]["method"] == "orb"
    manager.scanner.ocr_scan_tier2.assert_not_called()


@pytest.mark.parametrize("reason", ["stack_outline", "possible_copy"])
def test_uncertain_capture_always_requires_review(reason):
    from src.services.review_queue import should_route_to_review

    match = dict(auto_accept=True, candidates=[{"card_id": 1, "set_code": "ABC-EN001"}])
    ScannerManager._apply_capture_review(match, reason)
    assert not match["auto_accept"] and match["ambiguity"]
    assert should_route_to_review(match)[0]
    assert match["review_reason"] == reason


def test_print_strip_only_reorders_verified_review_candidates():
    mgr = ScannerManager()
    mgr.scanner = MagicMock()
    mgr.scanner.read_print_strip.return_value = "ABC-EN002"
    a = {"card_id": 1, "set_code": "ABC-EN001"}
    b = {"card_id": 1, "set_code": "ABC-EN002"}
    c = {"card_id": 2, "set_code": "ABC-EN002"}
    match = dict(candidates=[a, b, c], auto_accept=False)
    report = {"steps": []}
    with patch.object(scanner_manager_module.ygo_service, "lookup_card_by_id_or_image",
                      return_value=SimpleNamespace(type="Pendulum Effect Monster")):
        mgr._review_print_strip(None, match, report, "easyocr")
        mgr.scanner.read_print_strip.assert_not_called()
        match["identity_confident"] = True
        mgr._review_print_strip(None, match, report, "easyocr")
        mgr.scanner.read_print_strip.assert_called_once_with(None, True, "easyocr")
    assert match["candidates"] == [b, a, c]
    assert not match["auto_accept"]
