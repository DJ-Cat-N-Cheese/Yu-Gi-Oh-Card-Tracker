import { expect, test } from "vitest";

import { ApiError } from "../../api/errors";
import { asksEdition, isOnly, isPrintingClear, nameOf, neededBy, nextOf, type Printing, printingAnswer } from "./answer";

const printing = (more: Partial<Printing> = {}): Printing => ({
  id: "a", card_id: 1, name: "Card", set_code: "LOB-EN001", rarity: "Common", image_id: 10, variant_id: null, set_name: "Set", source: "catalog", ...more,
}) as Printing;

const refused = (code: string, current?: unknown) => neededBy(new ApiError(422, { code, detail: "Because.", current } as ConstructorParameters<typeof ApiError>[1]));
test("the edition is asked for by the page, the rest by the server; nothing is filled in", () => {
  expect(asksEdition({ open: ["rarity", "language", "edition"] }, {})).toBe(true);
  expect(asksEdition({ open: ["edition"] }, { first_edition: false })).toBe(false);
  expect(asksEdition({ open: ["language"] }, {})).toBe(false);
  expect(refused("language_needed", { code_language: "DE" })).toEqual({ part: "language", first: "DE", why: undefined });
  expect(refused("language_needed", { code_language: null })).toEqual({ part: "language", first: undefined, why: undefined });
  expect(refused("contradiction", { code_language: "FR" })).toEqual({ part: "language", first: "FR", why: "Because." });
  expect(refused("item_changed")).toBeUndefined();
  expect(neededBy(new Error("lost"))).toBeUndefined();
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
  expect(isPrintingClear({ open: [] })).toBe(true);
  expect(isPrintingClear({ open: ["edition", "language"] })).toBe(true);
  expect(isPrintingClear({ open: ["rarity", "edition"] })).toBe(false);
});
