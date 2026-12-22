import { expect, test } from "vitest";

import { GUIDE, HEIGHT, type Outline, PlacementFollower, sharpness, SharpestPicture, whiteShare, WIDTH } from "./follow";
import cases from "./follow.cases.json"; // what follow.py of the scanner core says about the same pictures

/** A striped card on a table, with a hand from below. */
function picture([card, dx = 0, dy = 0, hand = 0, light = 0]: number[]): Float64Array {
  const cells = new Float64Array(WIDTH * HEIGHT);
  for (let y = 0; y < HEIGHT; y++) {
    for (let x = 0; x < WIDTH; x++) {
      const u = x - 67.5 - dx;
      const v = y - 93 - dy;
      const kind = card!;
      const face = 120 + 45 * Math.sin(u * (0.11 + 0.05 * kind) + kind) * Math.cos(v * (0.07 + 0.03 * kind)) + 25 * Math.sin((u + v) / (4 + kind));
      let value = Math.abs(u) < 51 && Math.abs(v) < 75 ? face : 90 + 8 * Math.sin(x / 9) + 6 * Math.cos(y / 7);
      if (hand && y > 168 - hand) value = 200 + 3 * Math.sin(x / 5);
      cells[y * WIDTH + x] = Math.floor(value + light + 0.5);
    }
  }
  return cells;
}

test("sees the same as the reference of the scanner core", () => {
  const follower = new PlacementFollower();
  cases.script.forEach((drawn, number) => {
    const { placement, isNew, steady, covered, outline } = follower.add(picture(drawn));
    const [expectedPlacement, expectedNew, expectedSteady, expectedCovered, corner] = cases.steps[number] as [number, number, number, number, [number, number]];
    expect([number, placement, isNew, steady]).toEqual([number, expectedPlacement, expectedNew === 1, expectedSteady === 1]);
    expect(covered).toBeCloseTo(expectedCovered, 2);
    expect(outline[0][0]).toBeCloseTo(corner[0], 1);
    expect(outline[0][1]).toBeCloseTo(corner[1], 1);
  });
});

test("an empty table is no card", () => {
  const follower = new PlacementFollower();
  const table = new Float64Array(WIDTH * HEIGHT).fill(120);
  expect([1, 2, 3, 4, 5].map(() => follower.add(table).isNew)).not.toContain(true);
});

test("a blurred picture has less detail", () => {
  const sharp = Array.from({ length: 400 }, (_, i) => (i % 2 ? 200 : 40));
  const soft = Array.from({ length: 400 }, (_, i) => (i % 2 ? 130 : 110));
  expect(sharpness(soft, 20, 20)).toBeLessThan(sharpness(sharp, 20, 20));
});

test("the first picture goes out soon, the next when the camera has settled, always the sharpest", () => {
  const dropped: string[] = [];
  const pictures = new SharpestPicture<string>((one) => dropped.push(one), 3);
  pictures.add("soft", 10, 0);
  expect(pictures.take(0.05)).toBeUndefined();
  expect(pictures.take(0.13)).toBe("soft");
  pictures.add("a", 20, 0.2);
  pictures.add("b", 40, 0.3);
  expect(pictures.take(0.3)).toBeUndefined(); // still getting sharper
  pictures.add("c", 39, 0.4);
  pictures.add("d", 38, 0.5);
  expect(dropped).toEqual(["a"]);
  expect(pictures.take(0.5)).toBe("b");
  pictures.clear();
  expect(dropped).toEqual(["a", "c", "d"]);
});

test("white is counted on the card, wherever it lies, and not on the table beside it", () => {
  const bright = Float64Array.from({ length: WIDTH * HEIGHT }, (_, at) => (Math.floor(at / WIDTH) >= 78 && Math.floor(at / WIDTH) < 108 ? 255 : 90));
  expect(whiteShare(bright, GUIDE)).toBeCloseTo(0.227, 1); // 30 of the 132 lines that count
  const below: Outline = [[16, 112], [119, 112], [119, 238], [16, 238]];
  expect(whiteShare(bright, below)).toBe(0);
  const table = Float64Array.from({ length: WIDTH * HEIGHT }, (_, at) => (at % WIDTH < 18 || at % WIDTH > 117 ? 255 : 247));
  expect(whiteShare(table, GUIDE)).toBe(0);
});
