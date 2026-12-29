import { expect, test } from "vitest";

import { amountOf, askedElsewhere, askWords, centsOf, changeWords, foundWords, checkWords, isLeftOut, ratesUsed, readWords, rowRate, rowWords, saveLabel, savedWords, stepWords } from "./words";

const saves = { copies: 0, removed: 0, removed_stacks: 0, prices: 0, expected: 0, sealed: 0, purchase: false, open_rows: 0, left_out: 0, new_storages: 0, new_prices: 0, kept_storages: 0 } as unknown as Parameters<typeof savedWords>[0];
const label = (mode: string, more: object = {}, before = 5) => saveLabel({ options: { mode }, saves: { ...saves, ...more }, preview: { before, after: 7 } } as Parameters<typeof saveLabel>[0]);

test("the button says what it does", () => {
  expect(label("add", { copies: 1 })).toBe("Import 1 copy");
  expect(label("add", { copies: 1200 })).toBe("Import 1,200 copies");
  expect(label("add", { purchase: true })).toBe("Save the order");
  expect(label("replace")).toBe("Replace 5 copies");
  expect(label("replace", {}, 0)).toBe("Import 7 copies"); // there is nothing to replace
  expect(label("subtract", { removed: 2 })).toBe("Take away 2 copies");
  expect(label("prices_only", { prices: 1, new_prices: 2 })).toBe("Fill in prices for 2 cards");
  expect(label("prices_only", { prices: 1 })).toBe("Fill in dates");
  expect(label("prices_only", { prices: 2, new_prices: 3, copies: 1 })).toBe("Save: 1 card added, prices for 3 cards");
});

// The page goes by the codes of the server; the sentences can be worded anew at any time.
test("what the page asks for itself is not said twice", () => {
  expect(askedElsewhere({ block_code: "currency" })).toBe(true);
  expect(askedElsewhere({ block_code: "rate" })).toBe(true);
  expect(askedElsewhere({ block_code: null })).toBe(false);
  expect(label("prices_only", { purchase: true })).toBe("Save the order");
  expect(savedWords({ ...saves, prices: 2 }, "replace")).toBe("2 entries changed");
  expect(savedWords({ ...saves, prices: 2, kept_storages: 1 }, "replace")).toBe("2 entries changed, 1 empty storage kept");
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
  expect(rowWords({ status: "adds_to_existing", reason: "Worded anew.", reason_code: null, before_quantity: 1 })).toBe("1 copy already");
  expect(rowWords({ status: "adds_to_existing", reason: "Worded anew.", reason_code: "arrival", before_quantity: 1 })).toBe("Worded anew.");
  expect(rowWords({ status: "skipped", reason: "You took it off.", reason_code: "left_out", before_quantity: 1 })).toBe("Left out");
  expect(rowWords({ status: "skipped", reason: "Taken off; 2 copies go.", reason_code: "left_out_removes", before_quantity: 2 })).toBe("Taken off; 2 copies go.");
  expect(["left_out", "left_out_removes", null].map((code) => isLeftOut({ reason_code: code as "left_out" }))).toEqual([true, true, false]);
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
  expect(checkWords({ price_unclear: true })).toBe("Which price?");
  expect(checkWords({ price_unclear: false })).toBe("Please check");
  expect(centsOf(null)).toBeUndefined();
  expect(centsOf("1234.56")).toBe(123456);
  expect(amountOf(null)).toBeNull();
  expect(amountOf(5)).toBe("0.05");
});

test("the dates of a document are named in their order, with the time if it is known", () => {
  expect(stepWords({ arrived: "2026-11-09", ordered: "2026-11-03T14:02", sent: null, tracking: "LX000000000DE" })).toEqual([["Ordered", "3 November 2026, 14:02"], ["Arrived", "9 November 2026"]]);
  expect(askedElsewhere({ block_code: "again" })).toBe(true);
});

test("a line says which of its cards are there already", () => {
  const row = { kind: "card", arrived: 2, there: null, similar: 0, choose: [], found: 1, unpriced: 1, added_copies: 0, places: [{ storage: "Binder A", copies: 1 }] } as unknown as Parameters<typeof foundWords>[0];
  const [there, add] = [{ mode: "prices_only" as const, overwrite_prices: false }, { mode: "add" as const, overwrite_prices: false }];
  expect(foundWords(row, add)).toBe("");
  expect(foundWords(row, there)).toBe("1 of 2 found in Binder A");
  expect(foundWords({ ...row, added_copies: 2 }, there)).toBe(""); // the rows are older than the mode
  expect(foundWords({ ...row, there: 1, added_copies: 1 }, add)).toBe("1 of 2 found in Binder A, 1 will be added");
  expect(foundWords({ ...row, found: 2, unpriced: 0, places: [{ storage: null, copies: 1 }, { storage: "Binder A", copies: 1 }] }, there)).toBe("2 of 2 found in Binder A and no storage, with a price already");
  expect(foundWords({ ...row, found: 0, unpriced: 0, places: [] }, there)).toBe("Not found");
  expect(foundWords({ ...row, found: 0, similar: 2, places: [] }, there)).toBe("Not found, but 2 with another condition, language or edition");
  const unclear = { ...row, found: 2, unpriced: 0, places: [], choose: [{ storage: null, position: null, copies: 2 }, { storage: "Box", position: null, copies: 5 }] };
  expect(foundWords(unclear, { ...there, overwrite_prices: true })).toBe("2 of 2 found in Box or no storage. Which ones are they?");
  expect(foundWords(unclear, there)).toBe("2 of 2 found in Box or no storage, with a price already");
  expect(foundWords({ ...row, there: 0 }, there)).toBe("");
});

test("a line of an order says what came instead, what was not there and what came back", () => {
  const printing = { card_id: 5, variant_id: "v", name: "Emerald Dragon 5", set_code: "DS15-DE005", rarity: "Common", image_id: null } as unknown as NonNullable<Parameters<typeof changeWords>[0]["printing"]>;
  const row = {
    name: "Emerald Dragon 5", printing, language: "DE", condition: "Near Mint", first_edition: false, was: null, added: false, note: "", refunded_on: null, quantity: 2, unit_amount: "3.20", currency: "EUR",
    not_received: { missing: 0, not_sent: 0, cancelled: 0, refunded: null },
  } as unknown as Parameters<typeof changeWords>[0];
  expect(changeWords(row)).toBe("");
  const was = { replaced: false, kind: "card" as const, name: "Emerald Dragon 5", printing: { ...printing, set_code: "DS15-EN005" }, language: "EN", condition: "Near Mint", first_edition: false, quantity: 2, unit_amount: "3.20" } as unknown as NonNullable<typeof row.was>;
  expect(changeWords({ ...row, was })).toBe("German instead of English");
  expect(changeWords({ ...row, was: { ...was, replaced: true, name: "Frozen Dragon 6", printing: null }, note: "Sold out" })).toBe("Instead of Frozen Dragon 6. Sold out");
  expect(changeWords({ ...row, was: { ...was, language: "DE", printing, unit_amount: "4.00" } })).toBe("€4.00 on the order");
  expect(changeWords({ ...row, not_received: { ...row.not_received, not_sent: 1, refunded: "3.20" }, refunded_on: "2026-12-04" })).toBe("1 of 2 missing");
  expect(changeWords({ ...row, not_received: { ...row.not_received, cancelled: 1, missing: 1 } })).toBe("Missing");
  expect(changeWords({ ...row, not_received: { ...row.not_received, refunded: "3.20" }, refunded_on: "2026-12-04" })).toBe("€3.20 back on 4 December 2026");
  expect(changeWords({ ...row, added: true, note: "A gift" })).toBe("Added. A gift");
});
