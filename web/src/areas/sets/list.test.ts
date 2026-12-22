import { expect, test } from "vitest";

import { setProgress } from "../../data/query/sets";
import { testLibrary } from "../../data/testLibrary";
import { listSets, readSort, type SetFilter, sortText } from "./list";

const TODAY = "2026-06-01";
const library = testLibrary(
  [
    { id: 1, name: "A", printings: [{ code: "OLD-1", rarity: "Rare" }, { code: "NEW-1", rarity: "Common" }, { code: "SOON-1", rarity: "Common" }, { code: "WHEN-1", rarity: "Common" }] },
    { id: 2, name: "B", printings: [{ code: "OLD-2", rarity: "Common" }] },
  ],
  [{ id: 1, code: "OLD-1", rarity: "Rare" }, { id: 1, code: "NEW-1", rarity: "Common" }],
  { OLD: "2020-01-01", NEW: "2026-01-01", SOON: "2026-07-01" },
);
const ALL: SetFilter = { text: "", state: "all", from: null, to: null, least: null, most: null };
const list = (filter: Partial<SetFilter>, sort = "-released") =>
  listSets(library, setProgress(library), { ...ALL, ...filter }, readSort(sort, true), TODAY).map((set) => library.sets[set]!.code);

test("the newest is first, and one without a day last in both directions", () => {
  expect(list({})).toEqual(["SOON", "NEW", "OLD", "WHEN"]);
  expect(list({}, "released")).toEqual(["OLD", "NEW", "SOON", "WHEN"]);
});

test("every order", () => {
  expect(list({}, "code")).toEqual(["NEW", "OLD", "SOON", "WHEN"]);
  expect(list({}, "-name")).toEqual(["WHEN", "SOON", "OLD", "NEW"]);
  expect(list({}, "-cards")[0]).toBe("OLD");
  expect(list({}, "-complete").slice(0, 2)).toEqual(["NEW", "OLD"]);
  expect(sortText(readSort("nonsense", true))).toBe("-released");
  expect(sortText(readSort("-complete", false))).toBe("-released");
});

test("started, complete and coming are three different things", () => {
  expect(list({ state: "started" })).toEqual(["OLD"]);
  expect(list({ state: "complete" })).toEqual(["NEW"]);
  expect(list({ state: "soon" })).toEqual(["SOON"]);
});

test("a search finds names and codes, and the limits include their ends", () => {
  expect(list({ text: "set new" })).toEqual(["NEW"]);
  expect(list({ from: "2020-01-01", to: "2026-01-01" })).toEqual(["NEW", "OLD"]);
  expect(list({ least: 2 })).toEqual(["OLD"]);
  expect(list({ most: 1 })).toEqual(["SOON", "NEW", "WHEN"]);
});
