import { expect, test } from "vitest";

import type { components } from "../../api/schema";
import { keyOf } from "../../data/collectionChange";
import { idOfPrinting, type Library } from "../../data/library";
import { EMPTY_FILTER } from "../../data/query/filter";
import { type TestStack, testLibrary } from "../../data/testLibrary";
import { fileRenamed } from "../../data/renames";
import { addedOf, forgetAdded, noteOut, rememberAdded, takeLastOut, takeOuts } from "./added";
import { addOperation, onePerPrinting } from "./copies";
import { type Coming, kindOfStack, notDrawn, onItsWay, passes, printingOfKind, sourcesOf, sourceToTake } from "./stacks";
import { addStep, comingBack, joined, stepWords, takeStep } from "./useAddCopies";

const CARDS = [{ id: 1, name: "Azure", images: [1], printings: [{ code: "AB-EN001", rarity: "Common" }, { code: "AB-EN001", rarity: "Rare" }] }];
const NEW = { language: "EN", condition: "Near Mint", firstEdition: false, storage: null };
const stack = (more: Partial<TestStack> = {}): TestStack => ({ id: 1, code: "AB-EN001", rarity: "Common", image: 1, condition: "Near Mint", language: "EN", quantity: 2, ...more });
const ask = (stacks: TestStack[], coming: Coming[] = [], chosen?: number) => {
  const library = testLibrary(CARDS, stacks);
  const sources = sourcesOf(library, onePerPrinting(library, "EN"), 0, NEW, coming);
  const source = sourceToTake(sources, chosen === undefined ? undefined : sources[chosen]!.kind);
  return { sources, source };
};

test("the copy like the new ones goes first, then the only kind there is; otherwise it is asked", () => {
  expect(ask([stack({ condition: "Played" }), stack()]).source).toMatchObject({ stack: 1, fits: true });
  expect(ask([stack({ condition: "Played", storage: "Blue" })]).source).toMatchObject({ stack: 0, fits: false });
  const several = [stack({ condition: "Played" }), stack({ first: true })];
  expect(ask(several)).toMatchObject({ sources: [{ copies: 2 }, { copies: 2 }], source: undefined });
  expect(ask(several, [], 1).source).toMatchObject({ stack: 1 });
  expect(ask([stack(), stack({ image: null })]).source).toMatchObject({ stack: 0 }); // the same for everybody who looks
  expect(ask([stack({ rarity: "Rare" })])).toEqual({ sources: [], source: undefined });
});

test("what is on its way counts, so fast presses never take more than there is", () => {
  const library = testLibrary(CARDS, [stack()]);
  const one = addStep("a.json", idOfPrinting(library, 0), addOperation(library, 0, NEW, 1));
  const less = { ...one, copies: -1 };
  expect(ask([stack()], [less]).source).toMatchObject({ copies: 1 });
  expect(ask([stack()], [less, less])).toEqual({ sources: [], source: undefined });
  expect(ask([], [one]).source).toMatchObject({ copies: 1, fits: true }); // it is not in the collection yet
  expect(ask([], [one, less]).source).toBeUndefined();
});

test("what is loaded but not drawn yet counts for a press, in both directions", () => {
  const [none, two, three] = [[], [stack()], [stack({ quantity: 3 })]].map((stacks) => testLibrary(CARDS, stacks)) as [Library, Library, Library];
  expect(notDrawn(two.collection, two.collection)).toEqual([]);
  expect(notDrawn(two.collection, testLibrary(CARDS, [stack()]).collection)).toEqual([]);
  expect(notDrawn(none.collection, two.collection)).toEqual([{ kind: kindOfStack(two, 0), copies: 2 }]);
  expect(notDrawn(three.collection, two.collection)).toEqual([{ kind: kindOfStack(two, 0), copies: -1 }]);
  expect(ask([], notDrawn(none.collection, two.collection)).source).toMatchObject({ copies: 2, fits: true });
  expect(ask([stack()], notDrawn(two.collection, none.collection)).source).toBeUndefined();
});

test("a copy that came and went before it was sent is none; the rest is one operation for each kind", () => {
  const library = testLibrary(CARDS, [stack({ condition: "Played" })]);
  const more = addStep("a.json", "a", addOperation(library, 0, NEW, 1));
  const back = takeStep(library, "a.json", "a", more.kind, undefined);
  const [played] = ask([stack({ condition: "Played" })]).sources;
  const other = takeStep(library, "a.json", "a", played!.kind, played!.stack);
  expect(joined([more, back])).toEqual([]);
  expect(joined([more, more, back, other, other])).toMatchObject([{ op: "add", quantity: 1 }, { op: "remove", quantity: 2, entry: { condition: "Played" } }]);
  expect(joined([other])[0]).not.toHaveProperty("entry.expected_quantity"); // another device may have changed the number
  expect([stepWords(1, 0), stepWords(0, 2), stepWords(2, 1)]).toEqual(["1 copy added", "2 copies removed", "2 copies added, 1 removed"]);
});

type Answer = components["schemas"]["CollectionStack"];
const answer = (quantity: number): Answer => ({
  key: "k", card_id: 1, name: "Azure", variant_id: "v", set_code: "AB-EN001", rarity: "Common", image_id: 1, condition: "Near Mint", language: "EN", first_edition: false, quantity, purchase_price: 1.5, purchase_date: "2026-01-02",
} as Answer);

test("the list knows how many there were before, also when the last copy has gone", () => {
  const library = testLibrary(CARDS, [stack()]);
  const more = addStep("a.json", "a", addOperation(library, 0, NEW, 1));
  const less = takeStep(library, "a.json", "a", more.kind, undefined);
  rememberAdded("a.json", { changed: [answer(3)], removed: [] }, [more]);
  expect(addedOf("a.json").get("k")).toMatchObject({ before: 2, paid: 1.5, bought: "2026-01-02" });
  rememberAdded("a.json", { changed: [], removed: ["k", "of another device"] }, [less, less, less]);
  expect([...addedOf("a.json")]).toMatchObject([["k", { before: 2, kind: { set_code: "AB-EN001" } }]]);
  forgetAdded("a.json");
  const was = { before: 1, kind: more.kind, paid: null, bought: null };
  rememberAdded("a.json", { changed: [], removed: ["k"] }, [less], new Map([["k", was]]));
  expect(addedOf("a.json").get("k")).toEqual(was);
  forgetAdded("a.json");
});

test("the filters for copies say which kinds the minus means; the empty name is no storage", () => {
  const [loose, blue] = ask([stack({ first: true }), stack({ condition: "Played", storage: "Blue" })]).sources.map(({ kind }) => kind);
  expect([passes(loose!, EMPTY_FILTER), passes(blue!, EMPTY_FILTER)]).toEqual([true, true]);
  for (const filter of [{ storages: ["Blue"] }, { conditions: ["Played"] }, { firstEdition: false }]) {
    expect([passes(loose!, { ...EMPTY_FILTER, ...filter }), passes(blue!, { ...EMPTY_FILTER, ...filter })]).toEqual([false, true]);
  }
  expect([passes(loose!, { ...EMPTY_FILTER, storages: [""] }), passes(blue!, { ...EMPTY_FILTER, languages: ["DE"] })]).toEqual([true, false]);
  expect(onItsWay([{ kind: blue!, copies: 2 }, { kind: loose!, copies: 5 }, { kind: blue!, copies: -1 }], blue!)).toBe(1);
});

test("two artworks with the same code and rarity are two printings", () => {
  const cards = [{ id: 1, name: "Azure", images: [1, 9], printings: [{ code: "AB-EN001", rarity: "Common", image: 1 }, { code: "AB-EN001", rarity: "Common", image: 9 }] }];
  const library = testLibrary(cards, [stack({ image: 9 }), stack({ image: 1 }), stack({ image: null, condition: "Played" })]);
  const found = [0, 1, 2].map((one) => library.printings.image[printingOfKind(library, kindOfStack(library, one))!]);
  expect(found).toEqual([9, 1, 1]);
  expect(printingOfKind(library, { ...kindOfStack(library, 0), set_code: "XX-EN001" })).toBeUndefined();
});

test("a language in small letters, as older files have it, is the same for a filter and for the new copies", () => {
  const { source } = ask([stack({ language: "en" }), stack({ condition: "Played" })]);
  expect(source).toMatchObject({ kind: { language: "en" }, fits: true });
  expect(passes(source!.kind, { ...EMPTY_FILTER, languages: ["EN"] })).toBe(true);
  expect(passes(source!.kind, { ...EMPTY_FILTER, languages: ["DE"] })).toBe(false);
});

test("putting copies back undoes the changes that took out just those", () => {
  // The first was undone since: there were three again.
  for (const [id, from, to] of [["a", 1, 0], ["b", 3, 1], ["c", 1, 0]] as const) noteOut("a.json", "s", { id, from, to });
  expect(takeOuts("a.json", "s", 2)).toBeUndefined();
  expect(takeOuts("a.json", "s", 4)).toBeUndefined();
  expect(takeOuts("b.json", "s", 1)).toBeUndefined();
  expect(takeOuts("a.json", "s", 3)?.map(({ id }) => id)).toEqual(["b", "c"]);
  expect(takeOuts("a.json", "s", 3)).toBeUndefined(); // only once
});

test("what was changed goes along with a new name, and a new collection with the old one has none of it", () => {
  const more = addStep("old.json", "a", addOperation(testLibrary(CARDS, [stack()]), 0, NEW, 1));
  rememberAdded("old.json", { changed: [answer(3)], removed: [] }, [more]);
  noteOut("old.json", "k", { id: "old.json#1", from: 2, to: 1 });
  fileRenamed("old.json", "new.json");
  expect([addedOf("old.json").size, addedOf("new.json").size]).toEqual([0, 1]);
  expect(takeLastOut("old.json", "k", 1)).toBeUndefined();
  expect(takeLastOut("new.json", "k", 1)).toMatchObject({ id: "old.json#1" });
  // Its changes begin with the old name, which the page takes for the renamed one.
  noteOut("old.json", "k", { id: "old.json#2", from: 2, to: 1 });
  expect(takeLastOut("old.json", "k", 1)).toBeUndefined();
});

test("a tap brings back what was just taken out, and what it was not certain of is up to the server", () => {
  const now = testLibrary(CARDS, [stack({ quantity: 1 })]);
  const key = keyOf(now.collection!, 0);
  const inNow = (one: string) => (one === key ? 1 : 0);
  const more = addStep("a.json", "a", addOperation(now, 0, NEW, 1));
  const less = takeStep(now, "a.json", "a", more.kind, 0);
  const goOut = (from: number, to: number, id: string) => rememberAdded("a.json", { changed: [{ ...answer(to), key }], removed: [], undo_id: id }, Array.from({ length: from - to }, () => less));
  goOut(2, 1, "one");
  expect(comingBack([more, less], inNow)).toBeUndefined(); // nothing comes in the end
  const other = addStep("a.json", "b", addOperation(now, 1, NEW, 1));
  expect(comingBack([other, more, more], inNow)).toMatchObject([
    { copies: 1, operation: { op: "undo", stack: key, had: 1, outs: [{ id: "one" }] } }, { copies: 1, operation: { op: "add", quantity: 1 } }, { key: "b" },
  ]);
  expect(comingBack([more], inNow)).toBeUndefined(); // only once
  goOut(3, 1, "two");
  expect(comingBack([more], inNow)).toBeUndefined(); // one press took out two: which of them is not known
  forgetAdded("a.json");
});
