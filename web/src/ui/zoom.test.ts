import { expect, test } from "vitest";

import { movedBy, PRESSED, WHOLE, zoomAt } from "./zoom";

/** Where a place of the picture is seen. */
const seenAt = ({ scale, x, y }: typeof WHOLE, place: { x: number; y: number }) => ({ x: x + place.x * scale, y: y + place.y * scale });

test("the pressed place stays under the pointer, up to the corners", () => {
  for (const place of [{ x: 0, y: 0 }, { x: 0.4, y: 0.23 }, { x: -0.5, y: 0.5 }]) {
    const seen = seenAt(zoomAt(WHOLE, PRESSED, place), place);
    expect(seen.x).toBeCloseTo(place.x);
    expect(seen.y).toBeCloseTo(place.y);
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
