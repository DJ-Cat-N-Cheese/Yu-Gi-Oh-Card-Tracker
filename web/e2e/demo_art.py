"""Drawn pictures of invented cards for the guides in docs/ (``DEMO_ART=1``, see web/scripts/guide-pictures.mjs)."""

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZE = (536, 782)
SKIES = (((28, 42, 92), (240, 150, 110)), ((20, 70, 90), (170, 225, 200)), ((70, 30, 90), (245, 180, 190)), ((16, 24, 48), (90, 130, 210)),
         ((110, 40, 40), (250, 205, 130)), ((30, 80, 50), (225, 235, 160)))


def _mix(one: tuple, other: tuple, part: float) -> tuple:
    return tuple(round(a + (b - a) * part) for a, b in zip(one, other))


def _creature(draw: ImageDraw.ImageDraw, chance: random.Random, kind: int, colour: tuple) -> None:
    x, y, light = 268, 390, _mix(colour, (255, 255, 255), 0.45)
    if kind == 0:  # a crystal
        for step in range(5):
            side, height = (step - 2) * 62, 250 - abs(step - 2) * 65 + chance.randrange(30)
            draw.polygon([(x + side, y - height), (x + side + 38, y - height + 70), (x + side + 26, y + 120), (x + side - 26, y + 120), (x + side - 38, y - height + 70)], fill=colour)
            draw.polygon([(x + side, y - height), (x + side + 38, y - height + 70), (x + side + 4, y + 120)], fill=light)
    elif kind == 1:  # wings and a tail
        for way in (-1, 1):
            draw.polygon([(x, y - 60), (x + way * 210, y - 220 + chance.randrange(40)), (x + way * 170, y - 60), (x + way * 200, y + 10), (x + way * 70, y + 20)], fill=light)
        draw.ellipse((x - 58, y - 120, x + 58, y + 120), fill=colour)
        draw.polygon([(x - 40, y - 110), (x, y - 210), (x + 40, y - 110)], fill=colour)
        draw.line([(x + 60 * math.sin(t / 3), y + 100 + t * 14) for t in range(12)], fill=colour, width=26, joint="curve")
    elif kind == 2:  # a tower
        draw.rectangle((x - 60, y - 160, x + 60, y + 140), fill=colour)
        draw.polygon([(x - 90, y - 160), (x, y - 290), (x + 90, y - 160)], fill=light)
        for row in range(3):
            draw.ellipse((x - 16, y - 120 + row * 80, x + 16, y - 80 + row * 80), fill=(255, 235, 170))
    else:  # rings around a star
        for ring in range(4, 0, -1):
            draw.ellipse((x - ring * 46, y - 90 - ring * 46, x + ring * 46, y - 90 + ring * 46), outline=light if ring % 2 else colour, width=16)
        points = [(x + (92 if n % 2 else 34) * math.sin(n * math.pi / 5), y - 90 - (92 if n % 2 else 34) * math.cos(n * math.pi / 5)) for n in range(10)]
        draw.polygon(points, fill=(255, 235, 170))


def draw_card(folder: Path, number: int) -> None:
    chance = random.Random(number * 7919)
    top, bottom = chance.choice(SKIES)
    picture = Image.new("RGB", SIZE)
    draw = ImageDraw.Draw(picture)
    for row in range(SIZE[1]):
        draw.line((0, row, SIZE[0], row), fill=_mix(top, bottom, row / SIZE[1]))
    for _ in range(40):
        x, y = chance.randrange(SIZE[0]), chance.randrange(420)
        draw.ellipse((x, y, x + 3, y + 3), fill=_mix(top, (255, 255, 255), 0.7))
    moon = chance.randrange(60, 400)
    draw.ellipse((moon, 70, moon + 90, 160), fill=_mix(bottom, (255, 255, 255), 0.5))
    colour = tuple(chance.randrange(60, 220) for _ in range(3))
    for layer in range(3):
        height = 500 + layer * 80
        hills = [(x, height + 40 * math.sin(x / (70 - layer * 12) + chance.random() * 0.4 + number + layer)) for x in range(0, SIZE[0] + 20, 20)]
        if layer == 1:
            _creature(draw, chance, chance.randrange(4), colour)
        draw.polygon([(0, SIZE[1]), *hills, (SIZE[0], SIZE[1])], fill=_mix(top, (0, 0, 0), 0.15 + layer * 0.2))
    picture = picture.filter(ImageFilter.GaussianBlur(0.6))
    ImageDraw.Draw(picture).rounded_rectangle((10, 10, SIZE[0] - 11, SIZE[1] - 11), 22, outline=(244, 236, 214), width=12)
    picture.save(folder / f"{1000 + number}_high.jpg", quality=82)
    picture.resize((268, 391), Image.LANCZOS).save(folder / f"{1000 + number}.jpg", quality=82)


def draw_all(data: Path, cards: int) -> None:
    for number in range(1, cards + 1):
        (data / "images" / f"{1000 + number}.jpg").unlink(missing_ok=True)
        draw_card(data / "images", number)
