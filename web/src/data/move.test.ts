import { describe, expect, test } from "vitest";

import { keyOf } from "./collectionChange";
import { cardsIn, isJust, movedHere } from "./move";
import { testLibrary } from "./testLibrary";

const copy = { id: 1, code: "AAA-EN001", rarity: "Common" };
const library = testLibrary([{ id: 1, name: "Azure Wizard", printings: [{ code: "AAA-EN001", rarity: "Common" }] }], [
  { ...copy, quantity: 2, storage: "Red" },
  { ...copy, quantity: 3, storage: "Blue" },
  { ...copy, quantity: 1, language: "DE" },
]);
const collection = library.collection!;
const shown = (to: string | null, stacks: number[], make?: "Box") => {
  const now = movedHere(collection, stacks.map((stack) => ({ key: keyOf(collection, stack), to })), make && { name: to!, type: make })!;
  return now.entries.quantity.map((quantity, stack) => `${quantity} ${now.languages[now.entries.language[stack]!]} ${now.storages[now.entries.storage[stack] ?? -1]?.name ?? "-"}`).toSorted();
};

const places = (now: ReturnType<typeof movedHere>) => now!.entries.quantity.map((quantity, stack) => `${quantity} ${now!.entries.position[stack] ?? "-"}`).toSorted();

describe("moving is shown before the server has answered", () => {
  test("equal copies become one stack, others stay", () => {
    expect(shown("Blue", [0])).toEqual(["1 DE -", "5 EN Blue"]);
    expect(shown("Blue", [0, 2])).toEqual(["1 DE Blue", "5 EN Blue"]);
    expect(shown(null, [0, 1])).toEqual(["1 DE -", "5 EN -"]);
  });
  test("also into a storage that is only made now", () => expect(shown("Tin", [1], "Box")).toEqual(["1 DE -", "2 EN Red", "3 EN Tin"]));
  test("some copies of a stack into a slot, and two that change places", () => {
    const [red, blue] = [keyOf(collection, 0), keyOf(collection, 1)];
    const one = movedHere(collection, [{ key: blue, to: "Blue", position: "P1-S2", copies: 1 }]);
    expect(places(one)).toEqual(["1 -", "1 P1-S2", "2 -", "2 -"]);
    const both = movedHere(collection, [{ key: red, to: "Blue", position: "P1-S1" }, { key: blue, to: "Blue", position: "P1-S2" }]);
    expect(places(both)).toEqual(["1 -", "2 P1-S1", "3 P1-S2"]);
  });
  test("the news of an own move is known by what it does", () => {
    const [red, blue] = [keyOf(collection, 0), keyOf(collection, 1)];
    const [moves, others] = [[{ key: red, to: "Blue", copies: 1 }], [{ key: red, to: "Blue", copies: 2 }]];
    const answer = (of: typeof moves) => {
      const now = movedHere(collection, of)!;
      const [one] = now.entries.card_id.flatMap((_, at) => (keyOf(now, at) === red ? [now.entries.quantity[at]!] : []));
      const row = { card_id: 1, name: "Azure Wizard", variant_id: collection.entries.variant_id[0]!, set_code: copy.code, rarity: copy.rarity, condition: "Near Mint", language: "EN", first_edition: false };
      const changed = [{ ...row, key: blue, storage_location: "Blue", quantity: 5 - (one ?? 0) }, ...(one ? [{ ...row, key: red, storage_location: "Red", quantity: one }] : [])];
      return { file: collection.file, complete: true, previous_revision: collection.revision, revision: "next", changed, removed: one ? [] : [red] } as unknown as Parameters<typeof isJust>[1];
    };
    expect(isJust(collection, answer(moves), moves)).toBe(true);
    expect(isJust(collection, answer(others), others)).toBe(true);
    expect(isJust(collection, answer(others), moves)).toBe(false);
    expect(isJust(collection, { ...answer(moves), previous_revision: "older" }, moves)).toBe(false);
  });
  test("what is loaded is not changed", () => expect(collection.entries.quantity).toEqual([2, 3, 1]));
});

test("a refused move says which cards it was about", () => {
  const many = ["Azure Wizard", "Test Dragon", "Paper Knight"].map((name, at) => ({ id: at + 1, name, printings: [{ code: `AAA-EN00${at + 1}`, rarity: "Common" }] }));
  const all = testLibrary(many, many.flatMap(({ id, printings: [printing] }) => [{ id, ...printing!, quantity: 1 }, { id, ...printing!, quantity: 1, language: "DE" }]));
  expect([[0, 1], [0, 2], [0, 1, 2, 3, 4]].map((stacks) => cardsIn(all, stacks))).toEqual(["Azure Wizard", "Azure Wizard and Test Dragon", "Azure Wizard and 2 other cards"]);
});
