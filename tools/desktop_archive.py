"""Pack the test build and unpack it again for tools/check_build.py. Run from the repository root."""

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from check_licenses import LIBRARIES

APP = Path("dist/OpenYuGi")
SYSTEM = {"linux": "Linux", "darwin": "macOS", "win32": "Windows"}


def check_mac() -> None:
    import cv2

    info = cv2.getBuildInformation()
    print(info)
    # OpenCV 4.9 omits the line entirely when neither requested nor found.
    if ("Video I/O:" not in info or re.search(r"FFMPEG:\s+(?!NO\b)\S", info, re.I)
            or cv2.videoio_registry.hasBackend(cv2.CAP_FFMPEG)):
        raise SystemExit("OpenCV was not built with FFmpeg disabled")
    # Also check what PyInstaller actually collected, including libraries pulled in by other packages.
    libraries = [path for path in APP.rglob("*") if path.suffix in (".dylib", ".so") and path.is_file()]
    if not any(path.name.startswith("cv2") for path in libraries):
        raise SystemExit("The packaged OpenCV extension is missing")
    forbidden = re.compile("|".join(LIBRARIES[name] for name in ("FFmpeg", "x264", "x265", "LAME")), re.I)
    for start in range(0, len(libraries), 64):
        linked = subprocess.check_output(["otool", "-L", *libraries[start:start + 64]], text=True)
        for line in linked.splitlines():
            name = Path(line.strip().split(" (compatibility")[0]).name
            if forbidden.match(name) or "ffmpeg" in name.lower():
                raise SystemExit(f"Unexpected video library: {line}")


def main() -> None:
    system = SYSTEM[sys.platform]
    arch = "arm64" if system == "macOS" else "x86_64"
    if platform.machine().lower().replace("amd64", "x86_64") != arch:
        raise SystemExit(f"Expected {arch}, got {platform.machine()}")
    if system == "macOS":
        check_mac()
    name = f"OpenYuGi-{system}-{arch}"
    archive = Path(shutil.make_archive(name, "zip" if system == "Windows" else "gztar", APP.parent, APP.name))
    print(f"{archive.name}: {archive.stat().st_size:,} bytes")
    original = Path(tempfile.mkdtemp(prefix="before-archive-", dir="build")) / APP.name
    APP.rename(original)
    print(f"Original build: {original}")
    shutil.unpack_archive(archive, APP.parent)
    program = APP / ("OpenYuGi.exe" if system == "Windows" else "OpenYuGi")
    if not program.is_file() or not os.access(program, os.X_OK):
        raise SystemExit(f"{program} is missing or not executable after unpacking")


if __name__ == "__main__":
    main()
