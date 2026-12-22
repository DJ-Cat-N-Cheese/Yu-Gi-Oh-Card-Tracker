"""#613: the web process loads neither OpenCV nor a model; and the readers that were replaced stay away."""
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HEAVY = ("torch", "doctr", "cv2", "scipy.optimize")
GONE = re.compile(r"ultralytics|easyocr|yolo", re.I)


def test_scan_pages_scan_api_and_status_do_not_import_the_ml_stack(tmp_path):
    code = (
        "import sys\n"
        "import src.api.routes_scan, src.services.scanning\n"
        "from src.services import scan_api\n"
        "from src.services.scanner import missing_modules\n"
        "state = scan_api.status()\n"
        "assert state['missing'] == missing_modules(), state\n"
        "assert state['available'] or state['message'], state\n"
        f"loaded = [m for m in {HEAVY!r} if m in sys.modules]\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-4000:]


def test_the_replaced_readers_are_neither_installed_nor_used():
    needed = [line.split("#")[0].strip().lower() for line in (REPO / "requirements.txt").read_text().splitlines()]
    assert not [line for line in needed if GONE.search(line)]
    imports = re.compile(r"^\s*(?:import|from)\s+(ultralytics|easyocr|langdetect)\b", re.M)
    used = [str(path.relative_to(REPO)) for path in (REPO / "src").rglob("*.py") if imports.search(path.read_text(encoding="utf-8"))]
    assert not used


def test_there_is_one_opencv_package_and_its_version_is_limited():
    """Several of them write into the same folder, and the last one installed wins."""
    needed = [line.split("#")[0].strip().lower() for line in (REPO / "requirements.txt").read_text().splitlines()]
    packages = [line for line in needed if line.startswith("opencv")]
    assert len(packages) == 1 and re.match(r"opencv-python[<>=]", packages[0]) and "<" in packages[0]
