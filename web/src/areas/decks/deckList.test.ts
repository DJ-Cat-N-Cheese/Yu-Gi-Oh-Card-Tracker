import { expect, test } from "vitest";

import { allTags, type DeckFilter, type DeckItem, EVERY_DECK, flatFolders, folderColor, type FolderNode, folderPath, renamedPath, selectDecks } from "./deckList";

function deck(name: string, more: Partial<DeckItem> = {}, share: number | null = null, cards: number[] = []): DeckItem {
  const folder = more.folder ?? "main";
  return {
    key: `${folder}/${name}.ydk`, folder, filename: `${name}.ydk`, display_name: name, main_count: 40, extra_count: 0, side_count: 0,
    total_count: 40, owned_count: 0, ownership_pct: 0, favorite: false, tags: [], notes: "", format_label: "", updated_at: 0,
    ...more,
    summary: { card_ids: cards, owned: share === null ? null : { needed: 40, owned: share * 40, missing: 0, share } } as unknown as DeckItem["summary"],
  } as DeckItem;
}

const decks = [
  deck("Dragons", { folder: "Tournament", updated_at: 3, tags: ["Local", "budget"] }, 0.5, [1]),
  deck("Magic 10", { folder: "Tournament/2026", updated_at: 1, favorite: true, main_count: 60, notes: "Für den Laden" }, 0.9),
  deck("Magic 9", { updated_at: 2, tags: ["local"], format_label: "Edison" }),
];
const names = (filter: Partial<DeckFilter>) =>
  selectDecks(decks, { ...EVERY_DECK, ...filter }, (id) => (id === 1 ? "Blue-Eyes White Dragon" : undefined)).map((item) => item.display_name);

test("views, with and without the folders inside", () => {
  expect(names({ view: "favorites" })).toEqual(["Magic 10"]);
  expect(names({ view: { folder: "Tournament" } })).toEqual(["Magic 10", "Dragons"]);
  expect(names({ view: { folder: "Tournament" }, inside: false })).toEqual(["Dragons"]);
  expect(names({ view: { folder: "main" } })).toEqual(["Magic 9"]); // no folder, not all of them
  expect(names({ view: { folder: "Tour" } })).toEqual([]);
});

test("search looks at names, folders, notes, labels, tags and cards", () => {
  expect(names({ text: "blue eyes" })).toEqual(["Dragons"]);
  expect(names({ text: "fur laden" })).toEqual(["Magic 10"]);
  expect(names({ text: "edison" })).toEqual(["Magic 9"]);
  expect(names({ text: "2026" })).toEqual(["Magic 10"]);
  expect(names({ text: "main" })).toEqual([]); // the server's word for "no folder" is not shown, so not found
});

test("tags in any case, and all chosen ones", () => {
  expect(names({ tags: ["LOCAL"], sort: "name" })).toEqual(["Dragons", "Magic 9"]);
  expect(names({ tags: ["local", "Budget"] })).toEqual(["Dragons"]);
  expect(allTags(decks)).toEqual(["budget", "Local"]);
});

test("the orders; a deck without a known share comes last", () => {
  expect(names({})).toEqual(["Magic 10", "Dragons", "Magic 9"]);
  expect(names({ sort: "updated" })).toEqual(["Dragons", "Magic 9", "Magic 10"]);
  expect(names({ sort: "name" })).toEqual(["Dragons", "Magic 9", "Magic 10"]);
  expect(names({ sort: "owned" })).toEqual(["Magic 10", "Dragons", "Magic 9"]);
  expect(names({ sort: "size" })[0]).toBe("Magic 10");
});

const leaf = (path: string, children: FolderNode[] = []) => ({ path, children }) as unknown as FolderNode;

test("folders", () => {
  expect(flatFolders([leaf("main"), leaf("A", [leaf("A/B")]), leaf("C")]).map((node) => node.path)).toEqual(["main", "A", "A/B", "C"]);
  expect(folderPath(" New ", "main")).toBe("New");
  expect(folderPath("New", "A/B")).toBe("A/B/New");
  expect(renamedPath("A/B", "C")).toBe("A/C");
  expect(renamedPath("A", "C")).toBe("C");
  expect(folderColor("#cba6f7")).toBe("#cba6f7");
  expect(folderColor("red;background:url(x)")).toBeUndefined();
});
