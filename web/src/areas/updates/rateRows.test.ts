import { expect, test } from "vitest";

import type { Rate } from "../../data/rates";
import { rateRows, seemsWrong } from "./rateRows";

const rate = (currency: string): Rate => ({ currency, day: "2026-12-21", per_eur: "1.2", eur: "0.833333333333", source: "ecb" });

test("the dollar, then the currencies somebody paid in, always in the same order", () => {
  const today = ["CHF", "CZK", "GBP", "JPY", "PLN", "SEK", "USD"].map(rate);
  const codes = (used: string[]) => Object.values(rateRows({ today, used })).map((rates) => rates.map(({ currency }) => currency));
  expect(codes(["SEK", "PLN", "XXX"])).toEqual([["USD", "PLN", "SEK", "GBP", "CHF", "JPY"], ["CZK"]]);
  expect(codes(["PLN", "USD", "SEK"])).toEqual(codes(["SEK", "PLN"]));
  expect(codes([])).toEqual([["USD", "GBP", "CHF", "JPY"], ["CZK", "PLN", "SEK"]]);
});

test("a rate the wrong way round stands out, a usual change does not", () => {
  expect(seemsWrong("0,7", "1.25")).toBe(true);
  expect(seemsWrong("1,30", "1.25")).toBe(false);
});
