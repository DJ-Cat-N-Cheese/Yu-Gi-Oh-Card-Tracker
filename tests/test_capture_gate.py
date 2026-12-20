"""Hands-free capture gate (#626): one capture per card placement on simulated frame sequences."""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.services.scanner.capture_gate import CaptureGate  # noqa: E402


def _scene(seed):
    """A 1280x720 desk frame with a textured card in the reticle."""
    rng = np.random.default_rng(seed)
    frame = np.full((720, 1280, 3), 235, np.uint8)
    card = cv2.resize(rng.integers(0, 255, (14, 10, 3), dtype=np.uint8), (420, 600), interpolation=cv2.INTER_CUBIC)
    frame[60:660, 430:850] = card
    return frame


def _jitter(frame, kind, seed):
    rng = np.random.default_rng(seed)
    h, w = frame.shape[:2]
    if kind == "refocus":
        return cv2.GaussianBlur(frame, (0, 0), 0.8)
    if kind == "exposure":
        return cv2.convertScaleAbs(frame, alpha=float(rng.uniform(0.85, 1.15)), beta=float(rng.uniform(-10, 10)))
    if kind == "shift":
        m = np.float32([[1, 0, rng.uniform(-6, 6)], [0, 1, rng.uniform(-4, 4)]])
        return cv2.warpAffine(frame, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
    if kind == "blurred":
        return cv2.GaussianBlur(frame, (0, 0), 6)
    return frame


def _placement(gate, frame, t, absent_ms=1500.0, n=12):
    """The browser proposes a frame every 0.5 s while the card lies still."""
    before = gate.accepted
    kinds = ["none", "refocus", "exposure", "shift"]
    for k in range(n):
        f = frame if k == 0 else _jitter(frame, kinds[k % 4], k)
        gate.decide(f, trigger="initial_present" if k == 0 else "settled",
                    absent_ms=absent_ms if k == 0 else 0.0, now=t + 0.5 * k)
    return gate.accepted - before, t + 0.5 * n + 1.0


def test_one_capture_per_placement_despite_refocus_and_exposure():
    gate, t = CaptureGate(), 0.0
    counts = []
    for seed in range(5):
        c, t = _placement(gate, _scene(seed), t)
        counts.append(c)
    assert counts == [1, 1, 1, 1, 1]


def test_new_card_swapped_without_lifting_is_captured():
    gate = CaptureGate()
    c1, t = _placement(gate, _scene(1), 0.0)
    c2, _ = _placement(gate, _scene(2), t, absent_ms=0.0)  # swapped onto a stack, never left
    assert (c1, c2) == (1, 1)


def test_same_card_needs_to_leave_or_force_copy():
    gate = CaptureGate()
    card = _scene(7)
    c1, t = _placement(gate, card, 0.0)
    c2, t = _placement(gate, _jitter(card, "exposure", 3), t, absent_ms=100.0)  # flicker, not a removal
    c3, t = _placement(gate, card, t, absent_ms=1500.0)  # lifted and placed again
    assert (c1, c2, c3) == (1, 0, 1)
    assert gate.decide(card, trigger="force_copy", force=True, now=t).reason == "forced_copy"


def test_blurry_frames_and_cooldown():
    gate = CaptureGate()
    assert gate.decide(_jitter(_scene(3), "blurred", 0), now=0.0).reason == "blurry"
    assert gate.decide(_scene(3), now=0.1).accepted
    d = gate.decide(_scene(4), now=0.5)
    assert d.reason == "cooldown" and not d.accepted
    assert gate.decide(_scene(4), now=3.0).reason == "new_card"


def test_stack_mode_needs_motion_change_and_cooldown():
    gate = CaptureGate()
    card = _scene(7)
    moved = np.roll(card, 2, axis=1)
    assert gate.decide(card, now=0).accepted
    assert gate.decide(moved, now=.5, trigger="settled_after_motion").reason == "cooldown"
    assert gate.decide(card, now=3, trigger="settled_after_motion").reason == "duplicate"
    assert gate.decide(moved, now=3.5, trigger="settled_after_motion").reason == "duplicate"
    other = cv2.warpAffine(card, cv2.getRotationMatrix2D((640, 360), 3, 1), (1280, 720))
    assert gate.decide(other, now=4, trigger="settled_after_motion").reason == "duplicate"
    assert gate.decide(other, now=7, trigger="settled_after_motion").reason == "duplicate"


@pytest.mark.parametrize("trigger", ["settled_after_motion", "different_card_dhash", "initial_present"])
def test_one_per_placement_with_tilt_glare_hand_and_dark_jitter(trigger):
    rng = np.random.default_rng(42)
    card = _scene(42)
    gate = CaptureGate()
    assert gate.decide(card, now=0).accepted
    warp = cv2.getRotationMatrix2D((640, 360), 5, 1)
    warp[0, 2] += 40
    tilt = cv2.warpAffine(card, warp, (1280, 720), borderMode=cv2.BORDER_REPLICATE)
    dark = np.clip(tilt * .55 + rng.normal(0, 4, tilt.shape), 0, 255).astype(np.uint8)
    glare = cv2.circle(card.copy(), (640, 370), 115, (255, 255, 255), -1)
    hand = cv2.rectangle(card.copy(), (420, 120), (595, 410), (127, 131, 165), -1)
    for i, frame in enumerate((tilt, glare, hand, dark, card), 1):
        decision = gate.decide(frame, now=i * 1.5, trigger=trigger)
        assert decision.reason in {"duplicate", "blurry"}, (i, decision)
    assert gate.decide(_scene(1), now=9, trigger=trigger).accepted
    assert gate.decide(_scene(2), now=10.5, trigger=trigger).accepted
    assert gate.decide(_scene(2), now=12, absent_ms=1000).reason == "same_card_again"
    assert gate.accepted == 4


def _dim_text_frame():
    image = np.full((720, 1280, 3), 46, np.uint8)
    cv2.rectangle(image, (430, 60), (850, 660), (10, 10, 10), -1)
    for y in range(100, 640, 45):
        cv2.putText(image, "Vanity's Fiend", (450, y), cv2.FONT_HERSHEY_SIMPLEX, .9, (54, 54, 54), 2)
    return cv2.imdecode(cv2.imencode(".jpg", image, [1, 94])[1], cv2.IMREAD_COLOR)


def test_dim_card_keeps_structural_detail_and_original_placement():
    image = cv2.convertScaleAbs(_dim_text_frame(), alpha=.59)
    gate = CaptureGate()
    reasons = []
    first = gate.decide(image, now=0, enqueue=lambda why: reasons.append(why) or True)
    assert 35 < first.sharpness < 47 and first.native_sharpness > first.sharpness
    assert first.accepted and reasons == ["dim_review"] and first.detail > 6
    assert gate.decide(_dim_text_frame(), now=2).reason == "duplicate"
    assert gate.decide(cv2.convertScaleAbs(image, alpha=4), now=4).reason == "duplicate"


def test_reject_dim_blank_noise_and_blur_without_losing_next_placement():
    image = _dim_text_frame()
    blank = np.full_like(image, 30)
    noise = np.random.default_rng(42).integers(0, 60, image.shape, dtype=np.uint8)
    blur = cv2.GaussianBlur(image, (0, 0), 6)
    gate = CaptureGate()
    for frame in (blank, noise, blur):
        assert gate.decide(frame, now=0).reason == "blurry"
    assert gate.decide(image, now=1, enqueue=lambda _: False).reason == "queue_full"
    assert gate.decide(image, now=1.1).reason == "dim_review"


def test_one_second_swaps_and_passing_hand():
    gate = CaptureGate()
    for i in range(12):
        card = _scene(i)
        assert gate.decide(card, now=i).accepted
        covered = card.copy()
        covered[126:634, 386:686] = (68, 85, 136)
        assert not gate.decide(covered, now=i + .7, trigger="different_card_dhash").accepted
        assert not gate.decide(card, now=i + .9).accepted
    assert gate.accepted == 12


def test_shared_desk_strip_does_not_count_as_matching_art():
    rng = np.random.default_rng(42)
    desk = cv2.resize(rng.integers(50, 200, (90, 160, 3), dtype=np.uint8), (1280, 720))
    gate = CaptureGate()
    for i in range(10):
        frame = desk.copy()
        frame[128:593, 538:883] = cv2.resize(rng.integers(0, 255, (52, 48, 3), dtype=np.uint8), (345, 465))
        assert gate.decide(frame, now=i).accepted


def test_common_glare_and_desk_do_not_hide_a_replacement():
    rng = np.random.default_rng(42)

    def card():
        frame = np.full((720, 1280), 225, np.uint8)
        art = rng.integers(10, 200, (36, 28), np.uint8)
        frame[90:630, 410:870] = cv2.resize(art, (460, 540))
        cv2.rectangle(frame, (725, 200), (932, 410), 255, -1)  # fixed reflection
        cv2.rectangle(frame, (380, 484), (460, 603), 30, -1)
        return frame

    first, replacement = card(), card()
    gate = CaptureGate()
    assert gate.decide(first, now=0).accepted
    decision = gate.decide(replacement, now=1, trigger="different_card_dhash")
    assert decision.distance <= gate.config.dup_bits
    assert .75 <= decision.ncc < gate.config.dup_ncc
    assert decision.accepted and decision.reason == "possible_copy"
    assert gate.decide(replacement, now=2, trigger="settled_after_motion").reason == "duplicate"


def test_stack_mode_extends_review_to_near_hash_after_motion():
    from src.services.scanner.capture_gate import thumbnail

    first, second = (thumbnail(cv2.cvtColor(_scene(seed), cv2.COLOR_BGR2GRAY)) for seed in range(2))
    # Shared framing, distinct central texture. Supply a controlled near hash.
    assert .75 < (first * second).sum() < .95
    for trigger, reason in [("initial_present", "new_card"), ("settled_after_motion", "possible_copy")]:
        gate = CaptureGate()
        assert gate.decide_signature(100, 0, first, now=0).accepted
        result = gate.decide_signature(100, (1 << 14) - 1, second, trigger=trigger, now=1)
        assert result.accepted and result.reason == reason


def _lit_artwork(seed, angle=0):
    """A fixed vertical lamp reflection covers independently rotated art."""
    rng = np.random.default_rng(seed)
    art = cv2.resize(rng.integers(10, 180, (96, 120), dtype=np.uint8), (960, 640)).astype(np.float32)
    if angle:
        art = cv2.warpAffine(art, cv2.getRotationMatrix2D((480, 320), angle, 1), (960, 640))
    y, x = np.mgrid[:640, :960]
    reflection = 135 * np.exp(-((x - 430 - y * .1) / 104) ** 2)
    frame = np.full((720, 1280), 205, np.uint8)
    frame[40:680, 160:1120] = np.clip(art * .45 + reflection + 15, 0, 255)
    return frame


def test_stripe_of_glare_does_not_hide_new_art_or_requeue_a_turn():
    gate = CaptureGate()
    for seed in range(5):
        original = _lit_artwork(seed)
        first = gate.decide(original, now=seed * 3)
        assert first.accepted
        if seed:
            assert first.ncc > .95
            assert first.reason in {"possible_copy", "dim_possible_copy"}
        moved = _lit_artwork(seed, angle=13)
        assert gate.decide(moved, now=seed * 3 + 1).reason == "duplicate"
        assert gate.decide(original, now=seed * 3 + 2).reason == "duplicate"
    assert gate.accepted == 5


def test_replay_preserves_gate_order_absence_force_and_queue_rejection(tmp_path):
    import json
    from tools.scan_bench.replay_gate import replay

    attempts = []

    def attempt(seed, reason, accepted, **options):
        key = str(len(attempts))
        name = f"{key}-primary.jpg"
        assert cv2.imwrite(str(tmp_path / name), _scene(seed))
        row = dict(event="attempt", primary=name, attempt_id=key, gate_started=len(attempts),
                   reason=reason, queue_full=reason == "queue_full", accepted=accepted,
                   trigger="initial_present", force=False, rotation=90)
        attempts.append({**row, **options})

    attempt(0, "new_card", True)
    attempt(1, "queue_full", False)
    attempt(0, "duplicate", False)
    attempt(0, "same_card_again", True, absent_ms=1000)
    attempt(0, "forced_copy", True, trigger="force_copy", force=True)
    attempt(1, "manual", True, trigger="manual")
    attempt(1, "queue_full", False, trigger="manual", gate_reason="manual")
    attempt(0, "duplicate", False)
    events = [{"event": "start"}, *reversed(attempts), {"event": "end"}]
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    result = list(replay(tmp_path))
    assert [r["replayed"] for r in result] == [
        "new_card", "queue_full", "duplicate", "same_card_again", "forced_copy", None, None, "duplicate",
    ]


def test_matching_soft_retries_need_a_distinct_placement_and_force_review():
    gate = CaptureGate()
    first = np.array([1., 0.])
    replacement = np.array([.8, .6])
    h = (1 << 24) - 1
    assert gate.decide_signature(100, 0, first, now=0).accepted

    def propose(t, card=h, image=replacement):
        return gate.decide_signature(24, card, image, trigger="settled_after_motion",
                                     now=t, mean=100, detail=4)

    assert propose(1).reason == "blurry"
    assert propose(2).reason == "blurry"  # stale
    assert propose(2.2, h << 12).reason == "blurry"  # different proposal
    assert propose(2.4, h, first).reason == "blurry"  # same texture as accepted
    assert propose(2.6).reason == "blurry"
    assert propose(2.9).reason == "dim_review"
    assert gate.decide_signature(100, h, replacement, now=4).reason == "duplicate"
    assert gate.accepted == 2


@pytest.mark.parametrize("trigger", ["initial_present", "different_card_dhash", "manual"])
def test_soft_retry_requires_stack_motion(trigger):
    gate = CaptureGate()
    assert gate.decide_signature(100, 0, np.array([1., 0.]), now=0).accepted
    for t in (1, 1.25, 1.5):
        d = gate.decide_signature(24, (1 << 24) - 1, np.array([.8, .6]),
                                  trigger=trigger, now=t, mean=100, detail=4)
        assert d.reason == "blurry"


@pytest.mark.parametrize("rounding", [0., 1.5])
def test_pile_shift_needs_registered_texture_not_just_a_moving_border(rounding):
    from src.services.scanner.capture_gate import _matching_art, thumbnail

    rng = np.random.default_rng(42)
    previous = rng.integers(30, 230, (144, 144), dtype=np.uint8)
    pose = np.float32([[1, .1, -17], [-.1, 1, 48]])
    moved = cv2.warpAffine(previous, pose, (144, 144))
    # Only a thin band of landmarks survives the glare. A card with the
    # same frame on top of the same stack would share those features too.
    src = np.float32([[x, 65] for x in range(40, 100, 8)])
    descriptors = rng.integers(0, 256, (len(src), 32), dtype=np.uint8)
    first = src, descriptors
    second = src @ pose[:, :2].T + pose[:, 2] + rounding, descriptors
    assert _matching_art(thumbnail(previous), thumbnail(moved), first, second)
    replacement = rng.integers(30, 230, (144, 144), dtype=np.uint8)
    assert not _matching_art(thumbnail(previous), thumbnail(replacement), first, second)
