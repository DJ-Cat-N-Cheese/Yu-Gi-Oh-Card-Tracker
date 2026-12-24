import { expect, test } from "vitest";

import { GUIDE, HEIGHT, type Outline, PlacementFollower, printed, sharpness, SharpestPicture, whiteShare, WIDTH } from "./follow";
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

/**
 * The same with fine print, and maybe the same card once more over it, tilted (`x2`, `y2`, `squeeze`), or an `other` one.
 * `spot`: where a lamp mirrors, `shadow`: how far one reaches from the left.
 */
function laidOver([kind, dx, dy, hand, light, x2, y2, squeeze, gain, spot, shadow, other]: (number | null)[]): Float64Array {
  return Float64Array.from({ length: WIDTH * HEIGHT }, (_, at) => {
    const x = at % WIDTH;
    const y = Math.floor(at / WIDTH);
    const put = (below: number, left: number, top: number, wide: number, card: number) => {
      const u = (x - 67.5 - left) / wide;
      const v = y - 93 - top;
      if (Math.abs(u) >= 51 || Math.abs(v) >= 75) return below;
      const print = Math.sin(Math.floor((u + 200) / 2) * 12.9898 + Math.floor((v + 200) / 2) * 78.233 + card * 37.7) * 43758.5453;
      return 120 + 45 * Math.sin(u * (0.11 + 0.05 * card) + card) * Math.cos(v * (0.07 + 0.03 * card)) + 25 * Math.sin((u + v) / (4 + card))
        + 40 * (print - Math.floor(print));
    };
    let value = put(90 + 8 * Math.sin(x / 9) + 6 * Math.cos(y / 7), dx ?? 0, dy ?? 0, 1, kind!);
    if (typeof x2 === "number") value = put(value, x2, y2 ?? 0, squeeze ?? 1, other ?? kind!);
    if (hand && y > 168 - hand) value = 200 + 3 * Math.sin(x / 5);
    value = value * (gain ?? 1) + (light ?? 0);
    if (typeof shadow === "number" && x < shadow) value *= 0.4;
    if (typeof spot === "number") value += 230 * Math.exp(-((x - spot) ** 2 + (y - 93) ** 2) / 800);
    return Math.floor(Math.min(255, Math.max(0, value)) + 0.5);
  });
}

test.each(Object.entries(cases.moves))("moved or one more laid on it, also if it is the same, as the reference says: %s", (_, { script, placements }) => {
  const follower = new PlacementFollower();
  const steps = script.map((drawn) => follower.add(laidOver(drawn)));
  expect(steps.flatMap(({ isNew, began }, number) => (isNew ? [[number, began ?? null]] : []))).toEqual(placements);
});

test("a hand is smooth and a card is printed", () => {
  expect(printed(laidOver([2]))).toBeGreaterThan(0.9);
  expect(printed(laidOver([2, 0, 0, 168]))).toBeLessThan(0.05);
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

test("one hard edge does not make a picture sharp", () => {
  const fine = Array.from({ length: 64 * 64 }, (_, i) => ((i + Math.floor(i / 64)) % 2 ? 110 : 90));
  const edge = Array.from({ length: 64 * 64 }, (_, i) => (i % 64 < 8 ? 250 : 0));
  expect(sharpness(edge, 64, 64)).toBeLessThan(sharpness(fine, 64, 64));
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
