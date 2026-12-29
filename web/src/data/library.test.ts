import { expect, test } from "vitest";

import { keyOf } from "./collectionChange";
import { buildLibrary, copiesOf, entryOf, printingPrice } from "./library";
import { type TestStack, testLibrary, testSources } from "./testLibrary";

const DRAGON = {
  id: 1,
  name: "Test Dragon",
  images: [1, 11],
  printings: [
    { code: "AAA-EN001", rarity: "Rare" },
    { code: "AAA-DE001", rarity: "Rare" },
    { code: "AAA-EN001", rarity: "Secret Rare", image: 1 },
    { code: "AAA-EN001", rarity: "Secret Rare", image: 11 },
  ],
};
const stack = (more: Partial<TestStack>): TestStack => ({ id: 1, code: "AAA-EN001", rarity: "Rare", ...more });
const printingOf = (more: Partial<TestStack>) => testLibrary([DRAGON], [stack(more)]).stacks.printing[0];

test("a stack belongs to the printing with its number and rarity, first with its own region", () => {
  expect(printingOf({})).toBe(0);
  expect(printingOf({ code: "AAA-DE001" })).toBe(1);
  expect(printingOf({ code: "AAA-FR001" })).toBe(0); // the catalog has no French one
});

test("each artwork is a printing of its own", () => {
  expect(printingOf({ rarity: "Secret Rare", image: 1 })).toBe(2);
  expect(printingOf({ rarity: "Secret Rare", image: 11 })).toBe(3);
  expect(printingOf({ rarity: "Secret Rare" })).toBe(2); // not named: the main artwork
});

test("other spellings of a rarity are the same rarity", () => {
  const card = { ...DRAGON, printings: [{ code: "AAA-EN001", rarity: "Starfoil" }] };
  const library = testLibrary([card], [stack({ rarity: "STARFOIL RARE" })]);
  expect(library.stacks.printing[0]).toBe(0);
  expect(library.rarities[library.printings.rarity[0]!]).toEqual({ label: "Starfoil Rare", short: "SFR", badge: "Starfoil", tiny: "SFR", known: true });
});

test("copies the catalog does not know are kept", () => {
  const library = testLibrary([DRAGON], [stack({ code: "ZZZ-EN009", quantity: 2 }), stack({ id: 99, code: "ZZZ-EN009", quantity: 3 }), stack({ rarity: "New" })]);
  expect([...library.stacks.printing]).toEqual([4, 5, 6]);
  expect(library.cards.name).toEqual(["Test Dragon", "Own name 99"]);
  expect([copiesOf(library, 4), copiesOf(library, 5)]).toEqual([2, 3]);
  expect(library.sets.at(-1)).toMatchObject({ id: "ZZZ", name: "ZZZ" });
  expect(library.rarities.at(-1)).toEqual({ label: "New", short: "New", badge: "New", tiny: "New", known: false });
});

test("the shared catalog part is not changed by a collection", () => {
  const sources = testSources([DRAGON], [stack({ id: 99, rarity: "New" })]);
  buildLibrary(sources);
  const empty = buildLibrary({ ...sources, collection: undefined });
  expect(empty.cards.name).toEqual(["Test Dragon"]);
  expect(empty.cardOf.has(99)).toBe(false);
  expect(empty.rarities.every((rarity) => rarity.known)).toBe(true);
});

test("sets that share a code keep apart", () => {
  const library = testLibrary([{ ...DRAGON, printings: [{ code: "AAA-EN001", rarity: "Rare" }, { code: "AAA-ENSE1", rarity: "Rare", set: "Special" }, { code: "BBB-1", rarity: "Rare" }] }]);
  expect(library.sets.map((set) => set.id)).toEqual(["AAA:Set AAA", "AAA:Special", "BBB"]);
});

test("prices of another catalog are not used", () => {
  const sources = testSources([{ ...DRAGON, printings: [{ code: "A-1", rarity: "Rare", cents: 500 }] }]);
  expect(buildLibrary(sources).printings.cents[0]).toBe(500);
  expect(buildLibrary({ ...sources, prices: { ...sources.prices, catalog: "2" } }).printings.cents[0]).toBe(-1);
});

test("a price that is on its way is not a missing price", () => {
  const sources = testSources([{ ...DRAGON, printings: [{ code: "A-1", rarity: "Rare", cents: 1240 }] }]);
  expect(printingPrice(buildLibrary(sources), 0)).toMatchObject({ amount: 12.4, currency: "EUR", state: "normal" });
  expect(printingPrice(buildLibrary({ ...sources, prices: undefined }), 0)).toBeUndefined();
  expect(printingPrice(buildLibrary({ ...sources, prices: "failed" }), 0)).toMatchObject({ amount: null });
});

test("a language in small letters is the same language", () => {
  const library = testLibrary([DRAGON], [stack({ language: "de" }), stack({ language: "EN" }), stack({ language: "DE" })]);
  expect(library.languages).toEqual(["DE", "EN"]);
  expect([...library.stacks.language]).toEqual([0, 1, 0]);
});

test("a set shows the picture somebody chose, else its own one, never that of another set", () => {
  const sources = testSources([DRAGON]);
  const pictureWith = (more: object) => {
    const [first] = sources.printings.sets;
    return buildLibrary({ ...sources, printings: { ...sources.printings, sets: [{ ...first!, ...more }] } }).sets[0]!.picture;
  };
  expect(pictureWith({ cover: "AAA~prize" })).toBe("/media/sets/AAA~prize");
  expect(pictureWith({ cover: "AAA", picture: "chosen.jpg" })).toBe("/media/own-sets/chosen.jpg");
  expect(pictureWith({ cover: null })).toBeNull();
});

test("a copy the catalog does not have shows the price that Money finds by its code and rarity", () => {
  const card = { ...DRAGON, printings: [{ code: "AAA-EN001", rarity: "Rare", image: 1, cents: 500 }] };
  const sources = testSources([card], [stack({ image: 11 }), stack({ code: "OWN-EN001" }), stack({ code: "OWN-EN002" })]);
  const unlisted = { card_id: [1], code: ["OWN-EN001"], rarity: ["Rare"], cents: [700], state: [1], date: [0] };
  const library = buildLibrary({ ...sources, prices: { ...sources.prices, unlisted } });
  expect([...library.stacks.printing].map((printing) => library.printings.cents[printing])).toEqual([500, 700, -1]);
  expect(printingPrice(library, library.stacks.printing[1]!)).toMatchObject({ amount: 7, state: "normal" });
});

test("copies of another language with a price of their own show it, where they are all the copies of the printing", () => {
  const card = { ...DRAGON, printings: [{ code: "AAA-EN001", rarity: "Rare", image: 1, cents: 200 }] };
  const unlisted = { card_id: [1], code: ["AAA-DE001"], rarity: ["Rare"], cents: [4400], state: [1], date: [0] };
  const shown = (...codes: string[]) => {
    const sources = testSources([card], codes.map((code) => stack({ code })));
    const library = buildLibrary({ ...sources, prices: { ...sources.prices, unlisted } });
    return [...library.stacks.printing].map((printing) => [library.printings.code[printing], library.printings.cents[printing]]);
  };
  expect(shown("AAA-DE001")).toEqual([["AAA-EN001", 4400]]);
  // One price per printing: with an English copy beside it, neither gets the other's.
  expect(shown("AAA-DE001", "AAA-EN001")).toEqual([["AAA-EN001", 200], ["AAA-EN001", 200]]);
});

const numberedCode = (at: number) => `AAA-DE${1000 + at}`;
test("the prices stated beside the catalog are read once each, however many copies ask", () => {
  const many = 300;
  const card = { ...DRAGON, printings: [{ code: "AAA-EN001", rarity: "Rare", image: 1, cents: 200 }] };
  const sources = testSources([card], Array.from({ length: many }, (_, at) => stack({ code: numberedCode(at) })));
  let reads = 0;
  const card_id = new Proxy(Array.from({ length: many }, () => 1), {
    get: (list, key, receiver) => {
      if (typeof key === "string" && /^\d+$/.test(key)) reads++;
      return Reflect.get(list, key, receiver) as unknown;
    },
  });
  const unlisted = { card_id, code: Array.from({ length: many }, (_, at) => numberedCode(at)), rarity: Array.from({ length: many }, () => "Rare"), cents: Array.from({ length: many }, () => 4400), state: Array.from({ length: many }, () => 1), date: Array.from({ length: many }, () => 0) };
  const library = buildLibrary({ ...sources, prices: { ...sources.prices, unlisted } });
  expect(library.printings.cents[library.stacks.printing[0]!]).toBe(4400);
  expect(reads).toBeLessThan(5 * many);
});

test("two spellings of a language are one language to filter by, and each stack is named to the server as it is stored", () => {
  const library = testLibrary([DRAGON], [stack({ language: "en", quantity: 2 }), stack({ language: "EN" })]);
  expect(library.languages).toEqual(["EN"]);
  expect([entryOf(library, 0).language, entryOf(library, 1).language]).toEqual(["en", "EN"]);
  expect(keyOf(library.collection!, 0)).not.toBe(keyOf(library.collection!, 1));
});
