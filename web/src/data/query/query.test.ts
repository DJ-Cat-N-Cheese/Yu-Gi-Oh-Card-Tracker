/** The rules every list of cards follows. The names in brackets are the proven bugs of the old pages. */
import { describe, expect, test } from "vitest";

import { traitsOf } from "../library";
import { type TestCard, type TestStack, testLibrary } from "../testLibrary";
import { countCards, deckPoints, missingCards, ownedCopies } from "./decks";
import { evaluate, keepPage, positionText, type Question, rowPrice, type Sort, sortBy, type View } from "./evaluate";
import { activeFilters, clearFilter, EMPTY_FILTER, type Filter, filterFromParams, filterOptions, filterToParams, resetFilters } from "./filter";
import { newestSets, percentOwned, setProgress } from "./sets";

const NAME: Sort = { key: "name", descending: false };

type Ask = Partial<Filter> & Partial<Omit<Question, "filter">>;
function ask(library: ReturnType<typeof testLibrary>, { sort = NAME, view = "cards", serverHits, places, ...filter }: Ask) {
  const result = evaluate(library, { filter: { ...EMPTY_FILTER, ...filter }, sort, view, serverHits, places });
  const { cards, printings, rarities } = library;
  const names = Array.from(result.card, (card, row) => {
    const printing = result.printing[row]!;
    return view === "cards" ? cards.name[card]! : `${printings.code[printing]} ${rarities[printings.rarity[printing]!]!.short}`;
  });
  const prices = names.map((_, row) => rowPrice(library, result, row));
  return { ...result, names, copies: [...result.copies], prices };
}

const CARDS: TestCard[] = [
  {
    id: 1,
    name: "Alpha Dragon",
    race: "Dragon",
    archetype: "Alpha",
    categories: ["Effect", "Synchro", "Tuner"],
    level: 0,
    attack: 0,
    defense: 0,
    images: [1, 11],
    printings: [
      { code: "SD1-EN001", rarity: "Rare", cents: 100 },
      { code: "SD10-EN001", rarity: "Secret Rare", cents: 200_000 },
    ],
  },
  {
    id: 2,
    name: "Beta Knight",
    race: "Warrior",
    categories: ["Effect", "Tuner"],
    level: 4,
    attack: 1500,
    defense: null,
    printings: [
      { code: "SD1-EN002", rarity: "Common", cents: 5 },
      { code: "SD10-EN002", rarity: "Rare" },
    ],
  },
  { id: 3, name: "Gamma Rule", kind: "skill", type: "Skill Card", printings: [{ code: "SD10-EN003", rarity: "Common", cents: 20 }] },
  { id: 4, name: "Delta Token", kind: "token", type: "Token" },
];
const own = (id: number, code: string, rarity: string, more: Partial<TestStack> = {}): TestStack => ({ id, code, rarity, ...more });

describe("ownership", () => {
  const library = testLibrary(CARDS, [own(1, "SD1-EN001", "Rare")]);

  test("[C1, C2] owned with a set or rarity means owned in that set or rarity", () => {
    expect(ask(library, { owned: "owned", sets: ["SD1"] }).names).toEqual(["Alpha Dragon"]);
    expect(ask(library, { owned: "owned", sets: ["SD10"] }).names).toEqual([]);
    expect(ask(library, { owned: "owned", rarities: ["Secret Rare"] }).names).toEqual([]);
    expect(ask(library, { owned: "missing", sets: ["SD10"] }).names).toEqual(["Alpha Dragon", "Beta Knight", "Gamma Rule"]);
  });

  test("set and rarity must be true of the same printing", () => {
    expect(ask(library, { sets: ["SD1"], rarities: ["Secret Rare"] }).names).toEqual([]);
  });

  test("without a choice every card is shown, also skill cards, tokens and cards without a printing", () => {
    expect(ask(library, {}).names).toEqual(["Alpha Dragon", "Beta Knight", "Delta Token", "Gamma Rule"]);
  });
});

describe("copies", () => {
  const library = testLibrary(
    CARDS,
    [
      own(1, "SD1-EN001", "Rare", { language: "DE", condition: "Played", storage: "Box", quantity: 2 }),
      own(1, "SD1-EN001", "Rare", { language: "EN", condition: "Near Mint", quantity: 3 }),
      own(2, "SD1-EN002", "Common", { quantity: 150, first: true }),
    ],
    {},
    ["Box"],
  );

  test("[C3, B3] language, condition, storage and edition must be true of one and the same copy", () => {
    expect(ask(library, { languages: ["DE"], conditions: ["Played"] }).copies).toEqual([2]);
    expect(ask(library, { languages: ["DE"], conditions: ["Near Mint"] }).names).toEqual([]);
    expect(ask(library, { languages: ["EN"], storages: ["Box"] }).names).toEqual([]);
    expect(ask(library, { firstEdition: true }).names).toEqual(["Beta Knight"]);
    expect(ask(library, { firstEdition: false, storages: [""] }).copies).toEqual([3]);
  });

  test("[C4] a card that is not owned has no language and no condition", () => {
    expect(ask(library, { languages: ["EN"], conditions: ["Near Mint"], view: "printings" }).names).toEqual(["SD1-EN001 R", "SD1-EN002 C"]);
  });

  test("[C5] nothing is hidden for having many copies", () => {
    expect(ask(library, { owned: "owned" }).copies).toEqual([5, 150]);
    expect(ask(library, { copies: { min: 101 } }).names).toEqual(["Beta Knight"]);
    expect(ask(library, { copies: { max: 0 }, kinds: ["skill"] }).names).toEqual(["Gamma Rule"]);
  });

  test("both views say how many rows the other one has", () => {
    const questions: Ask[] = [{}, { owned: "owned" }, { owned: "missing" }, { rarities: ["Rare"] }, { languages: ["DE"] }, { copies: { min: 2 } }, { price: { min: 2 } }, { text: "dragon" }];
    for (const question of questions) {
      const [cards, printings] = (["cards", "printings"] as const).map((view) => ask(library, { ...question, view }).totals);
      expect({ ...question, cards: cards!.cards, printings: cards!.printings }).toEqual({ ...question, cards: cards!.rows, printings: printings!.rows });
      expect({ ...question, cards: printings!.cards, printings: printings!.printings }).toEqual({ ...question, cards: cards!.rows, printings: printings!.rows });
    }
  });

  test("[C8] totals follow every filter", () => {
    expect(ask(library, { owned: "owned" }).totals).toMatchObject({ rows: 2, cards: 2, copies: 155, value: { amount: 12.5 } });
    expect(ask(library, { rarities: ["Rare"] }).totals).toMatchObject({ copies: 5, value: { amount: 5 } });
    expect(ask(library, { languages: ["DE"] }).totals).toMatchObject({ copies: 2, value: { amount: 2 } });
    expect(ask(library, { sets: ["SD10"] }).totals).toMatchObject({ rows: 3, copies: 0, value: { amount: 0 } });
  });
});

test("the value says which copies are uncertain and which have no price", () => {
  const library = testLibrary(
    [{ id: 1, name: "A", printings: [{ code: "A-1", rarity: "Rare", cents: 300, state: "low" }, { code: "A-2", rarity: "Rare" }] }],
    [own(1, "A-1", "Rare", { quantity: 2 }), own(1, "A-2", "Rare", { quantity: 4 })],
  );
  expect(ask(library, {}).totals).toMatchObject({ value: { amount: 6, currency: "EUR", uncertain: 6, copiesWithoutPrice: 4 } });
});

test("the price of the card is shown, but is no part of the value", () => {
  const library = testLibrary(
    [{ id: 1, name: "A", printings: [{ code: "A-1", rarity: "Rare", cents: 300 }, { code: "A-2", rarity: "Rare", cents: 20, state: "card" }] }],
    [own(1, "A-1", "Rare"), own(1, "A-2", "Rare", { quantity: 4 })],
  );
  const cards = ask(library, {});
  expect(cards.totals).toMatchObject({ value: { amount: 3, uncertain: 0, copiesWithoutPrice: 0, general: 0.8, copiesGeneral: 4 } });
  expect(cards.prices[0]).toMatchObject({ amount: 3, state: "normal" });
});

describe("the price of a card", () => {
  const cards: TestCard[] = [
    { id: 1, name: "Owned", printings: [{ code: "OLD-1", rarity: "Rare", cents: 20_000 }, { code: "OLD-2", rarity: "Rare", cents: 30_000 }, { code: "NEW-1", rarity: "Common", cents: 5 }] },
    { id: 2, name: "Missing", printings: [{ code: "OLD-3", rarity: "Rare", cents: 900 }, { code: "NEW-2", rarity: "Common", cents: 100 }] },
    { id: 3, name: "Unpriced", printings: [{ code: "OLD-4", rarity: "Rare" }, { code: "NEW-3", rarity: "Common", cents: 700 }] },
  ];
  const library = testLibrary(cards, [own(1, "OLD-1", "Rare"), own(1, "OLD-2", "Rare"), own(3, "OLD-4", "Rare")]);

  test("is that of the cheapest printing the owner has, not of the cheapest there is", () => {
    const { names, prices } = ask(library, {});
    expect(names).toEqual(["Missing", "Owned", "Unpriced"]);
    expect(prices).toMatchObject([{ amount: 1, from: true }, { amount: 200, from: true }, { amount: null }]);
    expect(prices[2]).not.toHaveProperty("from");
  });

  test("counts the owned printings that have one", () => {
    const some = testLibrary(cards, [own(1, "OLD-1", "Rare"), own(3, "OLD-4", "Rare"), own(3, "NEW-3", "Common")]);
    const { names, prices } = ask(some, { owned: "owned" });
    expect(names).toEqual(["Owned", "Unpriced"]);
    expect(prices).toMatchObject([{ amount: 200 }, { amount: 7 }]);
    for (const price of prices) expect(price).not.toHaveProperty("from");
  });

  test("is sorted and filtered by the same number", () => {
    expect(ask(library, { sort: sortBy("price") }).names).toEqual(["Owned", "Missing", "Unpriced"]);
    expect(ask(library, { price: { max: 5 } }).names).toEqual(["Missing"]);
    expect(ask(library, { price: { min: 250 } }).names).toEqual([]);
    expect(ask(library, { price: { min: 100 } }).totals).toMatchObject({ copies: 2, value: { amount: 500 } });
  });

  test("one price for all is not a lowest price", () => {
    expect(ask(library, { sets: ["NEW"], text: "missing" }).prices[0]).not.toHaveProperty("from");
  });
});

describe("a row for each stack", () => {
  const library = testLibrary(
    CARDS,
    [
      own(1, "SD1-EN001", "Rare", { storage: "Box", quantity: 2 }),
      own(1, "SD1-EN001", "Rare", { language: "DE", quantity: 1 }),
      own(1, "SD1-EN001", "Rare", { condition: "Played", first: true, quantity: 4 }),
    ],
    {},
    ["Box"],
  );
  const stacks = (more: Ask) => ask(library, { view: "stacks", ...more });

  test("keeps language, condition, edition and storage apart", () => {
    const { names, copies, stack, totals } = stacks({ owned: "owned" });
    expect(names).toEqual(["SD1-EN001 R", "SD1-EN001 R", "SD1-EN001 R"]);
    expect(copies).toEqual([2, 1, 4]);
    expect(traitsOf(library, stack[0]!)).toMatchObject({ language: { label: "English" }, storage: "Box", firstEdition: false });
    expect(traitsOf(library, stack[2]!)).toMatchObject({ condition: { short: "PL" }, storage: null, firstEdition: true });
    expect(totals).toMatchObject({ rows: 3, cards: 1, printings: 1, copies: 7, value: { amount: 7 } });
  });

  test("filters and counts each stack by itself", () => {
    expect(stacks({ languages: ["DE"] }).copies).toEqual([1]);
    expect(stacks({ copies: { min: 2 }, sort: sortBy("copies") })).toMatchObject({ copies: [4, 2], totals: { copies: 6, value: { amount: 6 } } });
  });

  test("a printing without copies has one row", () => {
    expect(stacks({ owned: "missing" }).names).toEqual(["SD10-EN001 ScR", "SD1-EN002 C", "SD10-EN002 R", "SD10-EN003 C"]);
    expect(stacks({ sets: ["SD1"] })).toMatchObject({ copies: [2, 1, 4, 0] });
  });
});

describe("limits", () => {
  const library = testLibrary(CARDS);

  test("[C6] nothing is hidden for being expensive, and there is no fixed top", () => {
    expect(ask(library, { view: "printings" }).names).toContain("SD10-EN001 ScR");
    expect(ask(library, { price: { min: 1500 }, view: "printings" }).names).toEqual(["SD10-EN001 ScR"]);
  });

  test("a price limit finds what has no price only when asked to", () => {
    const loading = { ...library, prices: "loading" as const };
    for (const view of ["cards", "printings"] as const) {
      const priced = ask(library, { price: { min: 0 }, view }).totals.rows;
      const everything = ask(library, { view }).totals.rows;
      expect(ask(library, { price: { min: 0, unpriced: true }, view }).totals.rows).toBe(everything);
      expect(ask(library, { price: { min: 1e9, unpriced: true }, view }).totals.rows).toBe(everything - priced);
      expect(ask(library, { price: { unpriced: true }, view }).totals.rows).toBe(everything);
      expect(ask(loading, { price: { min: 1e9, unpriced: true }, view }).totals.rows).toBe(0);
    }
  });

  test("a card has to have all the link arrows", () => {
    const links = testLibrary([
      { id: 1, name: "Both", arrows: ["Top", "Bottom-Left"], printings: [{ code: "A-1", rarity: "Rare" }] },
      { id: 2, name: "One", arrows: ["Top"], printings: [{ code: "A-2", rarity: "Rare" }] },
      { id: 3, name: "None", printings: [{ code: "A-3", rarity: "Rare" }] },
    ]);
    expect(ask(links, { arrows: ["Top"] }).names).toEqual(["Both", "One"]);
    expect(ask(links, { arrows: ["Bottom-Left", "Top"] }).names).toEqual(["Both"]);
    expect(filterOptions(links).arrows.map((option) => option.label)).toContain("Bottom left");
  });

  test("a price limit does not find what has no price", () => {
    expect(ask(library, { price: { min: 0 }, view: "printings" }).names).not.toContain("SD10-EN002 R");
  });

  test("[C7] zero is a value: it can be filtered and sorts above nothing", () => {
    expect(ask(library, { level: { min: 0, max: 0 } }).names).toEqual(["Alpha Dragon"]);
    expect(ask(library, { attack: { max: 0 } }).names).toEqual(["Alpha Dragon"]);
    expect(ask(library, { defense: { min: 0 } }).names).toEqual(["Alpha Dragon"]);
    expect(ask(library, { sort: { key: "attack", descending: true } }).names).toEqual(["Beta Knight", "Alpha Dragon", "Delta Token", "Gamma Rule"]);
    expect(ask(library, { sort: { key: "attack", descending: false } }).names).toEqual(["Alpha Dragon", "Beta Knight", "Delta Token", "Gamma Rule"]);
  });
});

describe("the card", () => {
  const library = testLibrary(CARDS);

  test("[S4] monster categories combine with AND, all other lists with OR", () => {
    expect(ask(library, { categories: ["Effect", "Tuner"] }).names).toEqual(["Alpha Dragon", "Beta Knight"]);
    expect(ask(library, { categories: ["Effect", "Synchro"] }).names).toEqual(["Alpha Dragon"]);
    expect(ask(library, { races: ["Dragon", "Warrior"] }).names).toEqual(["Alpha Dragon", "Beta Knight"]);
  });

  test("[A2, K4] a set is meant exactly, by its code", () => {
    expect(ask(library, { sets: ["SD1"], view: "printings" }).names).toEqual(["SD1-EN001 R", "SD1-EN002 C"]);
    expect(ask(library, { sets: ["SD"] }).names).toEqual([]);
  });

  test("an address with a bare code finds every set that shares it by now", () => {
    const shared = testLibrary([{ id: 1, name: "A", printings: [{ code: "AB-1", rarity: "Rare" }, { code: "AB-2", rarity: "Rare", set: "Special" }] }]);
    expect(ask(shared, { sets: ["AB"], view: "printings" }).names).toHaveLength(2);
    expect(ask(shared, { sets: ["AB:Special"], view: "printings" }).names).toEqual(["AB-2 R"]);
  });
});

describe("search", () => {
  const cards: TestCard[] = [
    ...CARDS,
    { id: 5, name: "Secretary of Sécret Rarities", printings: [{ code: "XY-EN001", rarity: "Common" }] },
    { id: 6, name: "Omega", printings: [{ code: "SD1-EN009", rarity: "Prismatic Secret Rare" }] },
  ];
  const library = testLibrary(cards, [own(1, "SD1-EN001", "Rare", { storage: "Beta Box" })], {}, ["Beta Box"]);
  const RELEVANCE = sortBy("relevance");

  test("finds names without accents and signs, the best first", () => {
    expect(ask(library, { text: "  secret rarities " }).names).toEqual(["Secretary of Sécret Rarities"]);
    expect(ask(library, { text: "dragon alpha" }).names).toEqual(["Alpha Dragon"]);
    expect(ask(library, { text: "alpha dragon", sort: RELEVANCE }).names[0]).toBe("Alpha Dragon");
  });

  test("[C10] a set code finds this printing only", () => {
    expect(ask(library, { text: "sd1-en001", view: "printings" }).names).toEqual(["SD1-EN001 R"]);
    expect(ask(library, { text: "SD1-DE001", view: "printings" }).names).toEqual(["SD1-EN001 R"]); // another region
    expect(ask(library, { text: "SD1", view: "printings" }).names.every((name) => name.startsWith("SD1-"))).toBe(true);
  });

  test("the full name of a rarity finds exactly this rarity", () => {
    expect(ask(library, { text: "Secret Rare", view: "printings" }).names).toEqual(["SD10-EN001 ScR"]);
    expect(ask(library, { text: "secret rare" }).totals.printings).toBe(1);
  });

  test("a part of a rarity finds every rarity with a word that begins so", () => {
    expect(ask(library, { text: "secre", view: "printings" }).names).toEqual(["SD10-EN001 ScR", "SD1-EN009 PScR", "XY-EN001 C"]); // the last by its name
    expect(ask(library, { text: "prism", view: "printings" }).names).toEqual(["SD1-EN009 PScR"]);
    expect(ask(library, { text: "sec", view: "printings" }).names).toEqual(ask(library, { text: "secre", view: "printings" }).names); // three letters are enough
    expect(ask(library, { text: "matic", view: "printings" }).names).toEqual(["SD1-EN009 PScR"]); // a longer part from inside the word
    expect(ask(library, { text: "ecret rare", view: "printings" }).names).toEqual([]);
    expect(ask(library, { text: "Rare", view: "printings" }).names).toEqual(["SD1-EN001 R", "SD10-EN002 R"]); // its whole name: only this one
  });

  test("the name of a storage finds the copies in it, and only these count", () => {
    const stored = testLibrary(cards, [
      own(1, "SD1-EN001", "Rare", { storage: "Blue Binder", position: "P3-S1", quantity: 2 }),
      own(1, "SD1-EN001", "Rare", { storage: "Beta Box", quantity: 5, language: "DE" }),
      own(2, "SD1-EN002", "Common", { storage: "Beta Box" }),
      own(3, "SD10-EN003", "Common", { storage: "Blue Binder", quantity: 0 }),
    ], {}, ["Beta Box", "Blue Binder"]);
    const found = (text: string, view: View = "printings") => {
      const { names, copies, totals } = ask(stored, { text, view, owned: "owned", places: true });
      return [names, copies, totals.copies];
    };
    expect(found("blue binder")).toEqual([["SD1-EN001 R"], [2], 2]);
    expect(found("blue", "cards")).toEqual([["Alpha Dragon"], [2], 2]);
    expect(found("blue binder", "stacks")).toEqual([["SD1-EN001 R"], [2], 2]);
    expect(found("binder p3 s1")).toEqual([["SD1-EN001 R"], [2], 2]);
    expect(found("P3-S1")).toEqual([["SD1-EN001 R"], [2], 2]);
    expect(found("binder p4")).toEqual([[], [], 0]);
    expect(found("box", "cards")).toEqual([["Alpha Dragon", "Beta Knight"], [5, 1], 6]);
    expect(found("alpha", "cards")).toEqual([["Alpha Dragon"], [7], 7]); // found by its name: every copy
    expect(ask(stored, { text: "box", languages: ["EN"], owned: "owned", places: true }).names).toEqual(["Beta Knight"]);
    expect(ask(stored, { text: "box", owned: "owned" }).names).toEqual([]); // only where it is asked for
  });

  test("the name of a section, or the page of a binder, finds the copies there", () => {
    const stored = testLibrary(cards, [
      own(1, "SD1-EN001", "Rare", { storage: "Beta Box", position: "Div: Hand traps" }),
      own(2, "SD1-EN002", "Common", { storage: "Beta Box", position: "Staples" }), // as older files have it
      own(3, "SD10-EN003", "Common", { storage: "Blue Binder", position: "P3-S1" }),
      own(3, "SD10-EN003", "Common", { storage: "Blue Binder", position: "P31-S3", language: "DE" }),
    ], {}, ["Beta Box", "Blue Binder"]);
    const found = (text: string) => ask(stored, { text, view: "stacks", owned: "owned", places: true }).names;
    expect(found("traps")).toEqual(["SD1-EN001 R"]);
    expect(found("hand traps")).toEqual(["SD1-EN001 R"]);
    expect(found("div: hand traps")).toEqual(["SD1-EN001 R"]);
    expect(found("box traps")).toEqual(["SD1-EN001 R"]);
    expect(found("staples")).toEqual(["SD1-EN002 C"]);
    expect(found("p3")).toEqual(["SD10-EN003 C"]);
    expect(found("blue p3")).toEqual(["SD10-EN003 C"]);
    expect(found("div")).toEqual([]);
  });

  test("a passcode finds the card, also that of another artwork", () => {
    const large = testLibrary([{ id: 12345, name: "A", images: [12345, 12399] }]);
    expect(ask(large, { text: "12399" }).names).toEqual(["A"]);
  });

  test("hits of the server follow behind the own ones", () => {
    const serverHits = new Map([[2, 960], [1, 700], [777, 900]]);
    expect(ask(library, { text: "alpha", sort: RELEVANCE, serverHits }).names).toEqual(["Alpha Dragon", "Beta Knight"]);
  });

  test("text that is only signs finds nothing instead of everything", () => {
    expect(ask(library, { text: "???" }).names).toEqual([]);
    expect(ask(library, { text: "   " }).names).toHaveLength(6); // [A5] a cleared field is no search
  });
});

describe("order", () => {
  const library = testLibrary(
    [
      { id: 900, name: "Old", printings: [{ code: "OLD-1", rarity: "Rare", cents: 300 }] },
      { id: 1, name: "New", printings: [{ code: "NEW-1", rarity: "Common", cents: 100 }, { code: "OLD-2", rarity: "Common", cents: 900 }] },
      { id: 500, name: "Undated", printings: [{ code: "UND-1", rarity: "Secret Rare" }] },
    ],
    [own(900, "OLD-1", "Rare", { added: "2026-01-01" }), own(1, "NEW-1", "Common", { added: "2026-02-01", quantity: 2 })],
    { OLD: "2002-03-08", NEW: "2026-11-06" },
  );
  const order = (key: Sort["key"], descending = true) => ask(library, { sort: { key, descending } }).names;

  test("[S2] newest means the day of release, not the passcode", () => {
    expect(order("newest")).toEqual(["New", "Old", "Undated"]);
    expect(order("newest", false)).toEqual(["Old", "New", "Undated"]);
    expect(ask(library, { sets: ["OLD"], sort: sortBy("newest") }).names).toEqual(["New", "Old"]); // same day: by name
  });

  test("every order, without a value last", () => {
    expect(order("price")).toEqual(["Old", "New", "Undated"]); // New: €1.00, its cheapest owned one
    expect(order("price", false)).toEqual(["New", "Old", "Undated"]);
    expect(order("copies")).toEqual(["New", "Old", "Undated"]);
    expect(order("rarity", false)).toEqual(["Undated", "Old", "New"]);
    expect(order("set_code", false)).toEqual(["New", "Old", "Undated"]);
    expect(order("added")).toEqual(["New", "Old", "Undated"]);
    expect(order("name")).toEqual(["Undated", "Old", "New"]);
    expect(order("printings")).toEqual(["New", "Old", "Undated"]);
    expect(order("printings", false)).toEqual(["Old", "Undated", "New"]);
    expect(order("relevance")).toEqual(["New", "Old", "Undated"]); // without a search: by name
  });

  test("the newest is what was changed last; a printing has the time of its copies, else that of its card", () => {
    const variant = library.collection!.entries.variant_id;
    const lastChanges = { cards: { 1: 50, 900: 20 }, printings: { [variant[0]!]: 20, [variant[1]!]: 50 } };
    const newest = (view: View) => {
      const { card, printing } = evaluate(library, { filter: { ...EMPTY_FILTER, owned: "all" }, sort: sortBy("changed"), view, lastChanges });
      return [...card].map((one, row) => (view === "cards" ? library.cards.name[one] : library.printings.code[printing[row]!]));
    };
    expect(newest("cards")).toEqual(["New", "Old", "Undated"]);
    expect(newest("printings")).toEqual(["NEW-1", "OLD-2", "OLD-1", "UND-1"]);
    expect(order("changed")).toEqual(["New", "Old", "Undated"]); // no times: by name
  });

  test("[S3] list, order and totals use the same price", () => {
    const { prices, totals } = ask(library, { owned: "owned", view: "printings", sort: sortBy("price") });
    expect(prices.map((price) => price?.amount)).toEqual([3, 1]);
    expect(totals.value.amount).toBe(3 + 2 * 1);
  });
});

describe("the panel", () => {
  const filter: Filter = {
    ...EMPTY_FILTER,
    text: "blue & eyes",
    owned: "owned",
    kinds: ["monster"],
    sets: ["AB:Special, new", "SD1"],
    storages: ["", "Box=1"],
    price: { min: 0, unpriced: true },
    arrows: ["Top-Left", "Top"],
    level: { max: 4 },
    attack: { min: -1, max: 1500.5 },
    firstEdition: false,
  };

  test("a filter survives a reload through the address", () => {
    const params = filterToParams(filter, new URLSearchParams("page=3&sets=gone&unpriced=true"));
    expect(params.get("page")).toBe("3");
    expect(filterFromParams(new URLSearchParams(params.toString()))).toEqual(filter);
    expect(filterToParams(EMPTY_FILTER).toString()).toBe("");
  });

  test("an address that makes no sense is no filter", () => {
    expect(filterFromParams(new URLSearchParams("owned=x&price=abc&level=..&firstEdition=1"))).toEqual(EMPTY_FILTER);
  });

  test("[S1, A3, A4] reset takes away what is listed as set, and nothing else", () => {
    expect(activeFilters(filter)).toEqual(["kinds", "attack", "level", "arrows", "sets", "price", "storages", "firstEdition"]);
    const reset = resetFilters(filter);
    expect(activeFilters(reset)).toEqual([]);
    expect([reset.text, reset.owned]).toEqual(["blue & eyes", "owned"]);
    expect(activeFilters(clearFilter(filter, "storages"))).not.toContain("storages");
  });

  test("[F1, F2] every known rarity and language is offered, written out", () => {
    const options = filterOptions(testLibrary(CARDS, [own(1, "SD1-EN001", "New", { language: "KR" })]));
    expect(options.rarities.map((option) => option.label)).toEqual([
      "Prismatic Secret Rare (PScR)", "Secret Rare (ScR)", "Ultra Rare (UR)", "Super Rare (SR)", "Starfoil Rare (SFR)", "Rare (R)", "Common (C)",
      "New (not a known rarity)",
    ]);
    expect(options.languages.map((option) => option.label)).toEqual(["English", "German", "Japanese", "KR"]);
    expect(options.races.map((option) => option.label)).toEqual(["Dragon", "Warrior", "Continuous (Spell or Trap)", "Counter (Spell or Trap)"]);
    expect(options.sets[0]).toEqual({ value: "SD1", label: "Set SD1", hint: "SD1" });
  });
});

test("[C9] the place in a list is a sentence", () => {
  expect(positionText(0, 0, 0)).toBe("Nothing found");
  expect(positionText(1, 40, 14_236)).toBe("1 to 40 of 14,236");
});

test("[C11] a list that got shorter shows its last page", () => {
  expect(keepPage(5, 40, 81)).toBe(3);
  expect(keepPage(2, 40, 0)).toBe(1);
  expect(keepPage(2, 40, 200)).toBe(2);
});

describe("sets", () => {
  const cards: TestCard[] = [
    { id: 1, name: "A", images: [1, 11], printings: [{ code: "ART-1", rarity: "Rare", image: 1 }, { code: "ART-1", rarity: "Rare", image: 11 }, { code: "NEW-1", rarity: "Common" }] },
    { id: 2, name: "B", printings: [{ code: "ART-2", rarity: "Common" }, { code: "WHEN-1", rarity: "Common" }] },
  ];
  const library = testLibrary(cards, [own(1, "ART-1", "Rare", { image: 11, quantity: 2 })], { ART: "2020-01-01", NEW: "2026-01-01" });

  test("[B1] copies are counted once, however many artworks an entry has", () => {
    expect(setProgress(library)[0]).toEqual({ printings: 2, owned: 1, copies: 2, cards: 2, ownedCards: 1, elsewhere: 0 });
  });

  test("[B2, B5] a set counts only its own copies and shows only its own rarities", () => {
    expect(setProgress(library)[1]).toEqual({ printings: 1, owned: 0, copies: 0, cards: 1, ownedCards: 0, elsewhere: 1 });
    expect(ask(library, { sets: ["NEW"], view: "printings" }).names).toEqual(["NEW-1 C"]);
  });

  test("a set is only complete with its last printing", () => {
    expect([[0, 9], [1, 900], [899, 900], [9, 9], [0, 0]].map(([owned, total]) => percentOwned({ owned: owned!, total: total! }))).toEqual([0, 1, 99, 100, 0]);
  });

  test("[B4] sets without a day stay in the list", () => {
    expect(newestSets(library).map((set) => library.sets[set]!.code)).toEqual(["NEW", "ART", "WHEN"]);
  });

  test("[A1] every artwork of a printing is shown", () => {
    expect(ask(library, { sets: ["ART"], rarities: ["Rare"], view: "printings" }).names).toHaveLength(2);
  });
});

describe("decks", () => {
  const library = testLibrary([{ id: 1, name: "A", images: [1, 11], printings: [{ code: "A-1", rarity: "Rare", image: 11 }] }, { id: 2, name: "B" }], [own(1, "A-1", "Rare", { image: 11, quantity: 2 })]);

  test("[K1] another artwork is the same card", () => {
    expect(ownedCopies(library, 1)).toBe(2);
    expect([...missingCards(library, [1, 11, 2])]).toEqual([[2, 1]]);
    expect([...missingCards(library, [1, 1, 11])]).toEqual([[1, 1]]);
  });

  test("[K2, K3] limits and points count all artworks together", () => {
    expect([...countCards(library, [1, 11, 11, 77])]).toEqual([[1, 3], [77, 1]]);
    expect(deckPoints(library, [1, 11, 2], new Map([[11, 30]]))).toBe(60);
  });
});
