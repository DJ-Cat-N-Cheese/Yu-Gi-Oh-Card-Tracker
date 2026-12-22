import { expect, test } from "vitest";

import { copyWords, editionOf, stacksOfCard, summarise } from "./copies";
import { entryOf, traitsOf } from "./library";
import { testLibrary } from "./testLibrary";

const library = testLibrary(
  [{ id: 1, name: "A", printings: [{ code: "AAA-EN001", rarity: "Rare" }, { code: "LC01-EN001", rarity: "Common" }] }],
  [
    { id: 1, code: "AAA-EN001", rarity: "Rare", quantity: 2, language: "EN" },
    { id: 1, code: "AAA-EN001", rarity: "Rare", quantity: 1, language: "de", condition: "Played", first: true, storage: "Blue Binder" },
    { id: 1, code: "AAA-EN001", rarity: "Rare", quantity: 0, language: "JP" },
    { id: 1, code: "LC01-EN001", rarity: "Common", language: "EN" },
  ],
);

test("a tile says what is unusual about some of its copies, and everything in words", () => {
  const all = summarise(library, stacksOfCard(library, 0));
  expect(all.copies).toBe(4);
  expect(all.languages.map(({ label }) => label)).toEqual(["English", "German"]); // the empty stack does not count
  expect(all.marks.map(({ sign, copies, all: every }) => [sign, copies, every])).toEqual([["PL", 1, false], ["1st", 1, false], ["LE", 1, false]]);
  expect(all.words).toEqual(["2 x English, Near Mint, No storage", "German, Played, 1st edition, Blue Binder", "English, Near Mint, Limited Edition, No storage"]);
  expect(summarise(library, [1]).marks.every(({ all: every }) => every)).toBe(true);
});

test("an edition is only named where it is certain", () => {
  expect(editionOf({ firstEdition: false })).toBeUndefined();
  expect(editionOf({ firstEdition: true, limited: true })?.sign).toBe("1st");
  expect(copyWords({ language: { id: "EN", label: "English" }, condition: { id: "Near Mint", label: "Near Mint", short: "NM" }, firstEdition: false })).toBe("English, Near Mint");
});

test("a stack is named to the server as it is stored, with what the page shows", () => {
  expect(entryOf(library, 1)).toEqual({
    card_id: 1, variant_id: "1|AAA-EN001|Rare", condition: "Played", language: "de", first_edition: true,
    storage_location: "Blue Binder", storage_position: null, expected_quantity: 1,
  });
  expect(traitsOf(library, 1).language.id).toBe("DE");
});
