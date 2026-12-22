import { expect, test } from "vitest";

import { ApiError } from "../api/errors";
import { isReplaced, wholeCatalog } from "./catalog";
import { idOfPrinting, printingWithId } from "./library";
import { testLibrary, testSources } from "./testLibrary";

test("the last whole catalog stays until cards, printings and prices of the new one are there", () => {
  const { cards, printings, prices } = testSources([{ id: 1, name: "One", printings: [{ code: "AAA-EN001", rarity: "Rare", cents: 5 }] }]);
  const next = { cards: { ...cards, version: "2" }, printings: { ...printings, version: "2" }, prices: { ...prices, catalog: "2" } };
  const first = wholeCatalog(undefined, { cards, printings });
  expect(first).toEqual({ cards, printings, prices: undefined }); // cards do not wait for their prices
  const old = wholeCatalog(first, { cards, printings, prices })!;
  expect(old.prices).toBe(prices);
  for (const parts of [{ cards: next.cards, printings, prices }, { ...next, prices }, { ...next, prices: undefined }, { ...next, cards: undefined }]) {
    expect(wholeCatalog(old, parts)).toBe(old);
  }
  expect(wholeCatalog(old, next)).toEqual(next);
  expect(wholeCatalog(old, { ...next, prices: "failed" })).toEqual({ ...next, prices: "failed" });
});

test("a part whose version ended has not failed until the manifest was read again", () => {
  const ended = { error: new ApiError(404, { code: "version_changed" }), errorUpdatedAt: 20 };
  expect(isReplaced(ended, { error: null, dataUpdatedAt: 10 })).toBe(true);
  expect(isReplaced(ended, { error: null, dataUpdatedAt: 30 })).toBe(false); // the new manifest names it again
  expect(isReplaced(ended, { error: new Error("no answer"), dataUpdatedAt: 10 })).toBe(false);
  expect(isReplaced({ ...ended, error: new ApiError(500, undefined) }, { error: null, dataUpdatedAt: 10 })).toBe(false);
});

test("a printing is found by its id, wherever it stands by then", () => {
  const [one, two] = [{ code: "AAA-EN001", rarity: "Rare" }, { code: "BBB-EN001", rarity: "Rare" }];
  const before = testLibrary([{ id: 1, name: "One", printings: [one, two] }]);
  const after = testLibrary([{ id: 1, name: "One", printings: [{ code: "NEW-EN001", rarity: "Rare" }, two] }]);
  expect([printingWithId(after, 0, idOfPrinting(before, 1)), printingWithId(after, 0, idOfPrinting(before, 0))]).toEqual([1, undefined]);
});
