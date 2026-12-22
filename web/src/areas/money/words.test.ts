import { expect, test } from "vitest";

import type { components } from "../../api/schema";
import { costsOf, dayIn, detailOf, extrasOf, figureOf, lineWords, periodWords, putInByMonth, signed, sum, textOf, titleOf, valueByDay, yearPeriod } from "./words";

type Entry = components["schemas"]["EntryRow"];
const card = { kind: "card", key: "1001/v1-0", game: "yugioh", label: "Azure Dragon 1 DS10-EN001", facets: { language: "DE" }, info: { set_code: "DS10-EN001", rarity: "Rare" } };
const entry = (more: Partial<Entry>): Entry => ({
  id: "a", transaction_id: "t", type: "buy", state: "counted", date: "2026-12-18", platform: "cardmarket", counterparty: "Example Card Shop", currency: "EUR", total: "121.47", known: "121.47",
  costs: "2.20", without_price: 0, no_rate: false, lines: 11, copies: 14, cards: 14, first: { item: card, label: card.label, quantity: 1, image_id: 1001, reason: null }, on_the_way: 0, not_received: 0, taken_out: 0,
  cost: null, result: null, ...more,
});

test("a row says who, when, what and how much", () => {
  const bought = entry({ not_received: 1 });
  expect(titleOf(bought)).toBe("Example Card Shop");
  expect(detailOf(bought)).toEqual({ facts: "18 Dec 2026, Cardmarket, 14 cards", look: "1 not received" });
  expect(figureOf(bought).text).toBe("−€121.47");

  expect(detailOf(entry({ taken_out: 1 })).look).toBe("1 taken out again");

  const sold = entry({ type: "sell", lines: 1, copies: 1, cards: 1, total: "44.00", costs: "4.00", cost: "26.00" });
  expect(titleOf(sold)).toBe("Sold: Azure Dragon 1");
  expect(detailOf(sold).facts).toBe("18 Dec 2026, Cardmarket, fees and postage €4.00, bought for €26.00");
  expect(figureOf(sold)).toMatchObject({ text: "+€44.00", look: "money-good" });
});

test("what is not known is said, never shown as 0", () => {
  expect(figureOf(entry({ total: null, known: "0.00" }))).toMatchObject({ text: "not known", more: "" });
  expect(figureOf(entry({ total: null, known: "5.00" })).more).toBe("€5.00 is known");
  expect(detailOf(entry({ type: "sell", cost: null })).facts).toContain("cost not known");
  expect(sum(["1.10", null])).toBeNull();
  expect(signed(null)).toBe("not known");
});

test("an undone import and an order without a date say that they do not count", () => {
  expect(detailOf(entry({ state: "undone" })).look).toBe("import undone");
  expect(detailOf(entry({ state: "no_date", date: null }))).toEqual({ facts: "No date, Cardmarket, 14 cards", look: "not counted" });
});

test("cents add up without rounding", () => {
  expect(sum(["0.10", "0.20", "-0.05"])).toBe("0.25");
  expect(textOf(-5)).toBe("-0.05");
  expect(sum(Array.from({ length: 1000 }, () => "0.01"))).toBe("10.00");
});

test("costs nobody changed keep their notes", () => {
  const before = [{ kind: "shipping", amount: "1.80", note: "letter" }, { kind: "shipping", amount: "-2.00", note: "" }, { kind: "fee", amount: "0.40", note: "trustee" }, { kind: "discount", amount: "-1.00", note: "coupon" }] as const;
  expect(costsOf(before)).toEqual({ postage: 180, received: 200, fees: 40, other: 0, discount: 100 });
  expect(extrasOf(costsOf(before), before)).toEqual([before[0], before[1], before[2], before[3]]);
  expect(extrasOf({ ...costsOf(before), fees: 50, discount: 0 }, before)).toEqual([before[0], before[1], { kind: "fee", amount: "0.50", note: "" }]);
});

test("names of lines and of times", () => {
  expect(lineWords({ item: card, label: card.label })).toEqual({ name: "Azure Dragon 1", code: "DS10-EN001", rarity: "Rare", language: "DE" });
  expect(lineWords({ item: null, label: "Sleeves" }).name).toBe("Sleeves");
  expect(periodWords(yearPeriod(2026))).toBe("2026");
  expect(periodWords({ from: "2026-03-01", to: null })).toBe("Since 1 Mar 2026");
  expect(dayIn("2026-13-45")).toBeNull();
});

test("values of several collections are added day by day, and money at the end of a month", () => {
  expect(valueByDay([[{ date: "2026-01-01", value: "1.00" }, { date: "2026-01-03", value: "2.00" }], [{ date: "2026-01-02", value: "0.10" }]]).map(({ cents }) => cents)).toEqual([100, 110, 210]);
  const days = putInByMonth([{ month: "2026-11", net_so_far: "5.00" }, { month: "2026-12", net_so_far: null }], "2026-12-22");
  expect(days).toHaveLength(1);
  expect(days[0]!.cents).toBe(500);
});
