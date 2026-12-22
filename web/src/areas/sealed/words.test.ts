import { expect, test } from "vitest";

import { packWorth, type Pull } from "../../data/openings";
import { bestFirst, closedLots, codeOf, freeName, type Lot, pullName, signed, worthOf } from "./words";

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

test("a second box of the same product gets a number, ordered copies cannot be opened", () => {
  expect(freeName("Box", [])).toBe("Box");
  expect(freeName("Box", [{ name: "Box" }, { name: "Box 2" }])).toBe("Box 3");
  expect(closedLots([{ remaining: 2, expected: 2 }, { remaining: 2, expected: 1 }] as Lot[])).toHaveLength(1);
});

test("signs", () => {
  expect([signed(310), signed(0), signed(-310)]).toEqual(["+€3.10", "€0.00", expect.stringContaining("€3.10")]);
});
