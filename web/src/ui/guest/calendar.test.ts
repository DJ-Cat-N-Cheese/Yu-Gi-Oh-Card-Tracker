import { expect, test } from "vitest";

import { called, decide, type Diary, highestMark, shortKey } from "./calendar";

const DIARY: Diary = { since: "2026-01-01", marks: { a: 100 } };

test("never on the first day, and decided once a day", () => {
  const first = decide(undefined, "2026-01-01", 0, "a", 50);
  expect(first.does).toBe("nothing");
  expect(decide(first.diary, "2026-01-01", 0, "a", 50).does).toBe("nothing");
  const next = decide(first.diary, "2026-01-02", 0.4, "a", 50);
  expect(next.does).toBe("walk");
  expect(decide(next.diary, "2026-01-02", 0, "a", 50).does).toBe("nothing");
  const unlucky = decide(first.diary, "2026-01-02", 0.5, "a", 50);
  expect(unlucky.does).toBe("nothing");
  expect(decide(unlucky.diary, "2026-01-02", 0, "a", 50).does).toBe("nothing");
});

test("a mark is celebrated once, also if several were passed, and never on the day of a walk", () => {
  const walked = decide(DIARY, "2026-01-02", 0, "a", 120);
  expect(decide(walked.diary, "2026-01-02", 0, "a", 1200).does).toBe("nothing");
  const passed = decide(walked.diary, "2026-01-03", 0.9, "a", 1200);
  expect(passed).toEqual({ does: "run", diary: { since: "2026-01-01", decided: "2026-01-03", marks: { a: 1000 } } });
  expect(decide(passed.diary, "2026-01-04", 0.9, "a", 1100).does).toBe("nothing");
  expect(decide(passed.diary, "2026-01-04", 0.9, "a", 400).does).toBe("nothing");
});

test("another collection is not celebrated for what it has already, nor all of them together", () => {
  expect(decide(DIARY, "2026-01-02", 0.9, "b", 6000)).toMatchObject({ does: "nothing", diary: { marks: { a: 100, b: 5000 } } });
  expect(decide(DIARY, "2026-01-02", 0.9, undefined, 6000)).toMatchObject({ does: "nothing", diary: { marks: { a: 100 } } });
});

test("marks and keys", () => {
  expect([99, 100, 4999, 5000].map(highestMark)).toEqual([0, 100, 1000, 5000]);
  expect(shortKey("Demo.json")).not.toContain("Demo");
  expect(shortKey("Demo.json")).not.toBe(shortKey("Dem0.json"));
});

test("called by hand, it stays away for the rest of the day; a mark is celebrated the next day", () => {
  const diary = called(DIARY, "2026-03-01");
  expect(decide(diary, "2026-03-01", 0, "a", 600)).toEqual({ diary, does: "nothing" });
  expect(decide(diary, "2026-03-02", 0.9, "a", 600).does).toBe("run");
  expect(called(undefined, "2026-03-01")).toEqual({ since: "2026-03-01", decided: "2026-03-01", marks: {} });
});
