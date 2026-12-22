import { expect, test } from "vitest";

import { amountOf, askedElsewhere, askWords, centsOf, checkWords, ratesUsed, readWords, rowRate, rowWords, saveLabel, savedWords, stepWords } from "./words";

const saves = { copies: 0, removed: 0, removed_stacks: 0, prices: 0, expected: 0, sealed: 0, purchase: false, open_rows: 0, left_out: 0, new_storages: 0, new_prices: 0, kept_storages: 0 } as unknown as Parameters<typeof savedWords>[0];
const label = (mode: string, more: object = {}, before = 5) => saveLabel({ options: { mode }, saves: { ...saves, ...more }, preview: { before, after: 7 } } as Parameters<typeof saveLabel>[0]);

test("the button says what it does", () => {
  expect(label("add", { copies: 1 })).toBe("Import 1 copy");
  expect(label("add", { copies: 1200 })).toBe("Import 1,200 copies");
  expect(label("add", { purchase: true })).toBe("Save the order");
  expect(label("replace")).toBe("Replace 5 copies");
  expect(label("replace", {}, 0)).toBe("Import 7 copies"); // there is nothing to replace
  expect(label("subtract", { removed: 2 })).toBe("Take away 2 copies");
  expect(label("prices_only", { prices: 1 })).toBe("Fill in 1 stack");
});

test("what the page asks for itself is not said twice", () => {
  expect(askedElsewhere("Say in which currency the prices without a sign are.")).toBe(true);
  expect(askedElsewhere("2 prices are in GBP and USD. Enter the rate, or import without them.")).toBe(true);
  expect(askedElsewhere("Choose the collection.")).toBe(false);
  expect(label("prices_only", { purchase: true })).toBe("Save the order");
  expect(savedWords({ ...saves, prices: 2 }, "replace")).toBe("2 stacks changed");
  expect(savedWords({ ...saves, prices: 2, kept_storages: 1 }, "replace")).toBe("2 stacks changed, 1 empty storage kept");
});

test("what was saved, and what is still open", () => {
  expect(savedWords({ ...saves, copies: 3, expected: 1, open_rows: 2 })).toBe("3 copies added, 1 copy on the way. 2 rows left to decide");
  expect(readWords({ rows: 4, counts: { needs_decision: 1, unread: 2 } as never })).toBe("4 rows read: 1 to decide, 2 not readable.");
});

test("rows say in a word what is asked", () => {
  const row = { status: "needs_decision", kind: "card", reason: "Long reason.", alternatives: [], alternatives_total: 0, printing: null, product_alternatives: [] } as unknown as Parameters<typeof askWords>[0];
  expect(askWords(row)).toBe("Not found");
  expect(askWords({ ...row, alternatives_total: 3 })).toBe("Which printing?");
  expect(askWords({ ...row, kind: "sealed" })).toBe("New product?");
  expect(askWords({ ...row, kind: "unread" })).toBe("Not readable");
  expect(rowWords({ status: "adds_to_existing", reason: "", before_quantity: 1 })).toBe("1 copy already");
});

test("the exchange rate of a price is said with its day", () => {
  const use = { currency: "USD", prices: 1, eur: "0.5", day: "2026-03-05" };
  expect(ratesUsed({ ...use, basis: "day" }, "2")).toBe("1 price in USD, with the rate of 5 March 2026: 1 € = 2 USD");
  expect(ratesUsed({ ...use, basis: "day", prices: 3, eur: null, day: null }, "")).toBe("3 prices in USD, each with the rate of its own day");
  expect(ratesUsed({ ...use, basis: "today" }, "2")).toBe("1 price in USD without a date, so today's rate is used: 1 € = 2 USD");
  expect(ratesUsed({ ...use, basis: "typed", day: null }, "2")).toBe("1 price in USD, with the rate you entered: 1 € = 2 USD");
  expect(rowRate({ eur: "0.5", basis: "day", day: "2026-03-05" }, "USD", "2")).toBe("1 € = 2 USD on 5 March 2026");
  expect(rowRate({ eur: "0.5", basis: "today", day: "2026-12-22" }, "USD", "2")).toBe("1 € = 2 USD today, no date");
});

test("an unclear price is asked, and unknown is never 0", () => {
  expect(checkWords({ notes: ["The price '1.500' can be read in two ways; enter it."], unit_amount: null })).toBe("Which price?");
  expect(checkWords({ notes: ["The language was assumed."], unit_amount: "1.00" })).toBe("Please check");
  expect(centsOf(null)).toBeUndefined();
  expect(centsOf("1234.56")).toBe(123456);
  expect(amountOf(null)).toBeNull();
  expect(amountOf(5)).toBe("0.05");
});

test("the dates of a document are named in their order, with the time if it is known", () => {
  expect(stepWords({ arrived: "2026-11-09", ordered: "2026-11-03T14:02", sent: null, tracking: "LX000000000DE" })).toEqual([["Ordered", "3 November 2026, 14:02"], ["Arrived", "9 November 2026"]]);
  expect(askedElsewhere("This order was saved before. Its cards would be added a second time.")).toBe(true);
});
