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

test.each([0, 90, 180, 270] as const)("turned by %i, the whole picture is seen in every view, in the middle and as large as it fits", (rotation) => {
  for (const [videoWidth, videoHeight] of [[1920, 1080], [1080, 1920], [640, 480]] as const) {
    for (const [width, height] of [[718, 471], [390, 480], [844, 300], [600, 900]] as const) {
      const plane = planeOf(videoWidth, videoHeight, rotation);
      const { left, top, scale } = placeInView(plane, width, height);
      expect(left).toBeCloseTo(width - left - plane.width * scale);
      expect(top).toBeCloseTo(height - top - plane.height * scale);
      expect(Math.min(left, top)).toBeCloseTo(0);
    }
  }
});
