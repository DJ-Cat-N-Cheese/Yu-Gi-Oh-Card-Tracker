import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { Gathered } from "./liveChannel";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

test("many changes at once load the lists at once, and then only from time to time", () => {
  const runs: string[][] = [];
  const gathered = new Gathered<string>((items) => runs.push(items), 1000);
  gathered.add(["decks"]);
  expect(runs).toEqual([["decks"]]);
  for (let time = 0; time < 15; time++) {
    gathered.add(time % 2 ? ["decks"] : ["app"]);
    vi.advanceTimersByTime(100);
  }
  vi.advanceTimersByTime(5000);
  expect(runs).toEqual([["decks"], ["app", "decks"], ["app", "decks"]]);
  gathered.add(["images"]);
  expect(runs).toHaveLength(4);
});
