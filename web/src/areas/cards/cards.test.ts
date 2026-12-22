import { describe, expect, test } from "vitest";

import { keyOf } from "../../data/collectionChange";
import type { Library } from "../../data/library";
import { evaluate, type View } from "../../data/query/evaluate";
import { EMPTY_FILTER } from "../../data/query/filter";
import type { PictureOverview } from "../../data/query/pictures";
import { copiesIn, moveOperations, toMove } from "../../data/move";
import { testLibrary } from "../../data/testLibrary";
import { asCsv, exportLines } from "./exportList";
import { filterWords } from "../../data/query/filterWords";
import { rowPicture } from "../../data/rowPicture";
import { chosenStacks, rowKey } from "./selection";
import { sharesOf } from "../../data/query/shares";

const library = testLibrary(
  [{ id: 1, name: "Azure, \"Wizard\"", images: [1, 11], printings: [{ code: "AAA-EN001", rarity: "Common", cents: 150 }, { code: "AAA-EN001", rarity: "Ultra Rare", image: 11 }] },
    { id: 2, name: "=Knight", images: [2], printings: [{ code: "BBB-EN002", rarity: "Common" }] }],
  [{ id: 1, code: "AAA-EN001", rarity: "Common", quantity: 2, storage: "Blue" }, { id: 1, code: "AAA-DE001", rarity: "Common", language: "DE" }, { id: 2, code: "BBB-EN002", rarity: "Common", quantity: 3 }],
);
const ask = (view: View, from: Library = library) => evaluate(from, { filter: EMPTY_FILTER, sort: { key: "name", descending: false }, view });
const keys = (view: View, card: number) => {
  const result = ask(view);
  return new Set([...result.card].flatMap((one, row) => (library.cards.id[one] === card ? [rowKey(library, view, one, result.printing[row]!, result.stack[row]!)] : [])));
};

describe("what is ticked", () => {
  test.each(["cards", "printings", "stacks"] as const)("stands for all of its copies, by %s", (view) => {
    const chosen = chosenStacks(library, view, ask("stacks"), keys(view, 1));
    expect(copiesIn(library, chosen)).toBe(3);
    expect(chosen.map((stack) => library.cards.id[library.printings.card[library.stacks.printing[stack]!]!])).toEqual([1, 1]);
  });
  test("a line is one kind of copy", () => {
    const one = [...ask("stacks").stack].find((stack) => library.stacks.quantity[stack] === 2)!;
    expect(chosenStacks(library, "stacks", ask("stacks"), new Set([keyOf(library.collection!, one)]))).toEqual([one]);
  });
  test("copies that are there already do not move", () => {
    const all = chosenStacks(library, "cards", ask("stacks"), keys("cards", 1));
    const left = toMove(library, all, "Blue");
    expect(copiesIn(library, left)).toBe(1);
    expect(moveOperations(library, left.map((stack) => ({ stack, to: "Blue" })))).toEqual([expect.objectContaining({ op: "move", to_storage: "Blue", quantity: 1, entry: expect.objectContaining({ language: "DE", expected_quantity: 1 }) })]);
    expect(copiesIn(library, toMove(library, all, null))).toBe(2);
  });
});

test("the breakdown counts copies, the most first", () => {
  const { rarities, languages } = sharesOf(library, ask("stacks"));
  expect(rarities.map(({ value, copies }) => [value, copies])).toEqual([["Common", 6]]);
  expect(languages.map(({ value, copies }) => [value, copies])).toEqual([["EN", 5], ["DE", 1]]);
});

test("the export quotes, and runs nothing in a spreadsheet", () => {
  const rows = asCsv(exportLines(library, ask("stacks"))).trimEnd().split("\r\n");
  expect(rows).toHaveLength(5); // the head, three kinds of copy and the printing nobody owns
  expect(rows.some((row) => row.startsWith("'=Knight,2,BBB-EN002,"))).toBe(true);
  expect(rows.some((row) => row.startsWith('"Azure, ""Wizard""",1,AAA-DE001,Common,DE,'))).toBe(true);
  expect(rows.find((row) => row.includes("Blue"))).toMatch(/,1\.5,EUR$/);
});

test("a filter in words", () => {
  expect(filterWords(library, { ...EMPTY_FILTER, price: { min: 2, max: undefined } }, "price")).toBe("from €2");
  expect(filterWords(library, { ...EMPTY_FILTER, copies: { min: 1, max: 4 } }, "copies")).toBe("1 to 4");
  expect(filterWords(library, { ...EMPTY_FILTER, firstEdition: false }, "firstEdition")).toBe("Not 1st edition");
});

describe("the picture of a row", () => {
  const same = { card_id: 1, set_code: "AAA-EN001", rarity: "Common", language: "EN", first_edition: false, image_id: 1 };
  const overview: PictureOverview = {
    real: [], confirmed: [], photos: [], neutral: [], open_scans: 0, damaged_scans: 0,
    scans: [{ ...same, scans: 2, poor: 1, scan_id: "own" }, { ...same, rarity: "Ultra Rare", image_id: 11, scans: 1, poor: 0, scan_id: "other" }],
  };
  const { stacks, printings } = library;
  const english = [...stacks.quantity].indexOf(2);
  const german = [...stacks.quantity].indexOf(1);
  const picture = (of: number[], options: { asCard?: boolean; ownScans?: boolean } = {}) => rowPicture(library, overview, 0, stacks.printing[english]!, of, { asCard: false, ownScans: true, ...options });

  test("is an own scan only by choice and only of exactly this printing", () => {
    expect(picture([english]).address).toBe("/api/v1/card-scans/own/picture?size=small");
    expect(picture([english], { ownScans: false }).address).toBe("/media/cards/1");
    expect(picture([german]).address).toBe("/media/cards/1");
    expect(picture([english, german]).address).toBe("/media/cards/1"); // right for one of them only
    expect(picture([english], { asCard: true }).address).toBe("/media/cards/1");
  });
  test("counts the scans of its copies", () => {
    expect(picture([english]).scans).toEqual({ count: 2, poor: true });
    expect(picture([german]).scans).toBeUndefined();
  });
  test("a printing that is not owned has its own artwork", () => {
    const ultra = [...printings.image].indexOf(11);
    expect(rowPicture(library, overview, 0, ultra, [], { asCard: false, ownScans: false }).address).toBe("/media/cards/11");
  });
});
