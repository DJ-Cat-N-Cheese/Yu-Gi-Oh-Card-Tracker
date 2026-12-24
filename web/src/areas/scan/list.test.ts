import { expect, test } from "vitest";

import type { Item } from "../../data/scan";
import { isSameAgain } from "./line";
import { ago, agreed, byPack, canAgree, chosenItems, grouped, leaving, listed, type ListQuestion, optionsOf, packName, rangesIn, rangeText, rangeWords, sessionLines, valueOf } from "./list";

const priceOf = ({ card_id: id }: Item) => (id === 3 ? undefined : { amount: id === 1 ? 0.5 : 12 }) as never;
const from = (pack: number) => ({ product: { opening_id: "o1", name: "Box", pack } }) as unknown as Partial<Item>;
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

test("ranges: level and price of each card, copies of each group; what is not known is in none", () => {
  const library = { cardOf: new Map([[1, 0], [2, 1], [3, 2]]), cards: { level: [4, 7, null], attack: [1500, 2500, null], defense: [0, 100, null] } } as never;
  const items = [card(), card(), card({ card_id: 2 }), card({ card_id: 3 }), card({ card_id: null, name: null })];
  const found = (ranges: ListQuestion["ranges"]) => listed(items, { ...all, ranges: ranges! }, library, undefined, priceOf).map((group) => group.items[0]!.card_id);
  expect(found({ level: { min: 5 } })).toEqual([2]);
  expect(found({ level: { max: 13 } })).toEqual([2, 1]);
  expect(found({ defense: { min: 0, max: 0 } })).toEqual([1]);
  expect(found({ price: { max: 1 } })).toEqual([1]);
  expect(found({ copies: { min: 2 } })).toEqual([1]);
  expect(found({ copies: { max: 1 } })).toHaveLength(3);
});

test("ranges in the address and in words", () => {
  const ranges = rangesIn(new URLSearchParams("level=3..7&price=..2.5&attack=x"));
  expect(ranges).toEqual({ level: { min: 3, max: 7 }, price: { max: 2.5 } });
  expect(rangeText(ranges.level!)).toBe("3..7");
  expect(rangeText({})).toBeUndefined();
  expect([rangeWords({ min: 3, max: 7 }), rangeWords({ min: 3 }), rangeWords({ max: 7 }), rangeWords({ min: 0, max: 0 })]).toEqual(["3 to 7", "from 3", "up to 7", "0"]);
});

test("pack by pack in the order of the list, without a product last", () => {
  const items = [card(from(1)), card(from(1)), card(from(2)), card(), card(from(0))];
  const packs = byPack(listed(items, { ...all, inPacks: true }))!;
  expect(packs.map(packName)).toEqual(["In every copy", "Pack 2", "Pack 1", "From no product"]);
  expect(packs.map(({ groups }) => groups.reduce((sum, group) => sum + group.items.length, 0))).toEqual([1, 1, 2, 1]);
  expect(byPack(listed([card()], all))).toBeUndefined();
});

const same = (id: string) => id;
/** The lines from top to bottom. */
const shown = (items: Item[], waiting: string[] = [], places: Record<string, number> = {}) =>
  sessionLines(items, waiting.map((key) => ({ key })), same, (key) => places[key]).flatMap(({ lines }) => lines).map(({ number, item, waiting: one }) => `${number} ${item?.id ?? one!.key}`);

test("a card that waits stands below those that were laid after it, also if they are known sooner", () => {
  const second = card({ id: "b" });
  const places = { a: 1, b: 2, c: 3 };
  expect(shown([], ["a", "b", "c"], places)).toEqual(["3 c", "2 b", "1 a"]);
  expect(shown([second], ["a", "c"], places)).toEqual(["3 c", "2 b", "1 a"]);
  expect(shown([card({ id: "a" }), second], ["c"], places)).toEqual(["3 c", "2 b", "1 a"]);
  expect(shown([card({ id: "other phone" }), second], ["a"], places)).toEqual(["3 b", "2 a", "1 other phone"]);
});

test("packs divide the session and never sort it; a card in the middle that is not read yet makes no heading", () => {
  const items = [card(from(1)), card(from(1)), card({ state: "reading" }), card(from(2)), card(), card(from(1))];
  const runs = sessionLines(items, [], same, () => undefined);
  expect(runs.map(({ name, pack, lines }) => [name, pack, lines.length])).toEqual([["Box", 1, 1], [undefined, 0, 1], ["Box", 2, 1], ["Box", 1, 3]]);
  expect(runs.flatMap(({ lines }) => lines.map(({ item }) => item))).toEqual(items.toReversed());
  expect(runs.flatMap(({ lines }) => lines.map(({ number }) => number))).toEqual([6, 5, 4, 3, 2, 1]);
  const more = sessionLines([...items, card(from(1))], [], same, () => undefined);
  expect(more.map(({ key }) => key)).toEqual(runs.map(({ key }) => key)); // the headings are the same ones
});

test("nothing that happens to a card moves its line, and a double closes in place", () => {
  const items = [card({ id: "a" }), card({ id: "b", state: "reading" }), card({ id: "c" }), card({ id: "d" })];
  for (const change of [{ state: "ready" }, { state: "needs_review", question: "edition" }, { state: "saved" }, { name: "Another", changed_at: "2030-01-01" }] as Partial<Item>[]) {
    expect(shown(items.map((item) => (item.id === "b" ? { ...item, ...change } : item)))).toEqual(["4 d", "3 c", "2 b", "1 a"]);
  }
  expect(shown(items.filter(({ id }) => id !== "b"))).toEqual(["3 d", "2 c", "1 a"]);
});

test("one press is enough for the only fitting printing if nothing else is open", () => {
  const fits = { set_code: "LOB-EN001", rarity: "Common", image_id: 1, variant_id: null, language: "EN", first_edition: true };
  expect(canAgree({ state: "needs_review", fits })).toBe(true);
  expect(canAgree({ state: "needs_review", fits: { ...fits, first_edition: null } })).toBe(false);
  expect(canAgree({ state: "reading", fits })).toBe(false); // the next picture may say it
  expect(canAgree({ state: "needs_review", fits: null })).toBe(false);
});

test("yes names everything it settles, also what nobody has read for certain", () => {
  const fits = { set_code: "LOB-EN001", rarity: "Common", image_id: 1, variant_id: null, language: "DE", first_edition: true };
  const known = { fits, set_code: "LOB-EN001", open: ["rarity" as const], language: "DE", first_edition: true };
  expect(agreed(known)).toBe("Common");
  expect(agreed({ ...known, set_code: null })).toBe("LOB-EN001, Common");
  expect(agreed({ ...known, open: ["rarity", "edition"], first_edition: null })).toBe("Common, 1st Edition");
  expect(agreed({ ...known, open: ["rarity", "edition"] })).toBe("Common, 1st Edition"); // a guess is not certain
  expect(agreed({ ...known, open: ["rarity", "language"], language: null }, [{ id: "DE", label: "German" }])).toBe("Common, German");
  expect(agreed({ ...known, open: ["rarity", "edition"], fits: { ...fits, first_edition: false } })).toBe("Common, Unlimited");
});

test("before everything is deleted it is said how much goes", () => {
  const [ready, asked] = [card({ quantity: 1 }), card({ state: "needs_review", quantity: 1 })];
  expect(leaving([ready, asked, asked])).toEqual({ count: 3, text: "3 cards leave the list, 2 of them open questions." });
  expect(leaving([ready, asked]).text).toBe("2 cards leave the list, 1 of them an open question.");
  expect(leaving([asked, asked]).text).toBe("2 cards leave the list, all of them open questions.");
  expect(leaving([asked]).text).toBe("1 card leaves the list, an open question.");
  expect(leaving([ready, { ...ready, quantity: 3 }])).toEqual({ count: 4, text: "4 cards leave the list." });
});
