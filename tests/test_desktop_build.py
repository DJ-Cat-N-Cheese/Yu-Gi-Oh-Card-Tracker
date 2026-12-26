"""Check the package test against the same child entry points that the frozen program uses."""

import sys
from pathlib import Path

from tools.check_build import check_pdf


def test_the_build_check_can_read_a_pdf(tmp_path):
    check_pdf([sys.executable, str(Path(__file__).resolve().parents[1] / "main.py")], str(tmp_path))
