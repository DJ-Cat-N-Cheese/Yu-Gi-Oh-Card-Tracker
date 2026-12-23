import { afterEach, expect, test, vi } from "vitest";

import { placeAt } from "./place";

const windowOf = (clientWidth: number, clientHeight: number, bar = 56) =>
  vi.stubGlobal("document", { documentElement: { clientWidth, clientHeight }, querySelector: () => ({ getBoundingClientRect: () => ({ bottom: bar }) }) });
afterEach(() => vi.unstubAllGlobals());

const card = (top: number, bottom: number, left = 150) => ({ left, right: left + 200, top, bottom });
/** From where to where it may reach. */
const reach = (height: number, { top, bottom, maxHeight }: ReturnType<typeof placeAt>) => {
  const most = maxHeight as number;
  return top !== undefined ? [top as number, (top as number) + most] : [height - (bottom as number) - most, height - (bottom as number)];
};

test("in a small window it is never too low to read, and stays in the window below the bar", () => {
  for (const [height, top, bottom] of [[420, 70, 400], [420, 90, 440], [420, -20, 380], [420, 60, 412], [600, 100, 560]] as const) {
    windowOf(500, height);
    const place = placeAt(card(top, bottom), 250);
    expect(place.maxHeight).toBeGreaterThanOrEqual(160);
    const [from, to] = reach(height, place);
    expect(from).toBeGreaterThanOrEqual(68);
    expect(to).toBeLessThanOrEqual(height - 12);
  }
});

test("a line is never covered, so the next lines can still be reached", () => {
  for (const [width, height] of [[460, 360], [700, 480]] as const) {
    windowOf(width, height);
    for (let top = 60; top + 64 < height; top += 20) {
      const place = placeAt({ left: 16, right: width - 16, top, bottom: top + 64 }, 200);
      const [from, to] = reach(height, place);
      expect(from! >= top + 64 || to! <= top).toBe(true);
      expect(place.maxHeight).toBeGreaterThanOrEqual(100);
    }
  }
});

test("a window that is lower than that gets all of its height, and never less than nothing", () => {
  windowOf(500, 240);
  expect(placeAt(card(60, 230), 250).maxHeight).toBe(240 - 68 - 12);
});

test("with room below or beside the card it leaves the card free", () => {
  windowOf(500, 900);
  expect(placeAt(card(100, 400), 250)).toMatchObject({ top: 402, maxHeight: 486 });
  windowOf(1200, 600);
  expect(placeAt(card(100, 400), 250)).toMatchObject({ left: 362, top: 100, maxHeight: 488 });
});
