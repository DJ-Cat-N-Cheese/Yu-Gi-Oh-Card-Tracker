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
const setInterval = fn => { tick = fn; return 1; };
const clearInterval = () => {};
const performance = {now: () => now};
const events = [];
const emitEvent = (_, payload) => events.push(payload);
const updateHudDom = () => {};
const captureSingleFrame = async () => 'jpeg';
const _computeFrameMetrics = () => state;

async function observe(count, meanEdge, motionMad) {
    state = {meanEdge, motionMad, cardPresent: meanEdge >= 14, cx: .5, cy: .5,
             dhashHex: '0123456789abcdef', borderSample: Array(64).fill(0), hist: Array(16).fill(0)};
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
    await observe(3, 80, 20);
    await observe(60, 25, 0);
    assert.equal(events.length, 2);
    assert.equal(events[1].trigger, 'settled_after_motion');
    startHandsFreeLoop();
    assert.equal(window._hfPeakEdge, 0);
})().catch(err => {console.error(err); process.exitCode = 1;});
"""
    subprocess.run([node, "-"], input=loop + harness, text=True, timeout=10, check=True)
