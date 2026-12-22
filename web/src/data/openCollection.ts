import { queryOptions, useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { useLocation } from "react-router";

import { api, take } from "../api/client";
import { type Preferences, preferencesQuery, useRememberChoice } from "./preferences";

export const collectionsQuery = queryOptions({
  queryKey: ["collections", "list"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/collections", { signal }))).collections,
});

/** The file name without its ending, as every list shows it. */
export const collectionName = (file: string): string => file.replace(/\.(json|ya?ml)$/i, "");

/** Made by "Try it with sample cards", and not renamed: `Sample Collection.json`, `Sample Collection (2).json`. */
export const isSample = (file: string): boolean => /^Sample Collection( \(\d+\))?\.json$/.test(file);

/** The choice that holds the collection open before a sample collection was made; it opens again once that is deleted. */
export const BEFORE_SAMPLE = "sample.before";

/**
 * Which file is open: the one chosen last if it is still there, otherwise the one before the sample collection, or the
 * first. `null`: there is none.
 */
export function openFile(last: Preferences | undefined, files: string[] | undefined): string | null | undefined {
  const chosen = last?.collection;
  if (!files) return chosen ?? undefined; // most likely it is there, so its cards can load already
  if (chosen && files.includes(chosen)) return chosen;
  const before = chosen && isSample(chosen) ? last?.choices?.[BEFORE_SAMPLE] : undefined;
  return files.find((file) => file === before) ?? files[0] ?? null;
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
  /** Only for the page that is open, such as the one of a card: nothing is chosen for the others, or remembered. */
  openHere: (file: string) => void;
  countFrom: (from: OwnedFrom) => void;
}

/** The one that a page is about, without anybody having chosen it. */
let here: { page: string; file: string } | undefined;
const listeners = new Set<() => void>();
const setHere = (next: typeof here): void => {
  here = next;
  listeners.forEach((listener) => listener());
};
const listen = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/**
 * The collection that is open. The only way to ask for it. The choice is remembered for all devices, but a page that is
 * open elsewhere takes it over only when it asks again, not at once.
 */
export function useOpenCollection(): OpenCollection {
  const preferences = useQuery(preferencesQuery);
  const list = useQuery(collectionsQuery);
  const remember = useRememberChoice();
  const page = useLocation().pathname;
  const ofPage = useSyncExternalStore(listen, () => (here?.page === page ? here.file : undefined));
  const known = preferences.data !== undefined || preferences.isError; // without the last choice, the first one is open
  return {
    file: ofPage && list.data?.includes(ofPage) ? ofPage : known ? openFile(preferences.data, list.data) : undefined,
    files: list.data,
    error: list.data ? null : list.error,
    from: preferences.data?.owned_from ?? "open",
    choose: (collection) => {
      setHere(undefined);
      remember({ collection, owned_from: "open" });
    },
    openHere: (file) => setHere({ page, file }),
    countFrom: (from) => remember({ owned_from: from }),
  };
}
