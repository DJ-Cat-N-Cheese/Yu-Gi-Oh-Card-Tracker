"""Optional photo scanner (#575, #613).

Importing this package is cheap: whether the scanner can work is decided by
finding its dependencies on disk (``importlib.util.find_spec``), without
importing torch, EasyOCR, DocTR or ultralytics. They are imported on the first
scan (see ``ScannerManager.scanner``), so a web-only install never loads them.
"""
import importlib
import importlib.util
import logging
import sys
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

# Import names of the optional dependencies (requirements: opencv, numpy, torch,
# easyocr, python-doctr, ultralytics, langdetect).
REQUIRED_MODULES = ("cv2", "numpy", "torch", "easyocr", "doctr", "ultralytics", "langdetect")


def _installed(name: str) -> bool:
    if name in sys.modules:  # already imported (or stubbed in tests)
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def missing_modules() -> List[str]:
    """The optional scanner dependencies that are not installed, without importing any."""
    return [name for name in REQUIRED_MODULES if not _installed(name)]


_missing = missing_modules()
SCANNER_AVAILABLE = not _missing
if _missing:
    logger.warning(f"Scanner dependencies missing: {', '.join(_missing)}. Scanner module will be disabled.")


class _LazyModule:
    """Imports the module on first attribute access (cv2 and scipy cost ~50 MB at app start)."""

    def __init__(self, name: str):
        self.__dict__["_name"] = name
        self.__dict__["_module"] = None

    def __getattr__(self, attr: str) -> Any:
        module = self.__dict__["_module"]
        if module is None:
            module = self.__dict__["_module"] = importlib.import_module(self.__dict__["_name"])
        return getattr(module, attr)

    def __repr__(self) -> str:
        return f"<lazy module {self.__dict__['_name']!r}>"


def lazy_module(name: str) -> Optional[Any]:
    """``name`` imported on first use, or ``None`` when it is not installed."""
    if name in sys.modules:
        return sys.modules[name]
    return _LazyModule(name) if _installed(name.split(".")[0]) else None  # find_spec of a submodule imports its package
