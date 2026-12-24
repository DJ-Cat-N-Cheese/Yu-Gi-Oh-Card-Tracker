"""A new card is noticed although the camera moves. Drawn pictures, simulated tremor."""
import json
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.services.scanner.core.follow import GUIDE, Patch, PlacementFollower, SharpestPicture, even, printed, sharpness


def drawn(seed):
    rng = np.random.default_rng(seed)
    big = np.full((480, 270), 120, np.uint8)
    cv2.rectangle(big, (30, 34), (240, 338), 200, -1)
    for _ in range(60):
        x, y = rng.integers(45, 225), rng.integers(60, 320)
        cv2.circle(big, (int(x), int(y)), int(rng.integers(5, 22)), int(rng.integers(20, 250)), -1)
    return big


def seen(big, dx=0., dy=0., angle=0., size=1., gain=1., hand=None):
    matrix = cv2.getRotationMatrix2D((135, 186), angle, size)
    matrix[:, 2] += dx * 2, dy * 2
    small = cv2.resize(cv2.warpAffine(big, matrix, (270, 480), borderValue=120), (135, 240),
                       interpolation=cv2.INTER_AREA) * gain
    if hand is not None:
        small[40:240, hand:hand + 75] = 90
    return small


def tremor(seed, count, strength=1.):
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 1, (count + 8, 4))
    smooth = np.stack([np.convolve(noise[:, i], np.ones(5) / 5, "same") for i in range(4)], 1)[4:-4]
    return smooth * np.array([2., 2., 1.2, .015]) * strength


def run(follower, big, moves, hand=False):
    """``hand``: it passes over the card from the left."""
    return [follower.add(seen(big, dx, dy, angle, 1 + size, hand=5 + 18 * number if hand else None))
            for number, (dx, dy, angle, size) in enumerate(moves)]


@pytest.mark.parametrize("strength", [0., 1.])
def test_each_card_starts_one_placement_with_a_shaking_camera(strength):
    follower = PlacementFollower()
    starts = []
    for card in range(5):
        steps = run(follower, drawn(card), tremor(card, 14, strength))
        starts.append(sum(step.new for step in steps))
        run(follower, drawn(card), tremor(50 + card, 3, strength), hand=True)
    assert starts == [1] * 5 and follower.placement == 5


def test_a_card_held_for_long_while_the_exposure_changes_is_one_placement():
    follower, big = PlacementFollower(), drawn(7)
    for number, (dx, dy, angle, size) in enumerate(tremor(3, 90)):
        follower.add(seen(big, dx + number * .05, dy, angle, 1 + size, gain=1 - .3 * np.sin(number / 9)))
    assert follower.placement == 1


def test_a_hand_over_the_same_card_is_a_new_placement_with_the_covered_share():
    follower, big = PlacementFollower(), drawn(8)
    run(follower, big, tremor(1, 8, .5))
    run(follower, big, tremor(2, 3, .5), hand=True)
    new = [step for step in run(follower, big, tremor(3, 8, .5)) if step.new]
    assert len(new) == 1 and new[0].covered > .35


def test_an_empty_table_starts_nothing():
    follower = PlacementFollower()
    rng = np.random.default_rng(0)
    assert not any(follower.add(120 + rng.normal(0, 2, (240, 135))).new for _ in range(12))


def test_the_content_is_found_after_shift_turn_and_size():
    big = drawn(9)
    patch = Patch(even(seen(big)), GUIDE)
    found, _ = patch.find(even(seen(big, 6, -4, 5, 1.05)))
    centre = np.array([67.5, 93.])
    turn = np.deg2rad(-5)
    expected = ((GUIDE - centre) @ np.array([[np.cos(turn), np.sin(turn)], [-np.sin(turn), np.cos(turn)]]) * 1.05
                + centre + [6, -4])
    assert found.match > .95 and found.hidden < .1
    assert np.abs(found.outline - expected).max() < 1.5
    assert patch.find(even(seen(drawn(10))))[0].match < PlacementFollower.GONE


def test_a_hand_resting_on_the_card_starts_a_placement_too():
    """Known limit: the device cannot tell a still hand from a card. The server finds no new card there."""
    follower, big = PlacementFollower(), drawn(11)
    run(follower, big, tremor(1, 8, 0.))
    for _ in range(4):
        follower.add(seen(big, hand=20))
    assert follower.placement == 2


def test_the_first_picture_goes_soon_and_later_ones_wait_for_the_focus():
    choice, sent = SharpestPicture(), []
    # The camera refocuses for a second: sharpness rises from picture 3 to 14, then stays.
    levels = [20, 20, 20] + [20 + 30 * i for i in range(1, 12)] + [350, 340, 352, 345, 350, 341]
    for number, level in enumerate(levels):
        now = number / 15
        choice.add(number, level, now)
        picture = choice.take(now)
        if picture is not None:
            sent.append(picture)
    assert sent[0] <= 2 and sent[1] >= 13                 # nothing blurred in between
    assert len(set(sent)) == len(sent)


def test_a_shaking_hand_sends_the_sharpest_picture():
    choice = SharpestPicture()
    for number, level in enumerate([40, 300, 35, 60, 50]):
        choice.add(number, level, number / 15)
    assert [choice.take(1.), choice.take(1.1)] == [1, None]        # the others are far worse: rather wait
    choice.add(5, 280, 1.2)
    assert choice.take(1.2) == 5
    assert [choice.take(1.3), choice.take(2.5)] == [None, 3]       # but not forever


def test_a_card_that_never_gets_sharp_is_still_sent():
    choice = SharpestPicture()
    sent = 0
    for number in range(60):
        choice.add(number, 5 * 1.08 ** number, number / 15)
        sent += choice.take(number / 15) is not None
    assert 3 <= sent <= 5


def test_sharpness_falls_with_motion_and_defocus():
    small = np.random.default_rng(3).integers(0, 255, (480, 270), np.uint8)     # fine print, 4 pixels a stroke
    big = cv2.resize(small, (1080, 1920), interpolation=cv2.INTER_NEAREST)
    moved = cv2.blur(big, (15, 1))
    assert sharpness(big) > 2 * sharpness(moved) > 2 * sharpness(cv2.GaussianBlur(big, (0, 0), 9))


def test_the_part_with_the_code_decides_and_no_single_edge():
    """Before the first answer: the artwork and a reflection may be sharp while the code is not."""
    detail = np.random.default_rng(3).integers(0, 255, (1920, 1080), np.uint8)
    soft = cv2.GaussianBlur(detail, (0, 0), 3)
    code = (slice(int(.42 * 1920), int(.62 * 1920)), slice(int(.5 * 1080), int(.92 * 1080)))
    art, sharp_code, edge = detail.copy(), soft.copy(), soft.copy()
    art[code] = soft[code]
    sharp_code[code] = detail[code]
    edge[:, 600:640] = 255
    assert sharpness(art) < sharpness(sharp_code) / 2
    assert sharpness(edge) < sharpness(soft) * 1.2


def test_the_picture_sharpest_at_the_code_is_sent_first():
    """Reflections and the artwork may be sharp while the code is not."""
    rng = np.random.default_rng(3)
    detail = rng.integers(0, 255, (1920, 1080), np.uint8)
    area = (.6, .7, .8, .74)
    rows, columns = slice(int(.7 * 1920), int(.74 * 1920)), slice(int(.6 * 1080), int(.8 * 1080))
    soft_code, soft_rest = cv2.GaussianBlur(detail, (0, 0), 3), cv2.GaussianBlur(detail, (0, 0), 3)
    soft_code[:1300] = detail[:1300]
    soft_rest[rows, columns] = detail[rows, columns]
    assert sharpness(soft_code) > sharpness(soft_rest)
    assert sharpness(soft_code, area) < sharpness(soft_rest, area)
    dark = (soft_rest * .3).astype(np.uint8)
    assert sharpness(dark, area) == pytest.approx(sharpness(soft_rest, area), rel=.1)
    chooser = SharpestPicture()
    for at, picture in enumerate((soft_code, soft_rest)):
        chooser.add(picture, sharpness(picture), at * .1)
    chooser.measure_again(lambda picture: sharpness(picture, area))
    assert chooser.take(5.) is soft_rest and chooser.take(9.) is soft_code and chooser.take(20.) is None


def laid_over(card, dx=0, dy=0, hand=0, light=0, x2=None, y2=0, squeeze=1., gain=1., spot=None, shadow=None, other=None):
    """The picture of ``follow.test.ts``: a striped card, a hand from below, and maybe the same card over it, tilted, or
    an ``other`` one. ``spot``: where a lamp mirrors, ``shadow``: how far one reaches from the left."""
    y, x = np.mgrid[0:240, 0:135].astype(float)

    def put(cells, left, top, wide, card=card):
        u, v = (x - 67.5 - left) / wide, y - 93 - top
        print_there = np.sin(np.floor((u + 200) / 2) * 12.9898 + np.floor((v + 200) / 2) * 78.233 + card * 37.7) * 43758.5453
        face = (120 + 45 * np.sin(u * (.11 + .05 * card) + card) * np.cos(v * (.07 + .03 * card))
                + 25 * np.sin((u + v) / (4 + card)) + 40 * (print_there - np.floor(print_there)))
        return np.where((np.abs(u) < 51) & (np.abs(v) < 75), face, cells)
    cells = put(90 + 8 * np.sin(x / 9) + 6 * np.cos(y / 7), dx, dy, 1.)
    if x2 is not None:
        cells = put(cells, x2, y2, squeeze, other or card)
    if hand:
        cells = np.where(y > 168 - hand, 200 + 3 * np.sin(x / 5), cells)
    cells = cells * gain + light
    if shadow is not None:
        cells = np.where(x < shadow, cells * .4, cells)
    if spot is not None:
        cells = cells + 230 * np.exp(-((x - spot) ** 2 + (y - 93) ** 2) / 800)
    return np.floor(np.clip(cells, 0, 255) + .5)


MOVES = json.loads((Path(__file__).parent.parent / "web/src/areas/scan/follow.cases.json").read_text())["moves"]


@pytest.mark.parametrize("name", MOVES)
def test_moved_or_one_more_laid_on_it_also_if_it_is_the_same(name):
    """``follow.test.ts`` says the same about the same pictures."""
    follower = PlacementFollower()
    steps = [follower.add(laid_over(*drawn)) for drawn in MOVES[name]["script"]]
    assert [[number, step.began] for number, step in enumerate(steps) if step.new] == MOVES[name]["placements"]


def test_a_hand_is_smooth_and_a_card_is_printed():
    assert printed(laid_over(2)) > .9 and printed(laid_over(2, hand=168)) < .05
