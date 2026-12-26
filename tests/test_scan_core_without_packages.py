"""The scan session answers on a server where the scanner core is there but its packages (OpenCV) are not."""

from types import SimpleNamespace

from src.services import scan_core
from src.services.scan_core import ScanCore


def test_no_text_reader_to_choose_and_no_error_without_the_scanners_packages(monkeypatch):
    def missing():
        raise ModuleNotFoundError("No module named 'cv2'")

    monkeypatch.setattr(scan_core, "installed", lambda: True)
    monkeypatch.setattr(scan_core, "_engine_type", missing)
    assert ScanCore(SimpleNamespace(_cards_cache={})).readers() == []
