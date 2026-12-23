import { expect, test } from "vitest";

import { movedBy, nearTo, PRESSED, WHOLE, zoomAt } from "./zoom";

/** Where a place of the picture is seen. */
const seenAt = ({ scale, x, y }: typeof WHOLE, place: { x: number; y: number }) => ({ x: x + place.x * scale, y: y + place.y * scale });

test("the pressed place stays under the pointer, up to the corners", () => {
  for (const place of [{ x: 0, y: 0 }, { x: 0.4, y: 0.23 }, { x: -0.5, y: 0.5 }]) {
    const seen = seenAt(zoomAt(WHOLE, PRESSED, place), place);
    expect(seen.x).toBeCloseTo(place.x);
    expect(seen.y).toBeCloseTo(place.y);
  }
});

test("a press by finger brings the place to the middle, and the set code is seen from its first to its last letter", () => {
  expect(seenAt(nearTo({ x: 0.1, y: -0.2 }), { x: 0.1, y: -0.2 }).x).toBeCloseTo(0);
  const half = 390 / 358 / 2; // of a phone's window, as a share of the picture in it
  for (const x of [0.2, 0.26, 0.4]) { // pressed on the code, which stands between 0.58 and 0.94 of the width
    expect(seenAt(nearTo({ x, y: 0.23 }), { x: 0.08, y: 0.23 }).x).toBeGreaterThan(-half);
    expect(seenAt(nearTo({ x, y: 0.23 }), { x: 0.44, y: 0.23 }).x).toBeLessThan(half);
  }
});

test("back to one is the whole picture, wherever it was", () => {
  expect(zoomAt(zoomAt(WHOLE, 4, { x: 0.4, y: -0.3 }), 0.2, { x: -0.2, y: 0.1 })).toEqual(WHOLE);
});

test("it is never larger than eight times and never moved out of sight", () => {
  expect(zoomAt(WHOLE, 50).scale).toBe(8);
  expect(movedBy(zoomAt(WHOLE, 3), 9, -9)).toEqual({ scale: 3, x: 1, y: -1 });
  expect(movedBy(WHOLE, 0.3, 0.3)).toEqual(WHOLE);
});
