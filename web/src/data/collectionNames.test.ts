import { expect, test } from "vitest";

import { nameProblem } from "./collectionNames";

const FILES = ["Main.json", "Älter.yaml", "カード.json"];

test("a taken name is refused, also with other capitals and under another ending", () => {
  expect(nameProblem("Main", FILES)).toBe("There is a collection with this name");
  expect(nameProblem(" MAIN ", FILES)).toContain("There is already Main");
  expect(nameProblem("a\u0308lter", FILES)).toContain("There is already Älter");
  expect(nameProblem("MAIN", FILES, "Main.json")).toBeUndefined();
  expect(nameProblem("älter", FILES, "Main.json")).toContain("There is already Älter");
});

test("names that only look alike are free", () => {
  for (const name of ["Main 2", "Main+", "Alter", "魔法", "v1.5"]) expect(nameProblem(name, FILES)).toBeUndefined();
});

test("what cannot be a file name says why", () => {
  expect(nameProblem("  ", FILES)).toBe("Enter a name");
  for (const name of ["a/b", "a\\b", "..", ".hidden", "New.json", "ä".repeat(101)]) expect(nameProblem(name, FILES)).toMatch(/^Use a/);
});
