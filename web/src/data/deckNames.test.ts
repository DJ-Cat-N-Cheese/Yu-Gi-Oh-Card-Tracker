import { expect, test } from "vitest";

import { deckAddress, deckPlace, findDecks, isNamed } from "./deckNames";

const deck = (id: string) => {
  const { filename, folder } = deckPlace(id);
  return { id, name: filename.replace(".ydk", ""), folder: folder === "main" ? undefined : folder };
};
const DECKS = ["Azure Tide.ydk", "Old/Café Lantern.ydk", "Tournament/2026/Azure.ydk", "Tournament/2026/Lantern Azure.ydk", "Tournament/Tide.ydk"].map(deck);
const found = (text: string) => findDecks(DECKS, text).map(({ id }) => id);

test("a deck is found by its name, the best first, and by its folder", () => {
  expect(found("azure")).toEqual(["Tournament/2026/Azure.ydk", "Azure Tide.ydk", "Tournament/2026/Lantern Azure.ydk"]);
  expect(found("tide azure")).toEqual(["Azure Tide.ydk"]);
  expect(found("tournament tide")).toEqual(["Tournament/Tide.ydk"]);
  expect(found("cafe")).toEqual(["Old/Café Lantern.ydk"]);
  expect(found("2026")).toHaveLength(2);
  expect(found(" ")).toEqual([]);
  expect(found("main")).toEqual([]); // the server's name for no folder
});

test("only the whole name counts as the name", () => {
  expect(DECKS.filter((one) => isNamed(one, "cafe LANTERN")).map(({ id }) => id)).toEqual(["Old/Café Lantern.ydk"]);
  expect(DECKS.some((one) => isNamed(one, "Old Café Lantern") || isNamed(one, "Azur"))).toBe(false);
});

test("its address leads to its page, whatever is in the name", () => {
  expect(deckAddress(deckPlace("Old/2020/100% #1.ydk"))).toBe("/decks/Old/2020/100%25%20%231");
  expect(deckAddress(deckPlace("Azure Tide.ydk"))).toBe("/decks/Azure%20Tide");
});

test("names in other scripts are found, and are not all the same", () => {
  const decks = ["青眼.ydk", "ガイア 2.ydk", "Дракон.ydk"].map(deck);
  const names = (text: string) => findDecks(decks, text).map(({ name }) => name);
  expect(names("青")).toEqual(["青眼"]);
  expect(names("ガイア")).toEqual(["ガイア 2"]);
  expect(names("дракон")).toEqual(["Дракон"]);
  expect(names("黒")).toEqual([]);
  expect(isNamed(decks[0]!, "黒")).toBe(false);
});
