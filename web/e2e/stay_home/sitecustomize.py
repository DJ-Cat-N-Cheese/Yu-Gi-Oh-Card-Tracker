"""Python runs this at the start of every process that has this folder on PYTHONPATH (server.py hands it on)."""

import importlib.machinery
import importlib.util
import os
import sys

from offline import stay_at_home

stay_at_home()

# The installation may have one of its own, which this one stands before.
_here = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.machinery.PathFinder.find_spec("sitecustomize", [p for p in sys.path if os.path.abspath(p or ".") != _here])
if _spec and _spec.loader:
    _spec.loader.exec_module(importlib.util.module_from_spec(_spec))
