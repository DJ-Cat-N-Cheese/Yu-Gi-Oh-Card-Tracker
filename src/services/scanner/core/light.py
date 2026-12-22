"""Tell glare from darkness and blur, so the page can say what would help."""
from dataclasses import dataclass, field
from typing import Optional, Tuple

import cv2
import numpy as np

from .align import CARD_H, CARD_W, rectify

# Printed areas in card coordinates, as the page names them.
AREAS = {"name": (18, 18, 222, 44), "artwork": (32, 71, 237, 277),
         "set_code": (158, 275, 248, 297), "edition": (8, 369, 110, 391)}
GLARE, WHITE_SHARE, DARK_LEVEL, DARK_EDGE, BLUR = 250, .06, 45., 25., 20.


@dataclass(frozen=True)
class Light:
    sharpness: float
    brightness: float
    glare: float                              # share of the card that is burnt out
    hidden: Tuple[str, ...] = field(default=())   # printed areas nobody could read here
    problems: Tuple[str, ...] = field(default=())     # measured: reflection, dark, dark_edge, blur, far
    advice: Optional[str] = None              # a guess what helps: move_lamp, tilt_camera, more_light, hold_still, closer


def measure(gray: np.ndarray, matrix: Optional[np.ndarray] = None) -> Light:
    """``matrix`` places a known card. Without it the middle of the picture stands in for the card."""
    height, width = gray.shape
    if matrix is not None:
        card = rectify(gray, matrix, (0, 0, CARD_W, CARD_H), 2.)
        outline = cv2.perspectiveTransform(np.float32([[[0, 0], [CARD_W, 0], [CARD_W, CARD_H], [0, CARD_H]]]),
                                           matrix)[0]
        card_height = float(np.linalg.norm(outline[3] - outline[0]))
    else:
        card = gray[int(height * .06):int(height * .84), int(width * .08):int(width * .92)]
        card = cv2.resize(card, (CARD_W * 2, CARD_H * 2), interpolation=cv2.INTER_AREA)
        card_height = None
    lower = gray[int(height * .5):int(height * .8), int(width * .18):int(width * .88)]
    sharpness = float(cv2.Laplacian(lower, cv2.CV_32F).var())
    burnt = cv2.blur((card >= GLARE).astype(np.float32), (9, 9)) > .8     # single foil sparks do not count
    glare = float(burnt.mean())
    brightness = float(np.median(card[int(CARD_H * 1.45):]))
    hidden = []
    if matrix is not None:
        for name, (x0, y0, x1, y1) in AREAS.items():
            box = slice(y0 * 2, y1 * 2), slice(x0 * 2, x1 * 2)
            low, high = np.percentile(card[box], (5, 95))
            if burnt[box].mean() > .3 or high - low < 12:
                hidden.append(name)
    # The set code stands above the lower edge, edition and passcode on it.
    edge = float(np.median(card[int(CARD_H * 1.89):, 20:-20]))
    problems = [name for name, found in (
        ("reflection", glare > WHITE_SHARE), ("dark", brightness < DARK_LEVEL),
        ("dark_edge", matrix is not None and edge < DARK_EDGE),
        # A dark picture has little contrast, so its softness says nothing.
        ("blur", sharpness < BLUR and brightness >= DARK_LEVEL),
        ("far", card_height is not None and card_height < .42 * height)) if found]
    dim = brightness < DARK_LEVEL * 1.6 or "dark_edge" in problems
    advice = None
    if "reflection" in problems:
        # The lamp mirrors straight into the camera and the exposure starves the rest.
        advice = "move_lamp" if dim else "tilt_camera"
    elif "dark" in problems or "dark_edge" in problems:
        advice = "more_light"
    elif problems:
        advice = {"blur": "hold_still", "far": "closer"}[problems[0]]
    return Light(round(sharpness, 1), round(brightness, 1), round(glare, 3), tuple(hidden), tuple(problems), advice)
