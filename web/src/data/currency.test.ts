import { expect, test } from "vitest";

import { checkRate, rateOf, signOf } from "./currency";

test("a rate is taken as people type it, and nothing else", () => {
  expect(["0.92", "0,92", " 1 ", "0.00612"].map(checkRate)).toEqual([undefined, undefined, undefined, undefined]);
  expect(["", "0", "0,00", "1.234,5", "-1", "1e3", "about 1"].every((text) => checkRate(text) !== undefined)).toBe(true);
  expect([rateOf("0,92"), rateOf(" ")]).toEqual(["0.92", null]);
  expect([signOf("EUR"), signOf("CHF")]).toEqual(["€", "CHF"]);
});
