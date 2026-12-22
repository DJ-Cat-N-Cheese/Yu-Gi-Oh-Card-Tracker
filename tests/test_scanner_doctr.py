"""The text reader of Windows and Linux with its real models, on a drawn card. Downloads 165 MB, so only when asked for."""
import os
import time

import numpy as np
import pytest

if os.environ.get("OPENYUGI_READ_WITH_DOCTR") != "1":
    pytest.skip("set OPENYUGI_READ_WITH_DOCTR=1", allow_module_level=True)

import cv2

from src.services.scanner.core.readers import DoctrReader, create_reader


def test_it_reads_a_drawn_card():
    card = np.full((1172, 804), 205, np.uint8)
    card[200:850, 90:715] = 90
    for text, x, y, size in (("LANTERN KEEPER ONDRA", 50, 90, 1.3), ("TSTA-EN001", 540, 900, 1.),
                             ("Reveal one lantern from your hand", 60, 980, 1.)):
        cv2.putText(card, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, 15, 2, cv2.LINE_AA)
    reader = create_reader("doctr")
    assert isinstance(reader, DoctrReader) and reader.state == "cold"
    until = time.monotonic() + 600
    while reader.state != "ready":
        try:
            reader.prepare()
        except TimeoutError:                        # it tries again by itself, as in the app
            if time.monotonic() >= until and reader.reason == "download_failed":
                pytest.skip("Not reachable from here: neither the address of docTR's models nor its makers' release page")
            assert reader.reason in (None, "download_failed") and time.monotonic() < until, reader.reason
            time.sleep(1)
    found = [line.text for line in reader.read(card)]
    assert {"LANTERN KEEPER ONDRA", "TSTA-EN001"} <= set(found), found
