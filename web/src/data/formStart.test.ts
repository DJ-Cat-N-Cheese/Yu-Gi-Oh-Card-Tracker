import { describe, expect, test } from "vitest";

import { follow } from "./formStart";

const start = { name: "Lantern", notes: "Old", tags: ["Old", "Fun"] };
const opened = { start, opened: start };

describe("a form that is open while the same changes elsewhere", () => {
  test("nothing new: nothing happens", () => {
    expect(follow(opened, { ...start, notes: "Mine" }, { ...start })).toEqual({ next: opened, put: {}, conflicts: [], isNew: false });
  });

  test("untouched fields follow, typed ones stay", () => {
    const { next, put, conflicts } = follow(opened, { ...start, notes: "Mine" }, { ...start, name: "Lamp" });
    expect(put).toEqual({ name: "Lamp" });
    expect(conflicts).toEqual([]);
    expect(next.start).toEqual({ ...start, name: "Lamp" });
    expect(next.opened).toEqual(start);
  });

  test("the same field on both sides stays a question, however often it is looked at", () => {
    const [mine, live] = [{ ...start, notes: "Mine" }, { ...start, notes: "Theirs" }];
    const first = follow(opened, mine, live);
    expect(first).toMatchObject({ put: {}, conflicts: ["notes"], isNew: false });
    expect(follow(first.next, mine, live).conflicts).toEqual(["notes"]);
  });

  test("the same entered on both sides is no question", () => {
    const both = { ...start, notes: "Both" };
    expect(follow(opened, both, both)).toMatchObject({ put: {}, conflicts: [], next: { start: both, opened: both } });
  });

  test("lists are joined", () => {
    const { put, conflicts } = follow(opened, { ...start, tags: ["Old", "Fun", "Mine"] }, { ...start, tags: ["Fun", "Theirs"] });
    expect(put).toEqual({ tags: ["Fun", "Theirs", "Mine"] });
    expect(conflicts).toEqual([]);
    expect(follow(opened, { ...start, tags: ["Old"] }, { ...start, tags: ["Old", "Fun", "Theirs"] }).put).toEqual({ tags: ["Old", "Theirs"] });
  });

  test("a field that is new comes in without being called changed", () => {
    const one: Record<string, string> = { Alpha: "Alpha" };
    const { put, next } = follow({ start: one, opened: one }, one, { ...one, Beta: "Beta" });
    expect(put).toEqual({ Beta: "Beta" });
    expect(next.opened).toEqual({ Alpha: "Alpha", Beta: "Beta" });
  });
});
