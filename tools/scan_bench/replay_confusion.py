"""Replay the saved labelled frames through the hybrid evidence, with and without the
OCR confusion correction (#666).

    python -m tools.scan_bench.replay_confusion --base-hybrid PATH_TO_OLD_hybrid.py [--rotation 180]

Reads every frame once with the local Vision reader, then builds hybrid Evidence with
both versions of the module on the same zones, and reports corrections, ambiguities and
any change in the suggested card or code (a wrong suggestion with a code is counted).
"""
import argparse
import asyncio
import importlib.util
import json
import os

import cv2

from tools.scan_bench.refs import labelled_frames


def load_base(path):
    spec = importlib.util.spec_from_file_location("hybrid_base", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def outcome(module, catalog, zones):
    ev = module.Evidence(catalog, zones)
    report = {"match_result": {}}
    ev.fuse(report)
    m = report["match_result"]
    s = m.get("suggestion") or {}
    return {"codes": sorted(ev.codes), "card_id": s.get("card_id"), "set_code": s.get("set_code"),
            "verified": bool(m.get("hybrid_verified")),
            "corrections": [c.as_dict() for c in getattr(ev, "corrections", [])]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-hybrid", required=True)
    ap.add_argument("--rotation", type=int, default=180)
    a = ap.parse_args()
    from src.services.ygo_api import ygo_service
    from src.services.scanner import hybrid, localized

    for lang in ("en", "de", "fr", "it", "pt"):
        asyncio.run(ygo_service.load_card_database(lang))
    new_catalog = localized.scanner_catalog(ygo_service, None)
    base = load_base(a.base_hybrid)
    base_catalog = base.Catalog(ygo_service._cards_cache)
    reader = hybrid.vision
    rows = []
    for path, label in labelled_frames():
        frame = cv2.imread(path)
        if a.rotation == 180:
            frame = cv2.rotate(frame, cv2.ROTATE_180)
        zones = reader.accurate.read(frame, cold=True) or reader.fast.read(frame, cold=True) or ([], [])
        old, new = outcome(base, base_catalog, zones), outcome(hybrid, new_catalog, zones)
        rows.append({"file": os.path.basename(path), "label": label, "old": old, "new": new})
        print(os.path.basename(path), old["codes"], "->", new["codes"], [c["status"] for c in new["corrections"]], flush=True)
    reader.close()

    def wrong(o, label):
        return o["card_id"] not in (None, label) and bool(o["set_code"])

    summary = {
        "frames": len(rows),
        "corrected": sum(c["status"] == "corrected" for r in rows for c in r["new"]["corrections"]),
        "ambiguous": sum(c["status"] == "ambiguous" for r in rows for c in r["new"]["corrections"]),
        "suggestion_changed": [r["file"] for r in rows if (r["old"]["card_id"], r["old"]["set_code"]) != (r["new"]["card_id"], r["new"]["set_code"])],
        "wrong_with_code_old": sum(wrong(r["old"], r["label"]) for r in rows),
        "wrong_with_code_new": sum(wrong(r["new"], r["label"]) for r in rows),
        "verified_old": sum(r["old"]["verified"] for r in rows),
        "verified_new": sum(r["new"]["verified"] for r in rows),
        "right_card_old": sum(r["old"]["card_id"] == r["label"] for r in rows),
        "right_card_new": sum(r["new"]["card_id"] == r["label"] for r in rows),
    }
    os.makedirs(os.path.join("debug", "scan_bench"), exist_ok=True)
    with open(os.path.join("debug", "scan_bench", "replay-confusion.json"), "w") as f:
        json.dump({"summary": summary, "rows": rows}, f, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
