import { expect, test } from "vitest";

import type { components } from "../../api/schema";
import { besides, costsOf, dayIn, detailOf, extrasOf, figureOf, figuresOf, lineWords, periodWords, platformName, putInByMonth, signed, stepsOf, sum, textOf, timeIn, titleOf, valueByDay, yearPeriod } from "./words";

type Entry = components["schemas"]["EntryRow"];
const card = { kind: "card", key: "1001/v1-0", game: "yugioh", label: "Azure Dragon 1 DS10-EN001", facets: { language: "DE" }, info: { set_code: "DS10-EN001", rarity: "Rare" } };
const entry = (more: Partial<Entry>): Entry => ({
  id: "a", transaction_id: "t", type: "buy", state: "counted", date: "2026-12-18", platform: "cardmarket", counterparty: "Example Card Shop", currency: "EUR", total: "121.47", known: "121.47",
  paid: "121.47", original_total: null, costs: "2.20", without_price: 0, no_rate: false, lines: 11, copies: 14, cards: 14, first: { item: card, label: card.label, quantity: 1, image_id: 1001, reason: null }, on_the_way: 0, not_received: 0, taken_out: 0,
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

type Line = components["schemas"]["ResultLineOut"];
const NONE = { money_out: 0, money_in: 0, copies_sold: 0, copies_gone: 0, copies_opened: 0, copies_held: 0, value_held: 0 };
const lineOf = ({ unknown, ...more }: Partial<Omit<Line, "unknown">> & { unknown?: Partial<Line["unknown"]> }): Line => ({
  ...Object.fromEntries(["money_out", "money_in", "of_which_refunds", "cost", "sold_cost", "realized", "lost_cost", "lost_result", "held_cost", "held_cost_unpriced", "held_value", "held_value_unknown_cost", "unrealized", "on_the_way_cost", "unassigned_cost", "result"].map((name) => [name, "0.00"])),
  copies_sold: 0, copies_held: 0, packs_left: 0, provisional: false, estimated: false, unknown: { ...NONE, ...unknown }, ...more,
} as unknown as Line);
const values = (line: Line, scope: Parameters<typeof figuresOf>[1]) => figuresOf(line, scope).map(({ value }) => value);

test("a result without a price for what is held is not known, and has no other look", () => {
  const box = lineOf({ cost: "25.00", held_value: null, held_cost: "20.00", unrealized: null, copies_held: 1, result: "-5.00", unknown: { value_held: 1 } });
  expect(values(box, "all")).toEqual(["25.00", null, null]);
  expect(values(lineOf({ ...box, money_in: "4.00" }), "all")).toEqual(["25.00", "4.00", null]);
  const free = lineOf({ held_value: "7.00", held_value_unknown_cost: "7.00", copies_held: 1, unknown: { copies_held: 1 } });
  expect(values(free, "all")).toEqual([null, "7.00", null]);
  expect(values(free, "held")).toEqual([null, "7.00", null]);
});

test("a figure of which a part is missing says so", () => {
  const sold = lineOf({ cost: "2.00", money_in: null, held_value: "4.00", copies_held: 1, copies_sold: 1, result: "1.79", unknown: { money_in: 1 } });
  const [, now, result] = figuresOf(sold, "all");
  expect(now).toEqual({ value: "4.00", marks: ["an exchange rate is missing"] });
  expect(result.marks).toContain("not complete");
  expect(values(sold, "time")[1]).toBeNull();
  const expenses = figuresOf(lineOf({ money_out: "8.00", unknown: { money_out: 1 } }), "time")[0];
  expect(expenses).toEqual({ value: "8.00", marks: ["1 without a price"] });
});

test("a time: nothing sold, sold without a known cost, and a part of it", () => {
  expect(values(lineOf({}), "time")[2]).toBeUndefined();
  expect(values(lineOf({ copies_sold: 1, realized: null, unknown: { copies_sold: 1 } }), "time")[2]).toBeNull();
  expect(figuresOf(lineOf({ copies_sold: 2, realized: "1.00", unknown: { copies_sold: 1 } }), "time")[2]).toEqual({ value: "1.00", marks: ["1 without a known cost"] });
});

test("paid, now and result add up with what is named beside them, or nothing is named", () => {
  const line = lineOf({ cost: "72.50", money_in: "7.00", of_which_refunds: "5.00", lost_result: "0.00", lost_cost: "5.00", sold_cost: "1.00", realized: "1.00", held_value: "75.00", held_value_unknown_cost: "2.79", on_the_way_cost: "10.00", result: "16.71", copies_held: 9 });
  expect(besides(line)).toEqual([{ cents: 500, words: "money back for lost copies" }, { cents: 1000, words: "on the way" }, { cents: -279, words: "without a known cost" }]);
  expect(besides({ ...line, result: "16.70" })).toEqual([]);
});

test("the difference in one collection names what makes it another one than worth less cost", () => {
  const line = lineOf({ held_cost: "46.50", held_value: "54.00", held_value_unknown_cost: "5.00", unrealized: "2.50", copies_held: 9, unknown: { copies_held: 1 } });
  expect(figuresOf(line, "held")[2]).toEqual({ value: "2.50", marks: ["not complete", "−€5.00 without a known cost"] });
  const unpriced = lineOf({ held_cost: "10.00", held_cost_unpriced: "4.00", held_value: "7.00", unrealized: "1.00", copies_held: 3, unknown: { value_held: 1 } });
  expect(figuresOf(unpriced, "held")[2].marks).toEqual(["not complete", "+€4.00 paid for what has no price today"]);
  expect(figuresOf({ ...line, unrealized: "2.49" }, "held")[2].marks).toEqual(["not complete"]);
});

test("the time in an address is put the right way round", () => {
  expect(timeIn("2026-12-31", "2026-01-01")).toEqual({ from: "2026-01-01", to: "2026-12-31" });
});

test("a platform has one name, however it was written", () => {
  expect(["cardmarket", "card-market", "Card Market", "EBAY", "corner_shop", ""].map(platformName)).toEqual(["Cardmarket", "Cardmarket", "Cardmarket", "eBay", "Corner shop", ""]);
});

const words = (order: Parameters<typeof stepsOf>[0]) => stepsOf(order).map(({ at, words: missing }) => at ?? missing);
test("the way of an order: not yet is only said while something is on its way and a document gave times", () => {
  const moments = { ordered: "2026-11-03T14:02", paid: "2026-11-04T09:15", sent: null, arrived: null, tracking: null, days_until_sent: null, days_in_transit: null };
  expect(words({ moments, on_the_way: 4 })).toEqual(["2026-11-03T14:02", "2026-11-04T09:15", "not yet", "not yet"]);
  expect(words({ moments, on_the_way: 0 })).toEqual(["2026-11-03T14:02", "2026-11-04T09:15", "unknown", "unknown"]);
  expect(words({ moments: { ...moments, ordered: "2026-11-03", paid: null }, on_the_way: 4 })).toEqual(["2026-11-03", "unknown", "unknown", "not yet"]);
  expect(words({ moments: { ...moments, arrived: "2026-11-09T12:10" }, on_the_way: 4 })).toEqual(["2026-11-03T14:02", "2026-11-04T09:15", "unknown", "2026-11-09T12:10"]);
});

test("an order shows what was really paid, and beside it what had been ordered", () => {
  expect(figureOf(entry({ total: "10.75", paid: "8.65", original_total: "10.75" }))).toMatchObject({ text: "−€8.65", more: "€10.75 ordered" });
  expect(figureOf(entry({ total: "11.75", paid: "11.75", original_total: "10.75" }))).toMatchObject({ text: "−€11.75", more: "€10.75 ordered" });
  expect(figureOf(entry({ total: "10.75", paid: "9.75", original_total: null })).more).toBe("€10.75 ordered"); // only money came back
  expect(figureOf(entry({ total: "10.75", paid: "10.75", original_total: null })).more).toBe("");
  expect(figureOf(entry({ total: "10.75", paid: null, original_total: null })).text).toBe("−€10.75"); // came back in another currency
  expect(figureOf(entry({ type: "adjust", total: "1.00", first: { item: null, label: "", quantity: 0, image_id: null, reason: "refund" } }))).toMatchObject({ text: "+€1.00", more: "in the amount of its order" });
});
