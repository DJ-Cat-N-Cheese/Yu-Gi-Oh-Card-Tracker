import { expect, test } from "vitest";

import { onPlane, placeInView, planeOf } from "./frames";

test("a phone's whole picture is followed, a webcam's middle", () => {
  expect(planeOf(1080, 1920, 0)).toEqual({ width: 1080, height: 1920, crop: { x: 0, y: 0, width: 1080, height: 1920 } });
  expect(planeOf(1920, 1080, 0).crop).toEqual({ x: 656.25, y: 0, width: 607.5, height: 1080 });
  expect(planeOf(1920, 1080, 90)).toMatchObject({ width: 1080, height: 1920, crop: { width: 1080 } });
  expect(planeOf(640, 480, 90).crop).toMatchObject({ width: 360, height: 640, x: 60, y: 0 });
});

test("a cell has its place in the upright picture", () => {
  expect(onPlane(planeOf(1920, 1080, 0), [67.5, 120])).toEqual([960, 540]);
});

test("the card's place is in the middle of the view, without a gap at the edges", () => {
  const phone = placeInView(planeOf(1080, 1920, 0), 390, 480, 93 / 240);
  expect(phone.scale).toBeCloseTo(0.361, 3);
  expect(phone.top).toBeCloseTo(240 - (93 / 240) * 693.3, 0);
  expect(placeInView(planeOf(1920, 1080, 0), 718, 471, 93 / 240).top).toBeCloseTo(0);
});
