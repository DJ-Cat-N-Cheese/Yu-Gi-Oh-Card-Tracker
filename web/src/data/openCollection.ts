import { queryOptions, useQuery } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { preferencesQuery, useRememberChoice } from "./preferences";

export const collectionsQuery = queryOptions({
  queryKey: ["collections", "list"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/collections", { signal }))).collections,
});

/** The file name without its ending, as every list shows it. */
export const collectionName = (file: string): string => file.replace(/\.(json|ya?ml)$/i, "");

/** Which file is open: the one chosen last if it is still there, otherwise the first. `null`: there is none. */
export function openFile(chosen: string | null | undefined, files: string[] | undefined): string | null | undefined {
  if (!files) return chosen ?? undefined; // most likely it is there, so its cards can load already
  if (chosen && files.includes(chosen)) return chosen;
  return files[0] ?? null;
}

/** What counts as owned: the open collection, all of them together, or nothing. */
export type OwnedFrom = "open" | "all" | "none";

export interface OpenCollection {
  /** undefined: not known yet. null: there is no collection. */
  file: string | null | undefined;
  /** All of them; undefined until they are loaded. */
  files: string[] | undefined;
  error: Error | null;
  /** For pages that count what is owned; the others work with `file`. */
  from: OwnedFrom;
  choose: (file: string) => void;
  /** For the page of a card: opens this one, and the lists go on counting as they did. */
  openHere: (file: string) => void;
  countFrom: (from: OwnedFrom) => void;
}

/**
 * The collection that is open. The only way to ask for it. The choice is remembered for all devices, but a page that is
 * open elsewhere takes it over only when it asks again, not at once.
 */
export function useOpenCollection(): OpenCollection {
  const preferences = useQuery(preferencesQuery);
  const list = useQuery(collectionsQuery);
  const remember = useRememberChoice();
  const known = preferences.data !== undefined || preferences.isError; // without the last choice, the first one is open
  return {
    file: known ? openFile(preferences.data?.collection, list.data) : undefined,
    files: list.data,
    error: list.data ? null : list.error,
    from: preferences.data?.owned_from ?? "open",
    choose: (collection) => remember({ collection, owned_from: "open" }),
    openHere: (collection) => remember({ collection }),
    countFrom: (from) => remember({ owned_from: from }),
  };
}
