import { expect, test } from "vitest";

import { packWorth, type Pull } from "../../data/openings";
import { changedText } from "./data";
import { bestFirst, closedLots, closedWorth, codeOf, freeName, isWhole, leftText, type Lot, notScanned, pullName, shownPrice, signed, worthOf } from "./words";

const pull = (id: string, amount: string | null, more: Partial<Pull> = {}): Pull => ({
  id, pack: 1, estimated: false, value: amount === null ? null : { amount }, item: { label: `Card ${id} DS10-EN001`, info: { set_code: "DS10-EN001" } }, ...more,
} as unknown as Pull);

test("the name of a pulled card is without its set code", () => {
  expect(pullName(pull("a", "1.00"))).toBe("Card a");
  expect(codeOf(pull("a", "1.00"))).toBe("DS10-EN001");
});

test("the best card comes first, a guessed or missing price last", () => {
  const all = [pull("none", null), pull("guess", "99.00", { estimated: true }), pull("low", "0.10"), pull("high", "3.00")];
  expect(bestFirst(all).slice(0, 2).map(({ id }) => id)).toEqual(["high", "low"]);
});

test("a pack is worth at least what is known", () => {
  expect(packWorth([pull("a", "0.10"), pull("b", "0.20"), pull("c", "5.00", { pack: 2 } as Partial<Pull>)], 1)).toEqual({ cents: 30, atLeast: false });
  expect(packWorth([pull("a", "0.10"), pull("b", null)], 1)).toEqual({ cents: 10, atLeast: true });
});

test("what is not known is never 0", () => {
  const stock = { sealed: 2, known_cost: "10.00", unknown_cost_copies: 0 };
  const worth = (more: object, price: object | null) => worthOf({ stock: { ...stock, ...more }, price } as unknown as Parameters<typeof worthOf>[0]);
  expect(worth({}, { amount: "7.50" })).toEqual({ paid: 1000, today: 1500, difference: 500 });
  expect(worth({}, null)).toEqual({ paid: 1000, today: undefined, difference: undefined });
  expect(worth({ unknown_cost_copies: 1 }, { amount: "7.50" }).difference).toBeUndefined();
  expect(worth({ known_cost: null, unknown_cost_copies: 2 }, { amount: "7.50" }).paid).toBeUndefined();
});

test("a mere offer is shown as one, and counts in no sum", () => {
  const item = { stock: { sealed: 2, known_cost: "10.00", unknown_cost_copies: 0 }, price: { amount: null }, offer: { amount: "295.00", currency: "EUR", date: "2026-12-22" } } as unknown as Parameters<typeof shownPrice>[0];
  // Nobody offers two for twice the price: the offer of one stands for itself.
  expect(shownPrice(item)).toEqual({ amount: 295, currency: "EUR", state: "offer_only", date: "2026-12-22" });
  expect(worthOf(item)).toEqual({ paid: 1000, today: undefined, difference: undefined });
  expect(shownPrice({ ...item, offer: null }).state).toBe("none");
  const priced = { ...item, price: { amount: "7.50", currency: "EUR", confidence: "high", price_date: "2026-12-22" } } as unknown as typeof item;
  expect(shownPrice(priced)).toMatchObject({ amount: 15, state: "normal" });
});

test("a second box of the same product gets a number, ordered copies cannot be opened", () => {
  expect(freeName("Box", [])).toBe("Box");
  expect(freeName("Box", [{ name: "Box" }, { name: "Box 2" }])).toBe("Box 3");
  expect(closedLots([{ remaining: 2, expected: 2 }, { remaining: 2, expected: 1 }] as Lot[])).toHaveLength(1);
});

test("signs", () => {
  expect([signed(310), signed(0), signed(-310)]).toEqual(["+€3.10", "€0.00", expect.stringContaining("€3.10")]);
});

const box = (worth: object | null) => ({ packs: { unopened: 3, total: 4, closed_worth: worth }, cards: { recorded: 2, expected: 8 } }) as unknown as Parameters<typeof leftText>[0];
test("closed packs have a value only if somebody knows one", () => {
  expect(leftText(box({ amount: "9.30", by_share: false }))).toBe("3 of 4 packs closed (€9.30 today), 2 of 8 cards recorded");
  expect(closedWorth(box({ amount: "9.30", by_share: true }))).toBe("about €9.30");
  expect(closedWorth(box({ amount: null, by_share: false }))).toBeUndefined();
  expect(leftText(box(null))).toBe("3 of 4 packs closed, 2 of 8 cards recorded");
});

test("what another device changed is said in one line", () => {
  const seen = { name: "Box", type: "booster_box", packs_per_box: 24, set_codes: ["DS22"] } as Parameters<typeof changedText>[1];
  expect(changedText(seen, { ...seen, name: "New", packs_per_box: 36, set_codes: ["DS10"], note: "a" })).toBe("Changed meanwhile (Name: New, Set, Packs: 36, Note). Close this and look again.");
  expect(changedText(undefined, seen)).toBe("Changed meanwhile. Close this and look again.");
});

test("packs that nobody scanned leave no verdict", () => {
  expect([isWhole(over(0)), isWhole(over(2)), notScanned(over(2)), notScanned(over(2, "running"))]).toEqual([true, false, 2, 0]);
});
const over = (unopened: number, status = "finished") => ({ status, packs: { unopened }, cards: { not_recorded: 0, undecided: 0 }, cost: { cards_without_price: 0 }, result: { difference: "1.00" } }) as unknown as Parameters<typeof isWhole>[0];

test("an old price is said as on the page of its set, not as a doubtful one", () => {
  const price = { amount: "76.95", currency: "EUR", confidence: "low", price_date: "2026-11-01" };
  const item = { stock: { sealed: 1 }, price, offer: null, price_state: "normal" } as unknown as Parameters<typeof shownPrice>[0];
  expect(shownPrice(item)).toMatchObject({ state: "normal", date: "2026-11-01" });
  expect(shownPrice({ ...item, price_state: null }).state).toBe("low");
});
