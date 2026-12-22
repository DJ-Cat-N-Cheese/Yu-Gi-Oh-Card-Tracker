import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { fold } from "./text";

/** The server calls the folder without a name `main`. */
export const NO_FOLDER = "main";

export interface DeckPlace {
  folder: string;
  filename: string;
}
export interface DeckName {
  /** As in the address: `Tournament/2026/Blue-Eyes.ydk`, without the folder if it lies in none. */
  id: string;
  name: string;
  folder: string | undefined;
}

export const deckName = (filename: string): string => filename.replace(/\.ydk$/i, "");
/** `Tournament/2026/Blue-Eyes.ydk`, without the folder if it lies in none. */
export const deckId = ({ folder, filename }: DeckPlace): string => (folder === NO_FOLDER ? filename : `${folder}/${filename}`);
export function deckPlace(id: string): DeckPlace {
  const at = id.lastIndexOf("/");
  return { filename: id.slice(at + 1), folder: at < 0 ? NO_FOLDER : id.slice(0, at) };
}
/** `/decks/Tournament/2026/Blue-Eyes` */
export function deckAddress({ folder, filename }: DeckPlace): string {
  return ["/decks", ...(folder === NO_FOLDER ? [] : folder.split("/")).map(encodeURIComponent), encodeURIComponent(deckName(filename))].join("/");
}

/** All decks by name, for lists to choose from. */
export const deckNamesQuery = queryOptions({
  queryKey: ["decks", "names"],
  queryFn: async ({ signal }): Promise<DeckName[]> => {
    const decks = await take(api.GET("/api/v1/decks", { signal }));
    return decks.map((deck) => ({ id: deckId(deck), name: deckName(deck.filename), folder: deck.folder === NO_FOLDER ? undefined : deck.folder }))
      .toSorted((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }));
  },
});

/** The text is the whole name, however it is written. */
export const isNamed = ({ name }: DeckName, text: string): boolean => fold(name) === fold(text);

/** Every word is in the name or the folder. A name that begins with the text comes first, then the names, then the folders. */
export function findDecks(decks: readonly DeckName[], text: string): DeckName[] {
  const wanted = fold(text);
  if (!wanted) return [];
  const words = wanted.split(" ");
  const rank = ({ name, folder }: DeckName): number => {
    const own = fold(name);
    if (own.startsWith(wanted)) return own === wanted ? 0 : 1;
    if (words.every((word) => own.includes(word))) return 2;
    const both = `${fold(folder ?? "")} ${own}`;
    return words.every((word) => both.includes(word)) ? 3 : 4;
  };
  return decks.map((deck) => ({ deck, at: rank(deck) })).filter(({ at }) => at < 4).toSorted((a, b) => a.at - b.at).map(({ deck }) => deck);
}
