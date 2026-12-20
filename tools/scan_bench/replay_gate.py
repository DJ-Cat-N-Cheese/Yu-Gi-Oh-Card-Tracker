"""Replay a private recording's camera attempts through the current CaptureGate.

    python -m tools.scan_bench.replay_gate /path/to/recording

Emits JSON lines, without images. This replays the *submitted* attempts, including
rejects, with a fresh gate and the recorded queue failures. It cannot infer
unsubmitted placements, browser retries, or gate state before recording started.
Use a trusted local recording directory. No camera, services or model required.
"""
import argparse
import json
from pathlib import Path

import cv2

from src.services.scanner.capture_gate import CaptureGate


def replay(directory: Path):
    with (directory / "events.jsonl").open(encoding="utf-8") as events:
        attempts = [row for row in map(json.loads, events) if row["event"] == "attempt"]
    gate = CaptureGate()
    # Writer callbacks may complete after a later attempt. Use the original
    # gate start time, never file order or the time the result was logged.
    for event in sorted(attempts, key=lambda row: row["gate_started"]):
        before = event["reason"]
        after = None
        if before not in {"manual", "capture_unavailable"} and event.get("gate_reason") != "manual":
            # The live gate sees the primary JPEG before any worker rotation.
            name = event["primary"]
            path = directory / name
            if (not name.endswith("-primary.jpg") or name != path.name
                    or path.is_symlink() or not path.is_file()):
                raise ValueError(f"Invalid primary for attempt {event['attempt_id']}")
            frame = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if frame is None:
                raise ValueError(f"Unreadable primary for attempt {event['attempt_id']}")
            after = gate.decide(frame, trigger=event["trigger"], force=event["force"],
                                absent_ms=event.get("absent_ms"), now=event["gate_started"],
                                enqueue=lambda _: not event["queue_full"])
        yield {
            "attempt_id": event["attempt_id"], "trigger": event["trigger"],
            "timestamp": event["gate_started"], "recorded": before,
            "recorded_accepted": event["accepted"],
            "replayed": after.reason if after else None,
            "replayed_accepted": after.accepted if after else None,
            "distance": after.distance if after else None,
            "ncc": after.ncc if after else None,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    total = changed = originals = accepted = skipped = 0
    for row in replay(args.directory):
        print(json.dumps(row))
        if row["replayed"] is None:
            skipped += 1
            continue
        total += 1
        changed += row["recorded"] != row["replayed"]
        originals += row["recorded_accepted"]
        accepted += row["replayed_accepted"]
    print(json.dumps(dict(replayed_attempts=total, bypassed_or_unavailable=skipped,
                          recorded_accepts=originals, replayed_accepts=accepted,
                          changed_reasons=changed)))


if __name__ == "__main__":
    main()
