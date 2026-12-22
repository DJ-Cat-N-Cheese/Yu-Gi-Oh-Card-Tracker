import { expect, it } from "vitest";

import { testLibrary } from "../testLibrary";
import { quickResults } from "./quick";

const cards = Array.from({ length: 12 }, (_, index) => ({
  id: index + 1, name: `Lantern Dragon ${String(index + 1).padStart(2, "0")}`, printings: [{ code: `LAN-EN${index + 1}`, rarity: "Common", set: "Lantern Rising" }],
}));
const library = testLibrary(cards, [{ id: 11, code: "LAN-EN11", rarity: "Common", quantity: 3 }]);

it("shows few cards, the owned ones first", () => {
  const { cards: found } = quickResults(library, "lantern dragon");
  expect(found).toHaveLength(7);
  expect(found[0]).toEqual({ card: 10, copies: 3 });
});

it("finds a set by code or name, and nothing for nothing", () => {
  expect(quickResults(library, "lan").sets.map((set) => set.name)).toEqual(["Lantern Rising"]);
  expect(quickResults(library, " ")).toEqual({ cards: [], sets: [] });
});
