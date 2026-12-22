import { expect, test } from "vitest";

import type { Item } from "../../data/scan";
import { isSameAgain } from "./line";
import { ago, chosenItems, grouped, listed, type ListQuestion, optionsOf, valueOf } from "./list";

let order = 0;
const card = (more: Partial<Item> = {}): Item => ({
  id: `i${++order}`, order, state: "ready", question: null, open: [], card_id: 1, name: "Crimson Dragon", set_code: "LOB-EN001", rarity: "Common", image_id: 1,
  language: "EN", first_edition: false, condition: "Near Mint", storage: null, position: null, ...more,
}) as Item;
const all: ListQuestion = { text: "", order: "newest", uncertain: false, facets: {} };

test("equal cards stand together, a card with an open question alone", () => {
  const items = [card(), card(), card({ language: "DE" }), card({ first_edition: true }), card({ storage: "Box" }), card({ state: "needs_review" }), card({ state: "needs_review" })];
  expect(grouped(items).map((group) => group.items.length)).toEqual([2, 1, 1, 1, 1, 1]);
  expect(grouped(items).flatMap((group) => group.items)).toHaveLength(items.length);
});

test("found by name, code and rarity, with or without the hyphen", () => {
  const items = [card({ name: "Été Dragon", set_code: "ABC-DE012" }), card()];
  const found = (text: string) => chosenItems(items, { ...all, text }).map(({ name }) => name);
  expect(found("ete")).toEqual(["Été Dragon"]);
  expect(found("abcde012")).toEqual(["Été Dragon"]);
  expect(found("dragon common")).toHaveLength(2);
  expect(found("nothing")).toEqual([]);
});

test("also by the words on the card", () => {
  const library = { cardOf: new Map([[1, 0], [2, 1]]), cards: {} } as never;
  const texts = ["Destroy 1 monster.", null];
  const found = (text: string) => chosenItems([card(), card({ card_id: 2 })], { ...all, text }, library, texts).map(({ card_id: id }) => id);
  expect(found("destroy monster")).toEqual([1]);
  expect(found("1monster")).toEqual([]);
});

test("filters, uncertain ones and order", () => {
  const [first, second, third] = [card({ name: "B" }), card({ name: "a", rarity: "Ultra Rare" }), card({ name: null, state: "needs_review", rarity: null })];
  const ids = (question: Partial<ListQuestion>) => chosenItems([first!, second!, third!], { ...all, ...question }).map(({ id }) => id);
  expect(ids({})).toEqual([third!.id, second!.id, first!.id]);
  expect(ids({ order: "name" })).toEqual([second!.id, first!.id, third!.id]);
  expect(ids({ order: "name_down" })).toEqual([first!.id, second!.id, third!.id]); // without a name it stays at the end
  expect(ids({ uncertain: true })).toEqual([third!.id]);
  expect(ids({ facets: { rarities: "Ultra Rare" } })).toEqual([second!.id]);
  expect(ids({ facets: { rarities: "Ultra Rare", sets: "XYZ" } })).toEqual([]);
  expect(optionsOf([first!, second!, third!], undefined).rarities).toEqual([{ value: "Common", label: "Common", count: 1 }, { value: "Ultra Rare", label: "Ultra Rare", count: 1 }]);
});

test("most copies first", () => {
  const items = [card({ name: "Two" }), card({ name: "Two" }), card({ name: "One", card_id: 2 })];
  expect(listed(items, { ...all, order: "quantity" }).map(({ items: same }) => same[0]!.name)).toEqual(["Two", "One"]);
});

test("a card without a price is counted as such, never as 0", () => {
  const items = [card(), card(), card({ state: "needs_review" })];
  const price = (item: Item) => ({ amount: item.id === items[0]!.id ? 0.1 : null, currency: "EUR", state: "ok" }) as never;
  expect(valueOf(items, price)).toMatchObject({ amount: 0.1, copiesWithoutPrice: 1 });
  expect(valueOf(items, () => undefined)).toBeUndefined();
});

test("ages", () => {
  const now = Date.parse("2026-01-10T12:00:00Z");
  expect(["2026-01-10T12:00:01Z", "2026-01-10T11:59:50Z", "2026-01-10T11:50:00Z", "2026-01-10T09:00:00Z", "2026-01-09T11:00:00Z", "2026-01-01T12:00:00Z"].map((at) => ago(at, now)))
    .toEqual(["now", "10 s", "10 min", "3 h", "1 day", "9 days"]);
});

test("one press counts another copy only if nothing else is open", () => {
  expect(isSameAgain({ state: "needs_review", question: "possible_copy", open: [] })).toBe(true);
  expect(isSameAgain({ state: "needs_review", question: "possible_copy", open: ["rarity"] })).toBe(false);
  expect(isSameAgain({ state: "needs_review", question: "rarity", open: ["rarity"] })).toBe(false);
});
