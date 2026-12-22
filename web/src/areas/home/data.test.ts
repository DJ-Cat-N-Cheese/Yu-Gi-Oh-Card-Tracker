import { expect, test } from "vitest";

import type { Library } from "../../data/library";
import { pricesWords } from "../../data/money";
import { percent, priceDays } from "./data";
import { linesOf } from "./Waiting";

test("a small part never becomes nothing", () => {
  expect(percent(0, 0)).toBe("0 %");
  expect(percent(1, 45_048)).toBe("under 0.1 %");
  expect(percent(268, 14_178)).toBe("1.9 %");
  expect(percent(5, 5)).toBe("100 %");
});

test("what waits says what to do; what is not known is not a line", () => {
  const nothing = { scans_to_check: null, openings: [], imports: [], failed_updates: [], own_changes: null, card_questions: null, to_claim: null, money: null, failed: ["scans_to_check" as const] };
  expect(linesOf(nothing)).toEqual([]);
  const lines = linesOf({
    ...nothing,
    failed: [],
    scans_to_check: 1,
    openings: [{ id: "a", name: "Glorious Victors", pack: 10, packs_closed: 14 }, { id: "b", name: "", pack: null, packs_closed: null }],
    imports: [{ id: "c", filename: null, kind: "csv", rows: 1 }],
    failed_updates: ["Prices", "Cards"],
    own_changes: { missing: 3, damaged: false },
    card_questions: { rarity: 1, no_rarity: 1, artwork: 1 },
    to_claim: { copies: 1, shops: ["Example Card Shop"], amounts: { EUR: 2.7 }, without_price: 0 },
  });
  expect(lines.map(({ title, detail }) => [title, detail])).toEqual([
    ["3 of your changes to cards are missing", "Bring back or leave out"], ["Continue pack 10", "Glorious Victors, 14 packs still closed"], ["Continue opening", undefined], ["1 scan to check", undefined],
    ["Finish an import", "1 row"], ["1 card not received", "Example Card Shop, €2.70 to claim back"], ["3 questions about card data", "Rarities and artworks"], ["2 updates failed", "Prices, Cards"],
  ]);
  const claim = (to_claim: object) => linesOf({ ...nothing, to_claim: { copies: 2, shops: [], amounts: {}, without_price: 2, ...to_claim } }).map(({ title, detail }) => [title, detail]);
  expect(claim({})).toEqual([["2 cards not received", undefined]]);
  expect(claim({ shops: ["A", "B", "C"], amounts: { EUR: 1, USD: 2 } })).toEqual([["2 cards not received", "3 sellers, €1.00 + $2.00 to claim back"]]);
  expect(linesOf({ ...nothing, card_questions: { many_changes: 1 } }).map(({ title, detail, to }) => [title, detail, to])).toEqual([["1 question about card data", undefined, "/updates/questions"]]);
  const own = (missing: number, damaged: boolean) => linesOf({ ...nothing, own_changes: { missing, damaged } }).map(({ title, to }) => [title, to]);
  expect(own(1, false)).toEqual([["1 of your changes to cards is missing", "/updates"]]);
  expect(own(0, true)).toEqual([["The file with your changes to cards is damaged", "/updates"]]);
  expect(own(0, false)).toEqual([]);
});

test("the value says from which days its prices are", () => {
  const library = { printings: { cents: Int32Array.of(100, 200, -1, 300, 400), priceState: ["normal", "low", "none", "card", "normal"], priceDate: ["2026-03-02", "2026-12-22", null, "2025-01-01", "2024-01-01"] } } as unknown as Library;
  expect(priceDays(library, [0, 1, 2, 3])).toEqual(["2026-03-02", "2026-12-22"]);
  expect(priceDays(library, [2, 3])).toBeNull();
  expect(pricesWords("2026-03-02", "2026-12-22")).toBe("Prices from 2 March 2026 to 22 December 2026");
  expect(pricesWords("2026-12-22", "2026-12-22")).toBe("Prices from 22 December 2026");
  expect(pricesWords(null, null)).toBeNull();
});
