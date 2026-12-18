"""#625: the Recent Scans list must get a height.

Its column has no definite height (the page row only has a min-height), so a
q-scroll-area sized with ``h-full`` rendered 0 px tall and the list looked empty.
There is no browser in CI: this guards the layout the fix relies on.
"""
import os
import re

SCAN_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "ui", "scan.py")


def test_recent_scans_scroll_area_fills_a_box_with_a_floor():
    src = open(SCAN_PY, encoding="utf-8").read()
    block = src[src.index("page.render_recent_scans_header()"):src.index("page.render_live_list()")]
    box = re.search(r"ui\.column\(\)\.classes\('([^']*)'\)", block).group(1).split()
    area = re.search(r"ui\.scroll_area\(\)\.classes\('([^']*)'\)", block).group(1).split()
    assert {"relative", "flex-grow"} <= set(box) and any(c.startswith("min-h-") for c in box)
    assert {"absolute", "inset-0"} <= set(area) and "h-full" not in area
    panel_line = next(line for line in src.splitlines() if "lg:w-1/2" in line and "border-l" in line)
    assert "self-stretch" in panel_line  # the right panel takes the row's height
