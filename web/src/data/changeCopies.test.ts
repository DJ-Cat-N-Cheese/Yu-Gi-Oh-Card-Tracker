import { expect, test } from "vitest";

import { changeOperations, changeWords, codeChanges } from "./changeCopies";
import { entryOf } from "./library";
import { testLibrary } from "./testLibrary";

const CARDS = [
  { id: 1, name: "Azure", images: [1, 11], printings: [{ code: "AB-EN001", rarity: "Common" }, { code: "AB-DE001", rarity: "Common" }, { code: "AB-EN001", rarity: "Rare" }] },
  { id: 2, name: "Crimson", printings: [{ code: "AB-EN002", rarity: "Common" }] },
];

test("changing many sends only what becomes different, with the code of the new language", () => {
  const library = testLibrary(CARDS, [
    { id: 1, code: "AB-EN001", rarity: "Common", language: "EN", storage: "Blue" },
    { id: 2, code: "AB-DE002", rarity: "Common", language: "DE", storage: null },
  ]);
  const entry = (stack: number) => entryOf(library, stack);
  expect(changeOperations(library, [0, 1], { language: "DE" })).toMatchObject([{ op: "edit", changes: { language: "DE" }, printing: { set_code: "AB-DE001", rarity: "Common", image_id: 1 } }]);
  expect(changeOperations(library, [0, 1], { storage: null })).toEqual([{ op: "edit", entry: entry(0), changes: { storage_location: null } }]);
  expect(changeOperations(library, [0, 1], { firstEdition: false })).toEqual([]);
});

test("the button says what happens to the copies, not what was chosen", () => {
  const library = testLibrary(CARDS, [
    { id: 1, code: "AB-DE001", rarity: "Common", language: "DE", storage: null, quantity: 2 },
    { id: 2, code: "AB-EN002", rarity: "Common", language: "EN", storage: "Blue", quantity: 3 },
    { id: 1, code: "AB-EN001", rarity: "Rare", language: "EN", storage: null },
  ]);
  const words = (stacks: number[]) => changeWords(changeOperations(library, stacks, { language: "DE", storage: "Blue" }));
  expect(words([0])).toEqual({ button: "Move 2 copies", done: "Moved 2 copies" });
  expect(words([1]).button).toBe("Change 3 copies");
  expect(words([2]).button).toBe("Change and move 1 copy");
  expect(words([0, 1])).toEqual({ button: "Change 3, move 2 copies", done: "Changed 3, moved 2 copies" });
  expect(words([0, 1, 2]).button).toBe("Change 4, move 3 copies");
});

test("of a stack that is picked in part only so many change", () => {
  const library = testLibrary(CARDS, [{ id: 1, code: "AB-EN001", rarity: "Common", quantity: 3, position: "P1-S2" }, { id: 2, code: "AB-EN002", rarity: "Common", quantity: 2 }]);
  const operations = changeOperations(library, [0, 1], { language: "DE", firstEdition: true }, (stack) => [2, 2][stack]!);
  expect(operations).toMatchObject([{ copies: 2, entry: { expected_quantity: 3, storage_position: "P1-S2" }, changes: { language: "DE", first_edition: true } }, { entry: { expected_quantity: 2 } }]);
  expect(operations[1]).not.toHaveProperty("copies");
  expect(changeWords(operations).button).toBe("Change 4 copies");
});

test("a printing that the catalog does not have stays one in the new language", () => {
  const library = testLibrary(CARDS, [{ id: 2, code: "ZZ-EN999", rarity: "Common" }]);
  expect(changeOperations(library, [0], { language: "DE" })).toMatchObject([{ printing: { set_code: "ZZ-DE999", not_in_catalog: true } }]);
});

test("says which copies get another set code with the language", () => {
  const library = testLibrary([{ id: 1, name: "A", printings: [{ code: "AB-EN001", rarity: "Common" }, { code: "CD-002", rarity: "Common" }] }], [
    { id: 1, code: "CD-002", rarity: "Common", quantity: 4 }, // no letters for a language: the same in every one
    { id: 1, code: "AB-EN001", rarity: "Common", quantity: 3 },
  ]);
  expect(codeChanges(library, changeOperations(library, [0, 1], { language: "DE" }, () => 2))).toEqual({ copies: 2, from: "AB-EN001", to: "AB-DE001" });
  expect(codeChanges(library, changeOperations(library, [0, 1], { condition: "Played" }))).toBeUndefined();
});
