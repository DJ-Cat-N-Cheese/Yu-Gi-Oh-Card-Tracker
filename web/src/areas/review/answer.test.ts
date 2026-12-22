import { expect, test } from "vitest";

import { isOnly, isOnlyCopy, missing, nameOf, nextOf, type Printing, printingAnswer } from "./answer";

const printing = (more: Partial<Printing> = {}): Printing => ({
  id: "a", card_id: 1, name: "Card", set_code: "LOB-EN001", rarity: "Common", image_id: 10, variant_id: null, set_name: "Set", source: "catalog", ...more,
}) as Printing;

test("an open language or edition has to be said; nothing is filled in", () => {
  const item = { open: ["rarity", "language", "edition"], set_code: "LOB-EN001" } as Parameters<typeof missing>[0];
  expect(missing(item, {}, printing())).toEqual(["language", "edition"]);
  expect(missing(item, { language: "DE", first_edition: false }, printing())).toEqual([]);
  // With another set code the server knows the language from it, or asks.
  expect(missing(item, { first_edition: true }, printing({ set_code: "LOB-DE001" }))).toEqual([]);
});

test("a choice is sent by its id, another printing in full, with the artwork if it is known", () => {
  const choice = printing({ image_id: null });
  expect(printingAnswer(choice, [choice])).toEqual({ choice_id: "a" });
  expect(printingAnswer(choice, [choice], 11)).toEqual({ choice_id: "a", image_id: 11 });
  expect(printingAnswer(printing({ id: "b" }), [choice])).toEqual({ card_id: 1, set_code: "LOB-EN001", rarity: "Common", image_id: 10 });
  expect(printingAnswer(printing({ id: "b", image_id: null, variant_id: "v" }), [choice])).toEqual({ card_id: 1, set_code: "LOB-EN001", rarity: "Common", variant_id: "v" });
});

test("choices are named by what they differ in", () => {
  const rarities = [printing(), printing({ id: "b", rarity: "Ultra Rare" })];
  expect(rarities.map((one) => nameOf(one, rarities))).toEqual(["Common", "Ultra Rare"]);
  const artworks = [printing(), printing({ id: "b", image_id: 11 })];
  expect(artworks.map((one) => nameOf(one, artworks))).toEqual(["Artwork 1", "Artwork 2"]);
  const codes = [printing(), printing({ id: "b", set_code: "SDK-001" })];
  expect(codes.map((one) => nameOf(one, codes))).toEqual(["LOB-EN001", "SDK-001"]);
});

test("the next card, or the one before at the end", () => {
  expect(nextOf(["a", "b", "c"], "a")).toBe("b");
  expect(nextOf(["a", "b", "c"], "c")).toBe("b");
  expect(nextOf(["a"], "a")).toBeUndefined();
});

test("a word is enough only if nothing else is open", () => {
  expect(isOnly({ open: ["edition"] }, "edition")).toBe(true);
  expect(isOnly({ open: ["rarity", "edition"] }, "edition")).toBe(false);
  expect(isOnlyCopy({ question: "possible_copy", open: [] })).toBe(true);
  expect(isOnlyCopy({ question: "possible_copy", open: ["edition"] })).toBe(false);
});
