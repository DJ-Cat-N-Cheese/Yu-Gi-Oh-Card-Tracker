import { expect, test } from "vitest";

import { add, type CardFacts, type Cards, carry, copies, lookIn, missingPerStack, move, reorder, setCopies, sorted, stacks, stepWords, takeOut, toYdk } from "./deck";
import { SECTION } from "./rules";

const facts = (id: number, name: string, kind = "monster", level: number | null = null, extra = false): CardFacts => ({ id, name, kind, level, extra });
const known = new Map([
  [1, facts(1, "Blue-Eyes White Dragon", "monster", 8)],
  [1001, facts(1, "Blue-Eyes White Dragon", "monster", 8)],
  [2, facts(2, "Trade-In", "spell")],
  [3, facts(3, "Mirror Force", "trap")],
  [4, facts(4, "Stardust Dragon", "monster", 8, true)],
  [5, facts(5, "Kuriboh", "monster", 1)],
  [6, facts(6, "Alexandrite Dragon", "monster", 8)],
]);
const look = (passcode: number) => known.get(passcode);
const deck = (main: number[] = [], extra: number[] = [], side: number[] = []): Cards => ({ main, extra, side });

test("a card goes where it belongs, and the page can say so", () => {
  expect(add(deck([1]), 4, "main", look, 3, 0)).toEqual({ deck: deck([1], [4]), notes: [{ code: "moved", to: "extra" }] });
  expect(add(deck(), 2, "extra", look)?.deck).toEqual(deck([2]));
  expect(add(deck(), 4, "side", look)).toEqual({ deck: deck([], [], [4]), notes: [] });
  expect(add(deck(), 999, "extra", look)?.deck).toEqual(deck([], [999])); // nobody knows better
});

test("a card is put in at the place where it was dropped", () => {
  expect(add(deck([1, 2]), 3, "main", look, 3, 1)?.deck.main).toEqual([1, 3, 2]);
});

test("too many copies are named and still added; both artworks count", () => {
  const changed = add(deck([1, 1001], [], [1]), 1001, "main", look)!;
  expect(changed.notes).toEqual([{ code: "copies", now: 4, allowed: 3 }]);
  expect(copies(changed.deck, 1, look)).toBe(4);
  expect(add(deck([2]), 2, "main", look, 1)?.notes).toEqual([{ code: "copies", now: 2, allowed: 1 }]);
  expect(add(deck([], Array(15).fill(4)), 4, "extra", look, 99)?.notes).toEqual([{ code: "full", section: "extra", now: 16 }]);
  expect(add(deck(Array(200).fill(2)), 2, "main", look)).toBeUndefined();
});

test("taking out prefers the shown artwork", () => {
  expect(takeOut(deck([1, 1001, 1]), 1001, "main", look).main).toEqual([1, 1]);
  expect(takeOut(deck([1]), 1001, "main", look).main).toEqual([]);
  const same = deck([1]);
  expect(takeOut(same, 3, "main", look)).toBe(same);
});

test("moving keeps the number of copies", () => {
  expect(move(deck([1, 2]), "main", 0, "side", look)).toEqual({ deck: deck([2], [], [1]), notes: [] });
  expect(move(deck([1, 2, 3]), "main", 0, "main", look, 2)?.deck.main).toEqual([2, 1, 3]);
  expect(move(deck([2]), "main", 0, "extra", look)).toEqual({ deck: deck([2]), notes: [{ code: "moved", to: "main" }] });
  expect(move(deck([], [], [4]), "side", 0, "main", look)?.deck).toEqual(deck([], [4]));
  expect(move(deck([1]), "main", 1, "side", look)).toBeUndefined();
});

test("a card lands at its place in another area", () => {
  expect(move(deck([1, 2], [], [3, 3]), "main", 0, "side", look, 1)?.deck).toEqual(deck([2], [], [3, 1, 3]));
  expect(move(deck([3, 3], [], [1, 2]), "side", 1, "main", look, 0)?.deck).toEqual(deck([2, 3, 3], [], [1]));
});

test("the copy that was taken is the one that moves, with its own artwork", () => {
  expect(move(deck([1, 2, 1]), "main", 0, "main", look)?.deck.main).toEqual([2, 1, 1]);
  expect(move(deck([1, 2, 1]), "main", 2, "main", look, 0)?.deck.main).toEqual([1, 1, 2]);
  expect(move(deck([1, 1001, 2]), "main", 1, "side", look)?.deck).toEqual(deck([1, 2], [], [1001]));
});

const typeless = () => ({ id: 9, name: "Only in the collection", kind: "", level: null, extra: undefined });

test("a card without a type stays where it is put", () => {
  expect(add(deck(), 9, "extra", typeless)?.deck.extra).toEqual([9]);
  expect(move(deck([], [9, 9]), "extra", 0, "extra", typeless)?.deck).toEqual(deck([], [9, 9]));
  const library = { cards: { id: [9], name: ["Own"], kind: [""], level: [null], type: [""] }, cardOf: new Map([[9, 0]]) };
  expect(lookIn(library as unknown as Parameters<typeof lookIn>[0])(9)?.extra).toBeUndefined();
});

test("sorting: monsters by level, spells, traps, each by name, unknown cards last as they were", () => {
  expect(sorted(deck([999, 3, 2, 5, 1001, 998, 6, 1]), "main", look).main).toEqual([6, 1, 1001, 5, 2, 3, 999, 998]);
});

test("owned copies are used from the Main Deck on, whatever the artwork", () => {
  const cards = deck([1, 1, 1001], [], [1, 2]);
  expect(stacks(cards.main, look)).toEqual([
    { passcode: 1, id: 1, count: 2 },
    { passcode: 1001, id: 1, count: 1 },
  ]);
  expect(missingPerStack(cards, (id) => (id === 1 ? 2 : 0), look)).toEqual({ main: [0, 1], extra: [], side: [1, 1] });
});

test("the file has the three parts", () => {
  expect(toYdk(deck([1, 1], [4], [2]))).toBe("#created by OpenYuGi\n#main\n1\n1\n#extra\n4\n!side\n2\n");
});

test("a stack moves as a whole within its section", () => {
  expect(reorder(deck([1, 1, 2, 3]), 1, "main", 3).main).toEqual([2, 1, 1, 3]);
  expect(reorder(deck([1, 1, 2, 3]), 3, "main", 1).main).toEqual([3, 1, 1, 2]);
  expect(reorder(deck([1, 2]), 1, "main").main).toEqual([2, 1]);
});

test("the number of copies in a section can be set", () => {
  expect(setCopies(deck([1, 2]), 1, "main", 3, look).deck.main).toEqual([1, 1, 1, 2]);
  expect(setCopies(deck([1, 1, 1, 2], [], [1]), 1, "main", 1, look).deck).toEqual(deck([1, 2], [], [1]));
  expect(setCopies(deck([1, 1, 1]), 1, "main", 4, look).notes).toEqual([{ code: "copies", now: 4, allowed: 3 }]);
});

test("a step is made again in a deck that somebody else changed meanwhile", () => {
  expect(carry(deck([1, 2, 5]), deck([1, 2]), deck([1, 2, 3]))).toEqual(deck([1, 2, 5, 3]));
  expect(carry(deck([1, 2, 5]), deck([1, 2]), deck([1]))).toEqual(deck([1, 5]));
  expect(carry(deck([1, 2, 5]), deck([1, 2]), deck([1], [], [2]))).toEqual(deck([1, 5], [], [2]));
  expect(carry(deck([1, 2]), deck([1, 2]), deck([2, 1]))).toEqual(deck([2, 1]));
});

test("a step that does not fit is not made", () => {
  expect(carry(deck([2]), deck([1, 2]), deck([2]))).toBeUndefined(); // the card is gone already
  expect(carry(deck([1, 1, 1]), deck([1, 1]), deck([1, 1, 1]))).toBeUndefined(); // a fourth copy
  expect(carry(deck([1, 2, 5]), deck([1, 2]), deck([2, 1]))).toBeUndefined(); // only another order
});

test("a card that comes back lies where it was", () => {
  expect(carry(deck([2, 3, 3, 9]), deck([2, 3, 3]), deck([2, 5, 3, 3]))).toEqual(deck([2, 5, 3, 3, 9]));
  expect(carry(deck([1, 9]), deck([1]), deck([1, 2, 3]), true)).toEqual(deck([1, 2, 3, 9]));
  expect(carry(deck([3, 9]), deck([3]), deck([5, 3]))).toEqual(deck([5, 3, 9]));
  expect(carry(deck([2, 3, 5]), deck([2, 3]), deck([2, 2, 3]))).toEqual(deck([2, 2, 3, 5]));
});

const words = (from: Cards, to: Cards) => stepWords(from, to, (id) => look(id)!.name, SECTION);
test("a step is said in words", () => {
  expect(words(deck([1]), deck([1, 2, 2]))).toBe("2 Trade-In added");
  expect(words(deck([1, 2]), deck([1]))).toBe("Trade-In taken out");
  expect(words(deck([1, 2]), deck([1], [], [2]))).toBe("Trade-In moved to the Side Deck");
  expect(words(deck([1, 2]), deck([1, 3]))).toBe("Trade-In taken out, Mirror Force added");
  expect(words(deck([1, 2, 3]), deck([]))).toBe("changes to 3 cards");
  expect(words(deck([1, 2]), deck([2, 1]))).toBe("another order of the cards");
});
