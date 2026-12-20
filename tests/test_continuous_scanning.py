import asyncio
import base64
import json
import math
import os
import queue as pyqueue
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.models import ApiCard, Collection
from src.services.collection_editor import CollectionEditor
from src.services.scanner.manager import ScannerManager
from src.services.scanner.models import ScanRequest
from src.services.scanner.session_state import (
    CardReplacementStateMachine,
    FrameObservation,
    ScanSessionState,
    SessionSlotTracker,
    StateMachineConfig,
    SwapTrigger,
    atomic_save_json,
    hamming_distance_64,
    parse_dhash_hex,
)
from src.services.undo_service import UndoService


def _make_card_obs(
    *,
    card_present: bool = True,
    motion_mad: float = 1.0,
    centroid=(300.0, 400.0),
    bbox=(100.0, 100.0, 400.0, 580.0),
    angle_deg: float = 0.0,
    dhash: int = 0x0F0F0F0F0F0F0F0F,
    ncc_err=None,
    border_mad=None,
    hist_delta=None,
    glare_p95=None,
    edge_diff=None,
    signature=None,
    timestamp: float = 0.0,
) -> FrameObservation:
    return FrameObservation(
        card_present=card_present,
        timestamp=timestamp,
        motion_mad=motion_mad,
        centroid=centroid,
        bbox=bbox,
        angle_deg=angle_deg,
        dhash=dhash,
        ncc_err=ncc_err,
        border_mad=border_mad,
        hist_delta=hist_delta,
        glare_p95=glare_p95,
        edge_diff=edge_diff,
        signature=signature,
    )


def _settle_initial_card(sm: CardReplacementStateMachine, obs: FrameObservation):
    d1 = sm.process_frame(obs)
    assert not d1.should_capture
    assert d1.state == ScanSessionState.SETTLING
    d2 = sm.process_frame(obs)
    assert d2.should_capture
    assert d2.state == ScanSessionState.CAPTURE_READY
    assert d2.trigger == SwapTrigger.INITIAL_PRESENT
    return d2


def test_stationary_jitter_never_double_counts():
    sm = CardReplacementStateMachine()
    base = _make_card_obs()
    _settle_initial_card(sm, base)

    # 120 stationary frames with realistic camera noise / quantization jitter
    captures = 0
    for i in range(120):
        jitter_x = 300.0 + 3.0 * math.sin(i * 0.7)
        jitter_y = 400.0 + 2.5 * math.cos(i * 0.5)
        jitter_ang = 0.6 * math.sin(i * 0.3)
        # 2-bit dHash flicker (well below 10-bit different-card threshold)
        jitter_hash = base.dhash ^ (0x3 if i % 3 == 0 else 0x1)
        obs = _make_card_obs(
            motion_mad=1.5 + (i % 3) * 0.8,
            centroid=(jitter_x, jitter_y),
            bbox=(100.0, 100.0, 400.0 + (i % 5) - 2.0, 580.0 + (i % 5) - 2.0),
            angle_deg=jitter_ang,
            dhash=jitter_hash,
            ncc_err=0.02 + (i % 4) * 0.01,
            border_mad=2.5 + (i % 3),
            hist_delta=0.03 + (i % 3) * 0.01,
        )
        decision = sm.process_frame(obs)
        if decision.should_capture:
            captures += 1
        assert decision.state == ScanSessionState.LOCKED_STATIONARY

    assert captures == 0
    assert sm.total_captures == 1


def test_consecutive_identical_copy_via_absent_transition():
    sm = CardReplacementStateMachine()
    copy1 = _make_card_obs()
    _settle_initial_card(sm, copy1)

    # Card lifted -> 2 consecutive absent frames unlock the state machine
    d_abs1 = sm.process_frame(_make_card_obs(card_present=False))
    assert not d_abs1.should_capture
    assert d_abs1.state == ScanSessionState.ABSENT_DEBOUNCE

    d_abs2 = sm.process_frame(_make_card_obs(card_present=False))
    assert not d_abs2.should_capture
    assert d_abs2.state == ScanSessionState.IDLE

    # Identical physical copy placed in exact same pose & visual signature
    d_settle1 = sm.process_frame(copy1)
    assert not d_settle1.should_capture
    assert d_settle1.state == ScanSessionState.SETTLING

    d_cap2 = sm.process_frame(copy1)
    assert d_cap2.should_capture
    assert d_cap2.state == ScanSessionState.CAPTURE_READY
    assert d_cap2.trigger == SwapTrigger.PRESENT_AFTER_ABSENT
    assert sm.total_captures == 2


def test_consecutive_identical_copy_via_motion_burst_hand_occlusion():
    sm = CardReplacementStateMachine()
    copy1 = _make_card_obs()
    _settle_initial_card(sm, copy1)

    # Hand occlusion / fast swap motion burst (2 frames >= 14.0 MAD)
    d_m1 = sm.process_frame(_make_card_obs(motion_mad=18.5))
    assert not d_m1.should_capture
    assert d_m1.state == ScanSessionState.LOCKED_STATIONARY

    d_m2 = sm.process_frame(_make_card_obs(motion_mad=21.0))
    assert not d_m2.should_capture
    assert d_m2.state == ScanSessionState.SETTLING

    # Identical copy settles in exact same spot
    d_s1 = sm.process_frame(copy1)
    assert not d_s1.should_capture
    assert d_s1.state == ScanSessionState.SETTLING

    d_cap2 = sm.process_frame(copy1)
    assert d_cap2.should_capture
    assert d_cap2.trigger == SwapTrigger.MOTION_BURST
    assert sm.total_captures == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"centroid": (314.0, 400.0)},  # +14 px centroid shift
        {"angle_deg": 2.4},  # +2.4 deg rotation shift
        {"bbox": (100.0, 100.0, 430.0, 580.0)},  # +7.5% bbox width/aspect shift
    ],
)
def test_consecutive_identical_copy_via_drop_on_top_pose_shift(kwargs):
    sm = CardReplacementStateMachine()
    copy1 = _make_card_obs()
    _settle_initial_card(sm, copy1)

    # Fast stack drop on top of copy1 (NO empty mat, NO motion burst, identical dHash)
    copy2 = _make_card_obs(**kwargs)
    d1 = sm.process_frame(copy2)
    assert not d1.should_capture  # 2-frame debounce holds frame 1
    d2 = sm.process_frame(copy2)
    assert d2.should_capture
    assert d2.state == ScanSessionState.SWAP_DETECTED
    assert d2.trigger == SwapTrigger.POSE_SHIFT
    assert sm.total_captures == 2

    # Resting on copy2 does not triple-count
    for _ in range(10):
        assert not sm.process_frame(copy2).should_capture
    assert sm.total_captures == 2


def test_consecutive_identical_copy_via_normalized_centroid_shift():
    sm = CardReplacementStateMachine()
    copy1 = _make_card_obs(centroid=(0.50, 0.50), bbox=(0.2, 0.1, 0.5, 0.8))
    _settle_initial_card(sm, copy1)

    copy2 = _make_card_obs(centroid=(0.54, 0.50), bbox=(0.2, 0.1, 0.5, 0.8))
    assert not sm.process_frame(copy2).should_capture
    d2 = sm.process_frame(copy2)
    assert d2.should_capture
    assert d2.trigger == SwapTrigger.POSE_SHIFT


@pytest.mark.parametrize(
    "kwargs,expected_trigger",
    [
        ({"ncc_err": 0.11}, SwapTrigger.SUBTLE_VISUAL_SHIFT),
        ({"border_mad": 10.5}, SwapTrigger.SUBTLE_VISUAL_SHIFT),
        ({"hist_delta": 0.16}, SwapTrigger.SUBTLE_VISUAL_SHIFT),
        ({"glare_p95": 1.15, "edge_diff": 0.36}, SwapTrigger.SUBTLE_VISUAL_SHIFT),
        ({"dhash": 0x0F0F0F0F0F0F0F0F ^ 0xFFFF}, SwapTrigger.DIFFERENT_CARD_DHASH),
    ],
)
def test_consecutive_identical_copy_via_subtle_visual_pixel_shift(kwargs, expected_trigger):
    sm = CardReplacementStateMachine()
    copy1 = _make_card_obs()
    _settle_initial_card(sm, copy1)

    # Identical pose, no empty mat, no motion burst — caught by visual/illumination/pixel signature
    copy2 = _make_card_obs(**kwargs)
    assert not sm.process_frame(copy2).should_capture  # 2-frame debounce
    d2 = sm.process_frame(copy2)
    assert d2.should_capture
    assert d2.state == ScanSessionState.SWAP_DETECTED
    assert d2.trigger == expected_trigger
    assert sm.total_captures == 2


def test_subtle_visual_shift_via_signature_vector_ncc():
    sm = CardReplacementStateMachine()
    sig1 = (0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80)
    sig2 = (0.12, 0.35, 0.15, 0.55, 0.25, 0.65, 0.40, 0.75)
    copy1 = _make_card_obs(signature=sig1)
    _settle_initial_card(sm, copy1)

    copy2 = _make_card_obs(signature=sig2)
    assert not sm.process_frame(copy2).should_capture
    d2 = sm.process_frame(copy2)
    assert d2.should_capture
    assert d2.trigger == SwapTrigger.SUBTLE_VISUAL_SHIFT


def test_single_frame_flicker_does_not_trigger_false_double_scan():
    sm = CardReplacementStateMachine()
    base = _make_card_obs()
    _settle_initial_card(sm, base)

    # 1. Single-frame absent flicker
    d_abs = sm.process_frame(_make_card_obs(card_present=False))
    assert not d_abs.should_capture
    assert d_abs.state == ScanSessionState.ABSENT_DEBOUNCE
    d_back = sm.process_frame(base)
    assert not d_back.should_capture
    assert d_back.state == ScanSessionState.LOCKED_STATIONARY

    # 2. Single-frame pose quantization spike
    assert not sm.process_frame(_make_card_obs(centroid=(315.0, 400.0))).should_capture
    assert not sm.process_frame(base).should_capture

    # 3. Single-frame motion / lighting flash spike
    assert not sm.process_frame(_make_card_obs(motion_mad=22.0)).should_capture
    assert not sm.process_frame(base).should_capture

    # 4. Single-frame NCC/border spike
    assert not sm.process_frame(_make_card_obs(ncc_err=0.25, border_mad=15.0)).should_capture
    assert not sm.process_frame(base).should_capture

    assert sm.total_captures == 1


def test_force_copy_override_increments_and_stays_locked():
    sm = CardReplacementStateMachine()
    base = _make_card_obs()
    _settle_initial_card(sm, base)

    d_force = sm.force_copy(base)
    assert d_force.should_capture
    assert d_force.state == ScanSessionState.CAPTURE_READY
    assert d_force.trigger == SwapTrigger.FORCE_COPY
    assert sm.force_copy_count == 1
    assert sm.total_captures == 2

    # Subsequent stationary frames must not double-count
    for _ in range(10):
        assert not sm.process_frame(base).should_capture
    assert sm.total_captures == 2


def test_dhash_helpers():
    h1 = parse_dhash_hex("0f0f0f0f0f0f0f0f")
    h2 = parse_dhash_hex("0f0f0f0f0f0f0f00")
    assert hamming_distance_64(h1, h2) == 4
    assert parse_dhash_hex("not-hex") is None
    assert parse_dhash_hex(None) is None


def test_submit_frame_bytes_zero_disk_churn(tmp_path):
    queue_dir = tmp_path / "queue"
    debug_dir = tmp_path / "debug"
    temp_dir = tmp_path / "temp"
    queue_dir.mkdir()
    debug_dir.mkdir()
    temp_dir.mkdir()

    # Instantiate ScannerManager without touching real repo directories
    with patch("os.makedirs"):
        mgr = ScannerManager.__new__(ScannerManager)
        mgr.running = False
        mgr.scanner = None
        mgr.scan_queue = []
        import threading, queue as pyqueue
        mgr.queue_lock = threading.Lock()
        mgr.lookup_queue = pyqueue.Queue()
        mgr.result_queue = pyqueue.Queue()
        mgr.notification_queue = pyqueue.Queue()
        mgr.listeners = []
        mgr.listeners_lock = threading.Lock()
        mgr.debug_state = None
        mgr.debug_dir = str(debug_dir)
        mgr.queue_dir = str(queue_dir)
        mgr.temp_dir = str(temp_dir)

    fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
    req_id = mgr.submit_frame_bytes(fake_jpeg, {"rotation": 0, "save_raw_scan": False}, label="Hands-Free")

    assert req_id is not None
    assert len(mgr.scan_queue) == 1
    req = mgr.scan_queue[0]
    assert isinstance(req, ScanRequest)
    assert req.filepath is None
    assert req.image_bytes == fake_jpeg

    # Zero files written to scans/queue/
    assert os.listdir(queue_dir) == []

    # Queue snapshot must be JSON-serializable and exclude binary image_bytes
    dumped = req.model_dump()
    assert "image_bytes" not in dumped
    assert json.dumps(dumped)

    # Empty bytes are rejected cleanly
    assert mgr.submit_frame_bytes(b"", {}) is None
    assert len(mgr.scan_queue) == 1

    # Verify _decode_task_frame uses cv2.imdecode on in-memory bytes (works in lightweight CI too)
    fake_cv2 = MagicMock()
    fake_cv2.IMREAD_COLOR = 1
    fake_cv2.imdecode.return_value = "decoded-frame"
    fake_np = MagicMock()
    fake_buf = MagicMock()
    fake_buf.size = len(fake_jpeg)
    fake_np.frombuffer.return_value = fake_buf
    fake_np.uint8 = "uint8"

    with patch("src.services.scanner.manager.cv2", fake_cv2), patch("src.services.scanner.manager.np", fake_np):
        decoded = mgr._decode_task_frame(req)
        assert decoded == "decoded-frame"
        fake_cv2.imdecode.assert_called_once()
        fake_cv2.imread.assert_not_called()


def test_session_recovery_undo_and_500_card_burst_integrity(tmp_path):
    """Proves 520-card burst counting integrity, atomic staging persistence, slot tracking, and undo."""
    sm = CardReplacementStateMachine()
    slots = SessionSlotTracker(enabled=True, page=1, slot=1, slots_per_page=9)
    session_col = Collection(name="Recent Scans")
    api_card = ApiCard(id=14558127, name="Ash Blossom & Joyous Spring", type="Effect Monster", frameType="effect", desc="Handtrap")

    total_cards = 520
    current_cx = 300.0
    last_change_record = None

    for idx in range(total_cards):
        if idx == 0:
            # Initial card placement
            obs = _make_card_obs(centroid=(current_cx, 400.0))
            sm.process_frame(obs)
            dec = sm.process_frame(obs)
        elif idx % 3 == 1:
            # Signal 1A: Empty mat swap
            sm.process_frame(_make_card_obs(card_present=False))
            sm.process_frame(_make_card_obs(card_present=False))
            obs = _make_card_obs(centroid=(current_cx, 400.0))
            sm.process_frame(obs)
            dec = sm.process_frame(obs)
        elif idx % 3 == 2:
            # Signal 1B: Hand-occlusion motion burst + settle
            sm.process_frame(_make_card_obs(motion_mad=19.0, centroid=(current_cx, 400.0)))
            sm.process_frame(_make_card_obs(motion_mad=20.0, centroid=(current_cx, 400.0)))
            obs = _make_card_obs(centroid=(current_cx, 400.0))
            sm.process_frame(obs)
            dec = sm.process_frame(obs)
        else:
            # Signal 2: Drop-on-top pose shift (no empty mat, no motion burst)
            current_cx = 320.0 if current_cx < 310.0 else 300.0
            obs = _make_card_obs(centroid=(current_cx, 400.0))
            assert not sm.process_frame(obs).should_capture
            dec = sm.process_frame(obs)

        assert dec.should_capture, f"Expected capture on card #{idx}"

        # Add 3 stationary jitter frames after every card — must never double-count
        for j in range(3):
            assert not sm.process_frame(_make_card_obs(centroid=(current_cx + j * 0.5, 400.0))).should_capture

        added = CollectionEditor.apply_change(
            collection=session_col,
            api_card=api_card,
            set_code="RA01-EN008",
            rarity="Prismatic Secret Rare",
            language="EN",
            quantity=1,
            condition="Near Mint",
            first_edition=True,
            image_id=14558127,
            mode="ADD",
            storage_location="Trade Binder",
        )
        assert added
        slots.advance()
        last_change_record = {
            "type": "single",
            "action": "ADD",
            "quantity": 1,
            "card_data": {
                "card_id": 14558127,
                "name": api_card.name,
                "set_code": "RA01-EN008",
                "rarity": "Prismatic Secret Rare",
                "language": "EN",
                "condition": "Near Mint",
                "first_edition": True,
                "image_id": 14558127,
                "storage_location": "Trade Binder",
            },
        }

    assert sm.total_captures == total_cards
    # 520 advances from P1·S1 with 9 slots/page -> page 1 + 520//9 = 58, slot 1 + 520%9 = 8
    assert slots.label() == "P58·S8"

    # Atomic crash-safe staging save + reload in tmp_path (zero writes to real data/)
    staging_file = tmp_path / "scans_temp.json"
    atomic_save_json(str(staging_file), session_col.model_dump(mode="json"))
    assert staging_file.exists()
    # No stray temp files left behind
    assert [f for f in os.listdir(tmp_path) if f.startswith(".openyugi-tmp-")] == []

    reloaded = Collection(**json.loads(staging_file.read_text(encoding="utf-8")))
    assert reloaded.cards[0].variants[0].entries[0].quantity == total_cards

    # Undo last card + rewind slot
    UndoService.apply_inverse(reloaded, last_change_record)
    slots.rewind()
    assert reloaded.cards[0].variants[0].entries[0].quantity == total_cards - 1
    assert slots.label() == "P58·S7"


def test_scan_hud_and_idle_redirect_contracts():
    from src.ui.scan import JS_CAMERA_CODE, JS_IDLE_REDIRECT_CODE

    # Idle redirect suspended while hands-free scanning is active
    assert "window.handsFreeActive" in JS_IDLE_REDIRECT_CODE
    assert "idleTime = 0" in JS_IDLE_REDIRECT_CODE

    # Fast 720p / 0.82q capture + instant pulse + optional Web Audio chime + WCAG/a11y
    assert "1280" in JS_CAMERA_CODE and "720" in JS_CAMERA_CODE and "0.82" in JS_CAMERA_CODE
    assert "playScanChime" in JS_CAMERA_CODE
    assert "triggerCapturePulse" in JS_CAMERA_CODE
    assert "prefers-reduced-motion" in JS_CAMERA_CODE
    assert ":focus-visible" in JS_CAMERA_CODE
    assert "scan-hide-mobile" in JS_CAMERA_CODE and "scan-show-mobile" in JS_CAMERA_CODE
    assert "role" in JS_CAMERA_CODE and "aria-live" in JS_CAMERA_CODE
    # R1-04: Mobile touch targets >= 44px
    assert "min-height: 44px" in JS_CAMERA_CODE
    assert "min-width: 44px" in JS_CAMERA_CODE
    # R1-01: Browser loop mirrors unified disruption counter
    assert "_hfDisruptionCount" in JS_CAMERA_CODE


@pytest.mark.parametrize(
    "sequence",
    [
        # [motion, absent, settled_identical, settled_identical]
        [
            _make_card_obs(card_present=True, motion_mad=20.0),
            _make_card_obs(card_present=False, motion_mad=4.0),
            _make_card_obs(),
            _make_card_obs(),
        ],
        # [present+motion, absent+motion, present+motion, settled_identical, settled_identical]
        [
            _make_card_obs(card_present=True, motion_mad=20.0),
            _make_card_obs(card_present=False, motion_mad=18.0),
            _make_card_obs(card_present=True, motion_mad=16.0),
            _make_card_obs(),
            _make_card_obs(),
        ],
        # [absent+motion, present+motion, settled_identical, settled_identical]
        [
            _make_card_obs(card_present=False, motion_mad=22.0),
            _make_card_obs(card_present=True, motion_mad=19.0),
            _make_card_obs(),
            _make_card_obs(),
        ],
    ],
)
def test_r1_01_interleaved_motion_and_absent_hand_swap_unlocks_reliably(sequence):
    sm = CardReplacementStateMachine()
    base = _make_card_obs()
    _settle_initial_card(sm, base)

    captures = 0
    for obs in sequence:
        dec = sm.process_frame(obs)
        if dec.should_capture:
            captures += 1

    assert captures == 1
    assert sm.total_captures == 2
    assert sm.state == ScanSessionState.LOCKED_STATIONARY


def test_r1_02_async_atomic_save_and_slot_persistence(tmp_path):
    from src.ui.scan import ScanPage

    saved_ui_state = {}

    async def _fake_io_bound(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    page = ScanPage.__new__(ScanPage)
    page.recent_collection = Collection(name="Recent Scans")
    page.temp_scans_path = str(tmp_path / "scans_temp.json")
    page.slot_tracker = SessionSlotTracker(enabled=True, page=1, slot=1, slots_per_page=9)
    page.state_machine = CardReplacementStateMachine()
    page.pending_review_count = 0
    page.default_condition = "Near Mint"
    page.default_first_ed = False
    page.default_storage = "Trade Binder"
    page.save_warped_scan = False
    page.save_raw_scan = False
    page.load_data = AsyncMock()
    page._ensure_global_variant_exists = AsyncMock()
    page.render_session_stats = MagicMock()

    io_bound_spy = AsyncMock(side_effect=_fake_io_bound)

    def _capture_ui_state(patch_dict):
        saved_ui_state.update(patch_dict)

    api_card = ApiCard(id=14558127, name="Ash Blossom", type="Effect Monster", frameType="effect", desc="")
    with patch("src.ui.scan.run.io_bound", io_bound_spy), \
         patch("src.ui.scan.persistence.save_ui_state", side_effect=_capture_ui_state), \
         patch("src.ui.scan.ygo_service.get_card", return_value=api_card), \
         patch("src.ui.scan.changelog_manager.log_change"), \
         patch("src.ui.scan.ui.notify"):
        asyncio.run(page.on_card_confirmed({
            "card_id": 14558127,
            "name": "Ash Blossom",
            "set_code": "RA01-EN008",
            "rarity": "Secret Rare",
            "language": "EN",
            "first_edition": False,
        }))

    # atomic_save_json was dispatched through run.io_bound (non-blocking)
    called_fns = [call.args[0] for call in io_bound_spy.call_args_list]
    assert atomic_save_json in called_fns
    assert (tmp_path / "scans_temp.json").exists()

    # Slot advanced to P1·S2 and was persisted to ui_state for crash/reload recovery
    assert saved_ui_state["scan_slot_page"] == 1
    assert saved_ui_state["scan_slot_num"] == 2

    reloaded_slots = SessionSlotTracker(
        enabled=bool(saved_ui_state.get("scan_auto_slot", False)),
        page=int(saved_ui_state.get("scan_slot_page", 1)),
        slot=int(saved_ui_state.get("scan_slot_num", 1)),
    )
    assert reloaded_slots.label() == "P1·S2"


def test_r1_03_hands_free_zero_raw_disk_churn_and_state_machine_sync(tmp_path):
    from src.ui.scan import ScanPage

    queue_dir = tmp_path / "queue"
    temp_dir = tmp_path / "temp"
    queue_dir.mkdir()
    temp_dir.mkdir()

    mgr = ScannerManager.__new__(ScannerManager)
    mgr.running = False
    mgr.paused = False
    mgr.scanner = None
    mgr.scan_queue = []
    mgr.max_queue_size = 128
    mgr.queue_lock = threading.Lock()
    mgr.lookup_queue = pyqueue.Queue()
    mgr.result_queue = pyqueue.Queue()
    mgr.notification_queue = pyqueue.Queue()
    mgr.listeners = []
    mgr.listeners_lock = threading.Lock()
    mgr.debug_state = None
    mgr.queue_dir = str(queue_dir)
    mgr.temp_dir = str(temp_dir)

    page = ScanPage.__new__(ScanPage)
    page.hands_free_paused = False
    page.state_machine = CardReplacementStateMachine()
    page.hud_state = "Waiting"
    page.selected_track = "doctr"
    page.preprocessing_mode = "classic"
    page.art_match_yolo = True
    page.ambiguity_threshold = 10.0
    page.save_warped_scan = False
    page.save_raw_scan = True  # Even when global debug raw-save is True, hands-free defaults to False!
    page.art_match_threshold = 0.42
    page.rotation = 0
    page._timers = []

    # This transport test bypasses image decoding. The real JPEG gate is tested below.
    from types import SimpleNamespace
    def accept_frame(content, trigger, absent, enqueue):
        accepted = enqueue("new_card")
        return SimpleNamespace(accepted=accepted, reason="new_card" if accepted else "queue_full")
    page._gate_frame = accept_frame

    fake_jpeg_b64 = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0TEST\xff\xd9").decode("ascii")
    payload = {
        "image_b64": fake_jpeg_b64,
        "trigger": "present_after_absent",
        "metrics": {
            "card_present": True,
            "motion_mad": 1.2,
            "centroid": [0.5, 0.5],
            "bbox": [0.2, 0.1, 0.5, 0.8],
            "dhash_hex": "0f0f0f0f0f0f0f0f",
            "border_mad": 1.0,
            "hist_delta": 0.02,
        },
    }

    with patch("src.ui.scan.scanner_service.scanner_manager", mgr), patch("src.ui.scan.ui.run_javascript") as hud:
        asyncio.run(page.handle_hands_free_frame(payload))
        assert "triggerCapturePulse" in hud.call_args.args[0]
        asyncio.run(page.handle_hands_free_frame(dict(payload, previous_b64=fake_jpeg_b64)))
        prior = base64.b64encode(b"prior").decode("ascii")
        asyncio.run(page.handle_hands_free_frame(dict(payload, previous_b64=prior)))
        first, duplicate, burst = mgr.scan_queue
        assert first.frames_bytes is None and duplicate.frames_bytes is None
        assert burst.frames_bytes == [b"prior", first.image_bytes]
        assert burst.image_bytes == first.image_bytes
        mgr.max_queue_size = 3
        asyncio.run(page.handle_hands_free_frame(payload))
        assert "Queue full" in hud.call_args.args[0]
        assert "triggerCapturePulse" not in hud.call_args.args[0]

    # Python state machine stays 100% synced across all 3 browser captures
    assert page.state_machine.total_captures == 3
    assert page.state_machine.state == ScanSessionState.LOCKED_STATIONARY
    assert len(mgr.scan_queue) == 3
    # Every hands-free task has save_raw_scan=False and zero files written to queue_dir/temp_dir
    assert all(req.options.get("save_raw_scan") is False for req in mgr.scan_queue)
    assert os.listdir(queue_dir) == []
    assert os.listdir(temp_dir) == []


def test_queue_rejection_and_refocus_retry_real_jpeg():
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    from src.services.scanner.capture_gate import CaptureGate
    from src.ui.scan import ScanPage

    page = ScanPage.__new__(ScanPage)
    page.hands_free_paused = False
    page.stack_mode = True
    page.capture_gate = CaptureGate()
    page.state_machine = CardReplacementStateMachine()
    page._build_scan_options = lambda **kwargs: {}
    mgr = ScannerManager()
    mgr.max_queue_size = 1
    mgr.paused = False
    assert mgr.submit_frame_bytes(b"occupied", {})

    def send(frame, attempt, boosted=False):
        jpeg = cv2.imencode(".jpg", frame)[1]
        asyncio.run(page.handle_hands_free_frame({
            "image_b64": base64.b64encode(jpeg).decode(),
            "trigger": "settled_after_motion", "attempt": attempt,
            "metrics": {"boosted": boosted},
        }))

    sharp = np.random.default_rng(42).integers(0, 256, (320, 480, 3), dtype=np.uint8)
    with patch("src.ui.scan.scanner_service.scanner_manager", mgr), patch("src.ui.scan.ui.run_javascript") as hud:
        send(np.zeros_like(sharp), 123)
        assert 'retryHandsFreeCapture(123, "Out of focus")' in hud.call_args.args[0]
        send(sharp, 124)
        assert 'retryHandsFreeCapture(124, "Queue full")' in hud.call_args.args[0]
        assert page.capture_gate.accepted == page.state_machine.total_captures == 0
        mgr.scan_queue.pop()
        send(sharp, 125)
        assert "triggerCapturePulse" in hud.call_args.args[0]
        assert page.capture_gate.accepted == page.state_machine.total_captures == 1
        assert len(mgr.scan_queue) == 1
        assert mgr.scan_queue[0].options["gate_reason"] == "new_card"
        assert page.capture_gate.history[-1].trigger == "settled_after_motion"
        mgr.scan_queue.clear()
        page.capture_gate.config.cooldown_s = 0
        # A delayed/replayed event cannot enqueue another placement.
        send(np.flip(sharp, axis=1), 125)
        send(np.flip(sharp, axis=1), 124)
        assert not mgr.scan_queue
        send(np.flip(sharp, axis=1), 126, boosted=True)
        assert len(mgr.scan_queue) == 1
        assert mgr.scan_queue[0].options["gate_reason"] == "dim_review"
        assert "Dim capture queued for review" in hud.call_args.args[0]


@pytest.mark.parametrize("hybrid_verified", [False, True])
def test_r1_05_default_first_ed_and_start_camera_null_device_id(tmp_path, hybrid_verified):
    from src.ui.scan import ScanPage

    async def _fake_io_bound(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    page = ScanPage.__new__(ScanPage)
    page.recent_collection = Collection(name="Recent Scans")
    page.temp_scans_path = str(tmp_path / "scans_temp.json")
    page.slot_tracker = SessionSlotTracker(enabled=False)
    page.state_machine = CardReplacementStateMachine()
    page.default_condition = "Near Mint"
    page.default_first_ed = True  # User checked "1st Ed" default
    page.default_storage = None
    page.save_warped_scan = False
    page.save_raw_scan = False
    page.hands_free_enabled = True
    page.hands_free_paused = False
    page.chime_enabled = True
    page.rotation = 0
    page.camera_select = MagicMock(value=None)
    page.start_btn = MagicMock()
    page.stop_btn = MagicMock()
    page.load_data = AsyncMock()
    page._ensure_global_variant_exists = AsyncMock()
    page.render_session_stats = MagicMock()
    page.render_hands_free_hud_bar = MagicMock()

    api_card = ApiCard(id=46986414, name="Dark Magician", type="Normal Monster", frameType="normal", desc="")
    with patch("src.ui.scan.run.io_bound", AsyncMock(side_effect=_fake_io_bound)), \
         patch("src.ui.scan.persistence.save_ui_state"), \
         patch("src.ui.scan.ygo_service.get_card", return_value=api_card), \
         patch("src.ui.scan.changelog_manager.log_change"), \
         patch("src.ui.scan.ui.notify"):
        asyncio.run(page.on_card_confirmed({
            "card_id": 46986414,
            "name": "Dark Magician",
            "set_code": "LOB-EN005",
            "rarity": "Ultra Rare",
            "language": "EN",
            "first_edition": False,
            "hybrid_verified": hybrid_verified,
        }))

    assert page.recent_collection.cards[0].variants[0].entries[0].first_edition is (not hybrid_verified)

    # Verify start_camera passes JS null (never "None") when device_id is None
    js_calls = []

    def _fake_run_js(code, *args, **kwargs):
        js_calls.append(code)
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(True)
        return fut

    fake_mgr = MagicMock()
    fake_mgr.is_paused.return_value = False
    with patch("src.ui.scan.ui.run_javascript", side_effect=_fake_run_js), \
         patch("src.ui.scan.scanner_service.scanner_manager", fake_mgr):
        asyncio.run(page.start_camera())

    assert any("startCamera(null)" in c for c in js_calls)
    assert all('startCamera("None")' not in c for c in js_calls)


def test_r1_06_submit_frame_bytes_bounded_backpressure(tmp_path):
    mgr = ScannerManager.__new__(ScannerManager)
    mgr.running = False
    mgr.scanner = None
    mgr.scan_queue = []
    mgr.max_queue_size = 3
    mgr.queue_lock = threading.Lock()
    mgr.lookup_queue = pyqueue.Queue()
    mgr.result_queue = pyqueue.Queue()
    mgr.notification_queue = pyqueue.Queue()
    mgr.listeners = []
    mgr.listeners_lock = threading.Lock()
    mgr.debug_state = None
    mgr.queue_dir = str(tmp_path)

    payload = b"\xff\xd8\xff\xe0FRAME\xff\xd9"
    ids = [mgr.submit_frame_bytes(payload, {}) for _ in range(4)]

    assert all(i is not None for i in ids[:3])
    assert ids[3] is None
    assert len(mgr.scan_queue) == 3
    notif = mgr.get_latest_notification()
    assert notif is not None and notif[0] == "warning"


def test_manual_and_force_copy_share_hands_free_placement():
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    from src.services.scanner.capture_gate import CaptureGate
    from src.ui.scan import ScanPage

    page = ScanPage.__new__(ScanPage)
    page.hands_free_enabled = True
    page.hands_free_paused = False
    page.capture_gate = CaptureGate()
    page.capture_gate.config.cooldown_s = 0
    page.state_machine = CardReplacementStateMachine()
    page._build_scan_options = lambda **kwargs: {}
    page.scan_overlay_duration = 0
    page.rotation = 0
    mgr = ScannerManager()
    mgr.paused = False
    mgr.max_queue_size = 1
    frame = np.random.default_rng(42).integers(0, 256, (320, 480, 3), dtype=np.uint8)
    data = "data:image/jpeg;base64," + base64.b64encode(cv2.imencode(".jpg", frame)[1]).decode()

    def javascript(code):
        if code.startswith("captureSingleFrame("):
            return asyncio.sleep(0, result=data)

    with patch("src.ui.scan.scanner_service.scanner_manager", mgr), \
         patch("src.ui.scan.ui.run_javascript", side_effect=javascript) as browser, \
         patch("src.ui.scan.ui.notify"):
        asyncio.run(page.trigger_live_scan())
        assert len(mgr.scan_queue) == 1
        assert browser.call_args.args[0] == "consumeManualPlacement()"
        browser.reset_mock()
        asyncio.run(page.force_copy_scan())
        assert page.capture_gate.accepted == 1
        assert not any("consumeManualPlacement" in c.args[0] for c in browser.call_args_list)
        mgr.scan_queue.clear()
        asyncio.run(page.handle_hands_free_frame(dict(image_b64=data, attempt=100)))
        asyncio.run(page.trigger_live_scan())
        asyncio.run(page.handle_hands_free_frame(dict(image_b64="YmFkCg==", attempt=101)))
        assert len(mgr.scan_queue) == 0
        asyncio.run(page.force_copy_scan())
        assert page.capture_gate.accepted == 2 and len(mgr.scan_queue) == 1
        assert any("consumeManualPlacement" in c.args[0] for c in browser.call_args_list)


def test_page_consumes_final_result_after_idle_and_reviews_repeat():
    from src.services.review_queue import ReviewQueueService
    from src.services.scanner.models import ScanResult
    from src.ui.scan import ScanPage

    manager = ScannerManager()
    page = ScanPage.__new__(ScanPage)
    page.event_queue = pyqueue.Queue()
    page.tabs = MagicMock(value="Live Scan")
    page.capture_previews = MagicMock(page_id="test")
    page._processed_captures = 0
    page.review_queue = ReviewQueueService(storage_path=None)
    page.on_card_confirmed = AsyncMock()
    page.on_review_queue_changed = MagicMock()
    page.refresh_debug_ui = MagicMock()

    async def immediate(fn):
        return fn()

    async def run():
        for i in range(2):
            if i:
                manager.result_queue.put(ScanResult(
                    from_placement=True, hybrid={"signals": ["Camera frame"]}, review_reason="capture_error"))
                await page.event_consumer()
            # Camera continues sampling even when no work remains.
            await page.event_consumer()
            manager.result_queue.put(ScanResult(
                from_placement=True, card_id=42, name="Test", set_code="TEST-EN001",
                rarity="Common", auto_accept=True, overall_confidence=1.0,
                candidates=[dict(card_id=42, set_code="TEST-EN001", rarity="Common", score=100)],
            ))
            await page.event_consumer()
            assert manager.result_queue.empty()

    with patch("src.ui.scan.scanner_service.scanner_manager", manager), \
         patch("src.ui.scan.run.io_bound", immediate), patch("src.ui.scan.ui.notify") as notify:
        asyncio.run(run())
        assert not any(call.kwargs.get("type") == "negative" for call in notify.call_args_list)
    page.on_card_confirmed.assert_awaited_once()
    page.refresh_debug_ui.assert_not_called()
    assert page._processed_captures == 3
    assert page.review_queue.pending_count() == 2
    assert not page.review_queue.batch_accept_above_threshold(0)


def test_lookup_and_result_routing_across_tabs_and_page_deletion():
    from src.services.scanner.models import ScanResult
    from src.services.scanner.previews import CapturePreviews

    from src.services.review_queue import ReviewQueueService

    first, second = CapturePreviews(), CapturePreviews()
    manager = ScannerManager()
    manager.invoke_fallback_recognizer = AsyncMock()
    for page, card in [(first, 1), (second, 2), (first, 3)]:
        result = ScanResult(card_id=card, preview_page=page.page_id, auto_accept=True, hybrid_verified=True,
                            overall_confidence=1.0, set_code="TEST-EN001", rarity="Common",
                            candidates=[dict(card_id=card, set_code="TEST-EN001", rarity="Common", confidence=1.0)])
        manager.lookup_queue.put(dict(precomputed_result=result, preview_page=page.page_id))

    asyncio.run(manager.process_pending_lookups(second.page_id))
    assert manager.get_latest_result(first.page_id) is None
    assert manager.get_latest_result(second.page_id)["card_id"] == 2
    asyncio.run(manager.process_pending_lookups(first.page_id))
    assert manager.get_latest_result(second.page_id) is None
    assert manager.get_latest_result(first.page_id)["card_id"] == 1
    first.close()
    asyncio.run(manager.process_pending_lookups(second.page_id))
    recovered = manager.get_latest_result(second.page_id)
    assert recovered["card_id"] == 3 and not recovered["auto_accept"]
    queue = ReviewQueueService(storage_path=None)
    item = queue.enqueue_scan_result(recovered)
    assert not item.set_code and not queue.batch_accept_above_threshold(0)
    assert manager.is_idle()
