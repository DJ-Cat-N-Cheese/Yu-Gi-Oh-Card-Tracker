"""Opt-in smoke test for the offline browser replay. Requires local Chrome,
Node Playwright and ffmpeg. Run from the checkout with
PYTHONPATH=. python tests/replay_video_browser.py
"""
from pathlib import Path
import subprocess
import tempfile

import numpy as np

from tools.scan_bench.replay_video import replay


def main():
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "synthetic.webm"
        rng = np.random.default_rng(16)
        images = [rng.integers(30, 230, (90, 160), dtype=np.uint8) for _ in range(2)]
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pixel_format", "gray",
                        "-video_size", "160x90", "-framerate", "1/2", "-i", "-",
                        "-vf", "scale=1280:720:flags=neighbor,fps=30", "-c:v", "libvpx", str(path)],
                       input=b"".join(frame.tobytes() for frame in images), check=True)
        rows = list(replay(path, rotation=90))
        print(rows)
        assert rows[0]["event"] == "start" and rows[0]["rotation"] == 90
        assert rows[-1]["event"] == "end" and rows[-1]["accepted"] == 2
        shots = [r for r in rows if r.get("accepted")]
        assert shots[0]["media_s"] < 2 <= shots[1]["media_s"]
        assert all("jpeg" not in row for row in rows)


if __name__ == "__main__":
    main()
