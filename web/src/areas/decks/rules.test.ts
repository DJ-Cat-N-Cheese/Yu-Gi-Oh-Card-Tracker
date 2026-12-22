import { expect, test } from "vitest";

import { limitsOf } from "../../data/banLists";
import type { Summary } from "./data";
import { eachText, listName, missingCost, verdict } from "./rules";

const legality = (part: Partial<Summary["legality"]>): Summary["legality"] => ({ banlist: null, family: null, date: null, state: "not_checked", problems: [], ...part });
const price = (exact: boolean) => ({ amount: "2.00", currency: "EUR", exact }) as NonNullable<Summary["missing"][number]["price"]>;

test("allowed is said only after a check", () => {
  expect(verdict(legality({}))).toEqual({ list: "No list", kind: "open", text: "not checked" });
  expect(verdict(legality({ banlist: "TCG_2026-10-19", family: "TCG", date: "2026-10-19", state: "legal" }))).toEqual({ list: "TCG, 19 Oct 2026", kind: "good", text: "Allowed" });
  expect(verdict(legality({ banlist: "Goat_2005-04-01", family: "Goat", date: "2005-04-01", state: "within_limits", reason: "Not known" }))).toEqual({
    list: "Goat, 1 Apr 2005", kind: "open", text: "Within the limits", why: "Not known",
  });
  expect(verdict(legality({ unavailable: "Goat" })).list).toBe("Goat is not there");
});

test("one problem is named, several are counted", () => {
  const problem = { code: "too_many" as const, card_id: 1, name: "Raigeki", found: 2, allowed: 1 };
  expect(verdict(legality({ state: "not_legal", problems: [problem] })).text).toBe("Raigeki: 2 copies, 1 allowed");
  expect(verdict(legality({ state: "not_legal", problems: [problem, problem] })).text).toBe("2 problems");
});

test("limits hold for every artwork, points only for a list with points", () => {
  const library = { cardOf: new Map([[1, 0], [1001, 0]]) };
  const classic = limitsOf(library, { cards: { 1: "Forbidden", 7: "Semi-Limited" }, type: "classical" });
  expect([1, 1001, 7, 8].map(classic.allowed)).toEqual([0, 0, 2, 3]);
  expect(classic.points).toBeUndefined();
  expect(limitsOf(library, { cards: { 1001: "14" }, type: "genesys" }).points?.(1)).toBe(14);
});

test("a list without a date has its own name", () => {
  expect(listName({ name: "Goat, our house rules", family: "Goat, our house rules", date: null })).toBe("Goat, our house rules");
});

test("a price of the card, not of a printing, is said with from, and so is a sum that has one", () => {
  const missing = (...exact: boolean[]) => exact.map((one, id) => ({ card_id: id, name: null, quantity: 1, price: price(one) })) as Summary["missing"];
  const cost = { amount: "4.00", currency: "EUR" } as Summary["missing_cost"];
  expect([eachText(price(true)), eachText(price(false))]).toEqual(["€2.00", "from €2.00"]);
  expect(missingCost({ missing_cost: cost, missing: missing(true, true) })).toBe("€4.00");
  expect(missingCost({ missing_cost: cost, missing: missing(true, false) })).toBe("from €4.00");
  expect(missingCost({ missing_cost: { ...cost!, amount: null }, missing: [] })).toBeUndefined();
});
