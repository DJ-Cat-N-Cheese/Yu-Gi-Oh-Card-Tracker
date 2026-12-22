import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { Duel, Setup } from "./duel";

export interface DeckName {
  /** As in the address: `Tournament/2026/Blue-Eyes.ydk`, without the folder if it lies in none. */
  id: string;
  name: string;
  folder: string | undefined;
}
type Ref = Setup["you"];
const NO_FOLDER = "main";

export const deckId = ({ folder = NO_FOLDER, filename }: Ref): string => (folder === NO_FOLDER ? filename : `${folder}/${filename}`);
export function deckRef(id: string): Ref {
  const at = id.lastIndexOf("/");
  return { filename: id.slice(at + 1), folder: at < 0 ? NO_FOLDER : id.slice(0, at) };
}
export const deckTitle = (ref: Ref): string => ref.filename.replace(/\.ydk$/i, "");

export const deckNamesQuery = queryOptions({
  queryKey: ["decks", "names"],
  queryFn: async ({ signal }): Promise<DeckName[]> => {
    const decks = await take(api.GET("/api/v1/decks", { signal }));
    return decks.map((deck) => ({ id: deckId(deck), name: deckTitle(deck), folder: deck.folder === NO_FOLDER ? undefined : deck.folder }))
      .toSorted((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }));
  },
});

export const duelsQuery = queryOptions({
  queryKey: ["decks", "duels"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/playtest/duels", { signal })),
});
export const duelQuery = (id: string) =>
  queryOptions({
    queryKey: ["decks", "duel", id],
    queryFn: ({ signal }) => take(api.GET("/api/v1/playtest/duels/{duel_id}", { params: { path: { duel_id: id } }, signal })),
    // Answers can overtake each other; the board never goes back to an older one.
    structuralSharing: (old, next) => newer(old as Duel | undefined, next as Duel),
  });
export const newer = (old: Duel | undefined, next: Duel): Duel => (old && old.version > next.version ? old : next);
export const duelAddress = (id: string): string => `/playtest?duel=${encodeURIComponent(id)}`;

/** The two decks an address names, `?deck=&against=`. Links from before the web app say `?p1=&p1_group=&p2=&p2_group=`. */
export function decksAsked(params: URLSearchParams): { deck: string | undefined; against: string | undefined } {
  const named = (what: string) => {
    const name = params.get(what)?.trim();
    return name && (/\.ydk$/i.test(name) ? name : `${name}.ydk`);
  };
  const old = (side: "p1" | "p2") => {
    const filename = named(side);
    return filename ? deckId({ folder: params.get(`${side}_group`) || NO_FOLDER, filename }) : undefined;
  };
  return { deck: named("deck") || old("p1"), against: named("against") || old("p2") };
}

/** The last setup with this deck, or a sensible first one. What is gone by now is left out. `against`: the deck of the other side. */
export function setupFor(you: string | undefined, decks: readonly DeckName[], last: Setup | undefined, against?: string): Setup | undefined {
  const there = (ref: Ref | null | undefined) => (ref && decks.some(({ id }) => id === deckId(ref)) ? ref : undefined);
  const mine = (you === undefined ? undefined : there(deckRef(you))) ?? there(last?.you) ?? (decks[0] && deckRef(decks[0].id));
  if (!mine) return undefined;
  const another = decks.find(({ id }) => id !== deckId(mine));
  const wanted = against === undefined ? undefined : there(deckRef(against));
  const other = wanted ?? (last?.other === null ? null : there(last?.other) ?? (another ? deckRef(another.id) : null));
  return { you: mine, other, first: last?.first ?? "p1", view: last?.view ?? "both" };
}
