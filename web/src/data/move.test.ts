import { describe, expect, test } from "vitest";

import { keyOf } from "./collectionChange";
import { movedHere } from "./move";
import { testLibrary } from "./testLibrary";

const copy = { id: 1, code: "AAA-EN001", rarity: "Common" };
const library = testLibrary([{ id: 1, name: "Azure Wizard", printings: [{ code: "AAA-EN001", rarity: "Common" }] }], [
  { ...copy, quantity: 2, storage: "Red" },
  { ...copy, quantity: 3, storage: "Blue" },
  { ...copy, quantity: 1, language: "DE" },
]);
const collection = library.collection!;
const shown = (to: string | null, stacks: number[], make?: "Box") => {
  const now = movedHere(collection, new Set(stacks.map((stack) => keyOf(collection, stack))), { to, ...(make && { make }) })!;
  return now.entries.quantity.map((quantity, stack) => `${quantity} ${now.languages[now.entries.language[stack]!]} ${now.storages[now.entries.storage[stack] ?? -1]?.name ?? "-"}`).toSorted();
};

describe("moving is shown before the server has answered", () => {
  test("equal copies become one stack, others stay", () => {
    expect(shown("Blue", [0])).toEqual(["1 DE -", "5 EN Blue"]);
    expect(shown("Blue", [0, 2])).toEqual(["1 DE Blue", "5 EN Blue"]);
    expect(shown(null, [0, 1])).toEqual(["1 DE -", "5 EN -"]);
  });
  test("also into a storage that is only made now", () => expect(shown("Tin", [1], "Box")).toEqual(["1 DE -", "2 EN Red", "3 EN Tin"]));
  test("what is loaded is not changed", () => expect(collection.entries.quantity).toEqual([2, 3, 1]));
});
