import { expect, test } from "vitest";

import { aroundChange, changedPart } from "./changedPart";

test("only the part that differs is marked, also if one text has more", () => {
  expect(changedPart("DS12-E002", "DS12-EN002")).toEqual({ from: ["DS12-E", "", "002"], to: ["DS12-E", "N", "002"] });
  expect(changedPart("LOB-DE001", "LOB-EN001").to).toEqual(["LOB-", "EN", "001"]);
  expect(changedPart("AAB", "AB")).toEqual({ from: ["A", "A", "B"], to: ["A", "", "B"] });
  expect(changedPart("same", "same").from).toEqual(["same", "", ""]);
});

test("a long text begins shortly before the difference", () => {
  const same = "Fictional words that are the same in both of them and go on for a while. ";
  const { from, to } = aroundChange(`${same}Draw 1 card. ${"More. ".repeat(30)}`, `${same}Draw 2 cards. ${"More. ".repeat(30)}`);
  expect(from).toMatch(/^… .*Draw 1 card\..* …$/);
  expect(to).toMatch(/^… .*Draw 2 cards\..* …$/);
  expect(from.length).toBeLessThan(100);
});
