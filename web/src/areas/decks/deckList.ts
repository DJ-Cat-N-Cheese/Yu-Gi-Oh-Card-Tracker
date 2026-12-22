import type { components } from "../../api/schema";
import { fold } from "../../data/text";

export type DeckItem = components["schemas"]["DeckListItem"];
export type FolderNode = components["schemas"]["FolderNodeModel"];

/** The server calls the folder without a name `main`. */
export const NO_FOLDER = "main";

export const SORTS = {
  favorites: "Favourites, then last changed",
  updated: "Last changed",
  name: "Name",
  owned: "Most complete",
  size: "Most cards in the Main Deck",
} as const;
export type Sort = keyof typeof SORTS;

export interface DeckFilter {
  text: string;
  /** All decks, the favourites, or a folder. */
  view: "all" | "favorites" | { folder: string };
  /** Also the folders inside the chosen one. */
  inside: boolean;
  /** A deck must have all of them. */
  tags: readonly string[];
  sort: Sort;
}

export const EVERY_DECK: DeckFilter = { text: "", view: "all", inside: true, tags: [], sort: "favorites" };

export const isInside = (folder: string, parent: string): boolean => folder === parent || folder.startsWith(`${parent}/`);

const tagsOf = (deck: DeckItem): readonly string[] => deck.tags ?? [];
const share = (deck: DeckItem): number => deck.summary?.owned?.share ?? -1;
const byName = (a: DeckItem, b: DeckItem) =>
  a.display_name.localeCompare(b.display_name, "en", { numeric: true, sensitivity: "base" }) || (a.key < b.key ? -1 : 1);
const byDate = (a: DeckItem, b: DeckItem) => b.updated_at - a.updated_at;

const ORDER: Record<Sort, (a: DeckItem, b: DeckItem) => number> = {
  favorites: (a, b) => Number(b.favorite) - Number(a.favorite) || byDate(a, b),
  updated: byDate,
  name: byName,
  owned: (a, b) => share(b) - share(a) || (b.summary?.owned?.owned ?? 0) - (a.summary?.owned?.owned ?? 0),
  size: (a, b) => b.main_count - a.main_count || b.total_count - a.total_count,
};

/** `nameOf`: the name of a card, so that a deck is also found by what is in it. */
export function selectDecks(decks: readonly DeckItem[], filter: DeckFilter, nameOf: (cardId: number) => string | undefined): DeckItem[] {
  const words = fold(filter.text).split(" ").filter(Boolean);
  const tags = filter.tags.map((tag) => tag.toLowerCase());
  const { view } = filter;
  return decks
    .filter((deck) => {
      if (view === "favorites" && !deck.favorite) return false;
      if (typeof view === "object") {
        const inFolder = filter.inside && view.folder !== NO_FOLDER ? isInside(deck.folder, view.folder) : deck.folder === view.folder;
        if (!inFolder) return false;
      }
      const own = new Set(tagsOf(deck).map((tag) => tag.toLowerCase()));
      if (!tags.every((tag) => own.has(tag))) return false;
      if (words.length === 0) return true;
      const about = [deck.display_name, deck.folder === NO_FOLDER ? "" : deck.folder, deck.notes, deck.format_label, ...tagsOf(deck)];
      if (hasAll(fold(about.join(" ")), words)) return true;
      return !!deck.summary?.card_ids.some((id) => hasAll(fold(nameOf(id) ?? ""), words));
    })
    .toSorted((a, b) => ORDER[filter.sort](a, b) || byName(a, b));
}

const hasAll = (text: string, words: readonly string[]) => words.every((word) => text.includes(word));

export const allTags = (decks: readonly DeckItem[]): string[] => {
  const found = new Map<string, string>();
  for (const tag of decks.flatMap(tagsOf)) if (!found.has(tag.toLowerCase())) found.set(tag.toLowerCase(), tag);
  return [...found.values()].toSorted((a, b) => a.localeCompare(b, "en", { sensitivity: "base" }));
};

/** Every folder, each before those inside it. */
export const flatFolders = (nodes: readonly FolderNode[]): FolderNode[] =>
  nodes.flatMap((node) => [node, ...flatFolders(node.children ?? [])]);

export const folderPath = (name: string, parent: string): string => (parent === NO_FOLDER ? name.trim() : `${parent}/${name.trim()}`);

/** The new path of a folder that gets another name and stays where it is. */
export const renamedPath = (path: string, name: string): string =>
  path.includes("/") ? `${path.slice(0, path.lastIndexOf("/"))}/${name.trim()}` : name.trim();

/** The old app allowed any text here; only a colour goes into a style. */
export const folderColor = (color: string | undefined): string | undefined =>
  color && /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(color) ? color : undefined;
