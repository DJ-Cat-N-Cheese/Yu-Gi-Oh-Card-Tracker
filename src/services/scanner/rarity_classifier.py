"""
Multi-Frame Rarity, Foil, Edition, Multilingual Language & Constrained Alt-Art
Recognition for OpenYuGi (Item #4 / Issue #541).

Pure NumPy (+ optional OpenCV fast path) implementation with zero new external
dependencies. Supports graceful single-frame fallback, DB-constrained
non-guessing uncertainty routing, and optional local webcam calibration via
``data/rarity_calibration.json``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from src.services.scanner import lazy_module

cv2 = lazy_module("cv2")  # imported on first use (#613)
_scipy_optimize = lazy_module("scipy.optimize")


def _scipy_minimize_fn():
    """``scipy.optimize.minimize``, imported on first use, or ``None`` without scipy."""
    if _scipy_optimize is None:
        return None
    try:
        return _scipy_optimize.minimize
    except ImportError:
        return None

try:
    from src.core.utils import REGION_TO_LANGUAGE_MAP
except ImportError:
    REGION_TO_LANGUAGE_MAP = {
        "E": "EN", "G": "DE", "F": "FR", "I": "IT", "S": "ES", "P": "PT", "J": "JP", "K": "KR",
        "AE": "EN", "EN": "EN", "DE": "DE", "FR": "FR", "IT": "IT", "ES": "ES", "SP": "ES", "PT": "PT",
        "JP": "JP", "KR": "KR",
    }

logger = logging.getLogger(__name__)

# =============================================================================
# 1. CANONICAL ROIS (600x875 warped card space) & TAXONOMY
# =============================================================================

CANONICAL_WIDTH = 600
CANONICAL_HEIGHT = 875

ROI_NAME: Tuple[int, int, int, int] = (30, 25, 480, 50)
ROI_ART: Tuple[int, int, int, int] = (50, 110, 500, 490)
# Fixed 5px art-border overlap (art ends at y=600; trimmed start at y=605)
ROI_1ST_ED_LEGACY: Tuple[int, int, int, int] = (20, 605, 180, 35)
# Series 9+ bottom-left edition strip (strictly below ROI_DESC y=650..830)
ROI_1ST_ED_SERIES9: Tuple[int, int, int, int] = (205, 832, 195, 32)
ROI_SET_ID: Tuple[int, int, int, int] = (300, 580, 290, 80)
ROI_DESC: Tuple[int, int, int, int] = (35, 650, 530, 180)

# Outer border strips for full-card / textured holo (Ultimate / CR / QCR / Starlight)
ROI_BORDER_LEFT: Tuple[int, int, int, int] = (18, 110, 28, 490)
ROI_BORDER_RIGHT: Tuple[int, int, int, int] = (554, 110, 28, 490)
ROI_BORDER_TOP: Tuple[int, int, int, int] = (18, 16, 564, 12)

RARITY_TIERS: Tuple[str, ...] = (
    "Common",
    "Rare",
    "Super Rare",
    "Ultra Rare",
    "Secret Rare",
    "Textured Holo",
)
RARITY_TO_IDX: Dict[str, int] = {r: i for i, r in enumerate(RARITY_TIERS)}

DEFAULT_CALIBRATION_PATH = os.path.join("data", "rarity_calibration.json")

# Production non-guessing thresholds (Item #4 FINAL research spec)
DEFAULT_TAU_CONF: float = 0.95
DEFAULT_TAU_MARGIN: float = 0.45

LANGUAGES: Tuple[str, ...] = ("EN", "DE", "FR", "IT", "ES", "PT")
_SORTED_REGION_KEYS: List[str] = sorted(REGION_TO_LANGUAGE_MAP.keys(), key=len, reverse=True)

# Precomputed 96x96 real-FFT directional masks for fast CPU inference
_FFT_N = 96
_fy = np.fft.fftfreq(_FFT_N)
_fx = np.fft.rfftfreq(_FFT_N)
_FX, _FY = np.meshgrid(_fx, _fy)
_FRAD = np.hypot(_FX, _FY)
_FANG = np.degrees(np.arctan2(_FY, _FX)) % 180.0
_MASK_HF = (_FRAD >= 0.08) & (_FRAD <= 0.45)
_MASK_DIAG = _MASK_HF & (
    ((_FANG >= 28.0) & (_FANG <= 62.0)) | ((_FANG >= 118.0) & (_FANG <= 152.0))
)
_MASK_CARD = _MASK_HF & (
    (_FANG <= 18.0) | (_FANG >= 162.0) | ((_FANG >= 72.0) & (_FANG <= 108.0))
)
_WIN_2D = np.outer(np.hanning(_FFT_N), np.hanning(_FFT_N)).astype(np.float32)


def map_db_rarity_to_tier(db_rarity: Optional[str]) -> str:
    """
    Maps a YGOPRODeck / TCG database rarity string to one of the 6 canonical
    visual rarity tiers.
    """
    if not db_rarity:
        return "Common"
    r = db_rarity.strip().lower()
    if any(
        tok in r
        for tok in (
            "quarter century",
            "starlight",
            "collector's",
            "collectors",
            "ultimate",
            "ghost",
            "pharaoh",
            "10000",
            "millennium",
            "textured",
            "platinum rare",
        )
    ):
        return "Textured Holo"
    if "secret" in r:
        return "Secret Rare"
    if "ultra" in r or "gold" in r:
        return "Ultra Rare"
    if "super" in r or "parallel" in r or "shatterfoil" in r or "starfoil" in r or "mosaic" in r:
        return "Super Rare"
    if r == "rare" or r.endswith(" rare") and "common" not in r:
        return "Rare"
    return "Common"


# =============================================================================
# 2. IMAGE HELPERS (OpenCV fast path + pure-NumPy CI fallback)
# =============================================================================

def _crop_scaled(img: np.ndarray, roi: Tuple[int, int, int, int]) -> np.ndarray:
    """Crops canonical 600x875 ROI, scaling proportionally if frame has a different size."""
    h_img, w_img = img.shape[:2]
    x, y, w, h = roi
    if w_img != CANONICAL_WIDTH or h_img != CANONICAL_HEIGHT:
        sx = w_img / float(CANONICAL_WIDTH)
        sy = h_img / float(CANONICAL_HEIGHT)
        x = int(round(x * sx))
        y = int(round(y * sy))
        w = max(1, int(round(w * sx)))
        h = max(1, int(round(h * sy)))
    x0 = max(0, min(w_img - 1, x))
    y0 = max(0, min(h_img - 1, y))
    x1 = max(x0 + 1, min(w_img, x + w))
    y1 = max(y0 + 1, min(h_img, y + h))
    return img[y0:y1, x0:x1]


def _resize_img(img: np.ndarray, width: int, height: int) -> np.ndarray:
    if img.shape[0] == height and img.shape[1] == width:
        return img
    if cv2 is not None:
        return cv2.resize(img, (width, height), interpolation=cv2.INTER_AREA)
    # Pure-NumPy nearest/area-stride fallback for lightweight CI mode
    y_idx = np.linspace(0, img.shape[0] - 1, height).astype(np.int32)
    x_idx = np.linspace(0, img.shape[1] - 1, width).astype(np.int32)
    return img[np.ix_(y_idx, x_idx)]


def _bgr_to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img.astype(np.float32)
    if cv2 is not None:
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    b = img[:, :, 0].astype(np.float32)
    g = img[:, :, 1].astype(np.float32)
    r = img[:, :, 2].astype(np.float32)
    return 0.114 * b + 0.587 * g + 0.299 * r


def _bgr_to_hsv(img: np.ndarray) -> np.ndarray:
    """Returns OpenCV-compatible uint8 HSV (H in [0, 179], S in [0, 255], V in [0, 255])."""
    if cv2 is not None:
        return cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    bgr = img.astype(np.float32) / 255.0
    b, g, r = bgr[:, :, 0], bgr[:, :, 1], bgr[:, :, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin

    h = np.zeros_like(cmax)
    nz = delta > 1e-6
    r_max = nz & (cmax == r)
    g_max = nz & (cmax == g) & (~r_max)
    b_max = nz & (~r_max) & (~g_max)
    h[r_max] = (60.0 * (((g[r_max] - b[r_max]) / delta[r_max]) % 6.0)) / 2.0
    h[g_max] = (60.0 * (((b[g_max] - r[g_max]) / delta[g_max]) + 2.0)) / 2.0
    h[b_max] = (60.0 * (((r[b_max] - g[b_max]) / delta[b_max]) + 4.0)) / 2.0

    s = np.where(cmax > 1e-6, delta / np.maximum(cmax, 1e-6), 0.0) * 255.0
    v = cmax * 255.0
    return np.stack([np.clip(h, 0, 179), np.clip(s, 0, 255), np.clip(v, 0, 255)], axis=-1).astype(np.uint8)


def _bgr_to_lab(img: np.ndarray) -> np.ndarray:
    """Returns OpenCV-compatible float32 Lab (L in [0, 255], a,b centered at 128)."""
    if cv2 is not None:
        return cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    rgb = img[:, :, ::-1].astype(np.float32) / 255.0
    lin = np.where(rgb <= 0.04045, rgb / 12.92, np.power((rgb + 0.055) / 1.055, 2.4))
    X = (0.412453 * lin[:, :, 0] + 0.357580 * lin[:, :, 1] + 0.180423 * lin[:, :, 2]) / 0.950456
    Y = 0.212671 * lin[:, :, 0] + 0.715160 * lin[:, :, 1] + 0.072169 * lin[:, :, 2]
    Z = (0.019334 * lin[:, :, 0] + 0.119193 * lin[:, :, 1] + 0.950227 * lin[:, :, 2]) / 1.088754

    def _f(t: np.ndarray) -> np.ndarray:
        return np.where(t > 0.008856, np.cbrt(np.maximum(t, 0.0)), 7.787 * t + 16.0 / 116.0)

    fx, fy, fz = _f(X), _f(Y), _f(Z)
    L = (116.0 * fy - 16.0) * (255.0 / 100.0)
    a = 500.0 * (fx - fy) + 128.0
    b = 200.0 * (fy - fz) + 128.0
    return np.stack([np.clip(L, 0.0, 255.0), np.clip(a, 0.0, 255.0), np.clip(b, 0.0, 255.0)], axis=-1).astype(np.float32)


def _laplacian_var(gray: np.ndarray) -> float:
    if cv2 is not None:
        return float(cv2.Laplacian(gray.astype(np.float32), cv2.CV_32F).var())
    g = gray.astype(np.float32)
    if g.shape[0] < 3 or g.shape[1] < 3:
        return 0.0
    lap = (
        g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:] - 4.0 * g[1:-1, 1:-1]
    )
    return float(np.var(lap))


def _sobel_xy(gray: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    if cv2 is not None:
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        return gx, gy
    g = np.pad(gray.astype(np.float32), 1, mode="edge")
    gx = (
        -g[:-2, :-2] + g[:-2, 2:]
        - 2.0 * g[1:-1, :-2] + 2.0 * g[1:-1, 2:]
        - g[2:, :-2] + g[2:, 2:]
    )
    gy = (
        -g[:-2, :-2] - 2.0 * g[:-2, 1:-1] - g[:-2, 2:]
        + g[2:, :-2] + 2.0 * g[2:, 1:-1] + g[2:, 2:]
    )
    return gx, gy


# =============================================================================
# 3. MULTI-FRAME VISUAL + TEMPORAL FEATURE EXTRACTION (44-dim)
# =============================================================================

def _fft_directional_features(gray_crop: np.ndarray) -> Tuple[float, float, float]:
    """Returns (diag_to_card_ratio, hf_power_ratio, diag_energy_log) via 96x96 rfft2."""
    g = _resize_img(gray_crop, _FFT_N, _FFT_N).astype(np.float32)
    g -= float(np.mean(g))
    spec = np.fft.rfft2(g * _WIN_2D)
    mag2 = spec.real * spec.real + spec.imag * spec.imag
    total = float(np.sum(mag2)) + 1e-6
    hf = float(np.sum(mag2[_MASK_HF]))
    diag = float(np.sum(mag2[_MASK_DIAG]))
    card = float(np.sum(mag2[_MASK_CARD])) + 1e-6
    return diag / card, hf / total, math.log1p(diag / (_FFT_N * _FFT_N))


def _extract_single_frame_and_labs(
    frame_bgr: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Single-pass ROI resize + color conversion returning
    (24-dim feature vector, name_lab, art_lab, border_lab).
    """
    # 1. ROI NAME (160x24)
    name_small = _resize_img(_crop_scaled(frame_bgr, ROI_NAME), 160, 24)
    name_hsv = _bgr_to_hsv(name_small)
    name_lab = _bgr_to_lab(name_small)
    name_gray = name_lab[:, :, 0]

    mask_gold = (
        (name_hsv[:, :, 0] >= 12) & (name_hsv[:, :, 0] <= 38)
        & (name_hsv[:, :, 1] >= 85) & (name_hsv[:, :, 2] >= 90)
    )
    mask_silver = (name_hsv[:, :, 1] <= 35) & (name_hsv[:, :, 2] >= 185)
    n_pix = float(name_small.shape[0] * name_small.shape[1])
    gold_ratio = float(np.sum(mask_gold)) / n_pix
    silver_ratio = float(np.sum(mask_silver)) / n_pix

    name_l_std = float(np.std(name_gray))
    name_l_p98, name_l_p50 = np.percentile(name_gray, [98, 50])
    name_spec_excess = float(name_l_p98 - name_l_p50)
    name_b_p95 = float(np.percentile(name_lab[:, :, 2], 95))
    name_sat_p90 = float(np.percentile(name_hsv[:, :, 1], 90))
    name_chroma = np.hypot(name_lab[:, :, 1] - 128.0, name_lab[:, :, 2] - 128.0)
    name_chroma_std = float(np.std(name_chroma))

    # 2. ROI ART (96x96)
    art_small = _resize_img(_crop_scaled(frame_bgr, ROI_ART), 96, 96)
    art_hsv = _bgr_to_hsv(art_small)
    art_lab = _bgr_to_lab(art_small)
    art_gray = art_lab[:, :, 0]

    art_sat_mean = float(np.mean(art_hsv[:, :, 1]))
    art_sat_std = float(np.std(art_hsv[:, :, 1]))
    art_sat_p95 = float(np.percentile(art_hsv[:, :, 1], 95))
    a_p98, a_p50 = np.percentile(art_gray, [98, 50])
    art_l_tail = float(a_p98 - a_p50)

    sat_mask = art_hsv[:, :, 1] > 70
    if int(np.sum(sat_mask)) > 30:
        h_hist, _ = np.histogram(art_hsv[:, :, 0][sat_mask], bins=12, range=(0, 180))
        h_prob = h_hist.astype(np.float64) / (np.sum(h_hist) + 1e-9)
        hue_ent = float(-np.sum(h_prob * np.log(h_prob + 1e-9)))
    else:
        hue_ent = 0.0

    art_diag_ratio, art_hf_ratio, art_diag_log = _fft_directional_features(art_gray)
    art_lap_var = math.log1p(_laplacian_var(art_gray))

    # 3. ROI BORDER (left + right outer frame strips, 48x96)
    border_left = _crop_scaled(frame_bgr, ROI_BORDER_LEFT)
    border_right = _crop_scaled(frame_bgr, ROI_BORDER_RIGHT)
    min_h = min(border_left.shape[0], border_right.shape[0])
    border_cat = np.hstack([border_left[:min_h], border_right[:min_h]])
    border_small = _resize_img(border_cat, 48, 96)
    border_hsv = _bgr_to_hsv(border_small)
    border_lab = _bgr_to_lab(border_small)
    border_gray = border_lab[:, :, 0]

    b_lap_var = math.log1p(_laplacian_var(border_gray))
    b_diag_ratio, b_hf_ratio, b_diag_log = _fft_directional_features(border_gray)
    b_sat_p90 = float(np.percentile(border_hsv[:, :, 1], 90))
    b_p98, b_p50 = np.percentile(border_gray, [98, 50])
    b_l_tail = float(b_p98 - b_p50)
    b_chroma = np.hypot(border_lab[:, :, 1] - 128.0, border_lab[:, :, 2] - 128.0)
    b_chroma_std = float(np.std(b_chroma))
    b_l_std = float(np.std(border_gray))

    feat = np.array(
        [
            gold_ratio, silver_ratio, name_l_std, name_spec_excess,
            name_b_p95, name_sat_p90, name_chroma_std,
            art_sat_mean, art_sat_std, art_sat_p95, art_l_tail, hue_ent,
            art_diag_ratio, art_hf_ratio, art_diag_log, art_lap_var,
            b_lap_var, b_diag_ratio, b_hf_ratio, b_diag_log,
            b_sat_p90, b_l_tail, b_chroma_std, b_l_std,
        ],
        dtype=np.float32,
    )
    return feat, name_lab, art_lab, border_lab


def extract_single_frame_features(frame_bgr: np.ndarray) -> np.ndarray:
    """24-dim visual feature vector from a single warped card frame."""
    feat, _, _, _ = _extract_single_frame_and_labs(frame_bgr)
    return feat


def _specular_centroid_travel(lum_stack: np.ndarray) -> float:
    """Mean frame-to-frame shift of top-5% brightest pixel centroid (normalized [0, 1])."""
    T, H, W = lum_stack.shape
    if T < 2:
        return 0.0
    centroids: List[Tuple[float, float]] = []
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    for t in range(T):
        fr = lum_stack[t]
        thr = float(np.percentile(fr, 95))
        m = (fr >= thr).astype(np.float32)
        s = float(np.sum(m)) + 1e-6
        cx = float(np.sum(xx * m)) / (s * W)
        cy = float(np.sum(yy * m)) / (s * H)
        centroids.append((cx, cy))
    dists = [
        math.hypot(centroids[i + 1][0] - centroids[i][0], centroids[i + 1][1] - centroids[i][1])
        for i in range(T - 1)
    ]
    return float(np.mean(dists)) if dists else 0.0


def extract_multiframe_features(frames_bgr: Sequence[np.ndarray]) -> np.ndarray:
    """
    Extracts the 44-dim multi-frame temporal reflectivity + directional FFT +
    name-band metallic + border holo feature vector across 1..N warped frames.
    Gracefully degrades for 1-frame input (temporal dynamics = 0.0).
    """
    if not frames_bgr:
        return np.zeros(44, dtype=np.float32)

    per_frame_list: List[np.ndarray] = []
    name_L, name_A, name_B = [], [], []
    art_L, art_A, art_B = [], [], []
    bor_L, bor_A, bor_B = [], [], []

    for f in frames_bgr:
        feat, n_lab, a_lab, b_lab = _extract_single_frame_and_labs(f)
        per_frame_list.append(feat)
        name_L.append(n_lab[:, :, 0])
        name_A.append(n_lab[:, :, 1])
        name_B.append(n_lab[:, :, 2])
        art_L.append(a_lab[:, :, 0])
        art_A.append(a_lab[:, :, 1])
        art_B.append(a_lab[:, :, 2])
        bor_L.append(b_lab[:, :, 0])
        bor_A.append(b_lab[:, :, 1])
        bor_B.append(b_lab[:, :, 2])

    per_frame = np.stack(per_frame_list, axis=0)
    mean_sf = np.mean(per_frame, axis=0)
    max_diag_art = float(np.max(per_frame[:, 12]))
    max_diag_border = float(np.max(per_frame[:, 17]))

    name_L_s = np.stack(name_L, axis=0)
    name_A_s = np.stack(name_A, axis=0)
    name_B_s = np.stack(name_B, axis=0)
    art_L_s = np.stack(art_L, axis=0)
    art_A_s = np.stack(art_A, axis=0)
    art_B_s = np.stack(art_B, axis=0)
    bor_L_s = np.stack(bor_L, axis=0)
    bor_A_s = np.stack(bor_A, axis=0)
    bor_B_s = np.stack(bor_B, axis=0)

    # 1. Name-band temporal specular dynamics
    n_tstd_L = np.std(name_L_s, axis=0)
    n_tstd_C = np.hypot(np.std(name_A_s, axis=0), np.std(name_B_s, axis=0))
    n_tstd_B = np.std(name_B_s, axis=0)
    name_t_L_p95 = float(np.percentile(n_tstd_L, 95))
    name_t_L_mean = float(np.mean(n_tstd_L))
    name_t_C_p95 = float(np.percentile(n_tstd_C, 95))
    name_t_B_p95 = float(np.percentile(n_tstd_B, 95))
    name_t_ratio = name_t_C_p95 / (name_t_L_p95 + 1.0)
    name_travel = _specular_centroid_travel(name_L_s)

    # 2. Art-box temporal specular & rainbow chroma dynamics
    a_tstd_L = np.std(art_L_s, axis=0)
    a_tstd_C = np.hypot(np.std(art_A_s, axis=0), np.std(art_B_s, axis=0))
    art_t_L_mean = float(np.mean(a_tstd_L))
    art_t_L_p95 = float(np.percentile(a_tstd_L, 95))
    art_t_C_mean = float(np.mean(a_tstd_C))
    art_t_C_p95 = float(np.percentile(a_tstd_C, 95))
    art_chroma_to_lum = art_t_C_mean / (art_t_L_mean + 0.5)
    art_chroma_p95_ratio = art_t_C_p95 / (art_t_L_p95 + 0.5)
    art_travel = _specular_centroid_travel(art_L_s)

    # 3. Border temporal specular dynamics (Textured / Full-Card Holo)
    b_tstd_L = np.std(bor_L_s, axis=0)
    b_tstd_C = np.hypot(np.std(bor_A_s, axis=0), np.std(bor_B_s, axis=0))
    bor_t_L_mean = float(np.mean(b_tstd_L))
    bor_t_C_mean = float(np.mean(b_tstd_C))
    bor_t_C_p95 = float(np.percentile(b_tstd_C, 95))
    bor_chroma_to_lum = bor_t_C_mean / (bor_t_L_mean + 0.5)
    bor_to_art_C = bor_t_C_mean / (art_t_C_mean + 0.5)

    temporal = np.array(
        [
            max_diag_art, max_diag_border,
            name_t_L_p95, name_t_L_mean, name_t_C_p95, name_t_B_p95, name_t_ratio, name_travel,
            art_t_L_mean, art_t_L_p95, art_t_C_mean, art_t_C_p95,
            art_chroma_to_lum, art_chroma_p95_ratio, art_travel,
            bor_t_L_mean, bor_t_C_mean, bor_t_C_p95, bor_chroma_to_lum, bor_to_art_C,
        ],
        dtype=np.float32,
    )
    return np.concatenate([mean_sf, temporal], axis=0)


# =============================================================================
# 4. CALIBRATED MULTINOMIAL LOGISTIC REGRESSION (Pure NumPy + Optional SciPy)
# =============================================================================

class CalibratedLogReg:
    """
    Deterministic L2-regularized Multinomial Logistic Regression with optional
    quadratic self-features [z, z^2] and post-hoc temperature scaling.
    Supports JSON serialization for local webcam calibration profiles.
    """

    def __init__(self, n_classes: int = 6, l2_reg: float = 0.5, use_quad: bool = True):
        self.n_classes = n_classes
        self.l2_reg = l2_reg
        self.use_quad = use_quad
        self.mean_: Optional[np.ndarray] = None
        self.std_: Optional[np.ndarray] = None
        self.W_: Optional[np.ndarray] = None
        self.b_: Optional[np.ndarray] = None
        self.temperature_: float = 1.0

    def _transform(self, X: np.ndarray) -> np.ndarray:
        Z = (X - self.mean_) / self.std_
        Z = np.clip(Z, -6.0, 6.0)
        if self.use_quad:
            return np.concatenate([Z, Z * Z], axis=1)
        return Z

    @staticmethod
    def _softmax(logits: np.ndarray) -> np.ndarray:
        m = np.max(logits, axis=1, keepdims=True)
        e = np.exp(logits - m)
        return e / np.sum(e, axis=1, keepdims=True)

    def fit(self, X: np.ndarray, y: np.ndarray) -> "CalibratedLogReg":
        X = np.asarray(X, dtype=np.float64)
        y = np.asarray(y, dtype=np.int64)
        self.mean_ = np.mean(X, axis=0)
        self.std_ = np.std(X, axis=0) + 1e-6
        Phi = self._transform(X)
        N, D = Phi.shape
        K = self.n_classes

        Y_onehot = np.zeros((N, K), dtype=np.float64)
        Y_onehot[np.arange(N), y] = 1.0

        def loss_and_grad(params: np.ndarray) -> Tuple[float, np.ndarray]:
            W = params[: D * K].reshape(D, K)
            b = params[D * K :]
            logits = Phi @ W + b
            probs = self._softmax(logits)
            nll = -np.sum(Y_onehot * np.log(probs + 1e-12)) / N
            reg = 0.5 * self.l2_reg * np.sum(W * W) / N
            diff = (probs - Y_onehot) / N
            gW = Phi.T @ diff + (self.l2_reg / N) * W
            gb = np.sum(diff, axis=0)
            return float(nll + reg), np.concatenate([gW.ravel(), gb])

        init = np.zeros(D * K + K, dtype=np.float64)
        _scipy_minimize = _scipy_minimize_fn()
        if _scipy_minimize is not None:
            res = _scipy_minimize(
                loss_and_grad, init, jac=True, method="L-BFGS-B", options={"maxiter": 400}
            )
            params = res.x
        else:
            # Pure-NumPy gradient descent with momentum fallback
            params = init.copy()
            vel = np.zeros_like(params)
            lr = 0.25
            for _ in range(500):
                _, grad = loss_and_grad(params)
                vel = 0.85 * vel - lr * grad
                params += vel
                if float(np.linalg.norm(grad)) < 1e-5:
                    break

        self.W_ = params[: D * K].reshape(D, K)
        self.b_ = params[D * K :]
        return self

    def logits(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        if X.ndim == 1:
            X = X.reshape(1, -1)
        Phi = self._transform(X)
        return Phi @ self.W_ + self.b_

    def calibrate_temperature(self, logits_val: np.ndarray, y_val: np.ndarray) -> float:
        """Fits scalar temperature T > 0 minimizing NLL on calibration logits."""
        logits_val = np.asarray(logits_val, dtype=np.float64)
        y_val = np.asarray(y_val, dtype=np.int64)

        def nll(log_t: float) -> float:
            T = math.exp(log_t)
            probs = self._softmax(logits_val / T)
            return float(-np.mean(np.log(probs[np.arange(len(y_val)), y_val] + 1e-12)))

        _scipy_minimize = _scipy_minimize_fn()
        if _scipy_minimize is not None:
            res = _scipy_minimize(lambda arr: nll(float(arr[0])), np.array([0.0]), method="BFGS")
            best_t = math.exp(float(res.x[0]))
        else:
            grid = np.linspace(math.log(0.25), math.log(5.0), 61)
            best_log_t = min(grid, key=lambda lt: nll(float(lt)))
            best_t = math.exp(float(best_log_t))

        self.temperature_ = float(np.clip(best_t, 0.25, 5.0))
        return self.temperature_

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return self._softmax(self.logits(X) / self.temperature_)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "n_classes": self.n_classes,
            "l2_reg": self.l2_reg,
            "use_quad": self.use_quad,
            "temperature": self.temperature_,
            "mean": self.mean_.tolist() if self.mean_ is not None else None,
            "std": self.std_.tolist() if self.std_ is not None else None,
            "W": self.W_.tolist() if self.W_ is not None else None,
            "b": self.b_.tolist() if self.b_ is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CalibratedLogReg":
        model = cls(
            n_classes=int(data.get("n_classes", 6)),
            l2_reg=float(data.get("l2_reg", 0.5)),
            use_quad=bool(data.get("use_quad", True)),
        )
        model.temperature_ = float(data.get("temperature", 1.0))
        if data.get("mean") is not None:
            model.mean_ = np.asarray(data["mean"], dtype=np.float64)
        if data.get("std") is not None:
            model.std_ = np.asarray(data["std"], dtype=np.float64)
        if data.get("W") is not None:
            model.W_ = np.asarray(data["W"], dtype=np.float64)
        if data.get("b") is not None:
            model.b_ = np.asarray(data["b"], dtype=np.float64)
        return model


# =============================================================================
# 5. DB-CONSTRAINED NON-GUESSING DECISION GATE & MULTI-FRAME CLASSIFIER
# =============================================================================

def constrain_with_db_rarities(
    tier_probs: np.ndarray,
    db_plausible_rarities: Optional[Sequence[str]],
    tau_conf: float = DEFAULT_TAU_CONF,
    tau_margin: float = DEFAULT_TAU_MARGIN,
    frame_count: int = 1,
) -> Dict[str, Any]:
    """
    Constrains visual rarity tier probabilities to the matched card's DB
    plausible rarities and applies the strict non-guessing uncertainty gate.

    Key safety invariants:
    - Single DB rarity -> deterministic accept (confidence=1.0).
    - Multiple DB rarities -> renormalizes over plausible DB rarities, emits
      ranked ``rarity_candidates`` and calibrated ``rarity_confidence`` /
      ``rarity_margin``.
    - If two or more DB rarities collapse to the SAME visual tier (e.g., RA01/RA02
      Quarter Century Secret Rare vs Prismatic Collector's Rare vs Prismatic
      Ultimate Rare all mapping to Textured Holo) -> NEVER auto-accepts; always
      routes to Review Queue (``rarity_auto_accept=False``,
      ``review_reason="ambiguous_rarity"``).
    - If ``top1_p < tau_conf`` or ``margin < tau_margin`` -> routes to Review Queue.
    """
    probs = np.asarray(tier_probs, dtype=np.float64).ravel()
    if probs.size != len(RARITY_TIERS) or not np.all(np.isfinite(probs)):
        probs = np.full(len(RARITY_TIERS), 1.0 / len(RARITY_TIERS), dtype=np.float64)
    probs = np.clip(probs, 1e-9, 1.0)
    probs = probs / float(np.sum(probs))

    tier_prob_map = {RARITY_TIERS[i]: round(float(probs[i]), 4) for i in range(len(RARITY_TIERS))}
    best_tier_idx = int(np.argmax(probs))
    visual_tier = RARITY_TIERS[best_tier_idx]

    unique_db: List[str] = []
    if db_plausible_rarities:
        seen = set()
        for r in db_plausible_rarities:
            if r and r not in seen:
                seen.add(r)
                unique_db.append(r)

    if not unique_db:
        order = np.argsort(-probs)
        ranked = [(RARITY_TIERS[int(i)], float(probs[int(i)])) for i in order]
        top1_p = ranked[0][1]
        top2_p = ranked[1][1] if len(ranked) > 1 else 0.0
        margin = top1_p - top2_p
        accepted = bool(top1_p >= tau_conf and margin >= tau_margin and frame_count >= 2)
        return {
            "visual_tier": visual_tier,
            "pred_rarity": ranked[0][0] if accepted else None,
            "top_candidate": ranked[0][0],
            "rarity_confidence": round(top1_p, 4),
            "rarity_margin": round(margin, 4),
            "rarity_auto_accept": accepted,
            "ambiguity": not accepted,
            "review_reason": None if accepted else "ambiguous_rarity",
            "rarity_candidates": [r for r, _ in ranked[:3]],
            "ranked_candidates": [(r, round(p, 4)) for r, p in ranked[:3]],
            "tier_probs": tier_prob_map,
            "frame_count": frame_count,
        }

    if len(unique_db) == 1:
        only_r = unique_db[0]
        only_tier = map_db_rarity_to_tier(only_r)
        return {
            "visual_tier": visual_tier,
            "pred_rarity": only_r,
            "top_candidate": only_r,
            "rarity_confidence": 1.0,
            "rarity_margin": 1.0,
            "rarity_auto_accept": True,
            "ambiguity": False,
            "review_reason": None,
            "rarity_candidates": [only_r],
            "ranked_candidates": [(only_r, 1.0)],
            "tier_probs": tier_prob_map,
            "visual_support": round(float(probs[RARITY_TO_IDX[only_tier]]), 4),
            "frame_count": frame_count,
        }

    # Map each DB rarity to its visual tier and split tier probability evenly
    # among DB rarities sharing the same visual tier (non-guessing invariant!).
    tier_to_db: Dict[str, List[str]] = {}
    for db_r in unique_db:
        t = map_db_rarity_to_tier(db_r)
        tier_to_db.setdefault(t, []).append(db_r)

    raw_weights: List[Tuple[str, str, float]] = []
    for db_r in unique_db:
        t = map_db_rarity_to_tier(db_r)
        share = float(probs[RARITY_TO_IDX[t]]) / float(len(tier_to_db[t]))
        raw_weights.append((db_r, t, share))

    total_w = sum(w for _, _, w in raw_weights) + 1e-12
    ranked_full = sorted(
        [(db_r, t, w / total_w) for db_r, t, w in raw_weights],
        key=lambda item: (-item[2], item[0]),
    )

    top1_r, top1_tier, top1_p = ranked_full[0]
    top2_p = ranked_full[1][2] if len(ranked_full) > 1 else 0.0
    margin = top1_p - top2_p

    # Non-guessing guard: require multi-frame tilt evidence (frame_count >= 2)
    # and no visual-tier collision (e.g. RA01/RA02 QCR / PCR / PUR) before auto-accepting
    tier_collision = len(tier_to_db.get(top1_tier, [])) > 1
    accepted = bool(
        not tier_collision
        and top1_tier == visual_tier
        and probs[best_tier_idx] >= 0.50
        and frame_count >= 2
        and top1_p >= tau_conf
        and margin >= tau_margin
    )

    return {
        "visual_tier": visual_tier,
        "pred_rarity": top1_r if accepted else None,
        "top_candidate": top1_r,
        "rarity_confidence": round(float(top1_p), 4),
        "rarity_margin": round(float(margin), 4),
        "rarity_auto_accept": accepted,
        "ambiguity": not accepted,
        "review_reason": None if accepted else "ambiguous_rarity",
        "rarity_candidates": [r for r, _, _ in ranked_full],
        "ranked_candidates": [(r, round(float(p), 4)) for r, _, p in ranked_full],
        "tier_probs": tier_prob_map,
        "frame_count": frame_count,
    }


def _physics_prior_probs(feat44: np.ndarray, frame_count: int) -> np.ndarray:
    """
    Deterministic physics-informed calibrated probability estimator over the
    44-dim multi-frame feature vector when no user-fitted calibration profile
    is present on disk.

    Separates:
      - Common: matte name + matte art + matte border
      - Rare: metallic silver name (high silver/specular) + matte art + matte border
      - Super Rare: matte name + rainbow holo art + matte border
      - Ultra Rare: gold metallic name + rainbow holo art + matte border
      - Secret Rare: silver/prismatic name + diagonal-FFT holo art + matte border
      - Textured Holo: full-card border holo/texture + holo art + metallic name

    When lighting is flat (low temporal specular energy across multiple frames
    or single-frame fallback), entropy naturally increases so the non-guessing
    gate routes ambiguous foils to the Review Queue.
    """
    gold_ratio = float(feat44[0])
    silver_ratio = float(feat44[1])
    name_l_std = float(feat44[2])
    name_spec_excess = float(feat44[3])
    name_b_p95 = float(feat44[4])
    name_sat_p90 = float(feat44[5])

    art_sat_mean = float(feat44[7])
    art_sat_std = float(feat44[8])
    art_l_tail = float(feat44[10])
    hue_ent = float(feat44[11])
    art_diag_ratio = float(feat44[12])
    art_lap_var = float(feat44[15])

    b_lap_var = float(feat44[16])
    b_diag_ratio = float(feat44[17])
    b_sat_p90 = float(feat44[20])
    b_l_tail = float(feat44[21])
    b_chroma_std = float(feat44[22])

    max_diag_art = float(feat44[24])
    max_diag_border = float(feat44[25])
    name_t_L_p95 = float(feat44[26])
    name_t_C_p95 = float(feat44[28])
    name_t_B_p95 = float(feat44[29])
    art_t_L_mean = float(feat44[32])
    art_t_C_mean = float(feat44[34])
    art_t_C_p95 = float(feat44[35])
    art_chroma_to_lum = float(feat44[36])
    bor_t_C_mean = float(feat44[40])
    bor_t_C_p95 = float(feat44[41])
    bor_to_art_C = float(feat44[43])

    def _sig(x: float, center: float, scale: float) -> float:
        z = max(-12.0, min(12.0, (x - center) / max(scale, 1e-6)))
        return 1.0 / (1.0 + math.exp(-z))

    is_multiframe = frame_count >= 2

    # Evidence indicators in [0, 1]
    if is_multiframe:
        # Temporal rainbow foil on art (rejects achromatic sleeve glare via chroma-to-lum)
        art_holo = _sig(art_t_C_mean, 4.0, 2.0) * _sig(art_chroma_to_lum, 0.35, 0.18)
        art_holo = max(art_holo, _sig(art_t_C_p95, 11.0, 4.0) * _sig(art_chroma_to_lum, 0.30, 0.15))

        # Name metallic ink (silver vs gold)
        name_gold = max(
            _sig(gold_ratio, 0.08, 0.03),
            _sig(name_b_p95, 148.0, 8.0) * _sig(name_sat_p90, 95.0, 25.0) * _sig(name_t_B_p95, 3.0, 2.0),
        )
        name_metallic = max(
            name_gold,
            _sig(name_t_L_p95, 10.0, 4.0),
            _sig(silver_ratio, 0.10, 0.04) * _sig(name_l_std, 32.0, 10.0),
        )
        name_silver = name_metallic * (1.0 - 0.85 * name_gold)

        # Diagonal FFT Secret Rare signature (strong diagonal vs cardinal energy)
        art_secret_diag = _sig(max(art_diag_ratio, max_diag_art), 1.45, 0.25)

        # Full-card / border Textured Holo signature
        border_holo = max(
            _sig(bor_t_C_mean, 3.2, 1.5) * _sig(bor_to_art_C, 0.25, 0.12),
            _sig(bor_t_C_p95, 9.0, 3.5) * _sig(b_lap_var, 4.5, 1.0),
            _sig(b_chroma_std, 12.0, 4.0) * _sig(b_sat_p90, 85.0, 25.0) * _sig(max(b_diag_ratio, max_diag_border), 1.15, 0.25),
        )
    else:
        # Single-frame conservative fallback (no temporal dynamics available)
        art_holo = 0.65 * _sig(art_sat_std, 38.0, 12.0) * _sig(hue_ent, 1.5, 0.4) * _sig(art_l_tail, 35.0, 15.0)
        name_gold = _sig(gold_ratio, 0.10, 0.04) * _sig(name_b_p95, 148.0, 10.0)
        name_silver = _sig(silver_ratio, 0.12, 0.05) * _sig(name_l_std, 42.0, 12.0) * (1.0 - name_gold)
        name_metallic = max(name_gold, name_silver)
        art_secret_diag = 0.75 * _sig(art_diag_ratio, 1.65, 0.30)
        border_holo = 0.65 * _sig(b_lap_var, 5.2, 1.0) * _sig(b_chroma_std, 14.0, 4.0) * _sig(b_sat_p90, 95.0, 25.0)

    # Logits for the 6 canonical tiers
    scale = 6.5 if is_multiframe else 3.2
    logits = np.array(
        [
            # 0: Common — matte name, matte art, matte border
            scale * ((1.0 - name_metallic) * (1.0 - art_holo) * (1.0 - border_holo)),
            # 1: Rare — silver metallic name, matte art, matte border
            scale * (name_silver * (1.0 - art_holo) * (1.0 - border_holo)),
            # 2: Super Rare — matte name, holo art (non-secret), matte border
            scale * ((1.0 - name_metallic) * art_holo * (1.0 - 0.7 * art_secret_diag) * (1.0 - border_holo)),
            # 3: Ultra Rare — gold metallic name, holo art, matte border
            scale * (name_gold * art_holo * (1.0 - border_holo)),
            # 4: Secret Rare — silver/prismatic name + diagonal-FFT holo art, matte border
            scale * ((0.45 + 0.55 * name_silver) * art_holo * art_secret_diag * (1.0 - border_holo)),
            # 5: Textured Holo — border holo/texture + art holo
            scale * (border_holo * (0.4 + 0.6 * art_holo)),
        ],
        dtype=np.float64,
    )

    # Flat-light / static-burst dampening:
    # 1. Zero-tilt / identical static burst (no inter-frame luminance/chroma change):
    #    unconditionally dampen logits so static bursts cannot auto-accept "Common"
    #    over foil alternatives (R1-05).
    # 2. Low temporal specular energy on a shiny/textured surface: dampen logits so
    #    DB-constrained non-guessing routes to Review Queue.
    if is_multiframe:
        name_t_L_mean = float(feat44[27])
        interframe_var = art_t_L_mean + art_t_C_mean + bor_t_C_mean + name_t_L_mean
        total_temporal_signal = art_t_C_mean + bor_t_C_mean + name_t_L_p95 * 0.25
        if interframe_var < 0.25:
            logits = logits * 0.35
        elif total_temporal_signal < 1.8 and (
            art_sat_mean > 65.0 or art_lap_var > 5.0 or b_lap_var > 4.5 or name_spec_excess > 25.0
        ):
            logits = logits * 0.35

    logits -= float(np.max(logits))
    exps = np.exp(logits)
    return exps / float(np.sum(exps))


class MultiFrameRarityClassifier:
    """
    Production multi-frame rarity & foil classifier with optional local webcam
    calibration profile (``data/rarity_calibration.json``).
    """

    def __init__(
        self,
        calibration_path: Optional[str] = DEFAULT_CALIBRATION_PATH,
        tau_conf: float = DEFAULT_TAU_CONF,
        tau_margin: float = DEFAULT_TAU_MARGIN,
    ):
        self.calibration_path = calibration_path
        self.tau_conf = tau_conf
        self.tau_margin = tau_margin
        self.calibrated_model: Optional[CalibratedLogReg] = None
        self.ink_threshold: float = 0.025
        if calibration_path and os.path.exists(calibration_path):
            self.load_calibration(calibration_path)

    def load_calibration(self, path: str) -> bool:
        """Loads an optional local calibration/override JSON profile."""
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "tau_conf" in data:
                self.tau_conf = float(data["tau_conf"])
            if "tau_margin" in data:
                self.tau_margin = float(data["tau_margin"])
            if "ink_threshold" in data:
                self.ink_threshold = float(data["ink_threshold"])
            if isinstance(data.get("model"), dict) and data["model"].get("W") is not None:
                self.calibrated_model = CalibratedLogReg.from_dict(data["model"])
            logger.info("Loaded rarity calibration profile from %s", path)
            return True
        except Exception as e:
            logger.warning("Could not load rarity calibration profile %s: %s", path, e)
            return False

    def save_calibration(self, path: str) -> None:
        """Saves current thresholds and optional fitted CalibratedLogReg to JSON."""
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload: Dict[str, Any] = {
            "version": 2,
            "tau_conf": self.tau_conf,
            "tau_margin": self.tau_margin,
            "ink_threshold": self.ink_threshold,
            "model": self.calibrated_model.to_dict() if self.calibrated_model is not None else None,
        }
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, path)

    def predict_tier_probs(self, frames_bgr: Sequence[np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
        """Returns (tier_probs[6], features[44]) for a 1..N frame burst."""
        feat44 = extract_multiframe_features(frames_bgr)
        if self.calibrated_model is not None and self.calibrated_model.W_ is not None:
            probs = self.calibrated_model.predict_proba(feat44.reshape(1, -1))[0]
            return probs, feat44
        probs = _physics_prior_probs(feat44, frame_count=len(frames_bgr))
        return probs, feat44

    def classify_frames(
        self,
        frames_bgr: Sequence[np.ndarray],
        db_plausible_rarities: Optional[Sequence[str]] = None,
        tau_conf: Optional[float] = None,
        tau_margin: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        End-to-end multi-frame rarity analysis + optional DB candidate narrowing.
        """
        probs, features = self.predict_tier_probs(frames_bgr)
        result = constrain_with_db_rarities(
            probs,
            db_plausible_rarities=db_plausible_rarities,
            tau_conf=self.tau_conf if tau_conf is None else tau_conf,
            tau_margin=self.tau_margin if tau_margin is None else tau_margin,
            frame_count=max(1, len(frames_bgr)),
        )
        # Subtract the broad change shared by most pixels. Auto-exposure
        # and white balance drift alone are not evidence of a changing finish.
        name_glint = float(features[26] - features[27])
        art_sweep = float(features[35] - features[34])
        border_sweep = float(features[41] - features[40])
        # Motion on text edges can mimic a name glint. Require the signal
        # in the region appropriate for the predicted finish. No reflection
        # can prove Common under flat light, so abstain for mixed printings.
        tier = result["visual_tier"]
        if tier == "Rare":
            # Reject subpixel shifts on printed letters. A real broad glint
            # must survive averaging across roughly 10 x 10 pixel blocks.
            bands = [_bgr_to_lab(_resize_img(_crop_scaled(f, ROI_NAME), 48, 5))[:, :, 0]
                     for f in frames_bgr]
            change = np.std(bands, axis=0) if bands else np.zeros(1)
            cue = min(name_glint, float(np.percentile(change, 95) - np.mean(change)))
        elif tier == "Textured Holo":
            cue = border_sweep
        else:
            cue = art_sweep
        support = len(frames_bgr) >= 2 and tier != "Common" and cue >= 4.0
        result["temporal_support"] = support
        if not support and len(result["rarity_candidates"]) > 1:
            result.update(rarity_auto_accept=False, ambiguity=True, pred_rarity=None,
                          review_reason="ambiguous_rarity")
        return result



# =============================================================================
# 6. DEDICATED roi_1st_ed EDITION DETECTOR (Pre-Series 9 + Series 9+)
# =============================================================================

_LIMITED_TOKENS = ("LIMITED", "LIMITIERTE", "LIMITEE", "LIMITÉE", "LIMITATA", "LIMITADA")
_FIRST_TOKENS = (
    "1ST", "1.", "1RE", "1ÈRE", "1A", "AUFLAGE", "EDITION", "EDIZIONE", "EDICION",
    "EDICIÓN", "EDICAO", "EDIÇÃO",
)


def compute_roi_ink_ratio(frames_bgr: Sequence[np.ndarray], roi: Tuple[int, int, int, int]) -> float:
    """
    Computes glare-suppressed temporal-median ink stroke density inside an ROI.
    """
    if not frames_bgr:
        return 0.0
    crops = [_bgr_to_gray(_crop_scaled(f, roi)) for f in frames_bgr]
    # Normalize crop shapes if frame sizes differ slightly
    min_h = min(c.shape[0] for c in crops)
    min_w = min(c.shape[1] for c in crops)
    stack = np.stack([c[:min_h, :min_w] for c in crops], axis=0)
    med = np.median(stack, axis=0).astype(np.float32)
    bg = float(np.median(med))
    return float(np.mean(np.abs(med - bg) > 32.0))


def detect_edition_from_frames(
    frames_bgr: Sequence[np.ndarray],
    roi_1st_ed_text: str = "",
    ink_threshold: float = 0.025,
) -> Dict[str, Any]:
    """
    Dedicated edition detector inspecting ONLY ``roi_1st_ed`` (both pre-Series 9
    trimmed below the art border and Series 9+ bottom-left) — NEVER card
    description text!

    Returns dict with keys:
      - ``edition``: "1st Edition" | "Limited Edition" | "Unlimited" | "Uncertain"
      - ``first_edition``: bool
      - ``confidence``: float
      - ``accepted``: bool
      - ``ink_ratio``: float
    """
    ink_legacy = compute_roi_ink_ratio(frames_bgr, ROI_1ST_ED_LEGACY)
    ink_s9 = compute_roi_ink_ratio(frames_bgr, ROI_1ST_ED_SERIES9)
    ink_ratio = max(ink_legacy, ink_s9)

    if ink_ratio < ink_threshold:
        conf = float(np.clip(1.0 - ink_ratio / max(ink_threshold, 1e-6), 0.72, 0.99))
        return {
            "edition": "Unlimited",
            "first_edition": False,
            "confidence": round(conf, 4),
            "accepted": True,
            "ink_ratio": round(ink_ratio, 4),
        }

    upper = (roi_1st_ed_text or "").upper()
    if any(tok in upper for tok in _LIMITED_TOKENS):
        return {
            "edition": "Limited Edition",
            "first_edition": False,
            "confidence": 0.97,
            "accepted": True,
            "ink_ratio": round(ink_ratio, 4),
        }
    if any(tok in upper for tok in _FIRST_TOKENS):
        return {
            "edition": "1st Edition",
            "first_edition": True,
            "confidence": 0.97,
            "accepted": True,
            "ink_ratio": round(ink_ratio, 4),
        }

    # Ink detected in roi_1st_ed, but OCR text unreadable -> abstain to Review Queue
    return {
        "edition": "Uncertain",
        "first_edition": False,
        "confidence": 0.45,
        "accepted": False,
        "ink_ratio": round(ink_ratio, 4),
    }


# =============================================================================
# 7. MULTILINGUAL LANGUAGE DETECTOR (Set-Code + CharTrigramLangFallback)
# =============================================================================

_EDITION_LANG_CUES: Dict[str, str] = {
    "AUFLAGE": "DE",
    "LIMITIERTE": "DE",
    "1RE": "FR",
    "LIMITEE": "FR",
    "LIMITÉE": "FR",
    "EDIZIONE": "IT",
    "LIMITATA": "IT",
    "EDICION": "ES",
    "EDICIÓN": "ES",
    "EDICAO": "PT",
    "EDIÇÃO": "PT",
    "1ST": "EN",
}

# Built-in domain card-text calibration corpus (zero external network/package deps)
_BUILTIN_LANG_CORPUS: Dict[str, List[str]] = {
    "EN": [
        "When this card is Normal or Special Summoned you can add one monster from your Deck to your hand.",
        "Target one face up monster your opponent controls destroy it and draw one card during your Main Phase.",
        "Discard one card from your hand then Special Summon one Level four or lower monster from your Graveyard.",
        "During either player turn when a Spell or Trap Card is activated negate the activation and banish that card.",
        "You can only use this effect once per turn while this monster remains face up on the field.",
        "Inflict battle damage to your opponent and send one card from your Extra Deck to the GY.",
    ],
    "DE": [
        "Falls diese Karte als Normal oder Spezialbeschwoerung beschworen wird kannst du deiner Hand ein Monster von deinem Deck hinzufuegen.",
        "Waehle ein offenes Monster das dein Gegner kontrolliert zerstoere es und ziehe eine Karte waehrend deiner Main Phase.",
        "Wirf eine Karte ab dann beschwoere ein Monster der Stufe vier oder niedriger als Spezialbeschwoerung von deinem Friedhof.",
        "Wenn eine Zauber oder Fallenkarte aktiviert wird annulliere die Aktivierung und verbanne jene Karte.",
        "Du kannst diesen Effekt nur einmal pro Spielzug verwenden solange dieses Monster offen auf dem Spielfeld liegt.",
        "Fuege deinem Gegner Kampfschaden zu und lege eine Karte von deinem Extra Deck auf den Friedhof.",
    ],
    "FR": [
        "Lorsque cette carte est Invoquee Normalement ou Specialement vous pouvez ajouter un monstre depuis votre Deck a votre main.",
        "Ciblez un monstre face recto controle par votre adversaire detruisez le et piochez une carte durant votre Main Phase.",
        "Defaussez une carte depuis votre main puis Invoquez Specialement un monstre de Niveau quatre ou moins depuis votre Cimetiere.",
        "Lorsqu une Carte Magie ou Piege est activee annulez l activation et bannissez cette carte.",
        "Vous ne pouvez utiliser cet effet qu une fois par tour tant que ce monstre reste face recto sur le Terrain.",
        "Infligez des dommages de combat a votre adversaire et envoyez une carte depuis votre Extra Deck au Cimetiere.",
    ],
    "IT": [
        "Quando questa carta viene Evocata Normalmente o Specialmente puoi aggiungere un mostro dal tuo Deck alla tua mano.",
        "Scegli come bersaglio un mostro scoperto controllato dal tuo avversario distruggilo e pesca una carta durante la tua Main Phase.",
        "Scarta una carta dalla tua mano poi Evoca Specialmente un mostro di Livello quattro o inferiore dal tuo Cimitero.",
        "Quando viene attivata una Carta Magia o Trappola annulla l attivazione e bandisci quella carta.",
        "Puoi utilizzare questo effetto una sola volta per turno mentre questo mostro resta scoperto sul Terreno.",
        "Infliggi danno da combattimento al tuo avversario e manda una carta dal tuo Extra Deck al Cimitero.",
    ],
    "ES": [
        "Cuando esta carta es Invocada de Modo Normal o Especial puedes anadir a tu mano un monstruo en tu Deck.",
        "Selecciona un monstruo boca arriba que controle tu adversario destruyelo y roba una carta durante tu Main Phase.",
        "Descarta una carta de tu mano y despues Invoca de Modo Especial un monstruo de Nivel cuatro o menor desde tu Cementerio.",
        "Cuando es activada una Carta Magica o de Trampa niega la activacion y destierra esa carta.",
        "Solo puedes usar este efecto una vez por turno mientras este monstruo permanezca boca arriba en el Campo.",
        "Inflige dano de batalla a tu adversario y manda al Cementerio una carta en tu Deck Extra.",
    ],
    "PT": [
        "Quando este card for Invocado por Invocacao Normal ou Especial voce pode adicionar um monstro do seu Deck a sua mao.",
        "Escolha um monstro com a face para cima que seu oponente controla destrua o e compre um card durante sua Fase Principal.",
        "Descarte um card da sua mao e depois Invoque por Invocacao Especial um monstro de Nivel quatro ou menos do seu Cemiterio.",
        "Quando um Card de Magia ou Armadilha for ativado negue a ativacao e bana esse card.",
        "Voce so pode usar este efeito uma vez por turno enquanto este monstro permanecer com a face para cima no campo.",
        "Cause dano de batalha ao seu oponente e envie um card do seu Deck Adicional para o Cemiterio.",
    ],
}


def parse_set_code_language(set_code: Optional[str]) -> Optional[str]:
    """
    Longest-match set-code region parser supporting 2-letter (EN/DE/FR/IT/ES/SP/PT/JP/KR/AE)
    and legacy 1-letter (E/G/F/I/S/P/J/K) codes. Returns None for neutral codes (e.g. LOB-001)
    or occluded/missing set codes.
    """
    if not set_code or "-" not in set_code or set_code.startswith("---"):
        return None
    parts = set_code.strip().upper().split("-", 1)
    rest = parts[1]
    for reg in _SORTED_REGION_KEYS:
        if rest.startswith(reg):
            suffix = rest[len(reg) :]
            if suffix and any(ch.isdigit() for ch in suffix):
                return REGION_TO_LANGUAGE_MAP[reg]
    return None


class CharTrigramLangFallback:
    """
    Character 3-gram Laplace-smoothed Naive Bayes language detector fused with
    ``roi_1st_ed`` edition cues and calibrated uncertainty abstention.
    Zero external network or heavy ML dependencies.
    """

    def __init__(self, alpha: float = 0.5, auto_fit: bool = True):
        self.alpha = alpha
        self.log_probs_3: Dict[str, Dict[str, float]] = {}
        self.default_lp_3: Dict[str, float] = {}
        if auto_fit:
            self.fit(_BUILTIN_LANG_CORPUS)

    @staticmethod
    def _clean(text: str) -> str:
        trans = str.maketrans(
            {
                "ä": "a", "ö": "o", "ü": "u", "ß": "s",
                "à": "a", "á": "a", "â": "a", "ã": "a",
                "è": "e", "é": "e", "ê": "e",
                "ì": "i", "í": "i", "î": "i",
                "ò": "o", "ó": "o", "ô": "o", "õ": "o",
                "ù": "u", "ú": "u", "û": "u",
                "ñ": "n", "ç": "c",
            }
        )
        s = (text or "").lower().translate(trans)
        s = re.sub(r"[^a-z ]+", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
        return f" {s} "

    def fit(self, lang_texts: Dict[str, Sequence[str]]) -> "CharTrigramLangFallback":
        vocab = set()
        counts: Dict[str, Counter] = {}
        for lang in LANGUAGES:
            c: Counter = Counter()
            for t in lang_texts.get(lang, ()):
                s = self._clean(t)
                for i in range(max(0, len(s) - 2)):
                    ng = s[i : i + 3]
                    c[ng] += 1
                    vocab.add(ng)
            counts[lang] = c

        V = len(vocab) + 1
        for lang in LANGUAGES:
            total = sum(counts[lang].values()) + self.alpha * V
            self.log_probs_3[lang] = {
                ng: math.log((cnt + self.alpha) / total)
                for ng, cnt in counts[lang].items()
            }
            self.default_lp_3[lang] = math.log(self.alpha / total)
        return self

    def detect(
        self,
        set_code: Optional[str],
        roi_1st_ed_text: str = "",
        desc_text: str = "",
        min_alpha_chars: int = 18,
        tau_prob: float = 0.72,
        tau_margin: float = 0.35,
    ) -> Tuple[str, float, str]:
        """
        Returns ``(language, confidence, source)`` where ``source`` is one of:
          - ``"set_code"``: high-confidence set-code region extraction
          - ``"text_fallback"``: confident trigram + edition-cue detection
          - ``"fallback_uncertain"``: low-confidence / heavy glare -> route to review
        """
        lang_from_code = parse_set_code_language(set_code)
        if lang_from_code is not None:
            return lang_from_code, 0.995, "set_code"

        cleaned = self._clean(desc_text)
        alpha_len = sum(1 for ch in cleaned if ch.isalpha())
        if alpha_len < min_alpha_chars:
            return "EN", 0.35, "fallback_uncertain"

        ngrams = [cleaned[i : i + 3] for i in range(max(0, len(cleaned) - 2))]
        n_ng = max(1, len(ngrams))
        raw_scores: Dict[str, float] = {}
        ed_upper = (roi_1st_ed_text or "").upper()
        for lang in LANGUAGES:
            lp_map = self.log_probs_3[lang]
            def_lp = self.default_lp_3[lang]
            avg_lp = sum(lp_map.get(ng, def_lp) for ng in ngrams) / n_ng
            score = avg_lp * min(n_ng, 40) * 0.35
            for cue, cue_lang in _EDITION_LANG_CUES.items():
                if cue in ed_upper and cue_lang == lang:
                    score += 2.2
            raw_scores[lang] = score

        max_s = max(raw_scores.values())
        exps = {k: math.exp(v - max_s) for k, v in raw_scores.items()}
        tot = sum(exps.values()) + 1e-12
        probs = sorted([(k, v / tot) for k, v in exps.items()], key=lambda kv: -kv[1])

        top1_lang, top1_p = probs[0]
        top2_p = probs[1][1]
        margin = top1_p - top2_p

        if top1_p < tau_prob or margin < tau_margin:
            return top1_lang, round(float(top1_p), 4), "fallback_uncertain"
        return top1_lang, round(float(top1_p), 4), "text_fallback"


# =============================================================================
# 8. CONSTRAINED ALT-ART (image_id) COSINE TIE-BREAKER
# =============================================================================

def compute_art_descriptor(art_bgr: np.ndarray) -> np.ndarray:
    """
    Lightweight 176-dim spatial-grid Lab + 8-bin HOG-lite descriptor
    (4x4 grid x (3 Lab means + 8 orientation bins)), L2-normalized.
    Runs in <0.5 ms on CPU with zero neural network dependencies.
    """
    small = _resize_img(art_bgr, 96, 96)
    lab = _bgr_to_lab(small) / 255.0
    gray = _bgr_to_gray(small) / 255.0

    gx, gy = _sobel_xy(gray)
    mag = np.hypot(gx, gy)
    ang = np.degrees(np.arctan2(gy, gx)) % 180.0
    bin_idx = np.clip((ang / 22.5).astype(np.int32), 0, 7)

    feats: List[float] = []
    cell = 24
    for r in range(4):
        for c in range(4):
            y0, y1 = r * cell, (r + 1) * cell
            x0, x1 = c * cell, (c + 1) * cell
            lab_cell = lab[y0:y1, x0:x1]
            feats.extend(
                [
                    float(np.mean(lab_cell[:, :, 0])) * 0.7,
                    float(np.mean(lab_cell[:, :, 1])) * 1.4,
                    float(np.mean(lab_cell[:, :, 2])) * 1.4,
                ]
            )
            m_cell = mag[y0:y1, x0:x1]
            b_cell = bin_idx[y0:y1, x0:x1]
            hist = np.bincount(b_cell.ravel(), weights=m_cell.ravel(), minlength=8)
            hist_norm = hist / (float(np.linalg.norm(hist)) + 1e-6)
            feats.extend(hist_norm.tolist())

    vec = np.array(feats, dtype=np.float32)
    return vec / (float(np.linalg.norm(vec)) + 1e-8)


def match_alt_art_multiframe(
    frames_bgr: Sequence[np.ndarray],
    ref_descriptors: Dict[int, np.ndarray],
    tau_margin: float = 0.04,
    min_cosine: float = 0.75,
) -> Dict[str, Any]:
    """
    Temporal-median denoised art descriptor matched STRICTLY against the matched
    card's reference ``image_id`` descriptors via cosine similarity + margin gate.
    """
    if not frames_bgr or not ref_descriptors:
        return {
            "best_image_id": None,
            "alt_art_confidence": 0.0,
            "margin": 0.0,
            "accepted": False,
            "alt_art_candidates": [],
        }

    art_crops = [_resize_img(_crop_scaled(f, ROI_ART), 96, 96) for f in frames_bgr]
    med_art = np.median(np.stack(art_crops, axis=0), axis=0).astype(np.uint8)
    q_vec = compute_art_descriptor(med_art)

    scores = sorted(
        [(int(img_id), float(np.dot(q_vec, r_vec))) for img_id, r_vec in ref_descriptors.items()],
        key=lambda kv: -kv[1],
    )
    best_id, top1 = scores[0]
    top2 = scores[1][1] if len(scores) > 1 else -1.0
    margin = top1 - top2
    accepted = bool((margin >= tau_margin) and (top1 >= min_cosine))

    return {
        "best_image_id": best_id,
        "alt_art_confidence": round(max(0.0, min(1.0, top1)), 4),
        "margin": round(float(margin), 4),
        "accepted": accepted,
        "alt_art_candidates": [
            {"image_id": iid, "score": round(float(sc), 4)} for iid, sc in scores
        ],
    }
