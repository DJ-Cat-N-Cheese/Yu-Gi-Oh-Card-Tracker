import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { isNear, Rest } from "./rest";

const PLACE = { clientX: 100, clientY: 100 };
const close = vi.fn();
let rest: Rest;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
  close.mockClear();
  rest = new Rest(close);
});
afterEach(() => void vi.useRealTimers());

const press = () => {
  rest.pressed(PLACE);
  rest.released();
};
const passes = (ms: number) => {
  vi.advanceTimersByTime(ms);
  return close.mock.calls.length;
};

test("an empty place closes 300 ms after the last press, however much the mouse moves on it", () => {
  press();
  rest.changed(true);
  for (let at = 0; at < 29; at++) {
    rest.moved(0);
    expect(passes(10)).toBe(0);
  }
  expect(passes(10)).toBe(1);
});

test("every further press prolongs it, and a button that is held stops the time", () => {
  press();
  rest.changed(true);
  for (let times = 0; times < 6; times++) {
    expect(passes(290)).toBe(0);
    press();
  }
  rest.pressed(PLACE);
  expect(passes(2000)).toBe(0);
  rest.released();
  expect(passes(299)).toBe(0);
  expect(passes(1)).toBe(1);
});

test("a card that goes long after the press leaves its place empty for a moment all the same", () => {
  press();
  expect(passes(1500)).toBe(0);
  rest.changed(true);
  expect(passes(249)).toBe(0);
  expect(passes(1)).toBe(1);
});

test("a button that came up somewhere else counts as released, one that is held does not", () => {
  rest.pressed(PLACE);
  rest.changed(true);
  rest.moved(1);
  expect(passes(2000)).toBe(0);
  rest.moved(0);
  expect(passes(299)).toBe(0);
  expect(passes(1)).toBe(1);
});

test("a hand that slips is still at the place of the last press, the next row is not", () => {
  expect(isNear(rest.last, PLACE)).toBe(false);
  press();
  expect(isNear(rest.last, { clientX: 115, clientY: 108 })).toBe(true);
  expect(isNear(rest.last, { clientX: 100, clientY: 140 })).toBe(false);
});
