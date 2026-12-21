from nicegui import ui, app, run, events
from src.core.audit import audit, audited
import logging
import sys
from src.services.scanner.local_readers import vision, qwen
import os
import shutil
import asyncio
import time
import uuid
import base64
import queue
import json
from datetime import datetime
from typing import List, Dict, Any, Optional
from fastapi import UploadFile
from PIL import Image
import io

# Import the module, not the instance, to avoid stale references on reload
from src.services.scanner import manager as scanner_service
from src.services.scanner import SCANNER_AVAILABLE
from src.services.scanner.session_state import (
    CardReplacementStateMachine,
    FrameObservation,
    ScanSessionState,
    SessionSlotTracker,
    SwapTrigger,
    atomic_save_json,
    parse_dhash_hex,
)
from src.core.persistence import persistence
from src.ui.save_conflict import save_collection_from_ui
from src.core.models import Collection, CollectionCard, CollectionVariant, CollectionEntry, ApiCard
from src.services.collection_editor import CollectionEditor
from src.services.undo_service import UndoService
from src.services.ygo_api import ygo_service
from src.services.image_manager import image_manager
from src.services.scanner.previews import CapturePreviews
from src.services.scanner.models import require_individual_confirmation
from src.services.review_queue import (
    ReviewQueueService,
    ReviewResolution,
    should_route_to_review,
)
from src.ui.components.uncertainty_review import UncertaintyReviewPanel
from src.ui.components.filter_pane import FilterPane
from src.ui.components.single_card_view import SingleCardView
from src.ui.theme import page_header
from src.core import config_manager
from src.core.config import config_manager as app_config
from src.core.changelog_manager import changelog_manager
from src.core.constants import CARD_CONDITIONS, CONDITION_ABBREVIATIONS
from src.core.utils import generate_variant_id, normalize_set_code, extract_language_code, LANGUAGE_COUNTRY_MAP
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

@dataclass
class BulkCollectionEntry:
    id: str # Unique ID for UI
    api_card: ApiCard
    quantity: int
    set_code: str
    set_name: str
    rarity: str
    language: str
    condition: str
    first_edition: bool
    image_url: str
    image_id: int
    variant_id: str
    storage_location: Optional[str] = None
    price: float = 0.0

def _build_collection_entries(col: Collection, api_card_map: Dict[int, ApiCard]) -> List[BulkCollectionEntry]:
    entries = []
    if not col or not col.cards:
        return entries

    for card in col.cards:
        api_card = api_card_map.get(card.card_id)
        if not api_card:
            # Fallback if card not in map (shouldn't happen often if we load map correctly)
            api_card = ApiCard(id=card.card_id, name=card.name, type="", frameType="", desc="")

        for variant in card.variants:
            img_id = variant.image_id
            img_url = None
            # Attempt to resolve URL
            if api_card.card_images:
                 if img_id:
                     for img in api_card.card_images:
                         if img.id == img_id:
                             img_url = img.image_url_small
                             break
                 if not img_url:
                     img_url = api_card.card_images[0].image_url_small

            set_name = "Unknown Set"
            if api_card.card_sets:
                for s in api_card.card_sets:
                     if s.set_code == variant.set_code:
                         set_name = s.set_name
                         break

            for entry in variant.entries:
                # Include storage_location in ID to distinguish stacks
                loc_str = str(entry.storage_location) if entry.storage_location else "None"
                unique_id = f"{variant.variant_id}_{entry.language}_{entry.condition}_{entry.first_edition}_{loc_str}"
                entries.append(BulkCollectionEntry(
                    id=unique_id,
                    api_card=api_card,
                    quantity=entry.quantity,
                    set_code=variant.set_code,
                    set_name=set_name,
                    rarity=variant.rarity,
                    language=entry.language,
                    condition=entry.condition,
                    first_edition=entry.first_edition,
                    image_url=img_url,
                    image_id=img_id,
                    variant_id=variant.variant_id,
                    storage_location=entry.storage_location,
                    price=0.0
                ))
    return entries

JS_CAMERA_CODE = """
<style>
/* Hands-Free Scan HUD — WCAG 2.2 AA dark-surface tokens, :focus-visible & reduced motion */
.scan-hud-top,
.scan-hud-viewport {
    background: #12101a;
    color: #f5f2fb;
}
.scan-hud-btn:focus-visible,
.scan-hud-top button:focus-visible,
.scan-hud-top select:focus-visible {
    outline: 2px solid #b491ff !important;
    outline-offset: 2px !important;
}
.scan-state-badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.02em;
    border: 1px solid rgba(255, 255, 255, 0.22);
    color: #f5f2fb;
    background: rgba(255, 255, 255, 0.12);
}
.scan-state-badge.state-waiting { background: rgba(137, 180, 250, 0.22); color: #dceaff; border-color: rgba(137, 180, 250, 0.5); }
.scan-state-badge.state-settling { background: rgba(249, 226, 175, 0.22); color: #fff3d1; border-color: rgba(249, 226, 175, 0.55); }
.scan-state-badge.state-captured { background: rgba(166, 227, 161, 0.24); color: #e2fbe0; border-color: rgba(166, 227, 161, 0.6); }
.scan-state-badge.state-locked { background: rgba(203, 166, 247, 0.24); color: #f2e6ff; border-color: rgba(203, 166, 247, 0.6); }
.scan-state-badge.state-paused { background: rgba(249, 226, 175, 0.18); color: #ffefc7; border-color: rgba(249, 226, 175, 0.45); }
.scan-state-badge.state-error { background: rgba(243, 139, 168, 0.26); color: #ffe2ea; border-color: rgba(243, 139, 168, 0.65); }

.scan-reticle {
    position: absolute;
    top: 50%;
    left: 50%;
    box-sizing: border-box;
    transform: translate(-50%, -50%);
    border: 2px dashed rgba(203, 166, 247, 0.72);
    border-radius: 12px;
    pointer-events: none;
    transition: border-color 0.12s ease, box-shadow 0.12s ease;
}
.scan-reticle.pulse {
    border-style: solid;
    border-color: #a6e3a1;
    box-shadow: 0 0 0 4px rgba(166, 227, 161, 0.38), inset 0 0 24px rgba(166, 227, 161, 0.25);
}
.scan-reticle.locked {
    border-style: solid;
    border-color: #cba6f7;
}
.scan-reticle.error {
    border-style: solid;
    border-color: #f38ba8;
}
.scan-ack-toast {
    position: absolute;
    left: 12px;
    right: 12px;
    bottom: 10px;
    padding: 8px 12px;
    border-radius: 10px;
    background: rgba(18, 16, 26, 0.9);
    color: #f5f2fb;
    border: 1px solid rgba(255, 255, 255, 0.2);
    font-size: 12.5px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
}
.scan-ack-toast.err {
    border-color: rgba(243, 139, 168, 0.75);
    background: rgba(45, 16, 28, 0.94);
    color: #ffe2ea;
}
.scan-hide-mobile { display: inline-flex; }
.scan-show-mobile { display: none; }
@media (max-width: 767px) {
    .scan-hide-mobile { display: none !important; }
    .scan-show-mobile { display: inline-flex !important; }
    .scan-hud-btn,
    .scan-hud-top button,
    .scan-hud-top select {
        min-height: 44px !important;
        min-width: 44px !important;
    }
}
@media (prefers-reduced-motion: reduce) {
    .scan-reticle,
    .scan-reticle.pulse,
    #scan-overlay {
        transition: none !important;
        animation: none !important;
    }
}
</style>
<script>
window.scannerVideo = null;
window.debugVideo = null;
window.scannerStream = null;
window.overlayCanvas = null;
window.overlayCtx = null;
window.scanOverlayTimer = null;
window.scanner_js_loaded = true;

// Hands-Free continuous scanning state
window.handsFreeActive = false;
window.handsFreeEnabled = true;
window.handsFreePaused = false;
window.handsFreeChimeEnabled = true;
window.handsFreeTimer = null;
window.handsFreeRotation = 0;
window._hfCanvas = null;
window._hfCtx = null;
window._hfPrevGray = null;
window._hfLocked = null;
window._hfState = 'idle';
window._hfSettleCount = 0;
window._hfDisruptionCount = 0;
window._hfSwapCandidateCount = 0;
window._hfAudioCtx = null;

function initScanner() {
    setRotation(window.handsFreeRotation);
    window.scannerVideo = document.getElementById('scanner-video');
    window.overlayCanvas = document.getElementById('overlay-canvas');
    if (window.overlayCanvas) {
        window.overlayCtx = window.overlayCanvas.getContext('2d');
    }
}

function playScanChime(kind) {
    if (!window.handsFreeChimeEnabled) return;
    try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return;
        if (!window._hfAudioCtx) window._hfAudioCtx = new AudioCtx();
        const ctx = window._hfAudioCtx;
        if (ctx.state === 'suspended') ctx.resume();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.value = kind === 'error' ? 330 : 880;
        gain.gain.setValueAtTime(0.08, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.09);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.095);
    } catch (e) {
        // Ignore audio autoplay restrictions
    }
}

function triggerCapturePulse() {
    const reticle = document.getElementById('scan-reticle');
    if (!reticle) return;
    reticle.classList.add('pulse');
    setTimeout(() => {
        reticle.classList.remove('pulse');
    }, 140);
}

function updateHudDom(badgeText, badgeClass, toastText, isError) {
    const badge = document.getElementById('hud-state-badge');
    if (badge) {
        badge.textContent = badgeText;
        badge.className = 'scan-state-badge ' + badgeClass;
    }
    const toast = document.getElementById('hud-ack-toast');
    if (toast && toastText) {
        toast.textContent = toastText;
        toast.className = 'scan-ack-toast' + (isError ? ' err' : '');
        toast.setAttribute('role', isError ? 'alert' : 'status');
        toast.setAttribute('aria-live', isError ? 'assertive' : 'polite');
    }
    const reticle = document.getElementById('scan-reticle');
    if (reticle) {
        reticle.classList.toggle('locked', badgeClass === 'state-locked');
        reticle.classList.toggle('error', !!isError);
    }
}

function _computeFrameMetrics(video) {
    const W = 96, H = 64;
    if (!window._hfCanvas) {
        window._hfCanvas = document.createElement('canvas');
        window._hfCanvas.width = W;
        window._hfCanvas.height = H;
        window._hfCtx = window._hfCanvas.getContext('2d', { willReadFrequently: true });
    }
    const ctx = window._hfCtx;
    ctx.drawImage(video, 0, 0, W, H);
    const imgData = ctx.getImageData(0, 0, W, H).data;
    const gray = new Uint8Array(W * H);
    for (let i = 0, j = 0; i < imgData.length; i += 4, j++) {
        gray[j] = (imgData[i] * 77 + imgData[i + 1] * 150 + imgData[i + 2] * 29) >> 8;
    }

    // Fit a bounded global gain and offset before measuring motion.
    // Auto-exposure and LED flicker change all pixels together, while a
    // moving hand or replacement changes the spatial pattern.
    let motionMad = 0, rawMotionMad = 0;
    const prev = window._hfPrevGray;
    if (prev && prev.length === gray.length) {
        let sx = 0, sy = 0, xx = 0, xy = 0;
        for (let i = 0; i < gray.length; i++) {
            const x = prev[i], y = gray[i];
            sx += x; sy += y; xx += x*x; xy += x*y;
            rawMotionMad += Math.abs(y - x);
        }
        const n = gray.length;
        const variance = xx - sx*sx/n;
        const slope = variance > n*25 ? (xy - sx*sy/n)/variance : 1;
        const gain = Math.min(1.25, Math.max(.8, slope));
        const offset = Math.min(32, Math.max(-32, (sy - gain*sx)/n));
        for (let i = 0; i < n; i++) motionMad += Math.abs(gray[i] - gain*prev[i] - offset);
        rawMotionMad /= n;
        motionMad = Math.min(rawMotionMad, motionMad/n);
    }
    window._hfPrevGray = gray;

    // Reticle ROI (center 56% x 84%)
    const rx0 = Math.floor(W * 0.22), rx1 = Math.floor(W * 0.78);
    const ry0 = Math.floor(H * 0.08), ry1 = Math.floor(H * 0.92);
    let edgeSum = 0, edgeCount = 0, fineSum = 0;
    let cxSum = 0, cySum = 0, wSum = 0;
    let minX = rx1, maxX = rx0, minY = ry1, maxY = ry0;
    const hist = new Float32Array(16);
    let roiPixels = 0, graySum = 0, graySquares = 0;
    // Keep signed local edges in memory only. A fixed glare stripe can
    // dominate the sparse horizontal hash even after a complete swap.
    const texture = new Int8Array((rx1 - rx0 - 2) * (ry1 - ry0 - 2));

    for (let y = ry0 + 1; y < ry1 - 1; y++) {
        for (let x = rx0 + 1; x < rx1 - 1; x++) {
            const idx = y * W + x;
            const g = gray[idx];
            hist[g >> 4] += 1;
            const edge = gray[idx + W] - gray[idx - W];
            texture[roiPixels] = edge > 10 ? 1 : edge < -10 ? -1 : 0;
            roiPixels += 1;
            graySum += g;
            graySquares += g * g;
            const gx = Math.abs(gray[idx + 1] - gray[idx - 1]);
            const gy = Math.abs(gray[idx + W] - gray[idx - W]);
            const grad = gx + gy;
            // A broad shadow or a hand can have strong edges but little fine texture.
            fineSum += Math.abs(4 * g - gray[idx - 1] - gray[idx + 1] - gray[idx - W] - gray[idx + W]);
            edgeSum += grad;
            edgeCount += 1;
            if (grad > 28) {
                cxSum += x * grad;
                cySum += y * grad;
                wSum += grad;
                if (x < minX) minX = x;
                if (x > maxX) maxX = x;
                if (y < minY) minY = y;
                if (y > maxY) maxY = y;
            }
        }
    }
    const meanEdge = edgeCount > 0 ? (edgeSum / edgeCount) : 0;
    const fineDetail = fineSum / roiPixels;
    const luminance = graySum / roiPixels;
    const contrast = Math.sqrt(Math.max(0, graySquares / roiPixels - luminance ** 2));
    // Bounded gain on the edge measurement only. Retain the original
    // image, motion, hash and exposure floor for de-duplication.
    const focusEdge = meanEdge * Math.max(1, Math.min(3, 110 / Math.max(1, luminance)));
    const boosted = meanEdge < 14 || !wSum;
    const cardPresent = !boosted ||
        (focusEdge >= 14 && contrast >= 7 && luminance >= 12);
    const cx = wSum > 0 ? (cxSum / wSum) / W : 0.5;
    const cy = wSum > 0 ? (cySum / wSum) / H : 0.5;
    const bbox = cardPresent
        ? [minX / W, minY / H, Math.max(1, maxX - minX) / W, Math.max(1, maxY - minY) / H]
        : null;

    if (roiPixels > 0) {
        for (let b = 0; b < 16; b++) hist[b] /= roiPixels;
    }

    // 64-bit dHash (9x8 grid over reticle)
    let hashHi = 0, hashLo = 0;
    const stepX = (rx1 - rx0) / 9;
    const stepY = (ry1 - ry0) / 8;
    let bitIdx = 0;
    for (let row = 0; row < 8; row++) {
        const py = Math.min(H - 1, Math.floor(ry0 + (row + 0.5) * stepY));
        for (let col = 0; col < 8; col++) {
            const px1 = Math.min(W - 1, Math.floor(rx0 + (col + 0.5) * stepX));
            const px2 = Math.min(W - 1, Math.floor(rx0 + (col + 1.5) * stepX));
            const bit = gray[py * W + px1] > gray[py * W + px2] ? 1 : 0;
            if (bitIdx < 32) {
                hashHi = (hashHi * 2) + bit;
            } else {
                hashLo = (hashLo * 2) + bit;
            }
            bitIdx++;
        }
    }
    const dhashHex = (hashHi >>> 0).toString(16).padStart(8, '0') + (hashLo >>> 0).toString(16).padStart(8, '0');

    // Border/edge ring sample for subtle drop-on-top detection
    const borderSample = new Uint8Array(64);
    let bi = 0;
    for (let k = 0; k < 16; k++) {
        const tx = Math.floor(rx0 + ((rx1 - rx0) * k) / 16);
        const ty = Math.floor(ry0 + ((ry1 - ry0) * k) / 16);
        borderSample[bi++] = gray[ry0 * W + tx];
        borderSample[bi++] = gray[(ry1 - 1) * W + tx];
        borderSample[bi++] = gray[ty * W + rx0];
        borderSample[bi++] = gray[ty * W + (rx1 - 1)];
    }

    return { cardPresent, motionMad, rawMotionMad, meanEdge, fineDetail, contrast, luminance, focusEdge, boosted, cx, cy, bbox, dhashHex, hist, borderSample, texture };
}

function _hammingHex64(a, b) {
    if (!a || !b || a.length !== 16 || b.length !== 16) return 0;
    const hi = (parseInt(a.slice(0, 8), 16) ^ parseInt(b.slice(0, 8), 16)) >>> 0;
    const lo = (parseInt(a.slice(8, 16), 16) ^ parseInt(b.slice(8, 16), 16)) >>> 0;
    const pop = (v) => {
        v = v - ((v >>> 1) & 0x55555555);
        v = (v & 0x33333333) + ((v >>> 2) & 0x33333333);
        return (((v + (v >>> 4)) & 0x0F0F0F0F) * 0x01010101) >>> 24;
    };
    return pop(hi) + pop(lo);
}

function retryHandsFreeCapture(attempt, message) {
    // Ignore a late response if the user moved on or stopped the camera.
    if (window._hfState !== 'locked' || window._hfAttempt !== attempt ||
        !window.handsFreeActive || !window.handsFreeEnabled || window.handsFreePaused) return;
    if (window._hfRetries >= 3) {
        window._hfRetryTrigger = null;
        updateHudDom(message, 'state-locked', 'Move the card or try a manual capture', false);
        return;
    }
    if (message === "Reading again") window._hfLastAbsentMs = 0;
    window._hfRetries++;
    window._hfRetryBase = window._hfLocked;
    window._hfState = 'settling';
    window._hfLocked = null;
    window._hfPeakEdge = 0;
    // Count matching observations during the server round trip, but
    // always require a fresh frame after the rejection arrives.
    window._hfSettleCount = message === 'Out of focus' ? window._hfLockedTicks : 0;
    window._hfPreviousCapture = null;
    // Retry soft focus promptly. Back off longer when the bounded queue fills.
    window._hfRetryFocus = message === 'Out of focus';
    const delays = message === 'Queue full' ? [750, 1500, 2500]
        : [window._hfRetryFocus ? 225 : 300, 450, 700];
    window._hfRetryDelay = message === "Reading again" ? 650 : delays[window._hfRetries - 1];
    updateHudDom(message, 'state-settling', 'Hold steady · Retrying automatically', false);
}

function consumeManualPlacement() {
    // A successful manual scan already consumed any preceding removal.
    // Invalidate outstanding retry callbacks without unlocking a stationary card.
    window._hfLastEmptyTick = null;
    window._hfAbsentSince = null;
    window._hfLastAbsentMs = 0;
    window._hfAttempt = null;
    window._hfRetryTrigger = null;
    window._hfRetries = 0;
    window._hfRetryBase = null;
    window._hfAfterMotion = false;
    window._hfStillSince = null;
    window._hfLastMotion = null;
    window._hfSawSweep = false;
    window._hfEpoch = (window._hfEpoch || 0) + 1;
    window._hfSettleCount = window._hfSwapCandidateCount = window._hfDisruptionCount = 0;
    window._hfPeakEdge = 0;
    window._hfPreviousCapture = null;
}

function resetHandsFreeState() {
    consumeManualPlacement();
    window._hfPeakEdge = 0;
    window._hfState = 'idle';
    window._hfLocked = null;
    window._hfSettleCount = 0;
    window._hfDisruptionCount = 0;
    window._hfSwapCandidateCount = 0;
    window._hfPrevGray = null;
}

function setHandsFreeConfig(enabled, paused, chimeEnabled, rotation) {
    if (!enabled || paused || rotation !== window.handsFreeRotation) {
        consumeManualPlacement();
    }
    window.handsFreeEnabled = !!enabled;
    window.handsFreePaused = !!paused;
    window.handsFreeChimeEnabled = !!chimeEnabled;
    if (typeof rotation === 'number') window.handsFreeRotation = rotation;
    if (window.handsFreePaused) {
        updateHudDom('Paused', 'state-paused', 'Hands-free paused · Press Space to resume', false);
    } else if (window.handsFreeActive && window.handsFreeEnabled) {
        updateHudDom('Waiting', 'state-waiting', 'Ready for hands-free capture · Place card in reticle', false);
    }
}

function startHandsFreeLoop() {
    stopHandsFreeLoop();
    window.handsFreeActive = true;
    resetHandsFreeState();
    const videoSource = window.scannerVideo;
    const generation = window._hfGeneration;
    const started = performance.now();
    let lastTick = null, lastFrame = null, gapMax = 0;
    const tick = async () => {
        if (generation !== window._hfGeneration || !window.handsFreeActive || !window.handsFreeEnabled || window.handsFreePaused) return;
        const video = window.scannerVideo;
        const epoch = window._hfEpoch;
        const now = performance.now();
        const gap = now - (lastTick ?? started);
        if (lastTick !== null && gap < 55) return;
        const hidden = typeof document !== 'undefined' && document.hidden;
        if (gap > 350) {
            window._hfLockedTicks = 0;
            // Widely spaced samples cannot establish a stable placement.
            window._hfSettleCount = window._hfSwapCandidateCount = window._hfDisruptionCount = 0;
            window._hfPreviousCapture = null;
            window._hfLastEmptyTick = null;
            window._hfPeakEdge = 0;
            window._hfWarningUntil = now + 5000;
        }
        if (typeof document !== 'undefined') {
            const warning = document.getElementById?.('hf-timing-warning');
            if (warning) warning.textContent = hidden || now < window._hfWarningUntil
                ? 'Camera sampling slowed. Keep this tab visible and check for missed cards.' : '';
        }
        if (!video || video.readyState < 2 || video.paused || video.ended) return;
        const serial = video.getVideoPlaybackQuality?.().totalVideoFrames || video.currentTime;
        if (serial != null && serial === lastFrame) return;
        lastFrame = serial;
        lastTick = now;
        gapMax = Math.max(gap, gapMax);
        const m = _computeFrameMetrics(video);
        let shouldCapture = false;
        let trigger = 'none';
        let borderMad = 0;
        let histDelta = 0;

        // Low edge energy alone can be autofocus or a dim card. Count only
        // consecutive observations of a still, nearly uniform empty reticle.
        const empty = !m.cardPresent && m.meanEdge < 8 && m.contrast < 20 &&
            (m.luminance ?? 255) >= 40 && m.motionMad <= 4;
        const focusEdge = m.focusEdge ?? m.meanEdge;
        // A genuine replacement during a retry gets the normal cadence.
        // Never carry absence credit or stack intent to the next picture.
        if (window._hfRetries && window._hfRetryBase && m.cardPresent && m.motionMad <= 5 &&
                _hammingHex64(m.dhashHex, window._hfRetryBase.dhashHex) >= 16) {
            consumeManualPlacement();
            window._hfPeakEdge = 0;
            window._hfSettleCount = 0;
        }
        if (empty) {
            if (window._hfAbsentSince === null || window._hfLastEmptyTick === null || now - window._hfLastEmptyTick > 250) {
                window._hfAbsentSince = now;
            }
            window._hfLastEmptyTick = now;
            if (now - window._hfAbsentSince >= 800) {
                window._hfLastAbsentMs = now - window._hfAbsentSince;
                window._hfState = 'idle';
                window._hfLocked = null;
                window._hfRetries = 0;
                window._hfRetryBase = null;
            }
        } else {
            window._hfLastEmptyTick = null;
            window._hfAbsentSince = null;
        }
        const delay = window._hfRetryBase ? window._hfRetryDelay : 650;
        const attemptGap = now - (window._hfLastCaptureAt ?? -Infinity);
        // Let a dim, low-detail transition clear before locking this placement.
        // Sharp, well-exposed replacements keep the three-observation fast path.
        if (gap > 350) {
            window._hfLastMotion = null;
            window._hfSawSweep = false;
        }
        if (m.motionMad > 5) {
            window._hfSawSweep = window._hfLastMotion !== null && now - window._hfLastMotion <= 300;
            window._hfLastMotion = now;
        }
        if (gap > 350 || !m.cardPresent || m.motionMad > 5) window._hfStillSince = null;
        else if (window._hfStillSince === null) window._hfStillSince = now;
        const stillMs = now - (window._hfStillSince ?? now);
        const weak = m.luminance < 30 || (m.luminance < 40 && m.fineDetail < 22);
        // After a visible sweep, three normal timer intervals suffice. At
        // startup or after a single jump, allow a longer pause for the hand
        // to clear. Strong fine detail immediately restores normal cadence.
        const settleMs = weak ? (window._hfSawSweep ? 225 : 500) : 0;
        const cooled = attemptGap >= delay && stillMs >= settleMs;
        if (window._hfState === 'idle' || window._hfState === 'settling') {
            if (!m.cardPresent) {
                window._hfRetryTrigger = null;
                window._hfAfterMotion = false;
                window._hfState = 'idle';
                window._hfSettleCount = 0;
                window._hfPeakEdge = 0;
                const hint = m.luminance < 40 ? 'Very low light · Brighten the card or capture manually'
                    : 'Place card inside reticle · Auto-capture ready';
                updateHudDom('Waiting', 'state-waiting', hint, false);
            } else {
                window._hfState = 'settling';
                // Decay the focus reference by 4% per tick. A single high-contrast
                // hand or previous card must not block a steady placement forever.
                // The server still checks absolute sharpness before accepting.
                window._hfPeakEdge = Math.max((window._hfPeakEdge || 0) * 0.96, focusEdge);
                if (m.motionMad <= 4 && window._hfSettleCount === 0) {
                    // A bright hand over a dim card should cost at most one extra steady tick.
                    window._hfPeakEdge = Math.min(window._hfPeakEdge, focusEdge * 1.12);
                }
                // Autofocus can raise pixel MAD just as the picture resolves.
                // Keep settling credit only for a matching, increasingly detailed
                // retry, never for a sweep or an unrelated replacement.
                const retry = window._hfRetryBase;
                const refocused = retry && window._hfRetryFocus && m.motionMad <= 8 && !weak &&
                    m.fineDetail >= 1.2 * retry.fineDetail &&
                    _hammingHex64(m.dhashHex, retry.dhashHex) <= 6;
                // A resolving lens can briefly raise pixel differences on the
                // third steady tick. Require both the preceding picture and
                // rising fine detail before allowing this narrow exception.
                const last = window._hfPreviousCapture;
                const sharpening = !weak && window._hfSettleCount >= 2 && last?.image &&
                    now - last.time <= 180 && m.motionMad <= 5 && m.fineDetail > last.detail &&
                    _hammingHex64(m.dhashHex, last.hash) <= 6;
                if ((m.motionMad <= 4.0 || refocused || sharpening) && focusEdge >= 0.9 * window._hfPeakEdge) {
                    window._hfSettleCount++;
                } else {
                    window._hfSettleCount = 0;
                }
                updateHudDom('Settling', 'state-settling', 'Hold steady… capturing once settled', false);
                // If focus is still climbing, leave one more sample for it
                // to resolve. Bound this wait even when detail plateaus.
                const improving = retry && window._hfRetryFocus && attemptGap < 350 &&
                    m.fineDetail > 1.08 * retry.fineDetail && !refocused;
                if (window._hfSettleCount >= 3 && !improving && (cooled || (refocused && attemptGap >= 180))) {
                    shouldCapture = true;
                    trigger = window._hfRetryTrigger || (window._hfAfterMotion ? 'settled_after_motion' : 'initial_present');
                }
            }
        } else {
            const matches = m.cardPresent && m.motionMad <= 4 && window._hfLocked &&
                _hammingHex64(m.dhashHex, window._hfLocked.dhashHex) <= 6;
            window._hfLockedTicks = matches ? Math.min(2, window._hfLockedTicks + 1) : 0;
            // Keep the lock through focus and exposure dips. Motion can
            // propose a different card, but cannot prove a removal.
            const isMotionBurst = m.motionMad >= 14.0;
            if (isMotionBurst) {
                window._hfDisruptionCount++;
                window._hfSwapCandidateCount = 0;
                if (window._hfDisruptionCount >= 2) {
                    window._hfRetryTrigger = null;
                    window._hfLastAbsentMs = 0;
                    window._hfAfterMotion = true;
                    window._hfRetries = 0;
                    window._hfState = 'settling';
                    window._hfPeakEdge = 0;
                    window._hfLocked = null;
                    window._hfDisruptionCount = 0;
                    window._hfSettleCount = 0;
                    updateHudDom('Settling', 'state-settling', 'Motion detected · Settling next card…', false);
                }
            } else {
                window._hfDisruptionCount = 0;
                if (m.cardPresent && m.motionMad <= 5.0 && window._hfLocked) {
                    const base = window._hfLocked;
                    const disp = Math.hypot(m.cx - base.cx, m.cy - base.cy);
                    const dhashDist = _hammingHex64(m.dhashHex, base.dhashHex);
                    let bSum = 0;
                    for (let i = 0; i < 64; i++) bSum += Math.abs(m.borderSample[i] - base.borderSample[i]);
                    borderMad = bSum / 64.0;
                    for (let i = 0; i < 16; i++) histDelta += Math.abs(m.hist[i] - base.hist[i]);

                    // Only a clearly different picture counts as a new card. Pose, border and
                    // histogram shifts also happen when the camera refocuses or re-exposes the
                    // same card, which flooded the queue with duplicates (#626).
                    // Opposing edge directions survive a change of exposure
                    // or focus far less often than a genuine new picture.
                    let opposite = 0;
                    if (m.texture && base.texture) {
                        for (let i = 0; i < m.texture.length; i++) {
                            if (m.texture[i] * base.texture[i] < 0) opposite++;
                        }
                    }
                    const swapped = dhashDist >= 16 ||
                        (dhashDist >= 8 && opposite > .04 * (m.texture?.length ?? 0));
                    if (swapped) {
                        window._hfSwapCandidateCount++;
                        if (window._hfSwapCandidateCount >= 3 && cooled) {
                            shouldCapture = true;
                            trigger = 'different_card_dhash';
                            window._hfRetries = 0;
                            window._hfLastAbsentMs = 0;
                        }
                    } else {
                        window._hfSwapCandidateCount = 0;
                    }
                }
            }
        }

        // Reuse the last settled tick before capture. Never sample after the swap cue.
        const previous = window._hfPreviousCapture;
        window._hfPreviousCapture = null;
        if (!shouldCapture && m.cardPresent && m.motionMad <= 5.0 &&
            (window._hfSettleCount >= 2 || window._hfSwapCandidateCount >= 2) &&
            (attemptGap >= delay - 150 || (window._hfRetryBase && window._hfRetryFocus)) && stillMs >= settleMs - 90) {
            const session = window._fieldRecording?.activeId();
            // Retain the native settled pixels for one tick. Only encode a second
            // JPEG when a placement fires, against the remaining wire budget.
            const image = await captureSingleFrame(false, 0, window.handsFreeRotation, 1920, 1080, 0.94, false, true);
            if (generation !== window._hfGeneration || epoch !== window._hfEpoch) return;
            window._hfPreviousCapture = {image, session, time: now, hash: m.dhashHex, detail: m.fineDetail};
        }
        if (shouldCapture) {
            const session = window._fieldRecording?.activeId();
            const dataUrl = await captureSingleFrame(false, 0, window.handsFreeRotation, 1920, 1080, 0.94);
            if (generation !== window._hfGeneration || epoch !== window._hfEpoch ||
                !window.handsFreeEnabled || window.handsFreePaused) return;
            if (!dataUrl || typeof emitEvent !== 'function') {
                window._hfLastCaptureAt = now;
                updateHudDom('Not queued', 'state-error', 'Capture failed · Check camera and connection', true);
                return;
            }
            const stableTicks = Math.max(window._hfSettleCount, window._hfSwapCandidateCount);
            window._hfRetryBase = null;
            window._hfLastCaptureAt = performance.now();
            window._hfAttempt = window._hfLastCaptureAt;
            window._hfRetryTrigger = trigger;
            window._hfLocked = m;
            window._hfLockedTicks = 0;
            window._hfLastMotion = null;
            window._hfSawSweep = false;
            window._hfState = 'locked';
            window._hfSettleCount = 0;
            window._hfDisruptionCount = 0;
            window._hfSwapCandidateCount = 0;

            window._hfAfterMotion = false;
            updateHudDom('Checking', 'state-settling', 'Checking capture…', false);
            if (typeof emitEvent === 'function') {
                emitEvent('hands_free_frame', {
                    attempt: window._hfAttempt,
                    image_b64: dataUrl,
                    previous_b64: previous?.image && _hammingHex64(previous.hash, m.dhashHex) <= 10 &&
                                  performance.now() - previous.time < 250 &&
                                  dataUrl.length < 940000 ? previous.image(940000 - dataUrl.length) : null,
                    trigger: trigger,
                    metrics: {
                        browser_ms: now, epoch_ms: Date.now(), previous_ms: previous?.time,
                        recording_session: session, previous_session: previous?.session,
                        card_present: m.cardPresent,
                        hidden: !!hidden, gap_ms: Math.round(gap), max_gap_ms: Math.round(gapMax),
                        attempt_gap_ms: Number.isFinite(attemptGap) ? Math.round(attemptGap) : null,
                        stable_ticks: stableTicks, raw_motion: m.rawMotionMad,
                        motion_mad: m.motionMad,
                        centroid: [m.cx, m.cy],
                        bbox: m.bbox,
                        dhash_hex: m.dhashHex,
                        border_mad: borderMad,
                        hist_delta: histDelta,
                        mean_edge: m.meanEdge,
                        luminance: m.luminance,
                        boosted: m.boosted,
                        absent_ms: window._hfLastAbsentMs || 0
                    }
                });
                gapMax = 0;
            }
        }
    };
    // Prefer actual presented video frames. Keep one fallback clock for
    // browsers without video callbacks and for suspended compositor updates.
    if (videoSource?.requestVideoFrameCallback) {
        const onFrame = () => {
            if (generation !== window._hfGeneration) return;
            window._hfVideoHandle = videoSource.requestVideoFrameCallback(onFrame);
            return tick();
        };
        window._hfVideoSource = videoSource;
        window._hfVideoHandle = videoSource.requestVideoFrameCallback(onFrame);
    }
    window.handsFreeTimer = setInterval(tick, 75);
}

function stopHandsFreeLoop() {
    const warning = typeof document !== 'undefined' && document.getElementById?.('hf-timing-warning');
    if (warning) warning.textContent = '';
    window._hfGeneration = (window._hfGeneration || 0) + 1;
    if (window._hfVideoSource && window._hfVideoHandle != null) {
        window._hfVideoSource.cancelVideoFrameCallback?.(window._hfVideoHandle);
        window._hfVideoHandle = null;
        window._hfVideoSource = null;
    }
    window.handsFreeActive = false;
    if (window.handsFreeTimer) {
        clearInterval(window.handsFreeTimer);
        window.handsFreeTimer = null;
    }
    resetHandsFreeState();
}

async function startCamera(deviceId) {
    if (!window.scannerVideo) initScanner();
    if (!window.scannerVideo) return false;

    if (window.scannerStream) stopCamera();

    try {
        const constraints = {
            video: {
                deviceId: deviceId ? { exact: deviceId } : undefined,
                width: { ideal: 1920 },
                height: { ideal: 1080 }
            }
        };
        window.scannerStream = await navigator.mediaDevices.getUserMedia(constraints);
        window.scannerVideo.srcObject = window.scannerStream;
        await window.scannerVideo.play();

        // Monitor unexpected camera disconnects
        window.scannerStream.getVideoTracks().forEach(track => {
            track.onended = () => {
                stopHandsFreeLoop();
                playScanChime('error');
                updateHudDom('Camera Error', 'state-error', 'Camera disconnected · Session data safely persisted', true);
                if (typeof emitEvent === 'function') {
                    emitEvent('hands_free_camera_error', { reason: 'track_ended' });
                }
            };
        });

        attachDebugStream();

        if (window.overlayCanvas) {
            window.overlayCanvas.width = window.scannerVideo.videoWidth;
            window.overlayCanvas.height = window.scannerVideo.videoHeight;
        }

        if (window.handsFreeEnabled) {
            startHandsFreeLoop();
        }
        return true;
    } catch (err) {
        console.error("Error accessing camera:", err);
        updateHudDom('Camera Error', 'state-error', 'Camera access denied or unavailable · Check permissions', true);
        if (typeof emitEvent === 'function') {
            emitEvent('hands_free_camera_error', { reason: String(err) });
        }
        return false;
    }
}

function attachDebugStream() {
    window.debugVideo = document.getElementById('debug-video');
    if (window.debugVideo && window.scannerStream) {
        window.debugVideo.srcObject = window.scannerStream;
        window.debugVideo.play().catch(e => console.log("Debug video play error:", e));
    }
}

function initDebugStream() {
    let attempts = 0;
    const interval = setInterval(() => {
        window.debugVideo = document.getElementById('debug-video');
        if (window.debugVideo) {
            clearInterval(interval);
            attachDebugStream();
        } else if (attempts > 10) {
            clearInterval(interval);
        }
        attempts++;
    }, 100);
}

function stopCamera() {
    window._fieldRecording?.stop("camera_stop");
    stopHandsFreeLoop();
    window.isStreaming = false;
    if (window.streamInterval) {
        clearInterval(window.streamInterval);
        window.streamInterval = null;
    }
    if (window.scannerVideo && window.scannerVideo.srcObject) {
        const tracks = window.scannerVideo.srcObject.getTracks();
        tracks.forEach(track => track.stop());
        window.scannerVideo.srcObject = null;
    }
    if (window.debugVideo) {
        window.debugVideo.srcObject = null;
    }
    window.scannerStream = null;
    clearOverlay();
    updateHudDom('Waiting', 'state-waiting', 'Camera stopped · Start camera to resume scanning', false);
}

function drawOverlay(points) {
    if (!window.overlayCanvas || !window.overlayCtx || !window.scannerVideo) return;
    const w = window.overlayCanvas.width;
    const h = window.overlayCanvas.height;
    window.overlayCtx.clearRect(0, 0, w, h);

    if (!points || points.length < 4) return;
    window.overlayCtx.beginPath();
    window.overlayCtx.moveTo(points[0][0] * w, points[0][1] * h);
    for (let i = 1; i < points.length; i++) {
        window.overlayCtx.lineTo(points[i][0] * w, points[i][1] * h);
    }
    window.overlayCtx.closePath();
    window.overlayCtx.strokeStyle = '#00FF00';
    window.overlayCtx.lineWidth = 4;
    window.overlayCtx.stroke();
}

function clearOverlay() {
    if (window.overlayCtx && window.overlayCanvas) {
        window.overlayCtx.clearRect(0, 0, window.overlayCanvas.width, window.overlayCanvas.height);
    }
}

async function getVideoDevices() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return [];
    try {
        const devices = await navigator.mediaDevices.enumerateDevices();
        return devices
            .filter(device => device.kind === 'videoinput')
            .map(device => ({ label: device.label || 'Camera ' + (devices.indexOf(device) + 1), value: device.deviceId }));
    } catch (e) {
        return [];
    }
}

async function captureSingleFrame(showOverlay = false, duration = 1000, rotation = 0, maxWidth = 1280, maxHeight = 720, quality = 0.82, telemetry = false, deferEncoding = false) {
    const metrics = telemetry ? {recording_session: window._fieldRecording?.activeId(),
        browser_ms: performance.now(), epoch_ms: Date.now()} : null;
    let videoSource = window.scannerVideo;

    if (!videoSource || videoSource.readyState < 2) {
        if (window.debugVideo && window.debugVideo.readyState >= 2) {
             videoSource = window.debugVideo;
        } else {
             return null;
        }
    } else {
        if (videoSource.paused || videoSource.ended) {
             if (window.debugVideo && window.debugVideo.readyState >= 2) {
                 videoSource = window.debugVideo;
             }
        }
    }

    if (videoSource.paused) {
        try {
            await videoSource.play();
        } catch (e) {
            console.error("Failed to resume video for capture:", e);
        }
    }

    const srcW = videoSource.videoWidth || 1280;
    const srcH = videoSource.videoHeight || 720;
    const scale = Math.min(1.0, maxWidth / srcW, maxHeight / srcH);
    const dstW = Math.max(1, Math.round(srcW * scale));
    const dstH = Math.max(1, Math.round(srcH * scale));

    const canvas = document.createElement('canvas');
    canvas.width = dstW;
    canvas.height = dstH;
    canvas.getContext('2d').drawImage(videoSource, 0, 0, dstW, dstH);
    // Socket.IO accepts 1 MB per message. Leave room for event metadata,
    // compressing the same settled pixels instead of sampling another frame.
    const encode = budget => {
        for (const q of [quality, 0.86, 0.74, 0.55, 0.35, 0.2]) {
            if (q > quality) continue;
            const jpeg = canvas.toDataURL('image/jpeg', q);
            if (jpeg.length <= budget) return jpeg;
        }
        return null;
    };
    if (deferEncoding) return encode;
    const dataUrl = encode(940000);
    if (!dataUrl) return null;

    if (showOverlay) {
        showScanOverlay(dataUrl, duration, rotation);
    }

    if (telemetry) return {image_b64: dataUrl, metrics};
    return dataUrl;
}

function showScanOverlay(imageData, duration, rotation) {
    const overlay = document.getElementById('scan-overlay');
    if (!overlay) return;

    if (window.scanOverlayTimer) {
        clearTimeout(window.scanOverlayTimer);
        window.scanOverlayTimer = null;
    }

    // Set up onload to ensure we only show once the new image is decoded
    overlay.onload = function() {
        // Instant Show
        overlay.style.transition = 'none';
        overlay.style.opacity = '1';
        overlay.style.display = 'block';

        window.scanOverlayTimer = setTimeout(() => {
            // Start Fade Out
            overlay.style.transition = 'opacity 0.2s ease-out';
            void overlay.offsetHeight; // Force reflow
            overlay.style.opacity = '0';

            window.scanOverlayTimer = setTimeout(() => {
                 overlay.style.display = 'none';
                 overlay.src = ''; // Clear image to prevent showing old one before next load
                 window.scanOverlayTimer = null;
            }, 200);
        }, duration);
    };

    fitCameraMedia(overlay, rotation);

    // Set the new image data, which will trigger onload
    overlay.src = imageData;
}

function reattachScannerVideo() {
    setRotation(window.handsFreeRotation);
    window.scannerVideo = document.getElementById('scanner-video');
    window.overlayCanvas = document.getElementById('overlay-canvas');
    if (window.overlayCanvas) {
        window.overlayCtx = window.overlayCanvas.getContext('2d');
        if (window.scannerVideo) {
             window.overlayCanvas.width = window.scannerVideo.videoWidth;
             window.overlayCanvas.height = window.scannerVideo.videoHeight;
        }
    }

    if (window.scannerVideo && window.scannerStream) {
        window.scannerVideo.srcObject = window.scannerStream;
        window.scannerVideo.play().catch(console.error);
    }
}

function fitCameraMedia(element, deg) {
    if (!element) return;
    // Swap the box before rotating it. Container units follow a resize or
    // hidden tab becoming visible without measuring a zero-size viewport.
    const sideways = deg === 90 || deg === 270;
    Object.assign(element.style, {
        position: 'absolute', top: '50%', left: '50%', objectFit: 'contain',
        width: sideways ? '100cqh' : '100cqw',
        height: sideways ? '100cqw' : '100cqh',
        maxWidth: 'none', maxHeight: 'none',
        transform: 'translate(-50%, -50%) rotate(' + deg + 'deg)'
    });
}

function fitCameraReticle() {
    const video = document.getElementById('scanner-video');
    const reticle = document.getElementById('scan-reticle');
    if (!video || !reticle) return;
    // The gate samples the unrotated source. Fit its central 56% by 84%
    // inside the visible image, excluding letterboxing at any viewport size.
    const ratio = video.videoWidth && video.videoHeight ? video.videoWidth / video.videoHeight : 16 / 9;
    const sideways = window.handsFreeRotation === 90 || window.handsFreeRotation === 270;
    const aspect = sideways ? 1 / ratio : ratio;
    const width = sideways ? 84 : 56;
    const height = sideways ? 56 : 84;
    reticle.style.width = 'min(' + width + 'cqw, ' + (width * aspect) + 'cqh)';
    reticle.style.height = 'min(' + height + 'cqh, ' + (height / aspect) + 'cqw)';
}

function setRotation(deg) {
    window.handsFreeRotation = deg;
    for (const id of ['scanner-video', 'debug-video', 'scan-overlay', 'overlay-canvas']) {
        fitCameraMedia(document.getElementById(id), deg);
    }
    const video = document.getElementById('scanner-video');
    if (video) {
        video.addEventListener('resize', fitCameraReticle);
        video.addEventListener('loadedmetadata', fitCameraReticle);
        fitCameraReticle();
    }
}

// Global Hotkeys: Space (Pause/Resume or Live Scan), F (+1 Force Copy), Z (Undo Last)
document.addEventListener('keydown', (e) => {
    const target = e.target;
    if (target && target.matches && target.matches('input, textarea, select, button, a, [contenteditable]')) {
        return;
    }

    if (e.repeat) return;
    if (e.code === 'Space') {
        const pauseBtn = document.getElementById('btn-handsfree-pause');
        if (window.handsFreeActive && pauseBtn && pauseBtn.offsetParent !== null) {
            e.preventDefault();
            pauseBtn.click();
            return;
        }
        const btn = document.getElementById('btn-live-scan');
        if (btn && btn.offsetParent !== null) {
            e.preventDefault();
            btn.click();
        }
    } else if (e.key === 'f' || e.key === 'F') {
        const forceBtn = document.getElementById('btn-force-copy');
        if (forceBtn && forceBtn.offsetParent !== null) {
            e.preventDefault();
            forceBtn.click();
        }
    } else if (e.key === 'z' || e.key === 'Z') {
        if (!e.ctrlKey && !e.metaKey) {
            const undoBtn = document.getElementById('btn-undo-scan');
            if (undoBtn && undoBtn.offsetParent !== null) {
                e.preventDefault();
                undoBtn.click();
            }
        }
    }
});
</script>
"""

JS_IDLE_REDIRECT_CODE = """
<script>
let idleTime = 0;
const idleInterval = setInterval(() => {
    // Suspend idle redirect while hands-free scanning is active (supports 500-1000+ card sessions)
    if (window.handsFreeActive) {
        idleTime = 0;
        return;
    }
    idleTime++;
    if (idleTime >= 60) {
        window.location.href = '/';
    }
}, 60000);
const resetTimer = () => { idleTime = 0; };
['mousemove', 'keydown', 'click', 'scroll', 'touchstart'].forEach(evt => {
    document.addEventListener(evt, resetTimer);
});
</script>
"""

class ScanPage:
    def __init__(self):
        # ScanPage manages the scanning session
        self.recent_collection: Collection = Collection(name="Recent Scans")
        self.target_collection_file = None
        self.collections = persistence.list_collections()

        # Load UI state for persistence
        ui_state = persistence.load_ui_state()
        saved_target = ui_state.get('scan_target_collection')

        if self.collections:
            if saved_target and saved_target in self.collections:
                self.target_collection_file = saved_target
            else:
                self.target_collection_file = self.collections[0]

        self.camera_select = None
        self.start_btn = None
        self.stop_btn = None
        self.is_active = False
        self.default_condition = "Near Mint"
        self.temp_scans_path = "data/scans/scans_temp.json"

        # Hands-Free Continuous Scanning State & #543 Review Queue Hook
        self.state_machine = CardReplacementStateMachine()
        from src.services.scanner.capture_gate import CaptureGate
        self._hf_last_attempt = -1.0
        self.capture_gate = CaptureGate()  # one capture per card placement (#626)
        self.slot_tracker = SessionSlotTracker(
            enabled=bool(ui_state.get('scan_auto_slot', False)),
            page=int(ui_state.get('scan_slot_page', 1)),
            slot=int(ui_state.get('scan_slot_num', 1)),
            slots_per_page=int(ui_state.get('scan_slots_per_page', 9)),
        )
        self.hands_free_enabled = bool(ui_state.get('scan_hands_free', True))
        self.hands_free_paused = False
        self.chime_enabled = bool(ui_state.get('scan_chime_enabled', True))
        self.camera_running = False
        self.camera_error: Optional[str] = None
        self.hud_state: str = "Waiting"
        self.last_ack_message: str = "Place a card inside the reticle to auto-capture."
        self.capture_previews = CapturePreviews()
        self.review_queue = ReviewQueueService(storage_path="data/review_queue.json")
        self.pending_review_count: int = self.review_queue.pending_count()
        self.review_panel: Optional[UncertaintyReviewPanel] = None
        self.tabs = None
        self.review_tab_name: str = "Review Queue"
        self._hud_badge_el = None
        self._hud_toast_el = None

        # Load Configuration
        self.config = config_manager.load_config()

        # Initialize UI state from config
        self.hybrid_scan = self.config.get('hybrid_scan', sys.platform == 'darwin')
        self.hybrid_thorough = self.config.get('hybrid_thorough', False)
        self.hybrid_qwen = False  # Explicit opt-in on each page. Never persist image sharing.
        self.ocr_tracks = self.config.get('ocr_tracks', ['doctr'])
        if not self.ocr_tracks:
            self.ocr_tracks = ['doctr']
        self.selected_track = self.ocr_tracks[0]

        self.stack_mode = False
        self.preprocessing_mode = self.config.get('preprocessing_mode', 'classic')
        self.art_match_yolo = self.config.get('art_match_yolo', True)
        self.ambiguity_threshold = self.config.get('ambiguity_threshold', 10.0)
        self.save_warped_scan = self.config.get('save_warped_scan', True)
        self.save_raw_scan = self.config.get('save_raw_scan', True)
        self.art_match_threshold = self.config.get('art_match_threshold', 0.42)
        self.rotation = self.config.get('rotation', 0)
        self.scan_overlay_duration = self.config.get('scan_overlay_duration', 1000)

        # Load Recent Scans
        self.load_recent_scans()

        # Debug Lab State
        self.debug_report = {}
        self.debug_loading = False
        self.latest_capture_src = None
        self._processed_captures = 0
        self._last_placement_id = None

        # UI State Persistence
        self.expansion_states = {}
        self.undo_add_all_btn = None

        # --- NEW: Filter & Gallery State (Ported from BulkAddPage) ---
        page_size = app_config.get_bulk_add_page_size() # Reuse setting

        # Initialize defaults from persistence
        self.default_language = ui_state.get('scan_default_lang', 'EN')
        self.default_condition = ui_state.get('scan_default_cond', 'Near Mint') # Replaces self.default_condition initialization above if different, but consistent
        self.default_first_ed = ui_state.get('scan_default_first', False)
        self.default_storage = ui_state.get('scan_default_storage', None)

        self.update_apply_lang = ui_state.get('scan_update_apply_lang', False)
        self.update_apply_cond = ui_state.get('scan_update_apply_cond', False)
        self.update_apply_first = ui_state.get('scan_update_apply_first', False)
        self.update_apply_storage = ui_state.get('scan_update_apply_storage', False)

        self.col_state = {
            'collection_cards': [], # List[BulkCollectionEntry]
            'collection_filtered': [],
            'collection_page': 1,
            'collection_page_size': page_size,
            'collection_total_pages': 1,
            'search_text': '',
            'sort_by': ui_state.get('scan_sort_by', 'Newest'),
            'sort_desc': ui_state.get('scan_sort_desc', True),

            # Filters
            'filter_set': '',
            'filter_rarity': '',
            'filter_attr': '',
            'filter_card_type': ['Monster', 'Spell', 'Trap'],
            'filter_monster_race': '',
            'filter_st_race': '',
            'filter_archetype': '',
            'filter_monster_category': [],
            'filter_level': None,
            'filter_atk_min': 0, 'filter_atk_max': 5000,
            'filter_def_min': 0, 'filter_def_max': 5000,
            'filter_price_min': 0.0, 'filter_price_max': 1000.0,
            'filter_ownership_min': 0, 'filter_ownership_max': 100,
            'filter_condition': [], 'filter_owned_lang': '',

            # Metadata Placeholders (Will be populated by init_data)
            'available_sets': [],
            'available_monster_races': [],
            'available_st_races': [],
            'available_archetypes': [],
            'available_card_types': ['Monster', 'Spell', 'Trap', 'Skill'],
        }

        self.single_card_view = SingleCardView()
        self.collection_filter_pane = None
        self.api_card_map = {} # Cache for fast lookup

        # Debounced save task
        self.save_task = None
        self.target_storage_options = {None: 'None'}

    @ui.refreshable
    def render_header(self):
        with ui.row().classes('w-full items-center justify-between p-2 gap-4'):
             # Left: Collection Select
             if self.collections:
                 async def on_col_change(e):
                     self.target_collection_file = e.value
                     await run.io_bound(persistence.save_ui_state, {'scan_target_collection': e.value})
                     self.check_undo_add_all_availability()
                     await self.load_target_collection_storage()

                 ui.select(options=self.collections, value=self.target_collection_file, label='Target Collection',
                           on_change=on_col_change).classes('w-64').props('outlined dense options-dense')

             ui.space()

             # Center: Defaults
             with ui.row().classes('items-center gap-2'):
                 ui.label('DEFAULTS').classes('oy-label mr-2')
                 ui.select(['EN', 'DE', 'FR', 'IT', 'ES', 'PT', 'JP', 'KR'], label='Lang',
                           value=self.default_language,
                           on_change=lambda e: [setattr(self, 'default_language', e.value), persistence.save_ui_state({'scan_default_lang': e.value})]).props('dense options-dense borderless').classes('w-20')  # w-16 cut the value to "E"
                 ui.select(CARD_CONDITIONS, label='Cond',
                           value=self.default_condition,
                           on_change=lambda e: [setattr(self, 'default_condition', e.value), persistence.save_ui_state({'scan_default_cond': e.value})]).props('dense options-dense borderless').classes('w-36')  # fits "Near Mint"

                 # Ensure value is in options to prevent ValueError on render
                 if self.default_storage not in self.target_storage_options:
                     self.default_storage = None

                 ui.select(self.target_storage_options, label='Storage',
                           value=self.default_storage,
                           on_change=lambda e: [setattr(self, 'default_storage', e.value), persistence.save_ui_state({'scan_default_storage': e.value})]).props('dense options-dense borderless').classes('w-32')
                 ui.checkbox('1st Ed', value=self.default_first_ed,
                             on_change=lambda e: [setattr(self, 'default_first_ed', e.value), persistence.save_ui_state({'scan_default_first': e.value})]).props('dense').classes('text-xs')
                 ui.checkbox('Auto-slot', value=self.slot_tracker.enabled,
                             on_change=self.on_auto_slot_toggle).props('dense').classes('text-xs')

             # Right: Export, Clear Session & Commit
             with ui.row().classes('items-center gap-2'):
                 ui.button('EXPORT', on_click=self.export_scans).props('color=info icon=download dense').classes('font-bold px-3 scan-hud-btn')
                 ui.button('CLEAR', on_click=self.on_clear_session_click).props('color=negative outline icon=delete_sweep dense').classes('font-bold px-3 scan-hud-btn')
                 ui.button('COMMIT', on_click=self.commit_cards).props('color=positive icon=save dense').classes('font-bold px-5 scan-hud-btn')

    def get_session_card_count(self) -> int:
        """Total physical cards currently staged in recent_collection."""
        total = 0
        for card in self.recent_collection.cards:
            for variant in card.variants:
                for entry in variant.entries:
                    total += int(entry.quantity)
        return total

    async def _persist_slot_state_async(self):
        """Persists SessionSlotTracker page/slot/enabled off the event loop for crash recovery."""
        try:
            await run.io_bound(
                persistence.save_ui_state,
                {
                    'scan_auto_slot': self.slot_tracker.enabled,
                    'scan_slot_page': self.slot_tracker.page,
                    'scan_slot_num': self.slot_tracker.slot,
                },
            )
        except Exception as e:
            logger.error(f"Failed to persist slot state: {e}")

    async def on_auto_slot_toggle(self, e):
        self.slot_tracker.enabled = bool(e.value)
        await self._persist_slot_state_async()
        self.render_session_stats.refresh()

    @ui.refreshable
    def render_session_stats(self):
        total_cards = self.get_session_card_count()
        with ui.grid(columns=3).classes('w-full gap-2'):
            with ui.card().classes('p-2 bg-gray-900 border border-gray-700 text-center'):
                ui.label(str(total_cards)).classes('text-xl font-bold text-green-400 leading-tight')
                ui.label('SESSION CARDS').classes('text-[10px] tracking-wider text-gray-400 uppercase')
            with ui.card().classes('p-2 bg-gray-900 border border-gray-700 text-center cursor-pointer').on('click', self.open_review_queue_tab):
                ui.label(str(self.pending_review_count)).classes('text-xl font-bold text-amber-300 leading-tight')
                ui.label('PENDING REVIEW').classes('text-[10px] tracking-wider text-gray-400 uppercase')
            with ui.card().classes('p-2 bg-gray-900 border border-gray-700 text-center'):
                slot_text = self.slot_tracker.label() if self.slot_tracker.enabled else 'Off'
                ui.label(slot_text).classes('text-xl font-bold text-purple-300 leading-tight font-mono')
                ui.label('NEXT SLOT').classes('text-[10px] tracking-wider text-gray-400 uppercase')

    @ui.refreshable
    def render_hands_free_hud_bar(self):
        badge_class_map = {
            "Waiting": "state-waiting",
            "Settling": "state-settling",
            "Captured": "state-captured",
            "Locked — Swap Card": "state-locked",
            "Paused": "state-paused",
            "Camera Error": "state-error",
        }
        b_cls = badge_class_map.get(self.hud_state, "state-waiting")
        with ui.row().classes('w-full items-center justify-between gap-2 px-3 py-2 rounded border border-gray-700 scan-hud-top flex-wrap'):
            with ui.row().classes('items-center gap-2 flex-wrap'):
                ui.html(
                    f'<span id="hud-state-badge" class="scan-state-badge {b_cls}" role="status" aria-live="polite">{self.hud_state}</span>',
                    sanitize=False,
                )
                ui.switch('Stack mode', value=self.stack_mode,
                          on_change=lambda e: setattr(self, 'stack_mode', bool(e.value))).props('dense color=purple').tooltip(
                    'After motion, review uncertain replacements. For same-art copies, clear the reticle or press F.'
                )
                ui.switch('Hands-Free', value=self.hands_free_enabled, on_change=self.on_hands_free_toggle).props('dense color=purple').classes('text-xs text-white')

            with ui.row().classes('items-center gap-1 flex-wrap'):
                chime_icon = 'volume_up' if self.chime_enabled else 'volume_off'
                ui.button(
                    'Chime' if self.chime_enabled else 'Muted',
                    icon=chime_icon,
                    on_click=self.toggle_chime,
                ).props('flat dense size=sm color=white').classes('scan-hud-btn')

                pause_label = 'Resume [Space]' if self.hands_free_paused else 'Pause [Space]'
                pause_icon = 'play_arrow' if self.hands_free_paused else 'pause'
                ui.button(
                    pause_label,
                    icon=pause_icon,
                    on_click=self.toggle_hands_free_pause,
                ).props('flat dense size=sm color=warning id=btn-handsfree-pause').classes('scan-hud-btn')

                ui.button(
                    '+1 Force Copy [F]',
                    icon='add_circle',
                    on_click=self.force_copy_scan,
                ).props('dense size=sm color=purple id=btn-force-copy').classes('font-bold px-2 scan-hud-btn')

                ui.button(
                    'Undo [Z]',
                    icon='undo',
                    on_click=self.undo_last_action,
                ).props('flat dense size=sm color=white id=btn-undo-scan').classes('scan-hud-btn')

    def _sync_js_hands_free_config(self):
        try:
            en = 'true' if self.hands_free_enabled else 'false'
            pa = 'true' if self.hands_free_paused else 'false'
            ch = 'true' if self.chime_enabled else 'false'
            ui.run_javascript(f'setHandsFreeConfig({en}, {pa}, {ch}, {int(self.rotation)})')
        except Exception:
            pass

    def on_hands_free_toggle(self, e):
        self.hands_free_enabled = bool(e.value)
        persistence.save_ui_state({'scan_hands_free': self.hands_free_enabled})
        self._sync_js_hands_free_config()
        if self.camera_running:
            if self.hands_free_enabled:
                ui.run_javascript('startHandsFreeLoop()')
            else:
                ui.run_javascript('stopHandsFreeLoop()')
        self.render_hands_free_hud_bar.refresh()

    def toggle_chime(self):
        self.chime_enabled = not self.chime_enabled
        persistence.save_ui_state({'scan_chime_enabled': self.chime_enabled})
        self._sync_js_hands_free_config()
        self.render_hands_free_hud_bar.refresh()

    def toggle_hands_free_pause(self):
        self.hands_free_paused = not self.hands_free_paused
        self.hud_state = "Paused" if self.hands_free_paused else "Waiting"
        self._sync_js_hands_free_config()
        self.render_hands_free_hud_bar.refresh()

    async def on_clear_session_click(self):
        count = self.get_session_card_count()
        if count == 0:
            ui.notify("Session is already empty.", type='info')
            return
        with ui.dialog() as d, ui.card():
            ui.label(f"Clear all {count} staged cards from this session?").classes('text-lg font-bold')
            ui.label("Committed collections will not be affected.").classes('text-xs text-gray-400')
            with ui.row().classes('justify-end gap-2 mt-2'):
                ui.button("Cancel", on_click=d.close).props('flat')
                async def confirm():
                    d.close()
                    await self.clear_session()
                ui.button("Clear Session", on_click=confirm).props('color=negative')
        d.open()

    @ui.refreshable
    def render_review_cta(self):
        cnt = self.pending_review_count
        desktop_lbl = f'Review Queue ({cnt})' if cnt else 'Review Queue'
        mobile_lbl = f'Review ({cnt})' if cnt else 'Review'
        ui.button(
            desktop_lbl,
            icon='fact_check',
            on_click=self.open_review_queue_tab,
        ).props('outline dense color=warning').classes('scan-hide-mobile scan-hud-btn')
        ui.button(
            mobile_lbl,
            icon='fact_check',
            on_click=self.open_review_queue_tab,
        ).props('outline dense size=sm color=warning').classes('scan-show-mobile scan-hud-btn')

    def open_review_queue_tab(self):
        if self.tabs is not None:
            self.tabs.set_value(self.review_tab_name)
        if self.review_panel is not None:
            self.review_panel.refresh()

    def on_review_queue_changed(self, pending_count: int):
        self.pending_review_count = int(pending_count)
        try:
            self.render_session_stats.refresh()
        except Exception:
            pass
        try:
            self.render_review_cta.refresh()
        except Exception:
            pass

    def _normalize_review_resolution_params(self, res: ReviewResolution) -> Dict[str, Any]:
        """Normalizes ReviewResolution fields identically for ADD and REMOVE rollback symmetry."""
        api_card = ygo_service.get_card(res.card_id)
        if not api_card:
            api_card = ApiCard(id=res.card_id, name=res.name, type="", frameType="", desc="")
        storage_loc = res.storage_location if res.storage_location not in ("",) else None
        return {
            "api_card": api_card,
            "set_code": res.set_code,
            "rarity": res.rarity,
            "language": res.language or self.default_language or "EN",
            "quantity": max(1, int(res.quantity)),
            "condition": res.condition or self.default_condition,
            "first_edition": bool(res.first_edition),
            "image_id": res.image_id,
            "variant_id": res.variant_id,
            "storage_location": storage_loc,
        }

    def _apply_review_resolution(self, res: ReviewResolution, mode: str) -> bool:
        """Symmetrically applies (ADD) or reverses (REMOVE) a ReviewResolution on recent_collection."""
        if not res.card_id:
            return False
        params = self._normalize_review_resolution_params(res)
        changed = CollectionEditor.apply_change(
            collection=self.recent_collection,
            api_card=params["api_card"],
            set_code=params["set_code"],
            rarity=params["rarity"],
            language=params["language"],
            quantity=params["quantity"],
            condition=params["condition"],
            first_edition=params["first_edition"],
            image_id=params["image_id"],
            variant_id=params["variant_id"],
            mode=mode,
            storage_location=params["storage_location"],
        )
        if mode == "ADD":
            self._update_entry_timestamp(
                res.card_id,
                {
                    "set_code": params["set_code"],
                    "rarity": params["rarity"],
                    "condition": params["condition"],
                    "language": params["language"],
                    "first_edition": params["first_edition"],
                },
                datetime.now().isoformat(),
            )
            self.slot_tracker.advance()
        elif mode == "REMOVE":
            self.slot_tracker.rewind()
        return bool(changed)

    async def on_review_resolved(self, resolutions: List[ReviewResolution]):
        """Commits resolved review items directly into the active scan session."""
        if not resolutions:
            return
        added_names: List[str] = []
        for res in resolutions:
            if not res.card_id:
                continue
            queue = getattr(self, "review_queue", None)
            item = queue.get_item(res.item_id) if queue is not None else None
            # A local-language reference is a comparison, not authority to
            # publish a new printing to the global catalog.
            if not (item and (item.raw_metadata.get("hybrid") or {}).get("localized")):
                await self._ensure_global_variant_exists(res.to_collection_payload())
            self._apply_review_resolution(res, mode="ADD")
            added_names.append(res.name)
        await self.save_recent_scans_async()
        await self._persist_slot_state_async()
        await self.load_data()
        rq = getattr(self, 'review_queue', None)
        if rq is not None:
            await run.io_bound(rq.commit_resolved, [r.item_id for r in resolutions])
            self.pending_review_count = rq.pending_count()
        self.on_review_queue_changed(self.pending_review_count)
        if len(added_names) == 1:
            ui.notify(f"Added: {added_names[0]}", type='positive')
        elif len(added_names) > 1:
            ui.notify(f"Added {len(added_names)} resolved cards.", type='positive')

    async def on_review_undo_resolutions(self, resolutions: List[ReviewResolution]):
        """Reverses collection/session additions when a review resolution is undone."""
        if not resolutions:
            return
        for res in resolutions:
            self._apply_review_resolution(res, mode="REMOVE")
        await self.save_recent_scans_async()
        await self._persist_slot_state_async()
        await self.load_data()
        rq = getattr(self, 'review_queue', None)
        if rq is not None:
            self.pending_review_count = rq.pending_count()
        self.on_review_queue_changed(self.pending_review_count)

    async def clear_session(self):
        self.recent_collection = Collection(name="Recent Scans")
        self.state_machine.reset()
        rq = getattr(self, 'review_queue', None)
        self.pending_review_count = rq.pending_count() if rq is not None else 0
        self.slot_tracker.page = 1
        self.slot_tracker.slot = 1
        await self.save_recent_scans_async()
        await self._persist_slot_state_async()
        await self.load_data()
        self.render_session_stats.refresh()
        try:
            self.render_review_cta.refresh()
        except Exception:
            pass
        ui.notify("Scan session cleared.", type='info')

    def on_camera_error(self, payload: Dict[str, Any]):
        reason = (payload or {}).get('reason', 'Camera stream interrupted')
        self.camera_running = False
        self.camera_error = str(reason)
        self.hud_state = "Camera Error"
        self.last_ack_message = f"Camera Error: {self.camera_error} · Session data safely saved."
        if self.start_btn:
            self.start_btn.visible = True
        if self.stop_btn:
            self.stop_btn.visible = False
        self.render_hands_free_hud_bar.refresh()
        ui.notify("Camera disconnected — session progress is safely saved.", type='negative')

    async def load_target_collection_storage(self):
        if not self.target_collection_file:
            self.target_storage_options = {None: 'None'}
            return

        try:
            # We need to load the collection to get storage definitions
            col = await run.io_bound(persistence.load_collection, self.target_collection_file)
            opts = {None: 'None'}
            for s in col.storage_definitions:
                opts[s.name] = s.name
            self.target_storage_options = opts

            # Validate selected storage
            if self.default_storage not in opts:
                self.default_storage = None

            self.render_header.refresh()
        except Exception as e:
            logger.error(f"Failed to load target collection storage: {e}")

    @ui.refreshable
    def render_recent_scans_header(self):
        # Wraps onto a second line when narrow (it was cramped at 1024 px).
        with ui.row().classes('w-full p-2 bg-white/[.03] border-b border-white/10 items-center justify-between gap-2 flex-wrap'):
            ui.label('Recent Scans').classes('oy-display text-base font-semibold text-white whitespace-nowrap px-2')

            with ui.row().classes('items-center gap-1 flex-wrap'):
                # Undo
                ui.button(icon='undo', on_click=self.undo_last_action).props('flat dense color=white').tooltip("Undo last action")

                ui.separator().props('vertical')

                # Update Controls
                with ui.row().classes('gap-1 items-center bg-gray-800 rounded px-1 border border-gray-700'):
                    ui.button("UPDATE", on_click=self.on_update_all_click).props('flat dense color=warning size=sm').classes('font-bold')
                    ui.checkbox('Lang', value=self.update_apply_lang,
                                on_change=lambda e: [setattr(self, 'update_apply_lang', e.value), persistence.save_ui_state({'scan_update_apply_lang': e.value})]).props('dense size=xs').classes('text-[10px]')
                    ui.checkbox('Cond', value=self.update_apply_cond,
                                on_change=lambda e: [setattr(self, 'update_apply_cond', e.value), persistence.save_ui_state({'scan_update_apply_cond': e.value})]).props('dense size=xs').classes('text-[10px]')
                    ui.checkbox('Storage', value=self.update_apply_storage,
                                on_change=lambda e: [setattr(self, 'update_apply_storage', e.value), persistence.save_ui_state({'scan_update_apply_storage': e.value})]).props('dense size=xs').classes('text-[10px]')

                ui.button("REMOVE ALL", on_click=self.on_remove_all_click).props('flat dense color=negative size=sm').classes('font-bold whitespace-nowrap')

                ui.separator().props('vertical')

                # Search
                ui.input(placeholder='Search...',
                         on_change=lambda e: self.apply_scan_filters()) \
                    .bind_value(self.col_state, 'search_text') \
                    .props('dense borderless dark debounce=300') \
                    .classes('w-32 text-sm')

                ui.separator().props('vertical')

                # Pagination (Mini)
                async def change_page(delta):
                     new_p = max(1, min(self.col_state['collection_total_pages'], self.col_state['collection_page'] + delta))
                     if new_p != self.col_state['collection_page']:
                         self.col_state['collection_page'] = new_p
                         self.render_live_list.refresh()

                with ui.row().classes('gap-0 items-center'):
                    ui.button(icon='chevron_left', on_click=lambda: change_page(-1)).props('flat dense color=white size=sm')
                    ui.label().bind_text_from(self.col_state, 'collection_page', lambda p: f"{p}/{self.col_state['collection_total_pages']}").classes('text-xs font-mono')
                    ui.button(icon='chevron_right', on_click=lambda: change_page(1)).props('flat dense color=white size=sm')

                ui.separator().props('vertical')

                # Sort
                col_sort_opts = ['Newest', 'Name', 'Set Code', 'Quantity', 'Rarity']
                async def on_sort(e):
                    self.col_state['sort_by'] = e.value
                    persistence.save_ui_state({'scan_sort_by': e.value})
                    await self.apply_scan_filters()

                ui.select(col_sort_opts, value=self.col_state['sort_by'], on_change=on_sort).props('dense options-dense borderless').classes('w-24 text-xs')

                async def toggle_sort():
                    self.col_state['sort_desc'] = not self.col_state['sort_desc']
                    persistence.save_ui_state({'scan_sort_desc': self.col_state['sort_desc']})
                    await self.apply_scan_filters()

                ui.button(on_click=toggle_sort).props('flat dense color=white size=sm').bind_icon_from(self.col_state, 'sort_desc', lambda d: 'arrow_downward' if d else 'arrow_upward')

                # Filter
                ui.button(icon='filter_list', on_click=self.open_filter_dialog).props('flat dense color=white size=sm')

    async def init_data(self):
        try:
            # Load API cards (needed for filters and metadata)
            lang_code = app_config.get_language().lower()
            api_cards = await ygo_service.load_card_database(lang_code)
            self.api_card_map = {c.id: c for c in api_cards}

            self.col_state.update(await ygo_service.get_filter_metadata(lang_code))

            # Initial Data Load (Recent Scans -> View Model)
            await self.load_data()

            # Load Storage for Dropdown
            await self.load_target_collection_storage()

            # Update Filter Pane if exists
            if self.collection_filter_pane:
                self.collection_filter_pane.update_options()

        except Exception as e:
            logger.error(f"Error in init_data: {e}")
            ui.notify(f"Failed to initialize data: {e}", type='negative')

    async def load_data(self):
        # Reload from disk to ensure consistency if external changes happened or sync needed
        # Actually, self.recent_collection should be the source of truth.
        # But if 'load_recent_scans' wasn't called in init_data or constructor correctly, it might be stale?
        # Constructor calls load_recent_scans().
        # But let's reload just in case to match the persistence.
        # self.load_recent_scans() # Warning: This is sync and might block IO if file is large.

        # Build view model from recent_collection
        entries = await run.io_bound(_build_collection_entries, self.recent_collection, self.api_card_map)
        self.col_state['collection_cards'] = entries
        await self.apply_scan_filters()

    def _setup_card_tooltip(self, card: ApiCard, specific_image_id: int = None):
        if not card: return
        target_img = card.card_images[0] if card.card_images else None
        if specific_image_id and card.card_images:
            for img in card.card_images:
                if img.id == specific_image_id:
                    target_img = img
                    break
        if not target_img: return

        img_id = target_img.id
        high_res_url = target_img.image_url
        low_res_url = target_img.image_url_small
        is_local = image_manager.image_exists(img_id, high_res=True)
        initial_src = f"/images/{img_id}_high.jpg" if is_local else (high_res_url or low_res_url)

        with ui.tooltip().classes('bg-transparent shadow-none border-none p-0 overflow-visible z-[9999] max-w-none').props('style="max-width: none" delay=5000') as tooltip:
            if initial_src:
                ui.image(initial_src).classes('w-auto h-[65vh] min-w-[1000px] object-contain rounded-lg shadow-2xl').props('fit=contain')
            if not is_local and high_res_url:
                async def ensure_high():
                    if not image_manager.image_exists(img_id, high_res=True):
                         await image_manager.ensure_image(img_id, high_res_url, high_res=True)
                tooltip.on('show', ensure_high)

    async def open_single_view_collection(self, entry: BulkCollectionEntry):
        async def on_save(card, set_code, rarity, language, quantity, condition, first_edition, image_id, variant_id, mode, **kwargs):
             success = CollectionEditor.apply_change(
                 collection=self.recent_collection,
                 api_card=card,
                 set_code=set_code,
                 rarity=rarity,
                 language=language,
                 quantity=quantity,
                 condition=condition,
                 first_edition=first_edition,
                 image_id=image_id,
                 variant_id=variant_id,
                 mode=mode,
                 storage_location=kwargs.get('storage_location', entry.storage_location)
             )

             if success:
                 card_data = {
                    'card_id': card.id,
                    'name': card.name,
                    'set_code': set_code,
                    'rarity': rarity,
                    'image_id': image_id,
                    'language': language,
                    'condition': condition,
                    'first_edition': first_edition,
                    'variant_id': variant_id,
                    'storage_location': entry.storage_location
                 }
                 changelog_manager.log_change('scan_temp', mode, card_data, quantity)

                 await self.save_recent_scans_async()
                 await self.load_data()
                 ui.notify('Entry updated.', type='positive')

        await self.single_card_view.open_collectors(
            card=entry.api_card,
            owned_count=entry.quantity,
            set_code=entry.set_code,
            rarity=entry.rarity,
            set_name=entry.set_name,
            language=entry.language,
            condition=entry.condition,
            first_edition=entry.first_edition,
            image_url=entry.image_url,
            image_id=entry.image_id,
            set_price=entry.price,
            current_collection=self.recent_collection,
            save_callback=on_save,
            variant_id=entry.variant_id,
            hide_header_stats=False,
            storage_options=self.target_storage_options
        )

    async def reduce_collection_card_qty(self, entry: BulkCollectionEntry):
        success = CollectionEditor.apply_change(
            collection=self.recent_collection,
            api_card=entry.api_card,
            set_code=entry.set_code,
            rarity=entry.rarity,
            language=entry.language,
            quantity=-1,
            condition=entry.condition,
            first_edition=entry.first_edition,
            image_id=entry.image_id,
            variant_id=entry.variant_id,
            mode='ADD',
            storage_location=entry.storage_location
        )

        if success:
             card_data = {
                'card_id': entry.api_card.id,
                'name': entry.api_card.name,
                'set_code': entry.set_code,
                'rarity': entry.rarity,
                'image_id': entry.image_id,
                'language': entry.language,
                'condition': entry.condition,
                'first_edition': entry.first_edition,
                'variant_id': entry.variant_id,
                'storage_location': entry.storage_location
             }
             changelog_manager.log_change('scan_temp', 'REMOVE', card_data, 1)
             await self.save_recent_scans_async()
             await self.load_data()
             ui.notify(f"Removed 1x {entry.api_card.name}", type='info')

    async def apply_scan_filters(self):
        source = self.col_state['collection_cards']
        res = list(source)
        s = self.col_state

        txt = s['search_text'].lower()
        if txt:
            def matches(e: BulkCollectionEntry):
                return (txt in e.api_card.name.lower() or
                        txt in e.set_code.lower() or
                        txt in e.api_card.desc.lower())
            res = [e for e in res if matches(e)]

        if s['filter_card_type']: res = [e for e in res if any(t in e.api_card.type for t in s['filter_card_type'])]
        if s['filter_attr']: res = [e for e in res if e.api_card.attribute == s['filter_attr']]
        if s['filter_monster_race']: res = [e for e in res if "Monster" in e.api_card.type and e.api_card.race == s['filter_monster_race']]
        if s['filter_st_race']: res = [e for e in res if ("Spell" in e.api_card.type or "Trap" in e.api_card.type) and e.api_card.race == s['filter_st_race']]
        if s['filter_archetype']: res = [e for e in res if e.api_card.archetype == s['filter_archetype']]
        if s['filter_set']:
             target = s['filter_set'].split('|')[0].strip().lower()
             res = [e for e in res if target in e.set_name.lower() or target in e.set_code.lower()]
        if s['filter_rarity']:
             target = s['filter_rarity'].lower()
             res = [e for e in res if e.rarity.lower() == target]
        if s['filter_monster_category']:
             cats = s['filter_monster_category']
             res = [e for e in res if any(e.api_card.matches_category(cat) for cat in cats)]
        if s['filter_owned_lang']:
             res = [e for e in res if e.language == s['filter_owned_lang']]
        if s['filter_condition']:
             res = [e for e in res if e.condition in s['filter_condition']]

        key = s['sort_by']
        reverse = s['sort_desc']
        if key == 'Name': res.sort(key=lambda x: x.api_card.name, reverse=reverse)
        elif key == 'Set Code': res.sort(key=lambda x: x.set_code, reverse=reverse)
        elif key == 'Quantity': res.sort(key=lambda x: x.quantity, reverse=reverse)
        elif key == 'Rarity': res.sort(key=lambda x: x.rarity, reverse=reverse)
        elif key == 'Newest':
             # Assuming natural order is Oldest -> Newest
             if reverse:
                 res.reverse()

        self.col_state['collection_filtered'] = res
        self.col_state['collection_page'] = 1
        self.update_pagination()
        self.render_live_list.refresh()

    def update_pagination(self):
        count = len(self.col_state['collection_filtered'])
        self.col_state['collection_total_pages'] = max(1, (count + self.col_state['collection_page_size'] - 1) // self.col_state['collection_page_size'])

    async def reset_scan_filters(self):
        s = self.col_state
        s['search_text'] = ''
        s['filter_set'] = ''
        s['filter_rarity'] = ''
        s['filter_attr'] = ''
        s['filter_card_type'] = ['Monster', 'Spell', 'Trap']
        s['filter_monster_race'] = ''
        s['filter_st_race'] = ''
        s['filter_archetype'] = ''
        s['filter_monster_category'] = []
        s['filter_level'] = None
        s['filter_atk_min'] = 0
        s['filter_atk_max'] = 5000
        s['filter_def_min'] = 0
        s['filter_def_max'] = 5000
        s['filter_price_min'] = 0.0
        s['filter_price_max'] = 1000.0
        s['filter_ownership_min'] = 0
        s['filter_ownership_max'] = 100
        s['filter_condition'] = []
        s['filter_owned_lang'] = ''

        if self.collection_filter_pane:
            self.collection_filter_pane.reset_ui_elements()

        await self.apply_scan_filters()

    def build_filter_dialog(self):
        self.collection_filter_dialog = ui.dialog().props('position=right')
        with self.collection_filter_dialog, ui.card().classes('h-full w-96 bg-gray-900 border-l border-gray-700 p-0 flex flex-col'):
             with ui.scroll_area().classes('flex-grow w-full'):
                 self.collection_filter_pane = FilterPane(self.col_state, self.apply_scan_filters, self.reset_scan_filters)
                 self.collection_filter_pane.build()

    def open_filter_dialog(self):
        self.collection_filter_dialog.open()

    async def undo_last_action(self):
        # 1. Check if we should undo a Commit (Add All) - Prioritize commit undo if it's the last action on target
        last_scan_change = changelog_manager.get_last_change('scan_temp')
        last_target_change = None
        if self.target_collection_file:
            last_target_change = changelog_manager.get_last_change(self.target_collection_file)

        # Compare timestamps
        scan_time = last_scan_change.get('timestamp', 0) if last_scan_change else 0
        target_time = last_target_change.get('timestamp', 0) if last_target_change else 0

        # If target change is newer AND it's a Batch Add from Scan, undo it.
        if target_time > scan_time and last_target_change and last_target_change.get('description') == 'Batch Add from Scan':
             await self.undo_add_all()
             return

        # Else undo recent scan action
        await self.undo_recent_scan()

    async def process_batch_update(self, entries: List[BulkCollectionEntry]):
        if not self.recent_collection: return

        apply_lang = self.update_apply_lang
        apply_cond = self.update_apply_cond
        apply_first = self.update_apply_first
        apply_storage = self.update_apply_storage # Storage checkmark in update section

        if not (apply_lang or apply_cond or apply_first or apply_storage):
            ui.notify("No update options selected.", type='warning')
            return

        defaults = {
            'lang': self.default_language,
            'cond': self.default_condition,
            'first': self.default_first_ed,
            'storage': self.default_storage
        }

        processed_changes = []
        updated_count = 0
        collection = self.recent_collection

        for entry in entries:
            new_lang = defaults['lang'] if apply_lang else entry.language
            new_cond = defaults['cond'] if apply_cond else entry.condition
            new_storage = defaults['storage'] if apply_storage else entry.storage_location
            # Logic for first ed? "First Edition" checkbox value.
            # entry.first_edition is bool. defaults['first'] is bool.
            new_first = defaults['first'] if apply_first else entry.first_edition

            if (new_lang == entry.language and
                new_cond == entry.condition and
                new_first == entry.first_edition and
                new_storage == entry.storage_location):
                continue

            qty = entry.quantity
            if qty <= 0: continue

            # Remove Old
            CollectionEditor.apply_change(
                collection=collection,
                api_card=entry.api_card,
                set_code=entry.set_code,
                rarity=entry.rarity,
                language=entry.language,
                quantity=-qty,
                condition=entry.condition,
                first_edition=entry.first_edition,
                image_id=entry.image_id,
                variant_id=entry.variant_id,
                mode='ADD',
                storage_location=entry.storage_location
            )

            # Add New
            CollectionEditor.apply_change(
                collection=collection,
                api_card=entry.api_card,
                set_code=entry.set_code,
                rarity=entry.rarity,
                language=new_lang,
                quantity=qty,
                condition=new_cond,
                first_edition=new_first,
                image_id=entry.image_id,
                variant_id=entry.variant_id,
                mode='ADD',
                storage_location=new_storage
            )

            processed_changes.append({
                'action': 'UPDATE',
                'quantity': qty,
                'card_data': {
                    'card_id': entry.api_card.id,
                    'name': entry.api_card.name,
                    'set_code': entry.set_code,
                    'rarity': entry.rarity,
                    'image_id': entry.image_id,
                    'language': new_lang,
                    'condition': new_cond,
                    'first_edition': new_first,
                    'variant_id': entry.variant_id,
                    'storage_location': new_storage
                },
                'old_data': {
                    'language': entry.language,
                    'condition': entry.condition,
                    'first_edition': entry.first_edition,
                    'storage_location': entry.storage_location
                }
            })
            updated_count += qty

        if processed_changes:
            await self.save_recent_scans_async()
            changelog_manager.log_batch_change('scan_temp', f"Batch Update {len(processed_changes)} stacks", processed_changes)
            ui.notify(f"Updated {len(processed_changes)} entries", type='positive')
            await self.load_data()
        else:
            ui.notify("No entries updated.", type='info')

    async def process_batch_remove(self, entries: List[BulkCollectionEntry]):
        processed_changes = []
        collection = self.recent_collection

        for entry in entries:
            qty = entry.quantity
            if qty <= 0: continue

            CollectionEditor.apply_change(
                collection=collection,
                api_card=entry.api_card,
                set_code=entry.set_code,
                rarity=entry.rarity,
                language=entry.language,
                quantity=-qty,
                condition=entry.condition,
                first_edition=entry.first_edition,
                image_id=entry.image_id,
                variant_id=entry.variant_id,
                mode='ADD',
                storage_location=entry.storage_location
            )

            processed_changes.append({
                'action': 'REMOVE',
                'quantity': qty,
                'card_data': {
                    'card_id': entry.api_card.id,
                    'name': entry.api_card.name,
                    'set_code': entry.set_code,
                    'rarity': entry.rarity,
                    'image_id': entry.image_id,
                    'language': entry.language,
                    'condition': entry.condition,
                    'first_edition': entry.first_edition,
                    'variant_id': entry.variant_id,
                    'storage_location': entry.storage_location
                }
            })

        if processed_changes:
            await self.save_recent_scans_async()
            changelog_manager.log_batch_change('scan_temp', f"Batch Remove {len(processed_changes)} entries", processed_changes)
            ui.notify(f"Removed {len(processed_changes)} entries", type='positive')
            await self.load_data()

    async def on_update_all_click(self):
        count = len(self.col_state['collection_filtered'])
        if count == 0:
            ui.notify("No cards to update.", type='warning')
            return

        if not (self.update_apply_lang or self.update_apply_cond or self.update_apply_first or self.update_apply_storage):
            ui.notify("Select at least one property to update.", type='warning')
            return

        with ui.dialog() as d, ui.card():
             ui.label(f"Update {count} entries?").classes('text-lg')
             with ui.row().classes('justify-end'):
                 ui.button("Cancel", on_click=d.close).props('flat')
                 async def confirm():
                     d.close()
                     await self.process_batch_update(self.col_state['collection_filtered'])
                 ui.button("Update All", on_click=confirm).props('color=warning')
        d.open()

    async def on_remove_all_click(self):
        count = len(self.col_state['collection_filtered'])
        if count == 0: return

        with ui.dialog() as d, ui.card():
             ui.label(f"Remove {count} entries?").classes('text-lg')
             with ui.row().classes('justify-end'):
                 ui.button("Cancel", on_click=d.close).props('flat')
                 async def confirm():
                     d.close()
                     await self.process_batch_remove(self.col_state['collection_filtered'])
                 ui.button("Remove All", on_click=confirm).props('color=negative')
        d.open()

    def check_undo_add_all_availability(self):
        if not self.target_collection_file:
            if self.undo_add_all_btn: self.undo_add_all_btn.visible = False
            return

        last_change = changelog_manager.get_last_change(self.target_collection_file)
        can_undo = False
        if last_change and last_change.get('action') == 'BATCH' and last_change.get('description') == 'Batch Add from Scan':
             can_undo = True

        if self.undo_add_all_btn:
            self.undo_add_all_btn.visible = can_undo

    @audited("Undo last change")
    async def undo_add_all(self):
        if not self.target_collection_file: return

        last_change = changelog_manager.get_last_change(self.target_collection_file)
        if not last_change or last_change.get('description') != 'Batch Add from Scan':
            ui.notify("Cannot undo: Last action mismatch.", type='warning')
            self.check_undo_add_all_availability()
            return

        try:
            target_collection = await run.io_bound(persistence.load_collection, self.target_collection_file)

            # Revert on Target (Remove cards); mark it undone only once saved (#600)
            UndoService.apply_inverse(target_collection, last_change)
            with audit.batch("Undo add from scan", source="scan"):
                await save_collection_from_ui(target_collection, self.target_collection_file)
            changelog_manager.undo_last_change(self.target_collection_file)

            # Add cards back to Recent Scans
            changes = last_change.get('changes', [])
            count = 0
            timestamp = datetime.now().isoformat()

            for change in changes:
                 card_data = change.get('card_data', {})
                 qty = change.get('quantity', 1)

                 api_card = ygo_service.get_card(card_data.get('card_id'))
                 if not api_card:
                     api_card = ApiCard(id=card_data.get('card_id'), name=card_data.get('name', 'Unknown'), type="", frameType="", desc="")

                 CollectionEditor.apply_change(
                    collection=self.recent_collection,
                    api_card=api_card,
                    set_code=card_data.get('set_code'),
                    rarity=card_data.get('rarity'),
                    language=card_data.get('language'),
                    quantity=qty,
                    condition=card_data.get('condition'),
                    first_edition=card_data.get('first_edition'),
                    image_id=card_data.get('image_id'),
                    variant_id=card_data.get('variant_id'),
                    mode='ADD',
                    storage_location=card_data.get('storage_location')
                 )

                 self._update_entry_timestamp(card_data.get('card_id'), card_data, timestamp)
                 count += qty

            await self.save_recent_scans_async()
            await self.load_data()
            ui.notify(f"Restored {count} cards to Recent Scans.", type='positive')

            self.check_undo_add_all_availability()

        except Exception as e:
            logger.error(f"Undo Add All failed: {e}")
            ui.notify("Undo failed.", type='negative')

    def save_settings(self):
        """Saves current settings to config."""
        self.config['hybrid_scan'] = self.hybrid_scan
        self.config['hybrid_thorough'] = self.hybrid_thorough
        self.config['ocr_tracks'] = [self.selected_track]
        self.config['preprocessing_mode'] = self.preprocessing_mode
        self.config['art_match_yolo'] = self.art_match_yolo
        self.config['ambiguity_threshold'] = self.ambiguity_threshold
        self.config['save_warped_scan'] = self.save_warped_scan
        self.config['save_raw_scan'] = self.save_raw_scan
        self.config['art_match_threshold'] = self.art_match_threshold
        self.config['rotation'] = self.rotation
        self.config['scan_overlay_duration'] = self.scan_overlay_duration

        # Sync list used by logic
        self.ocr_tracks = [self.selected_track]

        config_manager.save_config(self.config)

    def load_recent_scans(self):
        """Loads scans from temp file, handling migration from list to Collection."""
        temp_path = self.temp_scans_path

        if not os.path.exists(temp_path):
            self.recent_collection = Collection(name="Recent Scans")
            return

        try:
            with open(temp_path, 'r') as f:
                data = json.load(f)

            if isinstance(data, list):
                logger.info("Migrating Recent Scans from List to Collection...")
                # Reset
                self.recent_collection = Collection(name="Recent Scans")
                # Migration Logic
                for item in data:
                     card_id = item.get('card_id')
                     if not card_id: continue

                     api_card = ApiCard(
                         id=card_id,
                         name=item.get('name', 'Unknown'),
                         type="", frameType="", desc=""
                     )

                     CollectionEditor.apply_change(
                        collection=self.recent_collection,
                        api_card=api_card,
                        set_code=item.get('set_code'),
                        rarity=item.get('rarity'),
                        language=item.get('language', 'EN'),
                        quantity=1,
                        condition=self.default_condition,
                        first_edition=item.get('first_edition', False),
                        image_id=item.get('image_id'),
                        variant_id=item.get('variant_id'),
                        mode='ADD'
                     )
                self.save_recent_scans()
            else:
                # Manually load collection since it's outside data/collections
                self.recent_collection = Collection(**data)
        except Exception as e:
            logger.error(f"Failed to load recent scans: {e}")
            # Ensure valid state
            self.recent_collection = Collection(name="Recent Scans")

    def save_recent_scans(self):
        """Synchronous atomic save for non-async callers (migration/sync remove)."""
        temp_path = self.temp_scans_path
        try:
            data = self.recent_collection.model_dump(mode='json')
            atomic_save_json(temp_path, data)
        except Exception as e:
            logger.error(f"Failed to save recent scans: {e}")

    async def save_recent_scans_async(self):
        """Non-blocking crash-safe atomic save via run.io_bound (keeps NiceGUI event loop responsive)."""
        temp_path = self.temp_scans_path
        try:
            data = self.recent_collection.model_dump(mode='json')
            await run.io_bound(atomic_save_json, temp_path, data)
        except Exception as e:
            logger.error(f"Failed to save recent scans asynchronously: {e}")

    async def init_cameras(self):
        try:
            js_loaded = await ui.run_javascript('window.scanner_js_loaded', timeout=5.0)
            if not js_loaded: return
            devices = await ui.run_javascript('getVideoDevices()')
            if devices and self.camera_select:
                self.camera_select.options = {d['value']: d['label'] for d in devices}
                if not self.camera_select.value and devices:
                    self.camera_select.value = devices[0]['value']
        except: pass

    def on_scanner_event(self, event):
        """Callback for scanner events."""
        if not self.is_active: return

        self.event_queue.put(event)

    async def on_card_confirmed(self, result_dict: Dict[str, Any]):
        """Callback from Ambiguity Dialog or direct addition."""

        # Save Warped Image logic
        if self.save_warped_scan and result_dict.get('scan_image_path') and result_dict.get('card_id'):
            try:
                src_path = result_dict['scan_image_path']
                if os.path.exists(src_path):
                    target_dir = "data/scans/card_images"
                    os.makedirs(target_dir, exist_ok=True)

                    card_id = result_dict['card_id']
                    base_name = str(card_id)
                    ext = ".jpg"
                    target_path = os.path.join(target_dir, f"{base_name}{ext}")

                    # Handle collisions
                    counter = 1
                    while os.path.exists(target_path):
                        target_path = os.path.join(target_dir, f"{base_name}({counter}){ext}")
                        counter += 1

                    shutil.copy2(src_path, target_path)
                    logger.info(f"Saved scan image to {target_path}")
            except Exception as e:
                logger.error(f"Failed to save warped scan image: {e}")

        # Save Raw Image logic
        if self.save_raw_scan and result_dict.get('raw_image_path') and result_dict.get('card_id'):
             try:
                src_path = result_dict['raw_image_path']
                if os.path.exists(src_path):
                    target_dir = "data/scans/raw_images"
                    os.makedirs(target_dir, exist_ok=True)

                    card_id = result_dict['card_id']
                    base_name = str(card_id)
                    ext = ".jpg"
                    target_path = os.path.join(target_dir, f"{base_name}{ext}")

                    # Handle collisions
                    counter = 1
                    while os.path.exists(target_path):
                        target_path = os.path.join(target_dir, f"{base_name}({counter}){ext}")
                        counter += 1

                    shutil.copy2(src_path, target_path)
                    logger.info(f"Saved raw scan image to {target_path}")
             except Exception as e:
                logger.error(f"Failed to save raw scan image: {e}")

        # Cleanup temp raw file
        if result_dict.get('raw_image_path') and os.path.exists(result_dict['raw_image_path']):
             try:
                 os.remove(result_dict['raw_image_path'])
             except: pass

        # Ensure variant exists in Global DB
        if result_dict.get('card_id'):
             await self._ensure_global_variant_exists(result_dict)

        # Add to Collection
        card_id = result_dict.get('card_id')
        if card_id:
            api_card = ygo_service.get_card(card_id)
            if not api_card:
                api_card = ApiCard(
                    id=card_id,
                    name=result_dict.get('name', 'Unknown'),
                    type="", frameType="", desc=""
                )

            # The scan timestamp goes to CollectionEntry.scanned_at (#573); purchase_date
            # is left for real purchase data. _update_entry_timestamp sets it after apply_change.

            first_ed = bool(result_dict.get('first_edition') or
                            (self.default_first_ed and not result_dict.get('hybrid_verified')))
            cond = result_dict.get('condition') or self.default_condition
            storage_loc = (
                result_dict['storage_location']
                if 'storage_location' in result_dict
                else self.default_storage
            )
            qty = max(1, int(result_dict.get('quantity', 1)))

            added = CollectionEditor.apply_change(
                collection=self.recent_collection,
                api_card=api_card,
                set_code=result_dict.get('set_code'),
                rarity=result_dict.get('rarity'),
                language=result_dict.get('language', 'EN'),
                quantity=qty,
                condition=cond,
                first_edition=first_ed,
                image_id=result_dict.get('image_id'),
                variant_id=result_dict.get('variant_id'),
                mode='ADD',
                storage_location=storage_loc
            )

            # Post-update: Find the entry and set timestamp if added
            # This is slightly inefficient but necessary for sorting
            if added:
                # Find the entry we just touched
                # Logic: Search for entry matching the props
                # ...
                pass

            # Log to Changelog
            # We need to construct card_data for the log
            card_data = {
                'card_id': card_id,
                'name': result_dict.get('name'),
                'set_code': result_dict.get('set_code'),
                'rarity': result_dict.get('rarity'),
                'language': result_dict.get('language', 'EN'),
                'condition': cond,
                'first_edition': first_ed,
                'variant_id': result_dict.get('variant_id'),
                'image_id': result_dict.get('image_id'),
                'storage_location': storage_loc
            }
            changelog_manager.log_change('scan_temp', 'ADD', card_data, qty)

            # Force timestamp update on the entry we just added/updated
            # Use shared helper
            self._update_entry_timestamp(
                card_id,
                {
                    'set_code': result_dict.get('set_code'),
                    'rarity': result_dict.get('rarity'),
                    'condition': cond,
                    'language': result_dict.get('language', 'EN'),
                    'first_edition': first_ed
                },
                datetime.now().isoformat()
            )

            self.slot_tracker.advance()
            await self.save_recent_scans_async()
            await self._persist_slot_state_async()
            await self.load_data()
            self.render_session_stats.refresh()
            ui.notify(f"Added: {result_dict.get('name')}", type='positive')

    async def handle_scan_result(self, res: Dict[str, Any]) -> str:
        """
        Routes a completed scan result non-blockingly:
        - `no_card_detected` -> resets HUD to Waiting
        - uncertain (`auto_accept=False`, `ambiguity_flag=True`, `ambiguous_rarity`, etc.) ->
          enqueues into `ReviewQueueService` with a non-blocking toast & HUD badge increment
        - high-confidence (`auto_accept=True` and no ambiguity) -> auto-accepts immediately
        """
        logger.info(
            "UI Received Result: %s, Ambiguous: %s, AutoAccept: %s",
            res.get('set_code'),
            res.get('ambiguity_flag'),
            res.get('auto_accept'),
        )

        retry = res.get("retry_review_id")
        if retry:
            # Even a successful retry belongs exclusively to its original row.
            previews = getattr(self, "capture_previews", None)
            if previews:
                previews.take(res.pop("preview_key", None))
            panel = getattr(self, "review_panel", None)

            def editing():
                return (panel and panel.focused_item_id == retry and
                        (panel.manual_expanded or panel._manual_override_active or
                         getattr(panel, "_scan_choice", None) is not None or
                         getattr(getattr(self, "tabs", None), "value", None) ==
                         getattr(self, "review_tab_name", "Review Queue")))

            if (not res.get("from_placement") or editing() or
                    res.get("placement_index") != self.capture_gate.accepted):
                return "ignored_retry"
            item = await run.io_bound(lambda: self.review_queue.improve_from_retry(retry, res))
            if not item:
                return "ignored_retry"
            if panel and not editing():
                if panel.focused_item_id == retry:
                    panel._sync_override_from_item(item)
                panel.refresh()
            ui.notify(f"Second pass · {item.name} updated in review", type="info")
            return "updated_review"

        if res.get("from_placement"):
            current = res.get("card_id")
            if current and current == getattr(self, "_last_placement_id", None) and not res.get("hybrid"):
                # Different poses can defeat the image lock. A second identity
                # is a suggestion only, including results of deferred lookups.
                require_individual_confirmation(res, "same_card_again")
            if current:
                self._last_placement_id = current

        previews = getattr(self, "capture_previews", None)
        thumbnail = previews.take(res.pop("preview_key", None),
                                  recovered=res.get("review_reason") == "recovered_scan") if previews else None
        if res.get('no_card_detected'):
            self.hud_state = "Waiting"
            try:
                self.render_hands_free_hud_bar.refresh()
            except Exception:
                pass
            return "no_card"

        needs_review, reason, _detail = should_route_to_review(res)
        if needs_review:
            rq = getattr(self, 'review_queue', None)
            if rq is None:
                self.review_queue = ReviewQueueService(storage_path="data/review_queue.json")
                rq = self.review_queue

            item = await run.io_bound(
                lambda: rq.enqueue_scan_result(
                    res,
                    thumbnail_bytes=thumbnail,
                    source_detail="upload" if res.get("uploaded") else (
                        "hands_free" if res.get("from_placement") else "live_scan"),
                    default_condition=getattr(self, 'default_condition', 'Near Mint'),
                    default_storage=getattr(self, 'default_storage', None),
                    default_language=getattr(self, 'default_language', 'EN'),
                    default_first_ed=bool(getattr(self, 'default_first_ed', False)),
                )
            )
            if (res.get("from_placement") and res.get("placement_index") and
                    ReviewQueueService.can_retry(item) and
                    self.capture_gate.arm_unknown(res["placement_index"], item.id)):
                attempt = getattr(self, "_hf_last_attempt", -1)
                ui.run_javascript(f"retryHandsFreeCapture({json.dumps(attempt)}, 'Reading again')")
            self.pending_review_count = rq.pending_count()
            self.last_ack_message = (
                f"Queued for Review ({self.pending_review_count}): {item.name} ({reason})"
            )
            self.on_review_queue_changed(self.pending_review_count)
            panel = getattr(self, 'review_panel', None)
            if panel is not None and getattr(getattr(self, "tabs", None), "value", None) == self.review_tab_name:
                panel.refresh()
            ui.notify(
                f"Queued for Review ({self.pending_review_count}): {item.name}",
                type='warning',
                timeout=3500,
            )
            if getattr(item, "frame_save_failed", False) or (previews and not thumbnail):
                ui.notify("Review item saved without a persistent camera frame.", type="warning")
            return "queued_review"

        proof = res.get("catalog_evidence")
        message = (f"{res['set_code']} ({proof['code_source']}) · Catalog rarity: {res['rarity']}"
                   if proof else "Scan Successful!")
        ui.notify(message, type='positive', timeout=3000)
        await self.on_card_confirmed(res)
        return "auto_accepted"

    async def event_consumer(self):
        """Consumes events from the local queue and updates UI."""
        try:
            manager = scanner_service.scanner_manager
            if manager.is_idle() and self.event_queue.empty():
                return
            page_id = self.capture_previews.page_id
            await manager.process_pending_lookups(page_id)

            # Coalesce the worker's progress burst. Rebuilding hidden debug
            # panels can otherwise delay the next capture and result delivery.
            snapshot = None
            changed = False
            while not self.event_queue.empty():
                event = self.event_queue.get_nowait()
                changed = True
                if event.snapshot:
                    snapshot = event.snapshot
                if event.type == "step_complete" and event.data.get("step") == "init":
                    self.latest_capture_src = None
                if event.type == "scan_finished" and not event.data.get("success"):
                    ui.notify(f"Scan Failed: {event.data.get('error', 'Unknown')}", type="negative")
                if event.type == "error":
                    ui.notify(event.data.get("message", "Error"), type="negative")

            if snapshot:
                self.debug_report = snapshot.model_dump()
            res = manager.get_latest_result(page_id)
            if res:
                await self.handle_scan_result(res)
                if res.get("from_placement") and not res.get("retry_review_id"):
                    self._processed_captures += 1
            if (changed or res) and self.tabs.value == "Debug Lab":
                self.refresh_debug_ui()
        except Exception as e:
            ui.notify("Scan processing failed. Check the review queue before retrying.", type="negative")
            logger.error(f"Error in event_consumer: {e}")

    @audited("Undo last change")
    async def undo_recent_scan(self):
        last_change = changelog_manager.undo_last_change('scan_temp')
        if not last_change:
            ui.notify("Nothing to undo.", type='info')
            return

        try:
            UndoService.apply_inverse(self.recent_collection, last_change)

            # If we just added a card back (Undo Remove), set its timestamp to now so it shows up at top
            if last_change.get('action') == 'REMOVE':
                card_data = last_change.get('card_data', {})
                self._update_entry_timestamp(card_data.get('card_id'), card_data, datetime.now().isoformat())
            elif last_change.get('action') == 'ADD':
                self.slot_tracker.rewind()

            await self.save_recent_scans_async()
            await self._persist_slot_state_async()
            await self.load_data()
            self.render_session_stats.refresh()

            # Construct Undo Message
            msg = "Undid last action."
            if last_change.get('type') == 'batch':
                msg = f"Undid: {last_change.get('description', 'Batch Action')}"
            else:
                action = last_change.get('action', 'Unknown').title()
                qty = last_change.get('quantity', 1)
                cd = last_change.get('card_data', {})
                name = cd.get('name', 'Unknown Card')
                set_code = cd.get('set_code', '???')
                rarity = cd.get('rarity', '???')
                msg = f"Undid {action}: {qty}x {name} ({set_code} - {rarity})"

            ui.notify(msg, type='positive')
        except Exception as e:
            logger.error(f"Undo failed: {e}")
            ui.notify("Undo failed.", type='negative')

    def _update_entry_timestamp(self, card_id, match_criteria, timestamp):
        if not card_id: return
        for c in self.recent_collection.cards:
            if c.card_id == card_id:
                for v in c.variants:
                    if v.set_code == match_criteria.get('set_code') and v.rarity == match_criteria.get('rarity'):
                         for e in v.entries:
                             if (e.condition == match_criteria.get('condition') and
                                 e.language == match_criteria.get('language') and
                                 e.first_edition == match_criteria.get('first_edition')):
                                 e.scanned_at = timestamp

    async def _ensure_global_variant_exists(self, result_dict: Dict[str, Any]):
        """Checks if the scanned variant exists in the global DB, adds it if not."""
        try:
            card_id = result_dict.get('card_id')
            set_code = result_dict.get('set_code')
            rarity = result_dict.get('rarity')

            if not card_id or not set_code or not rarity:
                return

            api_card = ygo_service.get_card(card_id)
            if not api_card:
                return # Should have been fetched/created?
                # Actually if it's not in DB, we can't add variant to it easily without creating the card first.
                # Assuming basic card data exists if we got a card_id.

            # Check for existing variant
            exists = False
            if api_card.card_sets:
                for s in api_card.card_sets:
                    if s.set_code == set_code and s.set_rarity == rarity:
                        exists = True
                        break

            if not exists:
                logger.info(f"Scan found new variant: {set_code} ({rarity}). Adding to Global DB.")

                # Resolve Set Name
                set_name = result_dict.get('set_name')
                if not set_name:
                    set_name = await ygo_service.get_set_name_by_code(set_code)
                if not set_name:
                    set_name = "Unknown Set"

                await ygo_service.add_card_variant(
                    card_id=card_id,
                    set_name=set_name,
                    set_code=set_code,
                    set_rarity=rarity,
                    image_id=result_dict.get('image_id')
                )
                ui.notify(f"Added new variant to database: {set_code}", type='positive')

        except Exception as e:
            logger.error(f"Error ensuring global variant: {e}")

    async def start_camera(self):
        device_id = self.camera_select.value if self.camera_select else None
        js_device_arg = json.dumps(device_id)
        try:
            self._sync_js_hands_free_config()
            if await ui.run_javascript(f'startCamera({js_device_arg})', timeout=20.0):
                scanner_service.scanner_manager.start()
                if scanner_service.scanner_manager.is_paused():
                    scanner_service.scanner_manager.resume()
                self.camera_running = True
                self.camera_error = None
                self.hands_free_paused = False
                self.hud_state = "Waiting"
                self.state_machine.reset()
                if self.start_btn:
                    self.start_btn.visible = False
                if self.stop_btn:
                    self.stop_btn.visible = True
                self.render_hands_free_hud_bar.refresh()
            else:
                self.on_camera_error({'reason': 'Camera permission denied or unavailable'})
        except Exception as e:
            logger.error(f"Error starting camera: {e}")
            self.on_camera_error({'reason': str(e)})

    async def stop_camera(self):
        if getattr(self, 'stop_field_preview', None):
            await self.stop_field_preview()
        await ui.run_javascript('stopCamera()')
        self.camera_running = False
        self.hud_state = "Waiting"
        self.state_machine.reset()
        if self.start_btn:
            self.start_btn.visible = True
        if self.stop_btn:
            self.stop_btn.visible = False
        self.render_hands_free_hud_bar.refresh()

    def remove_card(self, card: CollectionCard, variant: CollectionVariant, entry: CollectionEntry):
        """Removes a single quantity of the specified card/variant/entry."""

        # We use CollectionEditor to remove 1
        # Reconstruct params
        api_card = ApiCard(id=card.card_id, name=card.name, type="", frameType="", desc="")

        CollectionEditor.apply_change(
            collection=self.recent_collection,
            api_card=api_card,
            set_code=variant.set_code,
            rarity=variant.rarity,
            language=entry.language,
            quantity=-1, # Remove 1
            condition=entry.condition,
            first_edition=entry.first_edition,
            image_id=variant.image_id,
            variant_id=variant.variant_id,
            mode='ADD' # ADD -1 = Remove 1
        )

        # Log Removal
        card_data = {
            'card_id': card.card_id,
            'name': card.name,
            'set_code': variant.set_code,
            'rarity': variant.rarity,
            'language': entry.language,
            'condition': entry.condition,
            'first_edition': entry.first_edition,
            'variant_id': variant.variant_id,
            'image_id': variant.image_id
        }
        changelog_manager.log_change('scan_temp', 'REMOVE', card_data, 1)

        self.save_recent_scans()
        self.render_live_list.refresh()

    def export_scans(self):
        temp_path = self.temp_scans_path
        if os.path.exists(temp_path):
            ui.download(temp_path, "scans_temp.json")
            ui.notify("Exported scans successfully.", type='positive')
        else:
            ui.notify("No scans to export.", type='warning')

    async def commit_cards(self):
        if not self.target_collection_file:
            ui.notify("Please select a target collection.", type='warning')
            return

        if not self.recent_collection.cards:
            ui.notify("No cards to add.", type='warning')
            return

        try:
            target_collection = await run.io_bound(persistence.load_collection, self.target_collection_file)

            # Prepare batch changes for logging
            batch_changes = []

            # Iterate through all cards in recent_collection and move to target
            # Note: Modifying recent_collection while iterating might be risky if we remove from it.
            # But here we are adding to target. We will clear recent_collection after.

            count = 0
            for card in self.recent_collection.cards:
                api_card = ygo_service.get_card(card.card_id)
                if not api_card:
                     api_card = ApiCard(id=card.card_id, name=card.name, type="", frameType="", desc="")

                for variant in card.variants:
                    for entry in variant.entries:
                        # Add to target
                        CollectionEditor.apply_change(
                            collection=target_collection,
                            api_card=api_card,
                            set_code=variant.set_code,
                            rarity=variant.rarity,
                            language=entry.language,
                            quantity=entry.quantity,
                            condition=entry.condition,
                            first_edition=entry.first_edition,
                            image_id=variant.image_id,
                            variant_id=variant.variant_id,
                            mode='ADD',
                            storage_location=entry.storage_location
                        )

                        # Record for log
                        batch_changes.append({
                            'action': 'ADD',
                            'quantity': entry.quantity,
                            'card_data': {
                                'card_id': card.card_id,
                                'name': card.name,
                                'set_code': variant.set_code,
                                'rarity': variant.rarity,
                                'language': entry.language,
                                'condition': entry.condition,
                                'first_edition': entry.first_edition,
                                'variant_id': variant.variant_id,
                                'image_id': variant.image_id,
                                'storage_location': entry.storage_location
                            }
                        })
                        count += entry.quantity

            with audit.batch("Add scanned cards", source="scan"):
                await save_collection_from_ui(target_collection, self.target_collection_file)

            # Log Batch to Target, only once it is saved (#600)
            changelog_manager.log_batch_change(
                self.target_collection_file,
                "Batch Add from Scan",
                batch_changes
            )

            ui.notify(f"Added {count} cards to {target_collection.name}", type='positive')
            if self.pending_review_count > 0:
                ui.notify(
                    f"{self.pending_review_count} unresolved items remain safely in the Review Queue.",
                    type='info',
                )

            # Clear Recent Scans
            self.recent_collection = Collection(name="Recent Scans")
            self.state_machine.reset()
            await self.save_recent_scans_async()

            await self.load_data()
            self.render_session_stats.refresh()
            self.check_undo_add_all_availability()

        except Exception as e:
            logger.error(f"Error saving collection: {e}")
            ui.notify(f"Error saving collection: {e}", type='negative')

    def _hybrid_options(self, queued=False):
        enabled = getattr(self, "hybrid_scan", False)
        return {"hybrid_scan": enabled,
                "preview_page": getattr(getattr(self, "capture_previews", None), "page_id", None),
                "hybrid_thorough": queued or getattr(self, "hybrid_thorough", False),
                "hybrid_qwen": enabled and getattr(self, "hybrid_qwen", False)}

    def _build_scan_options(self, hands_free: bool = False) -> Dict[str, Any]:
        return {
            "tracks": [self.selected_track],
            "preprocessing": self.preprocessing_mode,
            "art_match_yolo": self.art_match_yolo,
            "ambiguity_threshold": self.ambiguity_threshold,
            "save_warped_scan": self.save_warped_scan,
            # Zero per-frame raw_hf_*.jpg disk churn during continuous hands-free bursts
            "hands_free": hands_free,
            "save_raw_scan": False if hands_free else self.save_raw_scan,
            "art_match_threshold": self.art_match_threshold,
            "rotation": self.rotation,
            **self._hybrid_options(),
            "camera_title_review": True,
        }

    async def _submit_camera(self, content, trigger, options, submit, *, metrics=None, prior=None,
                             force=False, gated=True):
        """Keep the original JPEGs and gate outcome together without awaiting media I/O."""
        session = getattr(getattr(self, "field_recorder", None), "session", None)
        metrics = metrics or {}
        attempt = session.begin(options, trigger, metrics, force) if session and session.owns_capture(metrics) else None
        request_id = decision = None

        def enqueue(reason):
            nonlocal request_id
            request_id = submit(reason)
            return request_id is not None

        try:
            if gated:
                kwargs = {"force": True} if force else {}
                decision = await asyncio.to_thread(self._gate_frame, content, trigger,
                                                   (metrics or {}).get("absent_ms"), enqueue=enqueue, **kwargs)
            else:
                enqueue("manual")
            return decision, request_id
        finally:
            if attempt:
                previous = prior if session.owns_capture(metrics, previous=True) else None
                session.finish(attempt, content, previous, decision, request_id, options)

    async def handle_hands_free_frame(self, payload: Dict[str, Any]):
        """Receives one or two settled frames from the browser hands-free loop and submits in memory."""
        if not payload or self.hands_free_paused or not getattr(self, "hands_free_enabled", True):
            return
        # The browser sends a monotonic capture timestamp. Drop stale events
        # before any await, including a replay that carries a previous removal.
        attempt = payload.get("attempt")
        if isinstance(attempt, (float, int)):
            if attempt <= getattr(self, "_hf_last_attempt", -1):
                return
            self._hf_last_attempt = attempt
        data_url = payload.get('image_b64')
        if not data_url:
            return
        try:
            if scanner_service.scanner_manager.is_paused():
                scanner_service.scanner_manager.resume()

            _, encoded = data_url.split(",", 1) if "," in data_url else ("", data_url)
            content = base64.b64decode(encoded)
            if not content:
                return

            metrics = payload.get('metrics') or {}
            trigger = payload.get('trigger', SwapTrigger.INITIAL_PRESENT.value)
            if trigger == "settled_after_motion" and not getattr(self, "stack_mode", False):
                trigger = "initial_present"
            centroid_raw = metrics.get('centroid')
            bbox_raw = metrics.get('bbox')
            obs = FrameObservation(
                card_present=bool(metrics.get('card_present', True)),
                timestamp=time.time(),
                motion_mad=float(metrics.get('motion_mad', 0.0)),
                centroid=(float(centroid_raw[0]), float(centroid_raw[1])) if centroid_raw and len(centroid_raw) == 2 else None,
                bbox=(float(bbox_raw[0]), float(bbox_raw[1]), float(bbox_raw[2]), float(bbox_raw[3])) if bbox_raw and len(bbox_raw) == 4 else None,
                dhash=parse_dhash_hex(metrics.get('dhash_hex')),
                border_mad=float(metrics['border_mad']) if 'border_mad' in metrics else None,
                hist_delta=float(metrics['hist_delta']) if 'hist_delta' in metrics else None,
            )

            fname = f"hf_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"
            previous = payload.get("previous_b64")
            prior = None
            if previous and previous != data_url:
                try:
                    prior = base64.b64decode(previous.split(",", 1)[-1], validate=True)
                except ValueError:
                    pass  # A malformed optional frame must not discard the primary.
            manager = scanner_service.scanner_manager
            submit = manager.submit_frame_burst if prior else manager.submit_frame_bytes
            options = self._build_scan_options(hands_free=True)
            options["wait_for_vision"] = bool(options.get("hybrid_scan"))
            options["dim_hint"] = bool(metrics.get("boosted"))

            def enqueue(reason):
                if options["dim_hint"] and reason != "unknown_retry":
                    reason = "dim_possible_copy" if reason in ("possible_copy", "dim_possible_copy") else "dim_review"
                options["gate_reason"] = reason
                # The gate holds its per-page lock until submission succeeds.
                gate = getattr(self, "capture_gate", None)
                if reason == "unknown_retry":
                    options.update(placement_index=gate.accepted, retry_review_id=gate.retry_target,
                                   hybrid_thorough=True)
                elif gate is not None:
                    options["placement_index"] = gate.accepted + 1
                return submit(
                    [prior, content] if prior else content,
                    options,
                    label=f"Hands-Free ({trigger})",
                    filename=fname,
                )

            started = time.perf_counter()
            decision, _ = await self._submit_camera(content, trigger, options, enqueue, metrics=metrics, prior=prior)
            timing = {k: metrics[k] for k in ("hidden", "gap_ms", "max_gap_ms", "attempt_gap_ms",
                      "stable_ticks", "mean_edge", "motion_mad", "raw_motion") if isinstance(metrics.get(k), (int, float))}
            logger.info("Hands-free gate and enqueue %.1f ms, sampling=%s", (time.perf_counter() - started) * 1000, timing)
            if decision is None:
                # A submission exception may occur after appending the request.
                # Never attempt a second enqueue when the first outcome is unknown.
                if "gate_reason" in options:
                    raise RuntimeError("Unable to confirm scan submission")
                ui.run_javascript("updateHudDom('Capture unavailable', 'state-locked', 'Check camera or try a manual capture', false)")
                return
            else:
                rejected = None if decision.accepted else decision.reason
                if hasattr(decision, "sharpness"):
                    logger.info("Hands-free gate accepted=%s reason=%s sharpness=%s native=%s light=%s "
                                "detail=%s queued=%s skipped=%s", decision.accepted,
                                options["gate_reason"] if decision.accepted else decision.reason,
                                decision.sharpness, decision.native_sharpness, decision.luminance,
                                decision.detail, self.capture_gate.accepted, self.capture_gate.rejected)
            if rejected in ("blurry", "queue_full", "cooldown"):
                message = {"blurry": "Out of focus", "queue_full": "Queue full", "cooldown": "Waiting"}[rejected]
                attempt = payload.get("attempt")
                if not isinstance(attempt, (float, int)):
                    attempt = None
                ui.run_javascript(f"retryHandsFreeCapture({json.dumps(attempt)}, {json.dumps(message)})")
                return
            if rejected:
                ui.run_javascript("updateHudDom('Locked — Swap Card', 'state-locked', 'Same card · Swap card or press [F] for +1 Force Copy', false)")
                return
            if options.get("retry_review_id"):
                ui.run_javascript("updateHudDom('Reading again', 'state-locked', 'Second look · Swap card', false)")
                return
            self.state_machine.record_external_capture(obs, trigger=trigger)
            self.hud_state = "Locked — Swap Card"
            message = {"possible_copy": "Possible copy queued for review",
                       "dim_possible_copy": "Dim possible copy queued for review",
                       "dim_review": "Dim capture queued for review"}.get(
                           options["gate_reason"], "Queued · Swap card or press F for another copy")
            ui.run_javascript(f"triggerCapturePulse(); playScanChime('ok'); updateHudDom('Queued', 'state-locked', {json.dumps(message)}, false)")
        except Exception as e:
            logger.error(f"Hands-free frame ingestion failed: {e}")
            ui.notify("Unable to confirm capture. Check the queue before retrying.", type="warning")

    def _gate_frame(self, content: bytes, trigger: str, absent_ms: Any, force: bool = False, enqueue=None):
        """Capture-gate decision for a hands-free JPEG; None if the gate cannot run."""
        try:
            import cv2
            import numpy as np
        except ImportError:  # scanner extras not installed: the scan itself reports that
            return None
        frame = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return None
        try:
            absent = float(absent_ms) if absent_ms is not None else None
        except (TypeError, ValueError):
            absent = None
        try:
            return self.capture_gate.decide(frame, trigger=trigger, absent_ms=absent, force=force, enqueue=enqueue)
        except Exception as e:
            logger.warning(f"Capture gate failed: {e}")
            return None

    async def force_copy_scan(self):
        """Manual `+1 Force Copy [F]` override for stacked identical copies."""
        try:
            if scanner_service.scanner_manager.is_paused():
                scanner_service.scanner_manager.resume()

            data_url = await ui.run_javascript(
                f'captureSingleFrame(true, {self.scan_overlay_duration}, {self.rotation}, 1920, 1080, 0.94, true)'
            )
            metrics = data_url.get("metrics") if isinstance(data_url, dict) else None
            if metrics:
                data_url = data_url["image_b64"]
            if not data_url:
                ui.notify("Camera not active or ready", type='warning')
                return

            _, encoded = data_url.split(",", 1)
            content = base64.b64decode(encoded)
            options = self._build_scan_options(hands_free=True)
            def enqueue(reason):
                options["gate_reason"] = reason
                return scanner_service.scanner_manager.submit_frame_bytes(
                    content, options, label="Force Copy", filename=f"force_{uuid.uuid4().hex[:8]}.jpg",
                )

            decision, _ = await self._submit_camera(content, "force_copy", options, enqueue, force=True, metrics=metrics)
            if decision is None:
                ui.notify("Unable to confirm capture", type='warning')
                return
            if not decision.accepted:
                ui.notify("Queue full · Copy not queued", type='warning')
                return
            ui.run_javascript('consumeManualPlacement()')
            self.state_machine.force_copy()
            ui.run_javascript('triggerCapturePulse(); playScanChime("ok");')
            ui.notify("+1 Force Copy queued", type='positive', timeout=2000)
        except Exception as e:
            ui.notify(f"Force Copy failed: {e}", type='negative')

    async def trigger_live_scan(self):
        """Triggers a scan from the Live Tab using current settings (in-memory transport)."""
        try:
            # Ensure scanner is running (unpause if needed)
            if scanner_service.scanner_manager.is_paused():
                scanner_service.scanner_manager.resume()

            data_url = await ui.run_javascript(
                f'captureSingleFrame(true, {self.scan_overlay_duration}, {self.rotation}, 1920, 1080, 0.94, true)'
            )
            metrics = data_url.get("metrics") if isinstance(data_url, dict) else None
            if metrics:
                data_url = data_url["image_b64"]
            if not data_url:
                ui.notify("Camera not active or ready", type='warning')
                return

            _, encoded = data_url.split(",", 1)
            content = base64.b64decode(encoded)

            fname = f"scan_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"
            options = self._build_scan_options(hands_free=self.hands_free_enabled)

            def enqueue(reason):
                options["gate_reason"] = reason
                if reason == "unknown_retry":
                    options.update(placement_index=self.capture_gate.accepted,
                                   retry_review_id=self.capture_gate.retry_target, hybrid_thorough=True)
                elif self.hands_free_enabled:
                    options["placement_index"] = self.capture_gate.accepted + 1
                return scanner_service.scanner_manager.submit_frame_bytes(
                    content, options, label="Live Scan", filename=fname,
                )

            decision, request_id = await self._submit_camera(content, "manual", options, enqueue,
                                                              gated=self.hands_free_enabled, metrics=metrics)
            if self.hands_free_enabled:
                if decision is None or not decision.accepted:
                    reason = decision.reason if decision else "capture unavailable"
                    ui.notify(f"Not queued ({reason}) · Press F for another copy", type="warning")
                    return
                ui.run_javascript('consumeManualPlacement()')
            elif request_id is None:
                ui.notify("Queue full · Scan not queued", type="warning")
                return
            ui.notify("Captured to Queue", type='positive')
        except Exception as e:
            ui.notify(f"Capture failed: {e}", type='negative')

    def refresh_debug_ui(self):
        self.render_debug_results.refresh()
        self.render_debug_analysis.refresh()
        self.render_debug_pipeline_results.refresh()
        self.render_scan_queue.refresh()
        self.render_status_controls.refresh()

    async def handle_debug_upload(self, e: events.UploadEventArguments):
        self.latest_capture_src = None
        try:
            # Handle NiceGUI version differences
            file_obj = getattr(e, 'content', getattr(e, 'file', None))
            if not file_obj:
                raise ValueError("No file content found in event")

            content = await file_obj.read()
            self.lab_upload = (content, getattr(e, 'name', None) or getattr(file_obj, 'name', None) or "upload.jpg")
            self.lab_result = None
            self.render_lab_methods.refresh()

            # Extract filename safely
            filename = getattr(e, 'name', None)
            if not filename and hasattr(file_obj, 'name'):
                filename = file_obj.name
            if not filename:
                filename = "upload.jpg"

            options = {
                **self._hybrid_options(queued=True),
                "tracks": [self.selected_track],
                "preprocessing": self.preprocessing_mode,
                "art_match_yolo": self.art_match_yolo,
                "ambiguity_threshold": self.ambiguity_threshold,
                "save_warped_scan": self.save_warped_scan,
                "art_match_threshold": self.art_match_threshold,
                "rotation": 0 # Explicitly 0 for uploads
            }
            # Use dynamic import access
            scanner_service.scanner_manager.submit_scan(content, options, label="Image Upload", filename=filename)
            ui.notify(f"Queued: {filename}", type='positive')
        except Exception as err:
            ui.notify(f"Upload failed: {err}", type='negative')
        # refresh triggered by event

    async def handle_debug_capture(self):
        # refresh triggered by event
        try:
            # Ensure scanner is running (unpause if needed)
            if scanner_service.scanner_manager.is_paused():
                scanner_service.scanner_manager.resume()

            data_url = await ui.run_javascript('captureSingleFrame()')
            if not data_url:
                ui.notify("Camera not active or ready", type='warning')
                return

            # Decode raw capture
            header, encoded = data_url.split(",", 1)
            content = base64.b64decode(encoded)

            # Create rotated preview locally if needed
            if self.rotation != 0:
                try:
                    img = Image.open(io.BytesIO(content))
                    # Map User Rotation (CW) to PIL Transpose
                    if self.rotation == 90:
                        img = img.transpose(Image.ROTATE_270)
                    elif self.rotation == 180:
                        img = img.transpose(Image.ROTATE_180)
                    elif self.rotation == 270:
                        img = img.transpose(Image.ROTATE_90)

                    buffered = io.BytesIO()
                    img.save(buffered, format="JPEG")
                    rotated_b64 = base64.b64encode(buffered.getvalue()).decode('utf-8')
                    self.latest_capture_src = f"data:image/jpeg;base64,{rotated_b64}"
                except Exception as e:
                    logger.error(f"Failed to rotate preview: {e}")
                    self.latest_capture_src = data_url
            else:
                self.latest_capture_src = data_url

            # We want to show the capture immediately?
            # Yes, locally.
            self.refresh_debug_ui()

            options = {
                **self._hybrid_options(queued=True),
                "tracks": [self.selected_track],
                "preprocessing": self.preprocessing_mode,
                "art_match_yolo": self.art_match_yolo,
                "ambiguity_threshold": self.ambiguity_threshold,
                "save_warped_scan": self.save_warped_scan,
                "art_match_threshold": self.art_match_threshold,
                "rotation": self.rotation
            }
            fname = f"capture_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"
            # Use dynamic import access
            scanner_service.scanner_manager.submit_scan(content, options, label="Camera Capture", filename=fname)
            ui.notify("Capture queued", type='positive')

        except Exception as err:
            ui.notify(f"Capture failed: {err}", type='negative')

    @ui.refreshable
    def render_live_list(self):
        start = (self.col_state['collection_page'] - 1) * self.col_state['collection_page_size']
        end = min(start + self.col_state['collection_page_size'], len(self.col_state['collection_filtered']))
        items = self.col_state['collection_filtered'][start:end]

        url_map = {}
        for item in items:
            if item.image_url: url_map[item.image_id] = item.image_url
        if url_map:
            asyncio.create_task(image_manager.download_batch(url_map, concurrency=5))

        if not items:
            ui.label('No recent scans found.').classes('text-gray-500 italic w-full text-center mt-10')
            return

        with ui.grid(columns='repeat(auto-fill, minmax(110px, 1fr))').classes('w-full gap-2 p-2').props('id="scan-list"'):
            for item in items:
                img_src = f"/images/{item.image_id}.jpg" if image_manager.image_exists(item.image_id) else item.image_url

                cond_short = CONDITION_ABBREVIATIONS.get(item.condition, item.condition[:2].upper())

                with ui.card().classes('p-0 cursor-pointer hover:scale-105 transition-transform border border-accent w-full aspect-[2/3] select-none') \
                        .on('click', lambda i=item: self.open_single_view_collection(i)) \
                        .on('contextmenu.prevent', lambda i=item: self.reduce_collection_card_qty(i)):

                    with ui.element('div').classes('relative w-full h-full'):
                         ui.image(img_src).classes('w-full h-full object-cover')

                         lang_code = item.language.strip().upper()
                         country_code = LANGUAGE_COUNTRY_MAP.get(lang_code)
                         if country_code:
                             ui.element('img').props(f'src="https://flagcdn.com/h24/{country_code}.png" alt="{lang_code}"').classes('absolute top-[1px] left-[1px] h-4 w-6 shadow-black drop-shadow-md rounded bg-black/30')
                         else:
                             ui.label(lang_code).classes('absolute top-[1px] left-[1px] text-xs font-bold shadow-black drop-shadow-md bg-black/30 rounded px-1')

                         ui.label(f"{item.quantity}").classes('absolute top-1 right-1 bg-accent text-dark font-bold px-2 rounded-full text-xs shadow-md')

                         with ui.column().classes('absolute bottom-0 left-0 bg-black/80 text-white text-[9px] px-1 gap-0 w-full'):
                             ui.label(item.api_card.name).classes('text-[9px] font-bold text-white leading-none truncate w-full')
                             with ui.row().classes('w-full justify-between items-center'):
                                 with ui.row().classes('gap-1'):
                                     ui.label(cond_short).classes('font-bold text-yellow-500')
                                     if item.first_edition:
                                         ui.label('1st').classes('font-bold text-orange-400')
                                 ui.label(item.set_code).classes('font-mono')
                             with ui.row().classes('w-full justify-between items-center gap-1'):
                                 ui.label(item.rarity).classes('text-[8px] text-gray-300 truncate flex-shrink')
                                 ui.label(item.storage_location or "None").classes('text-[8px] text-gray-400 font-mono truncate flex-shrink text-right')

                    self._setup_card_tooltip(item.api_card, specific_image_id=item.image_id)

    @ui.refreshable
    def render_debug_results(self):
        if self.debug_loading:
            ui.spinner(size='lg')
            return

        preview_src = self.latest_capture_src or self.debug_report.get('captured_image_url') or self.debug_report.get('input_image_url')
        if preview_src:
            ui.label("Latest Capture:").classes('font-bold mt-2 text-lg')
            ui.image(preview_src).classes('w-full h-auto border rounded shadow-md')
        elif scanner_service.scanner_manager.is_processing:
             ui.spinner()

    @ui.refreshable
    def render_debug_analysis(self):
        if self.debug_report.get('warped_image_url'):
            ui.label("Perspective Warp:").classes('font-bold text-lg')
            ui.image(self.debug_report['warped_image_url']).classes('w-full h-auto border rounded mb-2')
        else:
            ui.label("Waiting for input...").classes('text-gray-500 italic')

        if self.debug_report.get('roi_viz_url'):
            ui.label("Regions of Interest:").classes('font-bold text-lg')
            ui.image(self.debug_report['roi_viz_url']).classes('w-full h-auto border rounded mb-2')

        art_match = self.debug_report.get('art_match_yolo')
        if art_match:
             ui.separator().classes('my-2')
             ui.label("Art Match (YOLO):").classes('font-bold text-lg text-purple-400')
             with ui.row().classes('items-center gap-2'):
                 ui.label(f"{art_match.get('filename')}").classes('font-bold')
                 ui.badge(f"{art_match.get('score', 0):.3f}", color='purple')

             if art_match.get('image_url'):
                 ui.image(art_match['image_url']).classes('w-full h-auto border rounded border-purple-500 mb-2')

    @ui.refreshable
    def render_debug_pipeline_results(self):
        # Match Candidates (Moved to Top)
        candidates = self.debug_report.get('match_candidates', [])

        # Header Stats
        with ui.row().classes('w-full items-center justify-between mb-2'):
            ui.label("3. OCR & Match Results").classes('text-2xl font-bold text-secondary')

            # Show Detected Features prominently
            with ui.row().classes('gap-4'):
                # 1st Edition Status
                is_first_ed = self.debug_report.get('first_edition', False)
                color = 'green' if is_first_ed else 'gray'
                ui.badge(f"1st Ed: {'YES' if is_first_ed else 'NO'}", color=color).classes('text-sm')

                # Visual Rarity
                vis_rarity = self.debug_report.get('visual_rarity', 'Unknown')
                ui.badge(f"Visual: {vis_rarity}", color='blue').classes('text-sm')

                # Card Type
                card_type = self.debug_report.get('card_type')
                if card_type:
                    color = 'purple' if 'TRAP' in card_type.upper() else 'green'
                    ui.badge(f"Type: {card_type}", color=color).classes('text-sm')

        if candidates:
            with ui.card().classes('w-full bg-gray-900 border border-gray-600 p-2 mb-4'):
                ui.label("Match Candidates (Top 10)").classes('font-bold text-lg mb-2')

                # Header
                with ui.grid(columns=5).classes('w-full gap-2 border-b border-gray-600 pb-1 mb-1'):
                    ui.label("Name").classes('font-bold text-xs text-gray-400 col-span-2')
                    ui.label("Set").classes('font-bold text-xs text-gray-400')
                    ui.label("Rarity").classes('font-bold text-xs text-gray-400')
                    ui.label("Score").classes('font-bold text-xs text-gray-400 text-right')

                # Rows
                for c in candidates:
                    with ui.grid(columns=5).classes('w-full gap-2 items-center hover:bg-gray-800 p-1 rounded'):
                        ui.label(c.get('name', '')).classes('text-xs break-all leading-tight col-span-2')
                        ui.label(c.get('set_code', '')).classes('text-xs font-mono text-green-300')
                        ui.label(c.get('rarity', '')).classes('text-xs truncate text-blue-300')
                        ui.label(f"{c.get('score', 0):.1f}").classes('text-xs font-mono text-yellow-400 text-right')
        else:
            ui.label("No Match Candidates Found").classes('text-gray-500 italic mb-4')

        # 4 Collapsable Zones
        def render_zone(title, key):
            data = self.debug_report.get(key)
            # Use persistent state for expansion
            is_open = self.expansion_states.get(key, False) # Default closed to reduce clutter
            with ui.expansion(title, icon='visibility', value=is_open, on_value_change=lambda e: self.expansion_states.__setitem__(key, e.value)).classes('w-full bg-gray-800 border border-gray-600 mb-2'):
                if data:
                    with ui.column().classes('p-2 w-full'):
                        ui.label(f"Set ID: {data.get('set_id', 'N/A')}").classes('font-bold text-green-400')
                        if data.get('card_passcode'):
                             ui.label(f"ID: {data.get('card_passcode')}").classes('font-bold text-yellow-400')
                        if data.get('card_name'):
                             ui.label(f"Name: {data.get('card_name')}").classes('font-bold text-blue-400')
                        ui.label(f"Conf: {data.get('set_id_conf', 0):.1f}%").classes('text-sm')
                        ui.label(f"Lang: {data.get('language', 'N/A')}").classes('text-sm')
                        ui.separator().classes('bg-gray-600 my-1')
                        ui.label("Raw Text:").classes('text-xs text-gray-400')
                        ui.label(data.get('raw_text', '')).classes('font-mono text-xs break-all bg-black p-1 rounded')
                else:
                    ui.label("No Data").classes('italic text-gray-500 p-2')

        render_zone("Track 1: EasyOCR (Full Frame)", "t1_full")
        render_zone("Track 1: EasyOCR (Cropped)", "t1_crop")
        render_zone("Track 2: DocTR (Full Frame)", "t2_full")
        render_zone("Track 2: DocTR (Cropped)", "t2_crop")

        ui.separator().classes('my-4')

        ui.label("Execution Log:").classes('font-bold text-lg')
        logs = self.debug_report.get('logs', [])
        with ui.scroll_area().classes('h-48 border border-gray-600 p-2 bg-black rounded font-mono text-xs text-green-500'):
            for log in logs:
                ui.label(log)

    @ui.refreshable
    def render_scan_queue(self):
        # Use dynamic import access
        queue_items = scanner_service.scanner_manager.get_queue_snapshot()

        with ui.card().classes('w-full border border-gray-600 rounded p-0'):
             with ui.row().classes('w-full bg-gray-800 p-2 items-center'):
                 ui.icon('list', color='secondary')
                 ui.label(f"Scan Queue ({len(queue_items)})").classes('font-bold')

             if not queue_items:
                 ui.label("Queue is empty.").classes('p-4 text-gray-500 italic')
             else:
                 with ui.column().classes('w-full gap-1 p-2'):
                     for item in queue_items:
                         with ui.row().classes('w-full items-center justify-between bg-gray-800 p-2 rounded border border-gray-700'):
                             with ui.column().classes('gap-0'):
                                 ui.label(item.get('filename') or item.get('type')).classes('text-sm font-bold')
                                 ui.label(time.strftime("%H:%M:%S", time.localtime(item['timestamp']))).classes('text-xs text-gray-400')
                             ui.button(icon='delete', color='negative',
                                       on_click=lambda rid=item["id"]: self.delete_queue_item(rid)).props('flat size=sm')

    def delete_queue_item(self, request_id):
        if not scanner_service.scanner_manager.remove_scan_request(request_id):
            ui.notify("Scan already started or removed.", type="warning")
        self.render_scan_queue.refresh()

    @ui.refreshable
    def render_status_controls(self):
        # Use dynamic import access
        mgr = scanner_service.scanner_manager
        status = mgr.get_status()
        is_paused = mgr.is_paused()

        with ui.row().classes('w-full items-center justify-between bg-gray-800 p-2 rounded border border-gray-700'):
            with ui.row().classes('items-center gap-2'):
                if status == "Processing...":
                    ui.spinner(size='sm')
                elif is_paused:
                    ui.icon('pause_circle', color='warning').classes('text-xl')
                else:
                    ui.icon('play_circle', color='positive').classes('text-xl')

                label_text = status
                if is_paused and status == "Stopped":
                     label_text = "Ready to Start"
                elif is_paused:
                     label_text = "Paused"

                # Transient states
                if not is_paused and status == "Paused":
                    label_text = "Resuming..."
                elif is_paused and status not in ["Paused", "Stopped"]:
                    label_text = "Pausing..."

                with ui.column().classes('gap-0'):
                    ui.label(f"Status: {label_text}").classes('font-bold')
                    ui.label(f"Mgr: {getattr(mgr, 'instance_id', 'N/A')}").classes('text-[10px] text-gray-600')
                    # Access current_step safely from debug_report (it's a dict now in UI context)
                    current_step = self.debug_report.get('current_step', 'Idle')
                    if mgr.is_processing:
                        ui.label(f"{current_step}").classes('text-xs text-blue-400')

            # Controls
            if is_paused:
                 ui.button('Start Processing', icon='play_arrow', color='positive', on_click=self.toggle_pause).props('size=sm')
            else:
                 ui.button('Pause', icon='pause', color='warning', on_click=self.toggle_pause).props('size=sm')

    def toggle_pause(self):
        scanner_service.scanner_manager.toggle_pause()
        self.render_status_controls.refresh()

    def render_debug_lab(self):
        with ui.grid().classes('grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6 w-full'):

            # --- CARD 1: CONTROLS & INPUT ---
            with ui.card().classes('w-full p-4 flex flex-col gap-4 shadow-lg bg-gray-900 border border-gray-700'):
                ui.label("1. Configuration & Input").classes('text-2xl font-bold text-secondary')
                self.render_status_controls()

                # Configuration Section
                ui.label("Scanner Configuration").classes('font-bold text-lg mt-2')

                # Preprocessing Toggle
                ui.label("Preprocessing Strategy:").classes('font-bold text-gray-300 text-sm')
                with ui.row():
                    ui.radio(['classic', 'classic_white_bg', 'yolo', 'yolo26'], value=self.preprocessing_mode,
                            on_change=lambda e: (setattr(self, 'preprocessing_mode', e.value), self.save_settings())).props('inline')

                def configure_hybrid(key, value):
                    setattr(self, key, value)
                    if self.hybrid_scan:
                        vision.warm()
                    self.save_settings()

                ui.switch("Hybrid recognition", value=self.hybrid_scan,
                          on_change=lambda e: configure_hybrid("hybrid_scan", e.value))
                ui.switch("Thorough live scans · also run conventional OCR and artwork checks",
                          value=self.hybrid_thorough,
                          on_change=lambda e: configure_hybrid("hybrid_thorough", e.value))
                ui.switch("Send unresolved frames to local Qwen for this page",
                          value=self.hybrid_qwen,
                          on_change=lambda e: setattr(self, "hybrid_qwen", e.value))
                ui.label("Hybrid uses Apple Vision on macOS and falls back to the selected OCR engine. "
                         "Uploads always use thorough mode. Optional Qwen receives camera images and "
                         "catalog suggestions at 127.0.0.1:18093.").classes("text-sm text-gray-300")

                # Rotation
                ui.label("Camera Rotation:").classes('font-bold text-gray-300 text-sm')
                with ui.row():
                    ui.toggle({0: '0°', 90: '90°', 180: '180°', 270: '270°'}, value=self.rotation,
                            on_change=lambda e: (setattr(self, 'rotation', e.value), self.save_settings(), ui.run_javascript(f'setRotation({e.value})'))).props('toggle-color=accent')

                # Art Match
                with ui.row().classes('items-center justify-between w-full'):
                    ui.label("Art Style Match (YOLO):").classes('font-bold text-gray-300 text-sm')
                    with ui.row().classes('items-center gap-2'):
                         ui.button('Index Images', icon='refresh', on_click=lambda: scanner_service.scanner_manager.rebuild_art_index(force=True)).props('dense color=purple').tooltip("Rebuild Art Index from data/images")
                         ui.switch(value=self.art_match_yolo,
                                  on_change=lambda e: (setattr(self, 'art_match_yolo', e.value), self.save_settings())).props('color=purple')

                # Tracks Selector (Radio)
                ui.label("Active Track:").classes('font-bold text-gray-300 text-sm')
                ui.radio(['easyocr', 'doctr'], value=self.selected_track,
                        on_change=lambda e: (setattr(self, 'selected_track', e.value), self.save_settings())).props('inline')

                # Ambiguity Threshold
                ui.label("Ambiguity Threshold:").classes('font-bold text-gray-300 text-sm')
                ui.number(value=self.ambiguity_threshold, min=0, max=100, step=1.0,
                         on_change=lambda e: (setattr(self, 'ambiguity_threshold', e.value), self.save_settings())).classes('w-full')

                # Art Match Threshold
                ui.label("Art Match Threshold:").classes('font-bold text-gray-300 text-sm')
                ui.number(value=self.art_match_threshold, min=0, max=1.0, step=0.01,
                         on_change=lambda e: (setattr(self, 'art_match_threshold', e.value), self.save_settings())).classes('w-full')

                # Save Warped Scan
                ui.switch("Save Warped Scans", value=self.save_warped_scan,
                          on_change=lambda e: (setattr(self, 'save_warped_scan', e.value), self.save_settings())).props('color=secondary').classes('w-full')

                # Save Raw Scan
                ui.switch("Save Raw Scans", value=self.save_raw_scan,
                          on_change=lambda e: (setattr(self, 'save_raw_scan', e.value), self.save_settings())).props('color=secondary').classes('w-full')

                # Scan Overlay Duration
                ui.label("Scan Overlay Duration (ms):").classes('font-bold text-gray-300 text-sm')
                ui.number(value=self.scan_overlay_duration, min=0, max=5000, step=100,
                         on_change=lambda e: (setattr(self, 'scan_overlay_duration', e.value), self.save_settings())).classes('w-full')

                # Camera Preview
                ui.label("Camera Preview").classes('font-bold text-lg mt-4')
                with ui.element('div').classes('w-full aspect-video bg-black rounded relative overflow-hidden').style('container-type: size'):
                    ui.html('<video id="debug-video" autoplay playsinline muted style="width: 100%; height: 100%; object-fit: contain;"></video>', sanitize=False)

                # Controls
                with ui.row().classes('w-full gap-2'):
                    ui.button("Capture & Analyze", on_click=self.handle_debug_capture, icon='camera_alt').classes('flex-grow bg-accent text-black font-bold')

                ui.separator().classes('bg-gray-600')
                ui.upload(label="Upload Image", on_upload=self.handle_debug_upload, auto_upload=True).props('accept=.jpg,.png color=secondary').classes('w-full')

                self.render_scan_queue()
                self.render_debug_results()

            # --- CARD 2: VISUAL ---
            with ui.card().classes('w-full p-4 flex flex-col gap-4 shadow-lg bg-gray-900 border border-gray-700'):
                ui.label("2. Visual Analysis").classes('text-2xl font-bold text-secondary')
                self.render_debug_analysis()

            # --- CARD 3: RESULTS ---
            with ui.card().classes('w-full p-4 flex flex-col gap-4 shadow-lg bg-gray-900 border border-gray-700'):
                self.render_debug_pipeline_results()

        # --- CARD 4: METHODS, GATING, BENCHMARK, LABELLING (#626) ---
        with ui.card().classes('w-full p-4 flex flex-col gap-4 shadow-lg bg-gray-900 border border-gray-700 mt-6'):
            ui.label("4. Methods, capture gate & benchmark").classes('text-2xl font-bold text-secondary')
            self.render_lab_methods()
            ui.separator().classes('bg-gray-600')
            self.render_lab_settings()
            ui.separator().classes('bg-gray-600')
            self.render_lab_gate()
            ui.separator().classes('bg-gray-600')
            self.render_lab_benchmark()
            self._timers.append(ui.timer(1.0, lambda: self.render_lab_gate.refresh() if self.tabs.value == 'Debug Lab' else None))

        ui.run_javascript('initDebugStream()')
        ui.run_javascript(f'setRotation({self.rotation})')

    # ------------------------------------------------------------------ Debug Lab, card 4 (#626)
    async def lab_analyze(self):
        upload = getattr(self, 'lab_upload', None)
        if not upload:
            ui.notify("Upload an image first", type='warning')
            return
        from src.services.scanner import lab
        self.lab_busy = True
        self.render_lab_methods.refresh()
        try:
            self.lab_result = await asyncio.to_thread(lab.analyze, upload[0], self.lab_rotation)
        except Exception as err:
            self.lab_result = None
            ui.notify(f"Analysis failed: {err}", type='negative')
        self.lab_busy = False
        self.render_lab_methods.refresh()
        self.render_lab_settings.refresh()

    async def lab_save_label(self, value):
        upload = getattr(self, 'lab_upload', None)
        if not upload or not value:
            ui.notify("Upload an image and pick the correct card", type='warning')
            return
        from src.services.scanner import lab
        try:
            card_id = int(str(value).strip())
        except ValueError:
            card = ygo_service.lookup_by_normalized_name(str(value))
            card_id = card.id if card is not None else None
        if card_id is None or ygo_service.lookup_card_by_id_or_image(card_id) is None:
            ui.notify("Unknown card (use the card id or exact name)", type='warning')
            return
        content = upload[0]
        if self.lab_rotation in (90, 180, 270):
            from src.services import scan_api
            import cv2
            ok, buf = cv2.imencode('.jpg', scan_api._rotate(scan_api._decode(content), self.lab_rotation))
            content = buf.tobytes() if ok else content
        path = await asyncio.to_thread(lab.save_label, content, card_id)
        ui.notify(f"Labelled as {card_id}: {os.path.basename(path)}", type='positive')

    async def lab_run_benchmark(self):
        from src.services.scanner import lab
        self.lab_bench = {"running": True, "done": 0, "total": 0}
        self.render_lab_benchmark.refresh()

        def progress(done, total):
            self.lab_bench.update(done=done, total=total)
        try:
            summary = await asyncio.to_thread(lab.run_benchmark, self.lab_rotation, progress)
            self.lab_bench = {"running": False, **summary}
        except Exception as err:
            self.lab_bench = {"running": False, "error": str(err)}
        self.render_lab_benchmark.refresh()

    @ui.refreshable
    def render_lab_methods(self):
        if not hasattr(self, 'lab_rotation'):
            self.lab_rotation = self.rotation
        with ui.row().classes('items-center gap-4 w-full'):
            name = (getattr(self, 'lab_upload', None) or (None, 'no upload yet'))[1]
            ui.label(f"Image: {name}").classes('text-gray-300')
            ui.toggle({0: '0°', 180: '180°'}, value=self.lab_rotation if self.lab_rotation in (0, 180) else 0,
                      on_change=lambda e: setattr(self, 'lab_rotation', e.value)).props('dense toggle-color=accent')
            ui.button("Compare methods", icon='compare', on_click=self.lab_analyze).props('color=secondary')
            label_in = ui.input("Correct card (id or exact name)").props('dense dark').classes('w-64')
            ui.button("Save as labelled frame", icon='label',
                      on_click=lambda: self.lab_save_label(label_in.value)).props('flat color=accent')
        art = scanner_service.scanner_manager.art_index_status()
        catalog = len(getattr(ygo_service, '_cards_cache', {}).get('en') or []) if isinstance(
            getattr(ygo_service, '_cards_cache', None), dict) else 0
        with ui.row().classes('items-center gap-2'):
            ui.label(f"Art references: {art['items']} images indexed"
                     + (f" for a catalog of {catalog} cards" if catalog else "")
                     + (" (building…)" if art['building'] else "")).classes('text-sm text-gray-300')
            if catalog and art['items'] < catalog:
                ui.label("Cards without a local image can only be found by OCR; Settings > Card images > "
                         "Download missing images adds them to the index.").classes('text-xs text-amber-400')
        if getattr(self, 'lab_busy', False):
            ui.spinner(size='lg')
            return
        res = getattr(self, 'lab_result', None)
        if not res:
            ui.label("Upload an image in card 1, then Compare methods.").classes('text-gray-500 italic')
            return
        steps = res["steps"]
        with ui.row().classes('w-full gap-3 items-start flex-wrap'):
            for key, title in (("quad", "Card quad" if steps.get("quad_found") else "No card quad"),
                               ("warped", "Warped"), ("warped_180", "Warped 180°"), ("art", "Art crop"),
                               ("set_roi", "Set-code region"), ("name_roi", "Name region")):
                if steps.get(key):
                    with ui.column().classes('gap-1'):
                        ui.label(title).classes('text-xs text-gray-400')
                        width = 'w-80' if key in ("quad", "set_roi", "name_roi") else 'w-44'
                        ui.image(steps[key]).classes(f'{width} border rounded').props('fit=contain')
        o = steps.get("ocr") or {}
        ui.label(f"OCR: set code {o.get('set_code') or '-'} · name {o.get('name') or '-'} · "
                 f"passcode {o.get('passcode') or '-'}").classes('text-sm text-gray-300')
        fixes = steps.get("corrections") or []
        if fixes:
            labels = {"exact": "in catalog", "corrected": "corrected (only real look-alike)",
                      "ambiguous": "ambiguous: review", "unknown": "not in catalog",
                      "numeric_zero": "O/0 numeric review"}
            ui.label("OCR confusion check (5/S, 1/I/L, 0/O/D/Q, 8/B, 2/Z, 6/G, 7/T, E/F)").classes('text-sm font-bold text-gray-300')
            ui.table(columns=[{"name": k, "label": k, "field": k, "align": "left"}
                              for k in ("kind", "read", "result", "used", "real options")],
                     rows=[{"kind": f["kind"], "read": f["read"], "result": labels.get(f["status"], f["status"]),
                            "used": f["value"] or "-", "real options": ", ".join(f["options"]) or "-"}
                           for f in fixes], row_key="read").classes('w-full').props('dense dark')
        rows = []
        for m in res["methods"]:
            top = m["top"]
            rows.append({
                "method": m["method"],
                "top": " | ".join(f"{t['name']} ({t['card_id']})" + (f" {t['score']}" if t.get('score') is not None else "")
                                  for t in top) or "-",
                "confident": {True: "yes", False: "not sure", None: "-"}[m["confident"]],
                "ms": m.get("ms") or "",
                "detail": m.get("detail", ""),
            })
        ui.table(columns=[{"name": k, "label": k.title(), "field": k, "align": "left"}
                          for k in ("method", "top", "confident", "ms", "detail")],
                 rows=rows, row_key="method").classes('w-full').props('dense dark wrap-cells')
        d = res["decision"]
        ui.label(f"Decision: {d.get('name') or '-'} ({d.get('card_id') or '-'}) {d.get('set_code') or ''} · "
                 f"{'card confirmed' if d.get('card_confident') else 'not sure'} · "
                 f"{'auto-accept' if d.get('auto_accept') else 'review: ' + str(d.get('review_reason'))} · "
                 f"{res['total_ms']:.0f} ms").classes('font-bold')

    @ui.refreshable
    def render_lab_settings(self):
        """Art-verification and capture-gate thresholds; they apply until the app restarts."""
        ui.label("Thresholds (apply to all scans until restart)").classes('font-bold text-gray-300')
        verifier = scanner_service.scanner_manager.art_verifier() if scanner_service.scanner_manager.loaded_scanner else None
        gate = self.capture_gate.config
        with ui.row().classes('w-full gap-6 flex-wrap'):
            if verifier is not None:
                for attr, label, lo, hi, step in (("min_score", "Verify min score", 0.5, 0.95, 0.01),
                                                  ("min_margin", "Verify min margin", 0.0, 0.2, 0.005)):
                    with ui.column().classes('w-48 gap-0'):
                        ui.label(label).classes('text-xs text-gray-400')
                        ui.slider(min=lo, max=hi, step=step, value=getattr(verifier, attr),
                                  on_change=lambda e, a=attr: setattr(verifier, a, float(e.value))).props('label')
            else:
                ui.label("Verification thresholds appear once the scanner models are loaded.").classes('text-xs text-gray-500')
            for attr, label, lo, hi, step in (("min_sharpness", "Gate min sharpness", 0, 400, 5),
                                              ("dup_bits", "Duplicate pHash bits", 0, 24, 1),
                                              ("dup_ncc", "Duplicate NCC", 0.8, 1.0, 0.005),
                                              ("cooldown_s", "Cooldown s", 0, 10, 0.5),
                                              ("leave_ms", "Card gone ms", 0, 5000, 100)):
                with ui.column().classes('w-48 gap-0'):
                    ui.label(label).classes('text-xs text-gray-400')
                    ui.slider(min=lo, max=hi, step=step, value=getattr(gate, attr),
                              on_change=lambda e, a=attr: setattr(gate, a, type(getattr(gate, a))(e.value))).props('label')

    @ui.refreshable
    def render_lab_gate(self):
        gate = self.capture_gate
        ui.label(f"Capture gate: {gate.accepted} captured, {gate.rejected} rejected "
                 f"(hands-free frames this session)").classes('font-bold text-gray-300')
        traces = scanner_service.scanner_manager.recent_decisions()
        if traces:
            ui.label("Last worker decisions · memory only").classes("text-gray-300")
            ui.table(columns=[{"name": k, "label": k, "field": k} for k in traces[0]],
                     rows=traces, row_key="request").classes("w-full").props("dense dark")
        hist = list(gate.history)[-12:][::-1]
        if not hist:
            ui.label("No hands-free frames yet.").classes('text-gray-500 italic text-sm')
            return
        rows = [{"at": time.strftime('%H:%M:%S', time.localtime(d.at)), "result": "captured" if d.accepted else "skipped",
                 "reason": d.reason, "trigger": d.trigger, "sharpness": d.sharpness, "native": d.native_sharpness,
                 "light": d.luminance, "detail": d.detail, "phash_bits": d.distance,
                 "ncc": d.ncc, "absent_ms": d.absent_ms, "since_last_s": d.since_last_s} for d in hist]
        ui.table(columns=[{"name": k, "label": k, "field": k, "align": "left"} for k in rows[0]],
                 rows=rows, row_key="at").classes('w-full').props('dense dark')

    @ui.refreshable
    def render_lab_benchmark(self):
        from src.services.scanner import lab
        n = len(lab.labelled_frames())
        state = getattr(self, 'lab_bench', None) or {}
        with ui.row().classes('items-center gap-4'):
            ui.label(f"Benchmark: {n} labelled frames in data/scans/raw_images").classes('font-bold text-gray-300')
            ui.button("Run benchmark", icon='speed', on_click=self.lab_run_benchmark).props(
                'color=secondary' + (' disable' if state.get('running') or not n else ''))
        if state.get('running'):
            ui.label(f"Running… {state.get('done', 0)}/{state.get('total') or n}").classes('text-sm')
            ui.timer(1.0, self.render_lab_benchmark.refresh, once=True)
        elif state.get('error'):
            ui.label(f"Benchmark failed: {state['error']}").classes('text-negative')
        elif 'top1' in state:
            prec = state['confident_precision']
            ui.label(f"Settings: {state['frames']} frames at {state['resolution']}, rotation {state['rotation']}°, "
                     f"{state['references']} reference images indexed (same as `bench --live`)").classes('text-xs text-gray-400')
            ui.label(f"top-1 {state['top1']:.0%} · top-5 {state['top5']:.0%} · confident {state['confident']}/"
                     f"{state['frames']} ({'-' if prec is None else f'{prec:.0%}'} correct) · median "
                     f"{state['median_ms']:.0f} ms · failures exported to {state['export']}").classes('text-sm')
            rows = [{"file": f["file"], "label": f"{_lab_name(f['label'])} ({f['label']})",
                     "got": ", ".join(str(t) for t in f["top"][:3]) or "-",
                     "reason": f.get("review_reason") or f.get("error") or ""} for f in state.get("failures", [])]
            if rows:
                ui.table(columns=[{"name": k, "label": k, "field": k, "align": "left"} for k in rows[0]],
                         rows=rows, row_key="file").classes('w-full').props('dense dark')

    def toggle_track(self, track, enabled):
        # Deprecated logic in favor of single selection radio
        pass

def _lab_name(card_id) -> str:
    card = ygo_service.lookup_card_by_id_or_image(int(card_id)) if card_id is not None else None
    return card.name if card is not None else "?"


def scan_page():
    page = ScanPage()

    # Initialize event queue for this page instance
    page.event_queue = queue.Queue()
    page._timers = []

    def cleanup():
        # Unregister listener
        scanner_service.scanner_manager.unregister_listener(page.on_scanner_event)
        page.is_active = False
        page.capture_previews.close()
        for t in page._timers:
            t.cancel()

    ui.context.client.on_delete(cleanup)

    # Register listener
    scanner_service.scanner_manager.register_listener(page.on_scanner_event)

    # Ensure scanner service is running (idempotent)
    # Use dynamic import access
    scanner_service.scanner_manager.start()
    page.is_active = True

    # One page-owned timer survives idle gaps and concurrent submissions.
    # An idle tick only checks the queues. Page deletion cancels it after the reconnect window.
    page._timers.append(ui.timer(0.1, page.event_consumer))

    if not SCANNER_AVAILABLE:
        ui.label("Scanner dependencies not found.").classes('text-red-500 text-xl font-bold')
        return

    ui.add_head_html(JS_CAMERA_CODE)
    ui.add_head_html(JS_IDLE_REDIRECT_CODE)

    # Bind browser hands-free capture & camera-error events
    ui.on('hands_free_frame', lambda e: page.handle_hands_free_frame(e.args))
    ui.on('hands_free_camera_error', lambda e: page.on_camera_error(e.args))

    def handle_tab_change(e):
        if e.value == 'Live Scan':
            ui.run_javascript('reattachScannerVideo()')
        elif e.value == page.review_tab_name:
            if page.review_panel is not None:
                page.review_panel.refresh()
        elif e.value == 'Debug Lab':
            page.debug_report = scanner_service.scanner_manager.get_debug_snapshot()
            page.refresh_debug_ui()
            ui.run_javascript('initDebugStream()')

        # Re-apply rotation on tab change to ensure video element has correct style
        ui.run_javascript(f'setRotation({page.rotation})')

    with ui.row().classes('w-full items-end justify-between q-mb-sm gap-2'):
        page_header('Scan Cards', 'Hands-free local webcam scanner · <150ms capture pulse · zero cloud uploads.')
        # Single responsive Review Queue CTA hook (desktop vs mobile — never duplicated at 390px)
        page.render_review_cta()

    with ui.tabs(on_change=handle_tab_change).classes('w-full') as tabs:
        live_tab = ui.tab('Live Scan')
        review_tab = ui.tab(page.review_tab_name)
        debug_tab = ui.tab('Debug Lab')
    page.tabs = tabs

    with ui.tab_panels(tabs, value=live_tab).classes('w-full h-full'):

        # --- TAB 1: LIVE SCAN ---
        with ui.tab_panel(live_tab).classes('p-0 gap-0'):
            # Top Header Bar
            page.render_header()

            # Main Content Area (Responsive Split)
            with ui.row().classes('w-full min-h-[calc(100vh-140px)] gap-0 flex-wrap lg:flex-nowrap'):

                # LEFT PANEL: Camera & Hands-Free HUD
                with ui.column().classes('w-full lg:w-1/2 h-full p-2 gap-2 bg-black'):

                    # Camera Controls
                    with ui.card().classes('w-full p-2 bg-gray-900 border border-gray-700'):
                        with ui.row().classes('w-full items-center gap-2'):
                             page.camera_select = ui.select(options={}, label='Camera').classes('flex-grow').props('dense options-dense')
                             page.start_btn = ui.button('Start', on_click=page.start_camera).props('icon=videocam dense').classes('w-auto px-4 scan-hud-btn')
                             page.stop_btn = ui.button('Stop', on_click=page.stop_camera).props('icon=videocam_off color=negative dense').classes('w-auto px-4 scan-hud-btn')
                             page.stop_btn.visible = False

                    # Hands-Free HUD Bar (State badge, Chime, Pause [Space], +1 Force Copy [F], Undo [Z])
                    page.render_hands_free_hud_bar()

                    from src.ui.components.field_preview import mount_field_preview
                    page.stop_field_preview = mount_field_preview(lambda: page.rotation)
                    from src.ui.components.field_recording import FieldRecorder
                    page.field_recorder = FieldRecorder(lambda: page.rotation)
                    if page.hybrid_scan:
                        vision.warm()
                    hybrid_label = ui.label().classes("text-sm text-purple-200")
                    art_label = ui.label().classes("text-sm text-amber-200")
                    ui.html('<div id="hf-timing-warning" role="status" class="text-amber-300"></div>', sanitize=False)
                    gate_label = ui.label().classes("text-sm text-gray-300")
                    backlog_label = ui.label().classes("text-sm text-amber-300")

                    def update_art_status():
                        gate = page.capture_gate
                        pending = max(0, gate.accepted - page._processed_captures)
                        label = (f"{gate.accepted} captured · {page._processed_captures} processed · "
                                 f"{pending} in progress or waiting · {gate.rejected} skipped attempts · "
                                 f"{page.pending_review_count} pending review")
                        depth, capacity = scanner_service.scanner_manager.capture_capacity()
                        if capacity and depth >= .75 * capacity:
                            backlog_label.set_text(f"Pause now. Camera queue {depth}/{capacity}. "
                                                   "New scans may be skipped when full.")
                        else:
                            backlog_label.set_text("Recognition backlog. Pause swapping and keep this tab open."
                                                   if pending >= 5 else "")
                        if gate.history:
                            last = gate.history[-1]
                            label += f" · {last.reason} · sharpness {last.sharpness} (native {last.native_sharpness})"
                        gate_label.set_text(label)
                        mode = "Thorough" if page.hybrid_thorough else "Live"
                        if page.hybrid_scan and vision.holding_placements:
                            reader = f"Accurate Vision warming (1–3 min) · hands-free queued {depth}/{capacity}"
                        else:
                            reader = vision.detail
                        model = f" · Local Qwen {qwen.status}" if page.hybrid_qwen else ""
                        hybrid_label.set_text(f"{mode} hybrid · {reader}{model}" if page.hybrid_scan else "Conventional recognition")
                        state = scanner_service.scanner_manager.art_index_status()
                        progress = state["progress"]
                        if state["building"]:
                            text = (f"Building art index · {state['items']:,} images available · "
                                    f"{progress['done']:,} of {progress['total']:,} updates processed")
                        elif state.get("partial"):
                            text = f"Partial art index · {state['items']:,} of {state['files']:,} images available"
                        elif state["ready"]:
                            text = f"Art index ready · {state['items']:,} images"
                        else:
                            text = "Art index unavailable"
                        art_label.set_text(text if page.art_match_yolo else "Art matching off")

                    update_art_status()
                    page._timers.append(ui.timer(2, update_art_status))

                    # Camera Feed + Reticle + Live Ack Toast
                    with ui.card().classes('w-full aspect-video p-0 overflow-hidden relative bg-black border border-gray-700 scan-hud-viewport').style('container-type: size'):
                        ui.html('<video id="scanner-video" autoplay playsinline muted style="width: 100%; height: 100%; object-fit: contain;"></video>', sanitize=False)
                        ui.html('<canvas id="overlay-canvas" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; pointer-events: none;"></canvas>', sanitize=False)
                        ui.html('<div id="scan-reticle" class="scan-reticle" aria-hidden="true"></div>', sanitize=False)
                        # Overlay Image for "Freeze Frame" effect
                        ui.html('<img id="scan-overlay" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; object-fit: contain; display: none; pointer-events: none; transition: opacity 0.2s ease-out;">', sanitize=False)
                        ui.html(
                            f'<div id="hud-ack-toast" class="scan-ack-toast" role="status" aria-live="polite">{page.last_ack_message}</div>',
                            sanitize=False,
                        )

                    # Manual Capture Fallback & Worker Status
                    with ui.row().classes('w-full items-center gap-2'):
                        ui.button('Capture & Scan', on_click=page.trigger_live_scan).props('icon=camera color=secondary size=md id=btn-live-scan').classes('flex-grow font-bold scan-hud-btn')
                    page.render_status_controls()

                # RIGHT PANEL: Live Session Stats & Recent Scans Gallery
                # #625: the row only has a min-height, so "h-full" resolves to nothing. The panel
                # stretches to the row instead, and the list box gets a floor and an absolutely
                # filled scroll area (a q-scroll-area has no height of its own: "h-full" made it 0px).
                with ui.column().classes('w-full lg:w-1/2 h-full self-stretch bg-dark border-l border-gray-800 flex flex-col overflow-hidden'):
                    with ui.column().classes('w-full p-2 border-b border-gray-800'):
                        page.render_session_stats()
                    page.render_recent_scans_header()

                    with ui.column().classes('w-full flex-grow min-h-[20rem] relative bg-black/20 overflow-hidden'):
                        with ui.scroll_area().classes('absolute inset-0').props('id="scan-recent-scroll"'):
                            page.render_live_list()

        # --- TAB 2: REVIEW QUEUE (Non-Blocking) ---
        with ui.tab_panel(review_tab).classes('p-0'):
            page.review_panel = UncertaintyReviewPanel(
                page.review_queue,
                on_resolve=page.on_review_resolved,
                on_undo_resolutions=page.on_review_undo_resolutions,
                on_queue_changed=page.on_review_queue_changed,
                panel_id='scan-uncertainty-review-panel',
            )
            page.review_panel.build()

        # --- TAB 3: DEBUG LAB ---
        with ui.tab_panel(debug_tab):
             page.render_debug_lab()

    # Build Filter Dialog
    page.build_filter_dialog()

    page._timers.append(ui.timer(1.0, page.init_cameras, once=True))
    page._timers.append(ui.timer(0.1, page.init_data, once=True))

    # Initialize from current state immediately
    page.debug_report = scanner_service.scanner_manager.get_debug_snapshot()
