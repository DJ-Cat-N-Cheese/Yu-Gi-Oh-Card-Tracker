import { expect, test } from "vitest";

import { comparePositions, positionWords, readSection, readSlot, sectionPosition, slotName } from "./positions";

test("slots and sections are read as today's app writes them", () => {
  expect(readSlot("P3-S5")).toEqual({ page: 3, slot: 5 });
  expect(readSlot("p12-s4")).toEqual({ page: 12, slot: 4 });
  expect(readSlot("Div: P3")).toBeUndefined();
  expect(slotName({ page: 3, slot: 5 })).toBe("P3-S5");
  expect(readSection(sectionPosition("Hand traps"))).toBe("Hand traps");
  expect(readSection("Hand traps")).toBe("Hand traps");
  expect([readSection("P3-S5"), readSection(" "), readSection(null)]).toEqual([undefined, undefined, undefined]);
  expect([positionWords("P3-S5"), positionWords("Div: Traps"), positionWords("top shelf")]).toEqual(["Page 3, slot 5", "Traps", "top shelf"]);
});

test("sorted like the pages of a binder, then sections, then the rest", () => {
  expect([null, "Div: b", "P10-S1", "P2-S11", "a", "P2-S2"].toSorted(comparePositions)).toEqual(["P2-S2", "P2-S11", "P10-S1", "a", "Div: b", null]);
});
