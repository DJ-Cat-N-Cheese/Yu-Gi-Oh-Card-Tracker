import { expect, test } from "vitest";

import { contentsOf, type Storage } from "../../data/storages";
import { testLibrary } from "../../data/testLibrary";
import { binderOf, describe, freeSlots, placeSearch, sectionsOf, slotsOf } from "./layout";

const storage = (values: Partial<Storage>) => ({ name: "Blue", type: "Binder", description: "", layout_type: "none", dividers: [], ...values }) as Storage;
const cards = [{ id: 1, name: "One", printings: [{ code: "AB-EN001", rarity: "Common", cents: 150 }, { code: "AB-EN002", rarity: "Common" }] }];
const copy = (storageName: string | null, quantity = 1, code = "AB-EN001") => ({ id: 1, code, rarity: "Common", storage: storageName, quantity });
/** A library whose stacks have these positions. */
function placed(positions: (string | null)[]) {
  const library = testLibrary(cards, positions.map((_, index) => copy("Blue", index + 1)));
  return { ...library, stacks: { ...library.stacks, position: positions } };
}

test("a binder without numbers has those it always had, other storages have no pages", () => {
  expect(binderOf(storage({ layout_type: "binder" }))).toEqual({ pages: 20, rows: 3, cols: 3 });
  expect(binderOf(storage({}))).toBeUndefined();
  expect(describe(storage({ layout_type: "binder", pages: 1, rows: 4, cols: 3 }))).toBe("Binder, 1 page of 12");
  expect(describe(storage({ type: "Box", layout_type: "box", dividers: ["A", "B"] }))).toBe("Box, 2 sections");
});

test("what is in no slot of the binder is not lost", () => {
  const library = placed(["P1-S1", "p1-s1", "P9-S1", "P1-S10", null, "Div: Traps"]);
  const { slots, without } = slotsOf({ pages: 2, rows: 3, cols: 3 }, library, [0, 1, 2, 3, 4, 5]);
  expect([...slots]).toEqual([["P1-S1", [0, 1]]]);
  expect(without).toEqual([2, 3, 4, 5]);
});

test("free slots go on over the pages, start where they should and end with the binder", () => {
  const binder = { pages: 2, rows: 1, cols: 2 };
  expect(freeSlots(binder, new Set(["P1-S2"]), 9)).toEqual(["P1-S1", "P2-S1", "P2-S2"]);
  expect(freeSlots(binder, new Set(), 1, { page: 2, slot: 2 })).toEqual(["P2-S2"]);
});

test("sections: those of the box in their order, then those only cards have", () => {
  const library = placed(["Div: Zebra", "Div: Traps", "Div: Alpha", null]);
  expect(sectionsOf(storage({ layout_type: "box", dividers: ["Traps", "Empty"] }), library, [0, 1, 2, 3])).toEqual(["Traps", "Empty", "Alpha", "Zebra"]);
});

test("a typed place is a place, a name is not", () => {
  expect(placeSearch("p2", [])?.("P2-S4")).toBe(true);
  expect(placeSearch("p2", [])?.("P20-S4")).toBe(false);
  expect(placeSearch("P2-S4", [])?.("P2-S5")).toBe(false);
  expect(placeSearch("traps", ["Traps"])?.("Div: Traps")).toBe(true);
  expect(placeSearch("Dragon", ["Traps"])).toBeUndefined();
});

test("each storage has its copies and value, the most valuable first", () => {
  const library = testLibrary(cards, [copy("Blue", 2, "AB-EN002"), copy("Blue", 3), copy(null)]);
  const contents = contentsOf(library);
  expect(contents.get("Blue")).toMatchObject({ stacks: [1, 0], copies: 5, value: { amount: 4.5, copiesWithoutPrice: 2 } });
  expect(contents.get(null)).toMatchObject({ copies: 1 });
});
