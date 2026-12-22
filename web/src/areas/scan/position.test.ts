import { expect, test } from "vitest";

import { askedFor, pageProblem, positionOf, slotProblem, typedOf } from "./position";

test("a binder is asked for page and slot, everything else only for what is there already", () => {
  expect(askedFor(null, "Binder")).toBe("slot");
  expect(askedFor("P3-S5", "Box")).toBe("slot");
  expect(askedFor("Div: Traps", "Box")).toBe("section");
  expect(askedFor("Traps", "Binder")).toBe("section");
  expect(askedFor(null, "Box")).toBeUndefined();
  expect(askedFor(null, undefined)).toBeUndefined();
});

test("what nobody changed stays as it was, also in an unusual form", () => {
  for (const position of ["P3-S5", " p3 - s5", "Div: Traps", "top left"]) expect(positionOf(typedOf(position), position, askedFor(position, "Binder"))).toBe(position);
});

test("page and slot make one position, and both or none of them are needed", () => {
  const typed = { page: "3", slot: "5", section: "" };
  expect(positionOf(typed, null, "slot")).toBe("P3-S5");
  expect(positionOf({ ...typed, page: "", slot: "" }, "P1-S1", "slot")).toBeNull();
  expect(pageProblem({ ...typed, page: "" })).toBe("Enter the page too");
  expect(slotProblem({ ...typed, slot: " " })).toBe("Enter the slot too");
  expect([pageProblem(typed), slotProblem(typed)]).toEqual([undefined, undefined]);
  for (const wrong of ["0", "-1", "a", "1.5", "101"]) expect(slotProblem({ ...typed, slot: wrong })).toBe("Enter 1 to 100");
});

test("a section keeps the form in which boxes store it", () => {
  expect(positionOf({ page: "", slot: "", section: " Spells " }, "Div: Traps", "section")).toBe("Div: Spells");
  expect(positionOf({ page: "", slot: "", section: "" }, "Div: Traps", "section")).toBeNull();
});
