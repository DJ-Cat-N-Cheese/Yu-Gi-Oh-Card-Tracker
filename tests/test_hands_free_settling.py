"""Exercise the actual camera loop with synthetic 100 ms observations."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_transient_focus_peak_recovers_without_requeuing_stationary_card():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the browser loop test")
    source = (Path(__file__).resolve().parents[1] / "src/ui/scan.py").read_text(encoding="utf-8")
    loop = source[source.index("function _hammingHex64"):source.index("async function startCamera")]
    harness = """
const assert = require('node:assert/strict');
let tick, now = 3000, state;
const window = {handsFreeEnabled: true, scannerVideo: {readyState: 2}};
const warning = {};
const document = {getElementById: () => warning};
const setInterval = fn => { tick = fn; return 1; };
const clearInterval = () => {};
const performance = {now: () => now};
const events = [];
const emitEvent = (_, payload) => events.push(payload);
const updateHudDom = () => {};
const captureSingleFrame = async (...args) => {
    assert.deepEqual(args.slice(3, 6), [1920, 1080, 0.94]);
    return args[7] ? budget => { assert.equal(budget, 939996); return 'jpeg'; } : 'jpeg';
};
const _computeFrameMetrics = () => state;

async function observe(count, meanEdge, motionMad, contrast=meanEdge, hash='0123456789abcdef', luminance=80, texture=null) {
    state = {meanEdge, fineDetail: meanEdge, motionMad, luminance, texture, cardPresent: meanEdge >= 14, cx: .5, cy: .5,
             contrast, dhashHex: hash, borderSample: Array(64).fill(0), hist: Array(16).fill(0)};
    for (let i = 0; i < count; i++) {
        now += 100;
        await tick();
    }
}

(async () => {
    startHandsFreeLoop();
    await observe(40, 8, 0);    // flat background
    await observe(20, 72, 18);  // high-contrast motion
    await observe(3, 33, 0);    // still waiting for focus
    assert.equal(events.length, 0);
    await observe(30, 33, 0);
    assert.equal(events.length, 1);
    await observe(60, 33, 0);
    assert.equal(events.length, 1);
    await observe(13, 13, 0);   // sustained low light
    await observe(25, 24, 0);
    await observe(15, 5, 0, 40); // out of focus, but still high contrast
    await observe(25, 24, 0);
    await observe(1, 1, 0);
    setHandsFreeConfig(true, true, true, 0);
    setHandsFreeConfig(true, false, true, 0);
    await observe(1, 1, 0);
    await observe(25, 24, 0);
    assert.equal(events.length, 1);
    await observe(3, 80, 20);
    await observe(60, 25, 0);
    assert.equal(events.length, 2);
    assert.equal(events[1].trigger, 'settled_after_motion');
    await observe(10, 2, 0);
    await observe(5, 30, 0);
    assert.equal(events.length, 3);
    assert.ok(events[2].metrics.absent_ms >= 800);
    // A manual capture after a clear must consume the previous removal.
    await observe(11, 2, 0);
    await observe(1, 30, 0);
    consumeManualPlacement();
    await observe(4, 30, 0);
    assert.equal(events.length, 4);
    assert.equal(events[3].metrics.absent_ms, 0);
    retryHandsFreeCapture(events[3].attempt, 'Waiting');
    consumeManualPlacement();
    await observe(23, 30, 0);
    assert.equal(events.at(-1).metrics.absent_ms, 0);
    // Reject a late callback, then bound repeated rechecks for one stationary placement.
    retryHandsFreeCapture(events[3].attempt, 'Waiting');
    assert.equal(window._hfState, 'locked');
    const before = events.length;
    for (let i=0; i<6; i++) {
        retryHandsFreeCapture(events.at(-1).attempt, 'Queue full');
        await observe(22, 30, 0);
    }
    assert.equal(events.length, before + 3);
    startHandsFreeLoop();
    assert.equal(window._hfPeakEdge, 0);
    await observe(5, 30, 0);
    const first = events.at(-1);
    await observe(10, 30, 0);
    await observe(4, 30, 0, 30, 'fedcba9876543210');
    assert.equal(events.at(-1).trigger, 'different_card_dhash');
    assert.ok(events.at(-1).attempt-first.attempt <= 1500);
    assert.equal(events.at(-1).previous_b64, 'jpeg');
    const pending = events.at(-1);
    retryHandsFreeCapture(pending.attempt, 'Out of focus');
    await observe(12, 72, 18);
    await observe(5, 15, 0);
    assert.ok(events.at(-1).attempt - pending.attempt <= 1800);
    assert.equal(events.at(-1).trigger, 'initial_present');
    const count = events.length;
    await observe(18, 5, 0, 7, '0123456789abcdef', 25);
    await observe(25, 30, 0);
    assert.equal(events.length, count);
    // Single-frame jumps, even with no measurable motion.
    for (let i=0; i<12; i++) {
        await observe(10, 30, 0, 30, i%2 ? '0123456789abcdef' : 'fedcba9876543210');
        assert.equal(events.length, count+i+1);
    }
    const beforeStall = events.length;
    let next, cancelled;
    window.scannerVideo.requestVideoFrameCallback = fn => {next = fn; return 42;};
    window.scannerVideo.cancelVideoFrameCallback = id => cancelled = id;
    startHandsFreeLoop();
    document.hidden = true;
    for (let i=1; i<=5; i++) {
        window.scannerVideo.currentTime = i;
        now += 1000;
        await next();
    }
    assert.ok(warning.textContent.includes('visible'));
    document.hidden = false;
    await observe(60, 30, 0);
    assert.ok(warning.textContent.includes('visible')); // frozen video in foreground
    assert.equal(events.length, beforeStall);
    async function fresh() {
        window.scannerVideo.currentTime++;
        now += 75;
        await next();
        await tick(); // same frame via watchdog
    }
    await fresh(); await fresh();
    setHandsFreeConfig(true, true, true, 0);
    setHandsFreeConfig(true, false, true, 0);
    await fresh();
    assert.equal(events.length, beforeStall);
    await fresh(); await fresh();
    assert.equal(events.length, beforeStall+1);
    assert.equal(events.at(-1).metrics.stable_ticks, 3);
    assert.ok(events.at(-1).metrics.max_gap_ms >= 1000);
    stopHandsFreeLoop();
    assert.equal(cancelled, 42);
    const stale = next;
    next = null;
    await stale();
    assert.equal(next, null);
    assert.equal(warning.textContent, '');
    // Similar glare can preserve much of the sparse hash. A small hash
    // change alone is insufficient, but corroborating texture can retry.
    delete window.scannerVideo.requestVideoFrameCallback;
    delete window.scannerVideo.currentTime;
    startHandsFreeLoop();
    await observe(12, 30, 0, 30, '0000000000000000', 80, Array(100).fill(1));
    const firstPlacement = events.length;
    await observe(12, 30, 0, 30, 'ff00000000000000', 80, Array(100).fill(1));
    assert.equal(events.length, firstPlacement);
    await observe(12, 30, 0, 30, 'ff00000000000000', 80, Array(100).fill(-1));
    assert.equal(events.length, firstPlacement + 1);
    // Focus recovery raises MAD while the composition remains fixed.
    // Only blur retries can take the shorter path.
    for (const reason of ['Queue full', 'Waiting', 'Out of focus']) {
        startHandsFreeLoop();
        now += 1000;
        await observe(3, 25, 0);
        const initial = events.length;
        retryHandsFreeCapture(events.at(-1).attempt, reason);
        await observe(2, 25, 0);
        await observe(1, 38, 6);
        assert.equal(events.length, initial + Number(reason === 'Out of focus'));
    }
    assert.equal(events.at(-1).previous_b64, 'jpeg');
    // Two matching ticks while waiting for the server still count.
    // A partial improvement can use one more observation to finish focusing.
    for (const partial of [false, true]) {
        startHandsFreeLoop();
        now += 1000;
        await observe(3, 25, 0);
        const initial = events.length;
        await observe(2, 25, 0);
        retryHandsFreeCapture(events.at(-1).attempt, 'Out of focus');
        if (partial) {
            await observe(1, 28, 3);
            assert.equal(events.length, initial);
        }
        await observe(1, 38, 6);
        assert.equal(events.length, initial + 1);
    }
    stopHandsFreeLoop();
})().catch(err => {console.error(err); process.exitCode = 1;});
"""
    subprocess.run([node, "-"], input=loop + harness, text=True, timeout=10, check=True)


def test_real_browser_metrics_recover_dim_edges_but_not_dark_noise():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the browser metrics test")
    source = (Path(__file__).resolve().parents[1] / "src/ui/scan.py").read_text(encoding="utf-8")
    metrics = source[source.index("function _computeFrameMetrics"):source.index("function _hammingHex64")]
    harness = """
const assert = require('node:assert/strict');
const data = new Uint8ClampedArray(96 * 64 * 4);
const window = {_hfCanvas:{}, _hfCtx:{drawImage(){}, getImageData(){return {data}}}};
function sample(low, high) {
    for(let i=0; i<data.length; i+=4) {
        const col = (i / 4) % 96;
        const g = col % 8 < 4 ? low : high;
        data[i] = data[i+1] = data[i+2] = g;
    }
    return _computeFrameMetrics({});
}
const dim = sample(17, 39);
assert.ok(Number.isFinite(dim.fineDetail) && dim.fineDetail > 0);
assert.ok(dim.meanEdge < 14 && dim.focusEdge >= 14);
assert.ok(dim.boosted && dim.cardPresent);
assert.ok(!sample(20, 24).cardPresent);
assert.ok(!sample(0, 0).cardPresent);
assert.ok(!sample(25, 165).boosted);
const flicker = sample(23,155);
assert.ok(flicker.rawMotionMad > 4 && flicker.motionMad < 1);
assert.ok(sample(155,23).motionMad > 14);
"""
    subprocess.run([node, "-"], input=metrics + harness, text=True, timeout=10, check=True)


def test_dim_occlusion_requires_continuous_stability_but_sharp_swap_stays_fast():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the browser loop test")
    source = (Path(__file__).resolve().parents[1] / "src/ui/scan.py").read_text(encoding="utf-8")
    loop = source[source.index("function _hammingHex64"):source.index("async function startCamera")]
    harness = """
const assert = require('node:assert/strict');
const window = {handsFreeEnabled:true, scannerVideo:{readyState:4}};
let tick, now=4000;
const performance = {now:()=>now}, setInterval = fn=>{tick=fn; return 1}, clearInterval=()=>{};
const events = [], emitEvent=(_,p)=>events.push(p), updateHudDom=()=>{};
const captureSingleFrame=async(...args)=>args[7] ? () => 'jpeg' : 'jpeg';
const state = {cardPresent:true, luminance:35, meanEdge:20, fineDetail:10, motionMad:0,
               dhashHex:'0123456789abcdef', borderSample:Array(64).fill(0), hist:Array(16).fill(0)};
const _computeFrameMetrics=()=>({...state});
async function advance(n) {
    for(let i=0;i<n;i++) { now+=75; await tick() }
}
(async()=>{
    startHandsFreeLoop();
    await advance(6);  // stationary hand with strong outline but little detail
    assert.equal(events.length,0);
    setHandsFreeConfig(true,true,false,0);
    await advance(1);
    setHandsFreeConfig(true,false,false,0);
    await advance(3);
    assert.equal(events.length,0);
    state.motionMad=16;
    await advance(1);
    state.motionMad=0;
    state.fineDetail=30;
    await advance(3);
    assert.equal(events.length,1);
    await advance(12);
    state.dhashHex='fedcba9876543210';
    state.motionMad=12;
    state.luminance=23;
    await advance(1);
    state.motionMad=0;
    await advance(6);
    assert.equal(events.length,1);
    await advance(3);
    assert.equal(events.length,2);
    assert.equal(events[1].trigger,'different_card_dhash');
    await advance(40);
    assert.equal(events.length,2);
    // A visible sweep earns a shorter confirmation for the dim replacement.
    state.dhashHex='0123456789abcdef';
    state.motionMad=18;
    await advance(2);
    state.motionMad=0;
    await advance(3);
    assert.equal(events.length,2);
    await advance(1);
    assert.equal(events.length,3);
    assert.equal(events[2].trigger,'settled_after_motion');
    // A lens sharpening the same scene may temporarily raise MAD.
    // Rising detail alone, changed picture, and motion alone are insufficient.
    state.luminance=90;
    await advance(12);
    state.motionMad=18;
    await advance(2);
    for(const [delta, hash, motion] of [
        [-1,'0123456789abcdef',4.9], [4,'fedcba9876543210',4.9],
        [4,'0123456789abcdef',8], [4,'0123456789abcdee',4.9],
    ]) {
        assert.equal(events.length,3);
        state.dhashHex='0123456789abcdef';
        state.motionMad=2;
        state.fineDetail=35;
        await advance(2);
        state.fineDetail+=delta;
        state.motionMad=motion;
        state.dhashHex=hash;
        await advance(1);
    }
    assert.equal(events.length,4);
    assert.ok(events[3].previous_b64);
})().catch(err=>{console.error(err); process.exitCode=1});
"""
    subprocess.run([node, "-"], input=loop + harness, text=True, timeout=10, check=True)


def test_full_size_prior_uses_only_remaining_budget_without_resampling_video():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the browser loop test")
    source = (Path(__file__).resolve().parents[1] / "src/ui/scan.py").read_text(encoding="utf-8")
    capture = source[source.index("async function captureSingleFrame"):source.index("function showScanOverlay")]
    subprocess.run([node, "-e", capture + """
const assert = require('node:assert/strict');
const window = {scannerVideo: {readyState: 2, videoWidth: 1920, videoHeight: 1080}};
let draws = 0, encodes = 0;
const document = {createElement: () => ({
    getContext: () => ({drawImage(video, x, y, w, h) {
        assert.deepEqual([w, h], [1920, 1080]);
        draws++;
    }}),
    toDataURL: (_, quality) => {
        encodes++;
        return 'x'.repeat(Math.round(600000 * quality));
    }
})};
(async () => {
    const prior = await captureSingleFrame(false, 0, 0, 1920, 1080, .94, false, true);
    assert.equal(encodes, 0);
    const primary = await captureSingleFrame(false, 0, 0, 1920, 1080, .94);
    assert.equal(primary.length, 564000);
    assert.equal(prior(940000 - primary.length).length, 330000);
    assert.equal(prior(1000), null);
    assert.equal(draws, 2);
})();
"""], check=True, timeout=10)
