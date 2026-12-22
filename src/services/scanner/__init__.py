"""Card recognition: ``core`` reads cards, ``old_scans`` matches pictures kept earlier, ``accuracy`` counts.

Importing this package is cheap. OpenCV is loaded by the process of ``core/engine.py`` with the first picture.
"""
import importlib.util
import sys
from typing import List

# The text reader is a question of its own: ``core/readers.py`` finds it and says so when there is none.
REQUIRED_MODULES = ("cv2", "numpy")


def _installed(name: str) -> bool:
    if name in sys.modules:  # already imported (or stubbed in tests)
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def missing_modules() -> List[str]:
    """What card recognition needs and this installation does not have, without importing any of it."""
    return [name for name in REQUIRED_MODULES if not _installed(name)]


SCANNER_AVAILABLE = not missing_modules()
