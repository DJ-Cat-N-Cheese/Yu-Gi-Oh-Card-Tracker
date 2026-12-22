import { expect, test } from "vitest";

import type { Rate } from "../../data/rates";
import { rateRows, seemsWrong } from "./rateRows";

const rate = (currency: string): Rate => ({ currency, day: "2026-12-21", per_eur: "1.2", eur: "0.833333333333", source: "ecb" });

test("the currencies somebody paid in come first", () => {
  const today = ["CHF", "CZK", "GBP", "JPY", "PLN", "SEK", "USD"].map(rate);
  const { first, more } = rateRows({ today, used: ["PLN", "USD", "XXX"] });
  expect(first.map(({ currency }) => currency)).toEqual(["PLN", "USD", "GBP", "CHF", "JPY"].slice(0, first.length));
  expect([...first, ...more]).toHaveLength(today.length);
});

test("a rate the wrong way round stands out, a usual change does not", () => {
  expect(seemsWrong("0,7", "1.25")).toBe(true);
  expect(seemsWrong("1,30", "1.25")).toBe(false);
});
