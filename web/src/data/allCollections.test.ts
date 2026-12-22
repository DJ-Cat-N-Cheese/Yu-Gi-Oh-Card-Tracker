import { expect, test } from "vitest";

import { together } from "./allCollections";
import { buildLibrary } from "./library";
import { testSources } from "./testLibrary";

const CARDS = [{ id: 1, name: "Test Dragon", printings: [{ code: "AAA-EN001", rarity: "Common" }] }];
const stack = { id: 1, code: "AAA-EN001", rarity: "Common" };

test("several collections are one, with every copy in its own words", () => {
  const first = testSources(CARDS, [{ ...stack, quantity: 2, language: "EN", storage: "Box" }]);
  const second = testSources(CARDS, [{ ...stack, quantity: 3, language: "DE", storage: "Binder", condition: "Played" }, { ...stack, quantity: 1, storage: "Box" }]);
  const { stacks, languages, conditions, storages } = buildLibrary({ ...first, collection: together([first.collection!, second.collection!]) });
  const copies = [...stacks.quantity].map((quantity, row) =>
    [quantity, languages[stacks.language[row]!], conditions[stacks.condition[row]!], storages[stacks.storage[row]!]?.name]);
  expect(copies).toEqual([[2, "EN", "Near Mint", "Box"], [3, "DE", "Played", "Binder"], [1, "EN", "Near Mint", "Box"]]);
  expect(storages.map(({ name }) => name)).toEqual(["Box", "Binder"]);
});
