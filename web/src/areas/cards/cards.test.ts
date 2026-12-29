import { describe, expect, test } from "vitest";

import { entryOf, type Library } from "../../data/library";
import { evaluate, type View } from "../../data/query/evaluate";
import { EMPTY_FILTER } from "../../data/query/filter";
import type { PictureOverview } from "../../data/query/pictures";
import { copiesIn, moveOperations, toMove } from "../../data/move";
import { testLibrary } from "../../data/testLibrary";
import { asCsv, exportLines } from "./exportList";
import { filterWords } from "../../data/query/filterWords";
import { rowPicture } from "../../data/rowPicture";
import { copiesPicked, NOTHING, outsideWords, picksIn, putBack, removeOperations, rowKey, stacksByKey, stacksByRow, ticked, tickOf, withoutSaved } from "./selection";
import { sharesOf } from "../../data/query/shares";

const library = testLibrary(
  [{ id: 1, name: "Azure, \"Wizard\"", images: [1, 11], printings: [{ code: "AAA-EN001", rarity: "Common", cents: 150 }, { code: "AAA-EN001", rarity: "Ultra Rare", image: 11 }] },
    { id: 2, name: "=Knight", images: [2], printings: [{ code: "BBB-EN002", rarity: "Common" }] }],
  [{ id: 1, code: "AAA-EN001", rarity: "Common", quantity: 2, storage: "Blue" }, { id: 1, code: "AAA-DE001", rarity: "Common", language: "DE" }, { id: 2, code: "BBB-EN002", rarity: "Common", quantity: 3 }],
);
const ask = (view: View, from: Library = library) => evaluate(from, { filter: EMPTY_FILTER, sort: { key: "name", descending: false }, view });
/** What a page with this view selects when every row of the card is ticked. */
const pick = (view: View, card: number) => {
  const stacks = [...stacksByRow(library, view, ask("stacks")).values()].flat().filter((stack) => library.cards.id[library.printings.card[library.stacks.printing[stack]!]!] === card);
  return picksIn(library, stacksByKey(library), ticked(library, NOTHING, stacks, true));
};

/** The knight after another device changed it. */
const later = (quantity: number, storage?: string) => testLibrary([{ id: 2, name: "=Knight", images: [2], printings: [{ code: "BBB-EN002", rarity: "Common" }] }], [{ id: 2, code: "BBB-EN002", rarity: "Common", quantity, ...(storage && { storage }) }]);

describe("what is selected", () => {
  test.each(["cards", "printings", "stacks"] as const)("is all copies behind the ticked rows, by %s", (view) => {
    expect(copiesPicked(pick(view, 1))).toBe(3);
  });
  test("copies that are there already do not move", () => {
    const all = pick("cards", 1).map(({ stack }) => stack);
    const left = toMove(library, all, "Blue");
    expect(copiesIn(library, left)).toBe(1);
    expect(moveOperations(library, left.map((stack) => ({ stack, to: "Blue" })))).toEqual([expect.objectContaining({ op: "move", to_storage: "Blue", quantity: 1, entry: expect.objectContaining({ language: "DE", expected_quantity: 1 }) })]);
    expect(copiesIn(library, toMove(library, all, null))).toBe(2);
  });

  const search = (text: string) => evaluate(library, { filter: { ...EMPTY_FILTER, text }, sort: { key: "name", descending: false }, view: "stacks" });
  const onlyBlue = () => evaluate(library, { filter: { ...EMPTY_FILTER, storages: ["Blue"] }, sort: { key: "name", descending: false }, view: "stacks" });
  const row = rowKey(library, "cards", 0, 0, -1);

  test("a tile ticks the copies it shows, not those that a filter leaves out", () => {
    const shown = stacksByRow(library, "cards", onlyBlue()).get(row)!;
    const picked = ticked(library, NOTHING, shown, true);
    expect(copiesPicked(picksIn(library, stacksByKey(library), picked))).toBe(2);
    const all = stacksByRow(library, "cards", ask("stacks")).get(row)!; // the filter is gone: nothing more is selected by that
    expect(tickOf(library, picked, all)).toEqual({ checked: false, some: true });
    expect(tickOf(library, picked, shown)).toEqual({ checked: true, some: false });
    // Unticked where only a part is in sight, the rest stays.
    const both = ticked(library, NOTHING, all, true);
    expect(copiesPicked(picksIn(library, stacksByKey(library), ticked(library, both, shown, false)))).toBe(1);
  });
  test("gathers over several searches", () => {
    let picked = NOTHING;
    for (const text of ["azure", "knight"]) picked = ticked(library, picked, [...stacksByRow(library, "printings", search(text)).values()].flat(), true);
    expect(copiesPicked(picksIn(library, stacksByKey(library), picked))).toBe(6);
  });
  test("is never more than was ticked, and what is gone does not count", () => {
    const [stack] = pick("stacks", 2).map((one) => one.stack);
    const picked = ticked(library, NOTHING, [stack!], true);
    const copies = (now: Library) => copiesPicked(picksIn(now, stacksByKey(now), picked));
    expect([copies(later(5)), copies(later(2)), copies(later(3, "Blue"))]).toEqual([3, 2, 0]);
  });
  test("what was selected while the rest was saved stays selected", () => {
    const [sent, others] = [pick("stacks", 2), pick("stacks", 1)];
    const done = withoutSaved(library, sent);
    const now = ticked(library, NOTHING, [...sent, ...others].map(({ stack }) => stack), true);
    expect(copiesPicked(picksIn(library, stacksByKey(library), done(now)!))).toBe(3);
    expect(done(undefined)).toBeUndefined(); // "Done" was pressed
  });
  test("what did not move comes back beside what was selected meanwhile", () => {
    const [{ stack } = { stack: -1 }] = pick("stacks", 2); // three copies, of which two were to move
    const back = putBack(library, [{ stack, copies: 2 }]);
    const [key] = [...ticked(library, NOTHING, [stack], true).keys()];
    expect([...back(NOTHING)!]).toEqual([[key, 2]]);
    expect([...back(new Map([[key!, 1]]))!]).toEqual([[key, 3]]);
    expect(back(undefined)).toBeUndefined();
  });
  test("a part of equal copies is removed as such", () => {
    const [{ stack } = { stack: -1 }] = pick("stacks", 2);
    expect(removeOperations(library, [{ stack, copies: 2 }])).toMatchObject([{ op: "remove", quantity: 2, entry: { expected_quantity: 3 } }]);
    expect(removeOperations(library, [{ stack, copies: 3 }])[0]).not.toHaveProperty("quantity");
  });
  test("what is not in sight is named by number", () => {
    expect([outsideWords(0, 0), outsideWords(1200, 0), outsideWords(3, 1)]).toEqual([undefined, "1,200 not in this search", "3 not in this search, 1 gone"]);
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
  expect(rows.find((row) => row.includes("Blue"))).toMatch(/,1\.5,EUR,{16}$/);
});

test("the export carries what is stored of a stack and is not on the page", () => {
  const stored = {
    name: "Mine",
    description: "",
    storage_definitions: [{ name: "Blue", type: "Binder", layout_type: "binder" as const, pages: 4, rows: 3, cols: 3, dividers: [], description: "" }],
    cards: [...ask("stacks").stack].filter((stack) => stack >= 0).map((stack) => {
      const named = entryOf(library, stack);
      return {
        card_id: named.card_id, name: "x",
        variants: [{
          variant_id: named.variant_id!, set_code: "x", rarity: "Common", image_id: 11,
          entries: [{ ...named, quantity: 1, purchase_price: 0.25, priced_quantity: 1, purchase_date: "2026-05-05", market_value: 2, scanned_at: "2026-05-06T10:00:00+00:00" }],
        }],
      };
    }),
  };
  const lines = exportLines(library, ask("stacks"), stored);
  expect(lines.find((line) => line.storage === "Blue")).toMatchObject({
    purchase_price: 0.25, priced_quantity: 1, purchase_date: "2026-05-05", market_value: 2, scanned_at: "2026-05-06T10:00:00+00:00", image_id: 11,
    storage_type: "Binder", storage_layout: "binder", storage_pages: 4, storage_rows: 3, storage_columns: 3, storage_dividers: null,
  });
  expect(asCsv(lines).split("\r\n")[0]).toMatch(/^name,card_id,.*,price_today,currency,purchase_price,/);
  expect(() => exportLines(library, ask("stacks"), { ...stored, cards: [] })).toThrow("changed");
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
