import { expect, test } from "vitest";

import { checkRate, type KnownRate, rateOf, rateText, readRate, signOf } from "./currency";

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

const known = (per_eur: string): KnownRate => ({ day: "2026-01-02", per_eur, eur: `${1 / Number(per_eur)}`, source: "ecb" });

test("what a rate makes of the amount is always said", () => {
  expect(readRate("1,08", "USD", 35)).toEqual({ result: "$35.00 becomes €32.41" });
  expect(readRate("0.92", "USD", 35)).toEqual({ result: "$35.00 becomes €38.04" }); // nothing to compare with
  expect(readRate("163.45", "JPY", 35)).toEqual({ result: "¥35 becomes €0.21" });
  expect(readRate("1.08", "USD", null)?.result).toBe("$100.00 becomes €92.59");
  expect([readRate("", "USD", 35), readRate("1.", "USD", 35), readRate("0", "USD", 35)]).toEqual([undefined, undefined, undefined]);
});

test("a rate the wrong way round, or far from that of the day, is named with both readings", () => {
  expect(readRate("0.9604", "USD", 35, known("1.0412"))?.doubt).toBe("Is this the wrong way round? $35.00 becomes €36.44, the other way round €33.61.");
  expect(readRate("0.0061", "JPY", 35, known("163.45"))?.doubt).toBe("Is this the wrong way round? ¥35 becomes €5,737.70, the other way round €0.21.");
  expect(readRate("1.06", "CHF", 50, known("0.94"))?.doubt).toContain("wrong way round");
  expect(readRate("108", "USD", 35, known("1.08"))?.doubt).toBe("Is this right? $35.00 becomes €0.32, with the rate of that day €32.41.");
  // Another bank, a fee, another day: no doubt.
  for (const [typed, day] of [["1.08", "1.0412"], ["0.97", "0.94"], ["170", "163.45"], ["1", "1.01"], ["7.46", "7.4604"]] as const) {
    expect(readRate(typed, "USD", 35, known(day))?.doubt, `${typed} beside ${day}`).toBeUndefined();
  }
});
