import { expect, it } from "vitest";

import { type Change, changesOf, fieldName, itemWords } from "./changes";

const NAMES: Record<number, string> = { 1001: "Silent Dragon", 1002: "Amber Knight" };
const row = { card_id: 1001, name: "Silent Dragon", variant_id: "v1", set_code: "LAN-EN001", rarity: "Common", image_id: null, first_edition: false, storage_location: null, quantity: 1, purchase_price: null };
const of = (before: unknown, after: unknown) => changesOf({ before, after }, (card) => NAMES[card] ?? `Card ${card}`);
const different = (changes: Change[]) => changes.flatMap(({ title, fields }) => fields.filter(({ same }) => !same).map(({ name, old, now }) => [title, name, old, now]));

it("tells first what is different, with the names of the app", () => {
  const changes = of({ cards: { a: row } }, { cards: { a: { ...row, quantity: 3 } } });
  expect(different(changes)).toEqual([["Silent Dragon, LAN-EN001", "Quantity", "1", "3"]]);
  expect(changes[0]!.fields.filter(({ same }) => same).map(({ name, now }) => [name, now])).toEqual([
    ["Set code", "LAN-EN001"], ["Rarity", "Common"], ["First edition", "No"], ["Storage", "No storage"], ["Price paid", "None"],
  ]);
});

it("counts new and removed stacks from and to 0", () => {
  expect(different(of({ cards: {} }, { cards: { a: row } }))).toEqual([["Silent Dragon, LAN-EN001", "Quantity", "0", "1"]]);
  expect(different(of({ cards: { a: row } }, { cards: {} }))).toEqual([["Silent Dragon, LAN-EN001", "Quantity", "1", "0"]]);
});

it("shows a stack that moved as one", () => {
  expect(different(of({ cards: { a: row } }, { cards: { b: { ...row, storage_location: "Binder" } } }))).toEqual([["Silent Dragon, LAN-EN001", "Storage", "No storage", "Binder"]]);
});

it("names the cards of a deck", () => {
  const changes = of({ main: [1001, 1001, 1002], extra: [], side: [] }, { main: [1001, 1002], extra: [], side: [7] });
  expect(different(changes)).toEqual([["Main Deck", "Silent Dragon", "2", "1"], ["Side Deck", "Card 7", "0", "1"]]);
});

it("reads every other entry", () => {
  expect(different(of({ purchase_price: 1.5, tags: ["a"], bought: { purchase_date: null } }, { purchase_price: 2, tags: ["a", "b"], bought: { purchase_date: "2026-12-02" } })))
    .toEqual([["", "Price paid", "€1.50", "€2.00"], ["", "Tags", "a", "a, b"], ["", "Bought, bought on", "None", "2 Dec 2026"]]);
  expect(different(of(null, { folder: "Shop" }))).toEqual([["", "Folder", undefined, "Shop"]]);
  expect(different(of({ folder: "Shop", mode: "move_to_main" }, null))).toEqual([["", "Folder", "Shop", undefined], ["", "Decks in it", "moved to the main folder", undefined]]);
  expect(different(of("on", "off"))).toEqual([["", "Value", "on", "off"]]);
  expect(of(null, null)).toEqual([]);
  expect(fieldName("some_new_field")).toBe("Some new field");
});

it("names what people call an item", () => {
  expect([itemWords("Main.json"), itemWords("Main.json/Oak Box"), itemWords("Shop/Tide.ydk"), itemWords("x1")]).toEqual(["Main", "Main, Oak Box", "Shop, Tide", "x1"]);
});
