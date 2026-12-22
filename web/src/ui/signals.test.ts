import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { type Signal, Signals } from "./signals";

let given: Signal[];
let signals: Signals;
beforeEach(() => {
  vi.useFakeTimers();
  given = [];
  signals = new Signals((signal) => given.push(signal), () => Date.now());
});
afterEach(() => vi.useRealTimers());

test("at most one signal in 400 ms", () => {
  signals.give("recognised");
  vi.advanceTimersByTime(200);
  signals.give("recognised");
  signals.give("unreadable");
  vi.advanceTimersByTime(1000);
  expect(given).toEqual(["recognised"]);
  signals.give("unreadable");
  expect(given).toEqual(["recognised", "unreadable"]);
});

test("a question is never swallowed", () => {
  signals.give("recognised");
  vi.advanceTimersByTime(100);
  signals.give("question");
  signals.give("recognised");
  expect(given).toEqual(["recognised"]);
  vi.advanceTimersByTime(300);
  expect(given).toEqual(["recognised", "question"]);
});
