import { expect, test } from "vitest";

import { entryOf } from "../../data/library";
import { EMPTY_FILTER } from "../../data/query/filter";
import { evaluate, sortBy } from "../../data/query/evaluate";
import { testLibrary } from "../../data/testLibrary";
import { addOperation, changeOperations, changeWords, deckInCatalog, oncePerPrinting, onePerPrinting, stacksInAllLanguages, withoutPrinting } from "./copies";
import { joined } from "./useAddCopies";

const CARDS = [
  { id: 1, name: "Azure", images: [1, 11], printings: [{ code: "AB-EN001", rarity: "Common" }, { code: "AB-DE001", rarity: "Common" }, { code: "AB-EN001", rarity: "Rare" }, { code: "AB-EN001", rarity: "Common", image: 11 }] },
  { id: 2, name: "Crimson", printings: [{ code: "AB-EN002", rarity: "Common" }] },
];
const NEW = { language: "EN", condition: "Near Mint", firstEdition: false, storage: null };
const all = (library: ReturnType<typeof testLibrary>, language: string) => {
  const result = oncePerPrinting(evaluate(library, { filter: EMPTY_FILTER, sort: sortBy("set_code"), view: "printings" }), onePerPrinting(library, language));
  return Array.from(result.printing, (printing) => `${library.printings.code[printing]} ${library.rarities[library.printings.rarity[printing]!]!.short} ${library.printings.image[printing] ?? ""}`.trim()).toSorted();
};

test("a printing in several languages is there once, in the wanted one; rarities and artworks stay apart", () => {
  const library = testLibrary(CARDS, []);
  expect(all(library, "EN")).toEqual(["AB-EN001 C", "AB-EN001 C 11", "AB-EN001 R", "AB-EN002 C"]);
  expect(all(library, "DE")).toEqual(["AB-DE001 C", "AB-EN001 C 11", "AB-EN001 R", "AB-EN002 C"]);
});

test("cards without a known printing are named", () => {
  const library = testLibrary([...CARDS, { id: 3, name: "Lost", printings: [] }], []);
  expect(withoutPrinting(library, evaluate(library, { filter: EMPTY_FILTER, sort: sortBy("name"), view: "cards" }))).toEqual([2]);
});

test("copies in every language count for the printing", () => {
  const library = testLibrary(CARDS, [{ id: 1, code: "AB-EN001", rarity: "Common" }, { id: 1, code: "AB-DE001", rarity: "Common", language: "DE" }, { id: 1, code: "AB-EN001", rarity: "Rare" }]);
  expect(stacksInAllLanguages(library, onePerPrinting(library, "EN"), 0)).toEqual([0, 1]);
});

test("a new copy has the code of its language", () => {
  const library = testLibrary(CARDS, []);
  expect(addOperation(library, 4, { ...NEW, language: "DE", storage: "Blue" }, 2)).toMatchObject({ op: "add", card_id: 2, set_code: "AB-DE002", rarity: "Common", image_id: 2, quantity: 2, language: "DE", storage_location: "Blue" });
});

test("presses on the same card are one operation, other copies are not", () => {
  const library = testLibrary(CARDS, []);
  const one = { file: "a.json", key: "a", operation: addOperation(library, 4, NEW, 1) };
  const first = { file: "a.json", key: "a", operation: addOperation(library, 4, { ...NEW, firstEdition: true }, 1) };
  expect(joined([one, first, one]).map(({ quantity, first_edition }) => [quantity, first_edition])).toEqual([[2, false], [1, true]]);
});

const line = (set_code: string, rarity: string) => ({ set_code, rarity, name: "x", quantity: 3 });
test("a printed deck: the printing with its rarity, else any with the code; what is unknown is named", () => {
  const library = testLibrary(CARDS, []);
  const { found, missing } = deckInCatalog(library, [line("AB-EN001", "Rare"), line("AB-EN002", "Ultra Rare"), line("ZZ-EN001", "Common")]);
  expect(found.map(({ printing }) => printing)).toEqual([2, 4]);
  expect(missing.map(({ set_code }) => set_code)).toEqual(["ZZ-EN001"]);
});

test("changing many sends only what becomes different, with the code of the new language", () => {
  const library = testLibrary(CARDS, [
    { id: 1, code: "AB-EN001", rarity: "Common", language: "EN", storage: "Blue" },
    { id: 2, code: "AB-DE002", rarity: "Common", language: "DE", storage: null },
  ]);
  const entry = (stack: number) => entryOf(library, stack);
  expect(changeOperations(library, [0, 1], { language: "DE" }, entry)).toMatchObject([{ op: "edit", changes: { language: "DE" }, printing: { set_code: "AB-DE001", rarity: "Common", image_id: 1 } }]);
  expect(changeOperations(library, [0, 1], { storage: null }, entry)).toEqual([{ op: "edit", entry: entry(0), changes: { storage_location: null } }]);
  expect(changeOperations(library, [0, 1], { firstEdition: false }, entry)).toEqual([]);
});

test("the button says what happens to the copies, not what was chosen", () => {
  const library = testLibrary(CARDS, [
    { id: 1, code: "AB-DE001", rarity: "Common", language: "DE", storage: null, quantity: 2 },
    { id: 2, code: "AB-EN002", rarity: "Common", language: "EN", storage: "Blue", quantity: 3 },
    { id: 1, code: "AB-EN001", rarity: "Rare", language: "EN", storage: null },
  ]);
  const words = (stacks: number[]) => changeWords(changeOperations(library, stacks, { language: "DE", storage: "Blue" }, (stack) => entryOf(library, stack)));
  expect(words([0])).toEqual({ button: "Move 2 copies", done: "Moved 2 copies" });
  expect(words([1]).button).toBe("Change 3 copies");
  expect(words([2]).button).toBe("Change and move 1 copy");
  expect(words([0, 1])).toEqual({ button: "Change 3, move 2 copies", done: "Changed 3, moved 2 copies" });
  expect(words([0, 1, 2]).button).toBe("Change 4, move 3 copies");
});
