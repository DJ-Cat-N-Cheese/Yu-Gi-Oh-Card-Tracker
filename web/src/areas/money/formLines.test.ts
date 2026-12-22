import { expect, test } from "vitest";

import type { EntryDetail, EntryInput } from "./data";

import { differences, inputOf, momentsOf, newLine, sourcesFor, standsForPaid, type Stack, takeFrom, totalOf } from "./formLines";

const stack = (quantity: number, storage: string | null): Stack => ({ quantity, storage, condition: "Near Mint", language: "EN", first_edition: false, position: null });

test("sold copies leave the chosen stack first", () => {
  const stacks = [stack(2, "Box"), stack(3, null)];
  expect(takeFrom(stacks, 1, 4)).toEqual([stack(3, null), stack(1, "Box")]);
  expect(takeFrom(stacks, 0, 1)).toEqual([stack(1, "Box")]);
  expect(takeFrom(stacks, 0, 6)).toBeUndefined();
});

test("copies nobody recorded a purchase for are sold with an unknown cost", () => {
  expect(sourcesFor({ kind: "oldest" }, 3, 2)).toEqual({ sources: undefined, unknown: 1 });
  expect(sourcesFor({ kind: "oldest" }, 2, 2)).toEqual({ sources: undefined, unknown: undefined });
  expect(sourcesFor({ kind: "unknown" }, 2, 5)).toEqual({ sources: undefined, unknown: 2 });
  expect(sourcesFor({ kind: "lot", lot: "t:1" }, 2, 5)).toEqual({ sources: [{ lot: "t:1", quantity: 2 }], unknown: undefined });
});

test("a price nobody entered is sent as unknown and makes the sum unknown", () => {
  const line = { ...newLine(), label: "Sleeves" };
  expect(inputOf(line, "expense")).toMatchObject({ amount: null, quantity: 1 });
  expect(inputOf({ ...line, cents: 0 }, "expense").amount).toBe("0.00");
  expect(totalOf([line, { ...line, cents: 5 }])).toBeNull();
  expect(totalOf([{ ...line, cents: 10 }, { ...line, cents: 5 }])).toBe(15);
});

test("two states of an entry: only what differs, in words", () => {
  const now = { date: "2026-11-02", received_on: null, platform: "cardmarket", counterparty: "Shop", reference: null, note: "", currency: "USD", fx_rate: "0.8", stated_total: "9.00", extras: [], line_list: [{ item: null, label: "Sleeves", quantity: 1, amount: "5.00" }] } as unknown as EntryDetail;
  const mine: EntryInput = { type: "buy", date: "2026-11-01", platform: "Cardmarket", counterparty: "Shop", currency: "USD", fx_rate: "0.8", note: "Mine", extras: [{ kind: "shipping", amount: "1.80", note: "" }], lines: [{ label: "Sleeves", quantity: 1, amount: null }] };
  expect(differences(now, mine)).toEqual([
    { label: "Date", now: "2 Nov 2026", mine: "1 Nov 2026" }, { label: "Items", now: "1 copy, Sleeves, $5.00", mine: "1 copy, Sleeves, price not known" },
    { label: "Postage", now: "", mine: "$1.80" }, { label: "Notes", now: "", mine: "Mine" },
  ]);
});

test("the days of the way are sent only if one of them changed, and a day that stays keeps the time of the document", () => {
  const before = { ordered: "2026-11-03T14:02", paid: "2026-11-04T09:15", sent: null, arrived: null, tracking: null, days_until_sent: null, days_in_transit: null };
  const same = { own: "2026-11-03", beside: "2026-11-04", sent: null, received: null, tracking: "" };
  expect(momentsOf(before, "2026-11-03", same)).toEqual({});
  expect(momentsOf(before, "2026-11-03", { ...same, sent: "2026-11-05", tracking: "RX1" })).toEqual({ moments: { ordered: "2026-11-03T14:02", paid: "2026-11-04T09:15", sent: "2026-11-05", arrived: null, tracking: "RX1" } });
  expect(momentsOf(before, "2026-11-03", { ...same, beside: null })).toEqual({ moments: { ordered: "2026-11-03T14:02", paid: null, sent: null, arrived: null, tracking: null } });
  expect(momentsOf(before, "2026-11-03", { ...same, own: "2026-11-02", beside: "2026-11-06" }).moments).toMatchObject({ ordered: "2026-11-02", paid: "2026-11-06" });
});

test("where the day of the entry is the one of the payment, the other field is the day of the order", () => {
  const before = { ordered: "2026-11-02", paid: "2026-11-03T09:15", sent: null, arrived: null, tracking: null, days_until_sent: null, days_in_transit: null };
  expect(standsForPaid(before, "2026-11-03")).toBe(true);
  expect(momentsOf(before, "2026-11-03", { own: "2026-11-03", beside: "2026-11-01", sent: null, received: null, tracking: "" }).moments).toMatchObject({ ordered: "2026-11-01", paid: "2026-11-03T09:15" });
  const unknown = { ...before, ordered: null, paid: null };
  expect(standsForPaid(unknown, "2026-11-03")).toBe(false);
  const only = { own: "2026-11-03", beside: null, sent: "2026-11-05", received: null, tracking: "" };
  expect(momentsOf(unknown, "2026-11-03", only).moments).toMatchObject({ ordered: null, sent: "2026-11-05" });
  expect(momentsOf(unknown, "2026-11-03", { ...only, beside: "2026-11-04" }).moments).toMatchObject({ ordered: "2026-11-03", paid: "2026-11-04" });
});
