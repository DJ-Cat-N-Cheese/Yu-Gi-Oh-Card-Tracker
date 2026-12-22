import { expect, test } from "vitest";

import { insteadWords, type Thing, thingOf, withNote } from "./orderWords";

const card: Thing = { name: "Emerald Dragon 5", code: "DS15-EN005", rarity: "Ultra Rare", language: "EN", condition: "Near Mint", first: false };

test("what came is said against what had been ordered", () => {
  expect(insteadWords(card, { ...card, language: "DE", code: "DS15-DE005" })).toBe("German instead of English");
  expect(insteadWords(card, { ...card, condition: "Good", first: true })).toBe("Good instead of Near Mint, 1st Edition instead of Unlimited");
  expect(insteadWords({ ...card, first: undefined, condition: "" }, { ...card, first: true, condition: "Good" })).toBe("Good, 1st Edition");
  expect(insteadWords(card, { ...card, name: "Silent Dragon 2" })).toBe("Instead of Emerald Dragon 5");
  expect(insteadWords(card, card, true)).toBe("Instead of Emerald Dragon 5");
  expect(insteadWords(card, card)).toBe("");
});

test("another printing of the same card is named: a code without letters is the old one", () => {
  expect(insteadWords(card, { ...card, code: "DS15-005" })).toBe("DS15-005 instead of DS15-EN005");
  expect(insteadWords(card, { ...card, rarity: "Common" })).toBe("Common instead of Ultra Rare");
});

test("an item of the ledger and a note", () => {
  const item = { kind: "card" as const, key: "1/v", game: "yugioh", label: "Emerald Dragon 5 DS15-EN005", facets: { language: "EN", condition: "Near Mint", edition: "unlimited" }, info: { set_code: "DS15-EN005", rarity: "Ultra Rare" } };
  expect(thingOf(item)).toEqual(card);
  expect(withNote("Instead of X", "")).toBe("Instead of X");
  expect(withNote("Instead of X", "Sold out")).toBe("Instead of X. Sold out");
  expect(withNote("", "A gift")).toBe("A gift");
});
