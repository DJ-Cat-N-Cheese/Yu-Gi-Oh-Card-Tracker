import { expect, test } from "vitest";

import { freeName, nameProblem } from "./collectionNames";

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

test("one name on a Mac or on Windows is one name here", () => {
  for (const [taken, wanted] of [["Straße", "STRASSE"], ["strasse", "Straße"], ["Caf\u00E9", "CAFE\u0301"]]) {
    expect(nameProblem(wanted!, [`${taken}.json`])).toBe(`There is already ${taken}, which is the same name`);
  }
});

test("what Windows refuses is refused everywhere", () => {
  for (const name of ["a:b", "a?b", "a*b", "<a>", 'a"b', "a|b", "a\tb", "a\nb", "trail.", "%2e%2e", "a／b"]) expect(nameProblem(name, [])).toMatch(/^Use a name without/);
  for (const name of ["CON", "nul", "com1.x", "LPT¹"]) expect(nameProblem(name, [])).toContain("Windows keeps this name");
  for (const name of ["Console", "com", "100 % holo", "Nullify"]) expect(nameProblem(name, [])).toBeUndefined();
});

test("a free name like a taken one", () => {
  expect(freeName("Straße", ["Straße.json", "STRASSE 2.json"])).toBe("Straße 3");
});
