"""Replay a recorded camera video through the browser detector and server gate.

Requires Chrome and Node with Playwright, plus Python scanner dependencies.
Run from the checkout, for example:

    python -m tools.scan_bench.replay_video recording/camera.webm --rotation 90

JSON lines report media time, sampling, proposals and gate decisions. The video
plays locally, at actual speed by default. This is a new capture simulation:
scheduling, playback compression and a fresh gate can change the results. Use
replay_gate for the recorded JPEG attempts. Neither tool runs card recognition.
"""
import argparse
import base64
import json
from pathlib import Path
import subprocess

import cv2
import numpy as np

from src.services.scanner.capture_gate import CaptureGate


def replay(video: Path, *, rotation=0, rate=1., stack=False):
    """Drive the local browser over pipes. Never save or print camera pixels."""
    if not video.is_file() or video.suffix.lower() not in {".mp4", ".webm"}:
        raise ValueError("Provide a local MP4 or WebM recording")
    if not .25 <= rate <= 4 or rotation not in (0, 90, 180, 270):
        raise ValueError("Invalid playback rate or rotation")
    gate = CaptureGate()
    script = Path(__file__).with_suffix(".cjs")
    command = ["node", str(script), str(video.resolve()), str(rotation), str(rate)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        try:
            for line in child.stdout:
                event = json.loads(line)
                if event["event"] == "attempt":
                    image = base64.b64decode(event.pop("jpeg").split(",", 1)[1], validate=True)
                    frame = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        raise ValueError("Unreadable browser JPEG")
                    trigger = event["browser_trigger"]
                    if trigger == "settled_after_motion" and not stack:
                        trigger = "initial_present"
                    decision = gate.decide(frame, trigger=trigger, absent_ms=event["absent_ms"],
                                           now=event["attempt_ms"] / 1000)
                    event.update(trigger=trigger, accepted=decision.accepted, reason=decision.reason,
                                 sharpness=decision.sharpness, ncc=decision.ncc, distance=decision.distance)
                    print(decision.reason, file=child.stdin, flush=True)
                elif event["event"] == "end":
                    event.update(accepted=gate.accepted, rejected=gate.rejected)
                yield event
            if child.wait():
                raise RuntimeError("Browser playback failed")
        finally:
            if child.poll() is None:
                child.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--rotation", type=int, choices=[0, 90, 180, 270], default=0,
                        help="Live scanner setting. The gate always sees unrotated camera pixels.")
    parser.add_argument("--rate", type=float, default=1., help="Playback speed from 0.25 to 4")
    parser.add_argument("--stack", action="store_true", help="Use stack mode when interpreting motion")
    for event in replay(**vars(parser.parse_args())):
        print(json.dumps(event), flush=True)


if __name__ == "__main__":
    main()
