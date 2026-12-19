import os
import tempfile
from unittest.mock import MagicMock, patch

import numpy as np

from tests.mock_imports import import_with_module_mocks
from src.core.models import ApiCard, ApiCardImage, ApiCardSet
from src.core.utils import normalize_card_name
from src.services.ygo_api import YugiohService
from src.services.scanner.models import OCRResult, ScanResult
from src.services.scanner.rarity_classifier import (
    RARITY_TIERS,
    ROI_1ST_ED_LEGACY,
    ROI_1ST_ED_SERIES9,
    ROI_ART,
    ROI_BORDER_LEFT,
    ROI_BORDER_RIGHT,
    ROI_DESC,
    ROI_NAME,
    CalibratedLogReg,
    CharTrigramLangFallback,
    MultiFrameRarityClassifier,
    compute_art_descriptor,
    constrain_with_db_rarities,
    detect_edition_from_frames,
    extract_multiframe_features,
    map_db_rarity_to_tier,
    match_alt_art_multiframe,
    parse_set_code_language,
)

_SCANNER_MOCKS = {
    "cv2": MagicMock(),
    "torch": MagicMock(),
    "ultralytics": MagicMock(),
    "langdetect": MagicMock(),
    "easyocr": MagicMock(),
    "keras_ocr": MagicMock(),
    "doctr": MagicMock(),
    "doctr.io": MagicMock(),
    "doctr.models": MagicMock(),
    "mmocr": MagicMock(),
    "mmocr.apis": MagicMock(),
}

scanner_pipeline = import_with_module_mocks(
    "src.services.scanner.pipeline",
    _SCANNER_MOCKS,
    purge=("src.services.scanner",),
)
scanner_manager_module = import_with_module_mocks(
    "src.services.scanner.manager",
    {**_SCANNER_MOCKS, "src.services.scanner.pipeline": scanner_pipeline},
    purge=("src.services.scanner",),
)

CardScanner = scanner_pipeline.CardScanner
ScannerManager = scanner_manager_module.ScannerManager


# ---------------------------------------------------------------------------
# Synthetic Card Burst Generators (pure NumPy, deterministic, zero disk I/O)
# ---------------------------------------------------------------------------

def _base_card_canvas() -> np.ndarray:
    """Creates a clean 875x600 BGR card frame with matte surfaces."""
    img = np.full((875, 600, 3), (120, 125, 130), dtype=np.uint8)
    # Matte name box
    nx, ny, nw, nh = ROI_NAME
    img[ny : ny + nh, nx : nx + nw] = (145, 148, 152)
    # Matte art box
    ax, ay, aw, ah = ROI_ART
    img[ay : ay + ah, ax : ax + aw] = (110, 95, 85)
    # Matte borders
    for bx, by, bw, bh in (ROI_BORDER_LEFT, ROI_BORDER_RIGHT):
        img[by : by + bh, bx : bx + bw] = (105, 110, 115)
    return img


def _make_rarity_burst(tier: str, n_frames: int = 5, flat_light: bool = False) -> list[np.ndarray]:
    """
    Synthesizes a 5-frame tilt burst with physically distinct optical cues for
    each of the 6 canonical rarity tiers (or flat-light ambiguous illumination).
    """
    frames: list[np.ndarray] = []
    nx, ny, nw, nh = ROI_NAME
    ax, ay, aw, ah = ROI_ART
    yy_a, xx_a = np.mgrid[0:ah, 0:aw].astype(np.float32)

    for t in range(n_frames):
        phase = 0.0 if flat_light else (t / max(1, n_frames - 1)) * 2.0 * np.pi
        img = _base_card_canvas().astype(np.float32)

        if flat_light:
            # Uniform saturated art with almost zero temporal variation across frames
            img[ay : ay + ah, ax : ax + aw, 0] = 70.0 + 40.0 * np.sin(xx_a / 25.0)
            img[ay : ay + ah, ax : ax + aw, 1] = 160.0 + 30.0 * np.cos(yy_a / 25.0)
            img[ay : ay + ah, ax : ax + aw, 2] = 190.0
            frames.append(np.clip(img, 0, 255).astype(np.uint8))
            continue

        if tier == "Common":
            # Subtle sensor noise only; matte name, matte art, matte border
            img += (t - 2) * 0.3

        elif tier == "Rare":
            # Silver metallic name foil sweeping across ROI_NAME, matte art & border
            cx = int((0.15 + 0.17 * t) * nw)
            x0, x1 = max(0, cx - 55), min(nw, cx + 55)
            img[ny : ny + nh, nx + x0 : nx + x1] = (235.0, 235.0, 238.0)
            img[ny + 10 : ny + nh - 10, nx + 20 : nx + nw - 20 : 8] = (220.0, 222.0, 225.0)

        elif tier == "Super Rare":
            # Matte name, strong rainbow chroma sweep across art box, matte border
            wave = np.sin(xx_a / 32.0 + phase)
            wave2 = np.cos(yy_a / 36.0 - phase)
            img[ay : ay + ah, ax : ax + aw, 0] = 128.0 + 95.0 * wave
            img[ay : ay + ah, ax : ax + aw, 1] = 128.0 + 95.0 * wave2
            img[ay : ay + ah, ax : ax + aw, 2] = 128.0 - 90.0 * wave

        elif tier == "Ultra Rare":
            # Gold metallic name foil (high b*, gold HSV hue) + rainbow holo art
            img[ny : ny + nh, nx : nx + nw] = (25.0, 180.0 + 14.0 * t, 220.0 + 7.0 * t)
            wave = np.sin(xx_a / 30.0 + phase)
            wave2 = np.cos(yy_a / 34.0 - phase)
            img[ay : ay + ah, ax : ax + aw, 0] = 125.0 + 95.0 * wave
            img[ay : ay + ah, ax : ax + aw, 1] = 125.0 + 90.0 * wave2
            img[ay : ay + ah, ax : ax + aw, 2] = 125.0 - 85.0 * wave

        elif tier == "Secret Rare":
            # Silver metallic name + strong 45-degree diagonal Secret Rare foil lines in art
            cx = int((0.15 + 0.17 * t) * nw)
            x0, x1 = max(0, cx - 60), min(nw, cx + 60)
            img[ny : ny + nh, nx + x0 : nx + x1] = (238.0, 240.0, 242.0)
            diag = np.sin((xx_a + yy_a) / 4.5 + phase)
            img[ay : ay + ah, ax : ax + aw, 0] = 128.0 + 100.0 * diag
            img[ay : ay + ah, ax : ax + aw, 1] = 128.0 + 95.0 * np.cos((xx_a + yy_a) / 4.5 + phase)
            img[ay : ay + ah, ax : ax + aw, 2] = 128.0 - 95.0 * diag

        elif tier == "Textured Holo":
            # Full-card holo: textured/rainbow borders + holo art + metallic name
            img[ny : ny + nh, nx : nx + nw] = (230.0, 215.0 + 8.0 * t, 235.0)
            diag = np.sin((xx_a + yy_a) / 5.0 + phase)
            img[ay : ay + ah, ax : ax + aw, 0] = 128.0 + 95.0 * diag
            img[ay : ay + ah, ax : ax + aw, 1] = 128.0 + 90.0 * np.cos((xx_a - yy_a) / 5.0 + phase)
            img[ay : ay + ah, ax : ax + aw, 2] = 128.0 - 90.0 * diag
            for bx, by, bw, bh in (ROI_BORDER_LEFT, ROI_BORDER_RIGHT):
                yy_b, xx_b = np.mgrid[0:bh, 0:bw].astype(np.float32)
                b_wave = np.sin((xx_b + yy_b) / 3.5 + phase)
                img[by : by + bh, bx : bx + bw, 0] = 128.0 + 105.0 * b_wave
                img[by : by + bh, bx : bx + bw, 1] = 128.0 + 100.0 * np.cos((xx_b - yy_b) / 3.5 + phase)
                img[by : by + bh, bx : bx + bw, 2] = 128.0 - 100.0 * b_wave

        frames.append(np.clip(img, 0, 255).astype(np.uint8))
    return frames


def _make_card(
    card_id: int,
    name: str,
    sets: list[tuple[str, str, int | None]],
    image_ids: list[int] | None = None,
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
        type="Effect Monster",
        frameType="effect",
        desc="Test description",
        card_sets=card_sets,
        card_images=imgs,
    )


# ---------------------------------------------------------------------------
# 1. Multi-Frame Rarity Classification, DB Narrowing & Calibration Profile
# ---------------------------------------------------------------------------

def test_multiframe_rarity_classifier_separates_all_six_tiers():
    clf = MultiFrameRarityClassifier(calibration_path=None)
    for tier in RARITY_TIERS:
        burst = _make_rarity_burst(tier, n_frames=5)
        res = clf.classify_frames(burst)
        assert res["visual_tier"] == tier, f"Expected {tier}, got {res['visual_tier']} ({res['tier_probs']})"
        assert res["frame_count"] == 5


def test_single_frame_graceful_fallback_never_overclaims():
    clf = MultiFrameRarityClassifier(calibration_path=None)
    single_ultra = [_make_rarity_burst("Ultra Rare", n_frames=5)[2]]
    res = clf.classify_frames(single_ultra)
    assert res["frame_count"] == 1
    assert res["visual_tier"] in RARITY_TIERS
    assert res["rarity_auto_accept"] is False


def test_db_constrained_narrowing_and_ra01_ra02_non_guessing_guard():
    clf = MultiFrameRarityClassifier(calibration_path=None)

    # Case A: Single DB rarity -> deterministic accept
    single_res = clf.classify_frames(_make_rarity_burst("Common"), db_plausible_rarities=["Super Rare"])
    assert single_res["rarity_auto_accept"] is True
    assert single_res["pred_rarity"] == "Super Rare"
    assert single_res["rarity_confidence"] == 1.0

    # Case B: Distinct multi-DB rarities with strong Ultra Rare tilt burst -> narrows cleanly
    ultra_res = clf.classify_frames(
        _make_rarity_burst("Ultra Rare", n_frames=5),
        db_plausible_rarities=["Common", "Ultra Rare"],
    )
    assert ultra_res["rarity_auto_accept"] is True
    assert ultra_res["pred_rarity"] == "Ultra Rare"
    assert ultra_res["rarity_confidence"] >= 0.95
    assert ultra_res["rarity_margin"] >= 0.45
    assert ultra_res["rarity_candidates"][0] == "Ultra Rare"

    # Case C: RA01/RA02 flat-light -> NEVER guesses, routes to review with ranked candidates
    ra_rarities = [
        "Super Rare",
        "Ultra Rare",
        "Secret Rare",
        "Quarter Century Secret Rare",
        "Prismatic Collector's Rare",
        "Prismatic Ultimate Rare",
    ]
    flat_res = clf.classify_frames(
        _make_rarity_burst("Ultra Rare", n_frames=5, flat_light=True),
        db_plausible_rarities=ra_rarities,
    )
    assert flat_res["rarity_auto_accept"] is False
    assert flat_res["ambiguity"] is True
    assert flat_res["review_reason"] == "ambiguous_rarity"
    assert len(flat_res["rarity_candidates"]) == len(ra_rarities)

    # Case D: RA01/RA02 textured sub-tier collision (QCR vs PCR vs PUR all -> Textured Holo)
    # Even with a crystal-clear Textured Holo burst, NEVER silently guesses among sub-tiers!
    tex_res = clf.classify_frames(
        _make_rarity_burst("Textured Holo", n_frames=5),
        db_plausible_rarities=ra_rarities,
    )
    assert tex_res["rarity_auto_accept"] is False
    assert tex_res["ambiguity"] is True
    assert tex_res["review_reason"] == "ambiguous_rarity"
    assert set(tex_res["rarity_candidates"][:3]) == {
        "Quarter Century Secret Rare",
        "Prismatic Collector's Rare",
        "Prismatic Ultimate Rare",
    }


def test_local_calibration_profile_save_load_roundtrip():
    rng = np.random.default_rng(42)
    X = np.vstack([extract_multiframe_features(_make_rarity_burst(t, n_frames=3)) for t in RARITY_TIERS])
    # Repeat with tiny jitter to create a clean 24-sample calibration set
    X_cal = np.vstack([X + rng.normal(0.0, 0.05, size=X.shape) for _ in range(4)])
    y_cal = np.tile(np.arange(len(RARITY_TIERS)), 4)

    model = CalibratedLogReg(n_classes=len(RARITY_TIERS), l2_reg=0.5, use_quad=True)
    model.fit(X_cal, y_cal)
    logits = model.logits(X_cal)
    temp = model.calibrate_temperature(logits, y_cal)
    assert 0.25 <= temp <= 5.0

    with tempfile.TemporaryDirectory() as tmpdir:
        cal_path = os.path.join(tmpdir, "rarity_calibration.json")
        clf_save = MultiFrameRarityClassifier(calibration_path=None, tau_conf=0.93, tau_margin=0.40)
        clf_save.calibrated_model = model
        clf_save.save_calibration(cal_path)
        assert os.path.exists(cal_path)

        clf_load = MultiFrameRarityClassifier(calibration_path=cal_path)
        assert clf_load.calibrated_model is not None
        assert clf_load.tau_conf == 0.93
        assert clf_load.tau_margin == 0.40
        probs, _ = clf_load.predict_tier_probs(_make_rarity_burst("Secret Rare", n_frames=3))
        assert RARITY_TIERS[int(np.argmax(probs))] == "Secret Rare"


# ---------------------------------------------------------------------------
# 2. Edition Detection (roi_1st_ed overlap fix + adversarial card-text traps)
# ---------------------------------------------------------------------------

def test_roi_1st_ed_has_zero_overlap_with_roi_art():
    scanner = CardScanner()
    art_bottom = scanner.roi_art[1] + scanner.roi_art[3]
    assert scanner.roi_1st_ed[1] >= art_bottom, (
        f"roi_1st_ed y={scanner.roi_1st_ed[1]} overlaps roi_art bottom y={art_bottom}"
    )
    assert ROI_1ST_ED_LEGACY[1] >= ROI_ART[1] + ROI_ART[3]


def test_edition_detection_pre_series9_series9_and_adversarial_traps():
    # 1. Unlimited card with adversarial "Special Edition" / "Limited Edition" in card description
    unlimited_frames = [_base_card_canvas() for _ in range(3)]
    ed_unlim = detect_edition_from_frames(unlimited_frames, roi_1st_ed_text="")
    assert ed_unlim["edition"] == "Unlimited"
    assert ed_unlim["first_edition"] is False
    assert ed_unlim["accepted"] is True

    # Legacy text-only fallback also rejects adversarial traps
    scanner = CardScanner()
    assert scanner.detect_first_edition(["This Special Edition monster cannot be Normal Summoned."]) is False
    assert scanner.detect_first_edition(["Limited Edition promo card text"]) is False
    assert scanner.detect_first_edition(["1st Edition"]) is True

    # 2. Pre-Series 9 1st Edition ink inside ROI_1ST_ED_LEGACY
    first_ed_frames = []
    for _ in range(3):
        f = _base_card_canvas()
        x, y, w, h = ROI_1ST_ED_LEGACY
        f[y + 8 : y + 24, x + 15 : x + 125] = (15, 15, 15)
        first_ed_frames.append(f)
    ed_1st = detect_edition_from_frames(first_ed_frames, roi_1st_ed_text="1st Edition")
    assert ed_1st["edition"] == "1st Edition"
    assert ed_1st["first_edition"] is True
    assert ed_1st["accepted"] is True

    # 3. Series 9+ bottom-left Limited Edition ink inside ROI_1ST_ED_SERIES9
    lim_frames = []
    for _ in range(3):
        f = _base_card_canvas()
        x, y, w, h = ROI_1ST_ED_SERIES9
        f[y + 10 : y + 30, x + 20 : x + 150] = (15, 15, 15)
        lim_frames.append(f)
    ed_lim = detect_edition_from_frames(lim_frames, roi_1st_ed_text="LIMITED EDITION")
    assert ed_lim["edition"] == "Limited Edition"
    assert ed_lim["first_edition"] is False
    assert ed_lim["accepted"] is True

    # 4. Ink present in roi_1st_ed but OCR unreadable -> abstain ("Uncertain")
    ed_unc = detect_edition_from_frames(first_ed_frames, roi_1st_ed_text="")
    assert ed_unc["edition"] == "Uncertain"
    assert ed_unc["accepted"] is False


# ---------------------------------------------------------------------------
# 3. Multilingual Language Detection (Set-Code + CharTrigramLangFallback)
# ---------------------------------------------------------------------------

def test_multilingual_language_set_code_legacy_occluded_and_glare_routing():
    det = CharTrigramLangFallback()

    # Standard 2-letter & AE codes
    for code, expected in [
        ("LOB-EN001", "EN"),
        ("RA02-DE052", "DE"),
        ("MP24-FR010", "FR"),
        ("DUDE-IT003", "IT"),
        ("BLMR-ES044", "ES"),
        ("AGOV-PT019", "PT"),
        ("LOB-AE001", "EN"),
    ]:
        lang, conf, src = det.detect(code)
        assert lang == expected
        assert conf >= 0.99
        assert src == "set_code"

    # Legacy 1-letter codes
    for code, expected in [
        ("LOB-E001", "EN"),
        ("LOB-G001", "DE"),
        ("LOB-F001", "FR"),
        ("LOB-I001", "IT"),
        ("LOB-S001", "ES"),
        ("LOB-P001", "PT"),
    ]:
        assert parse_set_code_language(code) == expected
        lang, conf, src = det.detect(code)
        assert lang == expected
        assert src == "set_code"

    # Occluded / neutral set codes (LOB-001 / None) -> CharTrigramLangFallback
    occluded_samples = [
        ("EN", "1st Edition", "When this monster is Summoned target one card your opponent controls and destroy it."),
        ("DE", "1. Auflage", "Falls diese Karte beschworen wird waehle ein Monster das dein Gegner kontrolliert."),
        ("FR", "1re Edition", "Lorsque cette carte est Invoquee ciblez un monstre controle par votre adversaire."),
        ("IT", "1a Edizione", "Quando questa carta viene Evocata scegli come bersaglio un mostro del tuo avversario."),
        ("ES", "1a Edicion", "Cuando esta carta es Invocada selecciona un monstruo que controle tu adversario."),
        ("PT", "1a Edicao", "Quando este card for Invocado escolha um monstro que seu oponente controla."),
    ]
    for expected_lang, ed_cue, desc in occluded_samples:
        lang, conf, src = det.detect("LOB-001", roi_1st_ed_text=ed_cue, desc_text=desc)
        assert lang == expected_lang, f"Expected {expected_lang}, got {lang} ({conf}, {src})"
        assert src == "text_fallback"
        assert conf >= 0.72

    # Heavy-glare / garbled short fragment -> abstains to Review Queue!
    g_lang, g_conf, g_src = det.detect(None, roi_1st_ed_text="", desc_text="x?1a 0?q")
    assert g_src == "fallback_uncertain"
    assert g_conf < 0.72


# ---------------------------------------------------------------------------
# 4. Constrained Alt-Art (image_id) Discrimination & Close-Tie Routing
# ---------------------------------------------------------------------------

def test_constrained_alt_art_discrimination_and_close_tie_routing():
    ax, ay, aw, ah = ROI_ART
    yy, xx = np.mgrid[0:ah, 0:aw].astype(np.float32)

    # Two distinct artworks for Blue-Eyes White Dragon
    art_1 = np.zeros((ah, aw, 3), dtype=np.uint8)
    art_1[:, :, 0] = np.clip(210 - 0.3 * xx, 0, 255).astype(np.uint8)  # Blue sky left
    art_1[:, :, 2] = np.clip(40 + 0.25 * yy, 0, 255).astype(np.uint8)

    art_2 = np.zeros((ah, aw, 3), dtype=np.uint8)
    art_2[:, :, 2] = np.clip(220 - 0.25 * yy, 0, 255).astype(np.uint8)  # Fiery red top
    art_2[:, :, 1] = np.clip(50 + 0.35 * xx, 0, 255).astype(np.uint8)

    ref_desc = {
        89631139: compute_art_descriptor(art_1),
        89631140: compute_art_descriptor(art_2),
    }

    # Build a 3-frame burst of art_2 with a glare spot moving across frames
    burst = []
    for t in range(3):
        f = _base_card_canvas()
        f[ay : ay + ah, ax : ax + aw] = art_2.copy()
        f[ay + 40 + t * 50 : ay + 90 + t * 50, ax + 50 : ax + 120] = (255, 255, 255)
        burst.append(f)

    res = match_alt_art_multiframe(burst, ref_desc, tau_margin=0.04)
    assert res["accepted"] is True
    assert res["best_image_id"] == 89631140
    assert res["alt_art_confidence"] >= 0.85
    assert len(res["alt_art_candidates"]) == 2

    # Close-tie artworks (nearly identical descriptors) -> routes to review!
    near_dup = art_2.copy()
    near_dup[0:10, 0:10] = (255, 0, 0)
    tie_refs = {
        89631140: compute_art_descriptor(art_2),
        89631141: compute_art_descriptor(near_dup),
    }
    tie_res = match_alt_art_multiframe(burst, tie_refs, tau_margin=0.04)
    assert tie_res["accepted"] is False
    assert tie_res["margin"] < 0.04


# ---------------------------------------------------------------------------
# 5. ScannerManager Integration: submit_frame_burst, DB Narrowing & Uncertainty
# ---------------------------------------------------------------------------

def test_manager_find_best_match_with_multiframe_rarity_alt_art_and_uncertainty():
    service = YugiohService()
    card = _make_card(
        89631139,
        "Blue-Eyes White Dragon",
        sets=[
            ("RA01-EN001", "Common", 89631139),
            ("RA01-EN001", "Ultra Rare", 89631139),
        ],
        image_ids=[89631139, 89631140],
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    ocr = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="RA01-EN001 | Blue-Eyes White Dragon | 89631139",
        set_id="RA01-EN001",
        card_passcode="89631139",
        card_name="Blue-Eyes White Dragon",
        set_id_conf=98.0,
    )

    clf = MultiFrameRarityClassifier(calibration_path=None)
    ultra_analysis = clf.classify_frames(_make_rarity_burst("Ultra Rare", n_frames=5))

    # 1. Confident multi-frame Ultra Rare narrows DB candidates and auto-accepts!
    with patch.object(scanner_manager_module, "ygo_service", service):
        res_ok = manager.find_best_match_sync(
            ocr,
            {"filename": "89631139.jpg", "score": 0.95},
            sharpness=220.0,
            rarity_analysis=ultra_analysis,
            edition_analysis={"edition": "1st Edition", "first_edition": True, "confidence": 0.97, "accepted": True},
            language_analysis={"language": "EN", "confidence": 0.995, "source": "set_code"},
        )
    assert res_ok["auto_accept"] is True
    assert res_ok["ambiguity"] is False
    assert res_ok["rarity_auto_accept"] is True
    assert res_ok["candidates"][0]["rarity"] == "Ultra Rare"
    assert res_ok["edition"] == "1st Edition"
    assert res_ok["frame_count"] == 5

    # 2. Uncertain language (heavy glare) routes to Review Queue even when card matches
    with patch.object(scanner_manager_module, "ygo_service", service):
        res_lang = manager.find_best_match_sync(
            ocr,
            {"filename": "89631139.jpg", "score": 0.95},
            sharpness=220.0,
            rarity_analysis=ultra_analysis,
            language_analysis={"language": "EN", "confidence": 0.35, "source": "fallback_uncertain"},
        )
    assert res_lang["auto_accept"] is False
    assert res_lang["ambiguity"] is True
    assert res_lang["review_reason"] == "uncertain_language"

    # 3. Close-tie alt-art routes to Review Queue with alt_art_confidence & alt_art_candidates
    with patch.object(scanner_manager_module, "ygo_service", service):
        res_art = manager.find_best_match_sync(
            ocr,
            {"filename": "89631139.jpg", "score": 0.95},
            sharpness=220.0,
            rarity_analysis=ultra_analysis,
            alt_art_analysis={
                "best_image_id": 89631140,
                "alt_art_confidence": 0.88,
                "margin": 0.01,
                "accepted": False,
                "alt_art_candidates": [
                    {"image_id": 89631140, "score": 0.88},
                    {"image_id": 89631139, "score": 0.87},
                ],
            },
        )
    assert res_art["auto_accept"] is False
    assert res_art["ambiguity"] is True
    assert res_art["review_reason"] == "ambiguous_art"
    assert res_art["alt_art_confidence"] == 0.88
    assert len(res_art["alt_art_candidates"]) == 2

    # 4. ScanResult propagation carries all calibrated variant fields
    scan_result = manager._build_scan_result_from_match(
        ocr_res=ocr,
        match_res=res_ok,
        visual_rarity="Ultra Rare (98%)",
        first_edition=True,
        frame_count=5,
    )
    assert isinstance(scan_result, ScanResult)
    assert scan_result.rarity == "Ultra Rare"
    assert scan_result.rarity_auto_accept is True
    assert scan_result.rarity_margin >= 0.45
    assert scan_result.edition == "1st Edition"
    assert scan_result.frame_count == 5


def test_submit_frame_burst_and_single_frame_backward_compatibility():
    with tempfile.TemporaryDirectory() as tmpdir:
        manager = ScannerManager()
        manager.debug_dir = tmpdir
        manager.queue_dir = tmpdir
        manager.temp_dir = tmpdir
        manager.max_queue_size = 2

        # Multi-frame burst submission
        burst_id = manager.submit_frame_burst(
            [b"frame0", b"frame1", b"frame2"],
            options={"tracks": ["easyocr"]},
            label="Test Burst",
        )
        assert burst_id is not None
        assert len(manager.scan_queue) == 1
        req = manager.scan_queue[0]
        assert req.frames_bytes == [b"frame0", b"frame1", b"frame2"]
        assert req.image_bytes == b"frame1"

        # Single-frame backward compatibility
        single_id = manager.submit_frame_bytes(
            b"single_frame",
            options={"tracks": ["easyocr"]},
            label="Single Frame",
        )
        assert single_id is not None
        assert len(manager.scan_queue) == 2
        assert manager.scan_queue[1].frames_bytes is None
        assert manager.scan_queue[1].image_bytes == b"single_frame"

        # Backpressure drop when queue is full
        dropped = manager.submit_frame_burst([b"f1", b"f2"], options={})
        assert dropped is None
        assert len(manager.scan_queue) == 2

        # Zero files written to disk by in-memory submissions
        assert os.listdir(tmpdir) == []


# ---------------------------------------------------------------------------
# 6. Round 2 Regression Tests (R1-01 through R1-05)
# ---------------------------------------------------------------------------

def test_r1_01_single_frame_never_auto_accepts_multi_rarity_sets():
    clf = MultiFrameRarityClassifier(calibration_path=None)
    matte_frame = _base_card_canvas()

    for db_rarities in (["Common", "Ultra Rare"], ["Common", "Rare"]):
        res = clf.classify_frames([matte_frame], db_plausible_rarities=db_rarities)
        assert res["frame_count"] == 1
        assert res["rarity_auto_accept"] is False
        assert res["ambiguity"] is True
        assert res["review_reason"] == "ambiguous_rarity"
        assert set(res["rarity_candidates"]) == set(db_rarities)


def test_r1_02_guard_b_preserves_guard_a_confirmed_rarity_on_multi_rarity_multi_art():
    service = YugiohService()
    card = _make_card(
        89631139,
        "Blue-Eyes White Dragon",
        sets=[
            ("RA01-EN001", "Common", 89631140),
            ("RA01-EN001", "Ultra Rare", 89631139),
            ("RA01-EN001", "Ultra Rare", 89631140),
        ],
        image_ids=[89631139, 89631140],
    )
    service._cards_cache["en"] = [card]
    service._rebuild_card_lookups("en", service._cards_cache["en"])

    manager = ScannerManager()
    manager.scanner = MagicMock()
    manager.scanner._normalize_card_name = normalize_card_name

    ocr = OCRResult(
        engine="easyocr",
        scope="roi",
        raw_text="RA01-EN001 | Blue-Eyes White Dragon | 89631139",
        set_id="RA01-EN001",
        card_passcode="89631139",
        card_name="Blue-Eyes White Dragon",
        set_id_conf=98.0,
    )
    clf = MultiFrameRarityClassifier(calibration_path=None)
    ultra_analysis = clf.classify_frames(_make_rarity_burst("Ultra Rare", n_frames=5))

    # Case 1: Both Ultra Rare AND image_id=89631140 exist -> promotes (Ultra Rare, 89631140), NOT (Common, 89631140)
    with patch.object(scanner_manager_module, "ygo_service", service):
        res = manager.find_best_match_sync(
            ocr,
            {"filename": "89631140.jpg", "score": 0.95},
            sharpness=220.0,
            rarity_analysis=ultra_analysis,
            alt_art_analysis={
                "best_image_id": 89631140,
                "alt_art_confidence": 0.96,
                "margin": 0.25,
                "accepted": True,
                "alt_art_candidates": [
                    {"image_id": 89631140, "score": 0.96},
                    {"image_id": 89631139, "score": 0.71},
                ],
            },
        )
    assert res["auto_accept"] is True
    assert res["ambiguity"] is False
    assert res["candidates"][0]["rarity"] == "Ultra Rare"
    assert res["candidates"][0]["image_id"] == 89631140

    # Case 2: No DB variant has BOTH confirmed Ultra Rare AND best_image_id -> never overwrites rarity, routes to review
    card_mismatch = _make_card(
        89631139,
        "Blue-Eyes White Dragon",
        sets=[
            ("RA01-EN001", "Common", 89631140),
            ("RA01-EN001", "Ultra Rare", 89631139),
        ],
        image_ids=[89631139, 89631140],
    )
    service._cards_cache["en"] = [card_mismatch]
    service._rebuild_card_lookups("en", service._cards_cache["en"])
    with patch.object(scanner_manager_module, "ygo_service", service):
        res_mis = manager.find_best_match_sync(
            ocr,
            {"filename": "89631139.jpg", "score": 0.95},
            sharpness=220.0,
            rarity_analysis=ultra_analysis,
            alt_art_analysis={
                "best_image_id": 89631140,
                "alt_art_confidence": 0.96,
                "margin": 0.25,
                "accepted": True,
                "alt_art_candidates": [
                    {"image_id": 89631140, "score": 0.96},
                    {"image_id": 89631139, "score": 0.71},
                ],
            },
        )
    assert res_mis["candidates"][0]["rarity"] == "Ultra Rare"
    assert res_mis["auto_accept"] is False
    assert res_mis["ambiguity"] is True
    assert res_mis["review_reason"] == "ambiguous_art"


def test_r1_03_series9_edition_roi_has_zero_overlap_with_roi_desc_and_atk_def_trap():
    scanner = CardScanner()
    desc_bottom = ROI_DESC[1] + ROI_DESC[3]
    assert ROI_1ST_ED_SERIES9[1] >= desc_bottom
    assert scanner.roi_1st_ed_series9[1] >= scanner.roi_desc[1] + scanner.roi_desc[3]

    # Trap: Unlimited card with dark ATK/DEF text at y=817..827 (inside ROI_DESC bottom)
    trap_frames = []
    for _ in range(3):
        f = _base_card_canvas()
        f[817:828, 210:395] = (10, 10, 10)
        trap_frames.append(f)

    ed_res = scanner.detect_edition_detailed(trap_frames, roi_1st_ed_text="")
    assert ed_res["edition"] == "Unlimited"
    assert ed_res["first_edition"] is False
    assert ed_res["accepted"] is True


def test_r1_04_thin_stroke_1st_edition_detected_with_aligned_ink_threshold():
    scanner = CardScanner()
    assert scanner.rarity_classifier.ink_threshold == 0.025

    # Draw thin ~3.2% ink strokes inside ROI_1ST_ED_LEGACY (above 0.025, below old 0.045)
    thin_frames = []
    x, y, w, h = ROI_1ST_ED_LEGACY
    for _ in range(3):
        f = _base_card_canvas()
        # 2px tall x 100px wide = 200 px out of 180*35=6300 px -> ~0.0317 ink ratio
        f[y + 16 : y + 18, x + 20 : x + 120] = (10, 10, 10)
        thin_frames.append(f)

    ed_res = scanner.detect_edition_detailed(thin_frames, roi_1st_ed_text="1st Edition")
    assert ed_res["edition"] == "1st Edition"
    assert ed_res["first_edition"] is True
    assert ed_res["accepted"] is True
    assert 0.025 <= ed_res["ink_ratio"] < 0.045


def test_r1_05_zero_tilt_static_dark_burst_does_not_auto_accept_common_over_foil():
    clf = MultiFrameRarityClassifier(calibration_path=None)
    static_dark = _base_card_canvas()
    # Five identical frames -> zero inter-frame illumination/tilt variation
    static_burst = [static_dark.copy() for _ in range(5)]

    res = clf.classify_frames(static_burst, db_plausible_rarities=["Common", "Super Rare"])
    assert res["rarity_auto_accept"] is False
    assert res["ambiguity"] is True
    assert res["review_reason"] == "ambiguous_rarity"
    assert set(res["rarity_candidates"]) == {"Common", "Super Rare"}


def test_db_narrowing_cannot_override_visual_winner_or_flat_burst():
    clf = MultiFrameRarityClassifier(calibration_path=None)
    burst = _make_rarity_burst("Ultra Rare")
    # Removing the actual winner must not turn a remote runner-up into certainty.
    probs = np.array([0.019, 0.00001, 0.00001, 0.98, 0.00001, 0.00001])
    result = scanner_manager_module.constrain_with_db_rarities(probs, ["Common", "Rare"], frame_count=2)
    assert not result["rarity_auto_accept"]
    flat = clf.classify_frames([burst[0], burst[0]], ["Common", "Ultra Rare"])
    assert not flat["temporal_support"] and not flat["rarity_auto_accept"]
    pair = clf.classify_frames(burst[:2], ["Common", "Ultra Rare"])
    assert pair["temporal_support"] and pair["pred_rarity"] == "Ultra Rare"
