import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Rest } from "./rest";

const BOX = { left: 100, right: 200, top: 100, bottom: 160 };
const move = (clientX: number, clientY: number, buttons = 0) => ({ clientX, clientY, buttons });
const close = vi.fn();
let rest: Rest;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
  close.mockClear();
  rest = new Rest(close);
});
afterEach(() => void vi.useRealTimers());

const press = () => {
  rest.pressed(BOX);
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
    rest.moved(move(110 + at, 120));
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
  rest.pressed(BOX);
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

test("the mouse clearly away closes it at once, a hand that slips does not", () => {
  press();
  rest.changed(true);
  rest.moved(move(210, 170));
  expect(close).not.toHaveBeenCalled();
  rest.moved(move(230, 120, 1)); // something is dragged
  expect(close).not.toHaveBeenCalled();
  rest.moved(move(230, 120));
  expect(close).toHaveBeenCalledTimes(1);
  expect(passes(2000)).toBe(1);
});
