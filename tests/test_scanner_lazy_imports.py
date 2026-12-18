"""#613: a web-only process never imports the scanner's ML stack."""
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HEAVY = ("torch", "ultralytics", "easyocr", "doctr", "cv2", "scipy.optimize", "src.services.scanner.pipeline")


def test_scan_page_scan_api_and_status_do_not_import_the_ml_stack(tmp_path):
    code = (
        "import sys\n"
        "import src.ui.scan, src.api.routes_scan\n"
        "from src.services import scan_api\n"
        "from src.services.scanner import SCANNER_AVAILABLE, missing_modules\n"
        "state = scan_api.status()\n"
        "assert state['available'] == SCANNER_AVAILABLE, state\n"
        "assert state.get('models_loaded') in (None, False), state\n"
        "assert SCANNER_AVAILABLE or missing_modules(), 'unavailable must say what is missing'\n"
        f"loaded = [m for m in {HEAVY!r} if m in sys.modules]\n"
        "print(loaded)\n"
        "sys.exit(1 if loaded else 0)\n"
    )
    env = {**os.environ, "PYTHONPATH": REPO}
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True,
                            text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-4000:]
