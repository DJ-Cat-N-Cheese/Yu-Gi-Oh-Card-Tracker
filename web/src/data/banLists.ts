import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import type { Library } from "./library";

export type BanListInfo = components["schemas"]["BanListInfo"];

export const banListsQuery = queryOptions({
  queryKey: ["decks", "ban-lists"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/banlists", { params: { query: { details: true } }, signal })) as Promise<BanListInfo[]>,
});
export const banListQuery = (name: string) =>
  queryOptions({
    queryKey: ["decks", "ban-list", name],
    queryFn: ({ signal }) => take(api.GET("/api/v1/banlists/{name}", { params: { path: { name } }, signal })),
  });

export interface Limits {
  /** Copies the list allows; 3 where it says nothing. */
  allowed: (passcode: number) => number;
  /** Points per copy; undefined for a list that has none. */
  points: ((passcode: number) => number) | undefined;
}
const ALLOWED: Record<string, number> = { forbidden: 0, limited: 1, "semi-limited": 2 };
export const NO_LIMITS: Limits = { allowed: () => 3, points: undefined };

/** Whichever artwork the list names, it means the card. */
export function limitsOf(library: Pick<Library, "cardOf">, list: components["schemas"]["BanListContent"]): Limits {
  const key = (passcode: number) => library.cardOf.get(passcode) ?? -passcode;
  const entries = new Map(Object.entries(list.cards).map(([id, value]) => [key(Number(id)), value]));
  if (list.type === "genesys") {
    return { allowed: () => 3, points: (passcode) => Number(entries.get(key(passcode)) ?? 0) || 0 };
  }
  return { allowed: (passcode) => ALLOWED[entries.get(key(passcode))?.toLowerCase() ?? ""] ?? 3, points: undefined };
}

export const limitWord = (allowed: number): string | undefined => ({ 0: "Forbidden", 1: "Limited to 1", 2: "Limited to 2" })[allowed];
