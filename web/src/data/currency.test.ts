import { expect, test } from "vitest";

import { checkRate, rateOf, rateText, signOf } from "./currency";

test("a rate is taken as people type it, and nothing else", () => {
  expect(["0.92", "0,92", " 1 ", "0.00612"].map(checkRate)).toEqual([undefined, undefined, undefined, undefined]);
  expect(["", "0", "0,00", "1.234,5", "-1", "1e3", "about 1"].every((text) => checkRate(text) !== undefined)).toBe(true);
  expect([rateOf("1,25"), rateOf("163"), rateOf(" ")]).toEqual(["0.8", "0.0061349693", null]);
  expect([signOf("EUR"), signOf("CHF")]).toEqual(["€", "CHF"]);
});

test("a rate is typed as one euro in dollars, kept as euros for one dollar, and comes back as it was typed", () => {
  for (const typed of ["1.08", "1.16", "1.0823", "163", "0.8412", "25.31", "1"]) expect(rateText(rateOf(typed))).toBe(typed);
  expect(rateText("0.92")).toBe("1.08696");
  expect(rateOf("1.08696", "0.92")).toBe("0.92"); // nobody changed it
  expect(rateText(null)).toBe("");
});
