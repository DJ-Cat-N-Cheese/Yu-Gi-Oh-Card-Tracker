import { type QueryClient, queryOptions, useQuery } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useState, useSyncExternalStore } from "react";
import { useLocation } from "react-router";

import { api, take } from "../api/client";
import { preferencesQuery, useRememberChoice } from "./preferences";
import { SHOWN } from "./recent";
import { fileNow } from "./renames";
import { openFile, replacedBy } from "./whichOpen";

export const collectionsQuery = queryOptions({
  queryKey: ["collections", "list"],
  queryFn: async ({ signal, client }) => {
    const { collections } = await take(api.GET("/api/v1/collections", { signal }));
    // The open one is gone. The server knows which one is open now; without its answer the page finds the same by itself.
    const chosen = client.getQueryData(preferencesQuery.queryKey)?.collection;
    for (const there of collections) for (const marks of [deleted, missing]) marks.delete(there);
    if (chosen && !collections.includes(fileNow(chosen))) {
      missing.add(chosen);
      await client.fetchQuery({ ...preferencesQuery, staleTime: 0 }).catch(() => undefined);
    }
    return collections;
  },
});

/** The file name without its ending, as every list shows it. */
export const collectionName = (file: string): string => file.replace(/\.(json|ya?ml)$/i, "");

/** Made by "Try it with sample cards", and not renamed: `Sample Collection.json`, `Sample Collection (2).json`. */
export const isSample = (file: string): boolean => /^Sample Collection( \(\d+\))?\.json$/.test(file);

/** What counts as owned: the open collection, all of them together, or nothing. */
export type OwnedFrom = "open" | "all" | "none";

export interface OpenCollection {
  /** undefined: not known yet. null: there is no collection. */
  file: string | null | undefined;
  /** All of them; undefined until they are loaded. */
  files: string[] | undefined;
  error: Error | null;
  /** It was open and is gone, and nobody has chosen another one since. What nobody named a collection for has to ask. */
  replaced: string | undefined;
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

let shown: string | null | undefined;
/** What this page showed last; before it has shown any, what this browser did. */
export function lastShown(): string | undefined {
  if (shown !== undefined) return shown ?? undefined;
  try {
    return localStorage.getItem(SHOWN) ?? undefined;
  } catch {
    return undefined; // the browser keeps nothing
  }
}
function setShown(file: string | null): void {
  shown = file;
  try {
    if (file === null) localStorage.removeItem(SHOWN);
    else localStorage.setItem(SHOWN, file);
  } catch {}
}
/** Deleted from this page, which says so itself. */
export const told = new Set<string>();
/** Of these the server said that they were deleted. */
export const deleted = new Set<string>();
/** The list came without them, and is not on the page yet. */
const missing = new Set<string>();
let replacedBefore: string | null | undefined; // undefined: nothing was shown yet

/** For code outside a page: the collection that is open. */
export const openNow = (client: QueryClient): string | null | undefined =>
  openFile(client.getQueryData(preferencesQuery.queryKey), client.getQueryData(collectionsQuery.queryKey), lastShown());

/** Once for the whole app: `say` when the open collection is gone and another one is open instead, whoever deleted it. */
export function useCollectionGone(say: (gone: string, next: string | null, isDeleted: boolean) => void): void {
  const { file, files, replaced } = useOpenCollection();
  const tell = useEffectEvent(say);
  useEffect(() => {
    if (file === undefined || !files) return;
    const last = lastShown();
    const isNew = replaced !== undefined && replacedBefore !== undefined && replacedBefore !== replaced;
    setShown(file);
    replacedBefore = replaced ?? null;
    if (!last || last === file || fileNow(last) === file) return;
    const isGone = !files.includes(last) || missing.has(last) || deleted.has(last) || (isNew && replaced === last);
    const isDeleted = deleted.has(last) || replaced === last; // otherwise it may have a new name that this page has not heard of
    if (!told.delete(last) && isGone) tell(last, file, isDeleted);
  }, [file, files, replaced]);
}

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
    file: ofPage && list.data?.includes(ofPage) ? ofPage : known ? openFile(preferences.data, list.data, lastShown()) : undefined,
    files: list.data,
    error: list.data ? null : list.error,
    replaced: replacedBy(preferences.data, list.data),
    from: preferences.data?.owned_from ?? "open",
    choose: (collection) => {
      setHere(undefined);
      remember({ collection, owned_from: "open" });
    },
    openHere: (file) => setHere({ page, file }),
    countFrom: (from) => remember({ owned_from: from }),
  };
}

/** Closes what was begun for one collection, such as a selection or an open form, when the page goes on with another
 * one. Otherwise it would be done to that one. */
export function useOtherCollection(file: string | null | undefined, close: () => void): void {
  const [before, setBefore] = useState(file);
  if (before === file) return;
  setBefore(file);
  if (before && fileNow(before) !== file) close();
}
