import { type QueryClient, queryOptions, useQuery } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useState, useSyncExternalStore } from "react";
import { useLocation } from "react-router";

import { api, take } from "../api/client";
import { preferencesQuery, useRememberChoice } from "./preferences";
import { SHOWN } from "./recent";
import { fileNow } from "./renames";
import { backTo, type Left, openFile, openHere, page as onPage, replacedBy, stay } from "./whichOpen";

const ASK_AGAIN_MS = 500;

export const collectionsQuery = queryOptions({
  queryKey: ["collections", "list"],
  queryFn: async ({ signal, client }) => {
    const { collections } = await take(api.GET("/api/v1/collections", { signal }));
    // The open one is gone. The server knows which one is open now; without its answer the page finds the same by itself.
    const chosen = client.getQueryData(preferencesQuery.queryKey)?.collection;
    for (const there of collections) for (const marks of [deleted, missing]) marks.delete(there);
    if (chosen && !collections.includes(fileNow(chosen))) {
      const isNews = !missing.has(chosen);
      missing.add(chosen);
      const ask = () => client.fetchQuery({ ...preferencesQuery, staleTime: 0 }).catch(() => undefined);
      const now = (await ask())?.collection;
      // It is just being renamed: the file has its new name a moment before the choice has it.
      if (isNews && now && !collections.includes(fileNow(now))) {
        await new Promise((done) => setTimeout(done, ASK_AGAIN_MS));
        await ask();
      }
    }
    return collections;
  },
});

/** The file name without its ending, as every list shows it. */
export const collectionName = (file: string): string => file.replace(/\.(json|ya?ml)$/i, "");

/** "'Main' was deleted. You are now in 'Trades'." `next`: undefined if none is on the page. */
export function goneText(gone: string, next: string | null | undefined, how = "was deleted"): string {
  const now = next === undefined ? "" : next === null ? " There is no collection now." : ` You are now in '${collectionName(next)}'.`;
  return `'${collectionName(gone)}' ${how}.${now}`;
}

/** What counts as owned: the open collection, all of them together, or nothing. */
export type OwnedFrom = "open" | "all" | "none";

export interface OpenCollection {
  /** undefined: not known yet. null: there is no collection. */
  file: string | null | undefined;
  /** The open one, also while this page is about another one. */
  own: string | null | undefined;
  /** All of them; undefined until they are loaded. */
  files: string[] | undefined;
  error: Error | null;
  /** It was open and is gone, and nobody has chosen another one since. What nobody named a collection for has to ask. */
  replaced: string | undefined;
  /** The same, also if there are several and nobody ever chose one. */
  asks: boolean;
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

/** What this page showed last; before it has shown any, what this browser did. */
export function lastShown(): string | undefined {
  if (onPage.shown !== undefined) return onPage.shown ?? undefined;
  try {
    return localStorage.getItem(SHOWN) ?? undefined;
  } catch {
    return undefined; // the browser keeps nothing
  }
}
function setShown(file: string | null): void {
  onPage.shown = file;
  if (file === onPage.chosen) onPage.chosen = undefined; // from now on it is what the page shows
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

/** The newest open form or question; a message is none. */
const openWindow = () => [...document.querySelectorAll("[role=dialog]:not(.toast)")].at(-1) ?? null;

/** After a rename that this page took for a deletion. The pages are drawn anew: the list and the choice may both be right already. */
export function goBackTo(from: string, to: string): Left | undefined {
  const left = backTo(from, to, openWindow());
  if (left) listeners.forEach((listener) => listener());
  return left;
}

/** For code outside a page: the collection that is open. */
export const openNow = (client: QueryClient): string | null | undefined =>
  openHere(client.getQueryData(preferencesQuery.queryKey), client.getQueryData(collectionsQuery.queryKey), lastShown());

/** Once for the whole app: `say` when the open collection is gone and another one is open instead, whoever deleted it. It gives the number of its message. */
export function useCollectionGone(say: (gone: string, next: string | null, isDeleted: boolean) => number): void {
  const { own: file, files, replaced } = useOpenCollection(); // a look at a card of another one leaves nothing behind
  const tell = useEffectEvent(say);
  useEffect(() => {
    if (file === undefined || !files) return;
    const last = lastShown();
    const isNew = replaced !== undefined && replacedBefore !== undefined && replacedBefore !== replaced;
    setShown(file);
    replacedBefore = replaced ?? null;
    if (onPage.left && files.includes(onPage.left.gone)) stay(); // brought back: what is done to it now is another matter
    if (!last || last === file || fileNow(last) === file) return;
    const isGone = !files.includes(last) || missing.has(last) || deleted.has(last) || (isNew && replaced === last);
    const isDeleted = deleted.has(last) || replaced === last; // otherwise it may have a new name that this page has not heard of
    const isTold = told.delete(last);
    if (isGone && !isTold) onPage.left = { gone: last, next: file, window: openWindow(), message: tell(last, file, isDeleted) };
    else stay();
  }, [file, files, replaced]);
}

/**
 * The collection that is open. The only way to ask for it. The choice is remembered for all devices, but a page that is
 * open elsewhere stays with its own until it is loaded again, see `openHere`.
 */
export function useOpenCollection(): OpenCollection {
  const preferences = useQuery(preferencesQuery);
  const list = useQuery(collectionsQuery);
  const remember = useRememberChoice();
  const page = useLocation().pathname;
  const ofPage = useSyncExternalStore(listen, () => (here?.page === page ? here.file : undefined));
  useSyncExternalStore(listen, lastShown); // see `goBackTo`
  const known = preferences.data !== undefined || preferences.isError; // without the last choice, the first one is open
  const opened = known ? openHere(preferences.data, list.data, lastShown()) : undefined;
  const replaced = opened === openFile(preferences.data, list.data, lastShown()) ? replacedBy(preferences.data, list.data) : undefined;
  return {
    file: ofPage && list.data?.includes(ofPage) ? ofPage : opened,
    own: opened,
    files: list.data,
    error: list.data ? null : list.error,
    replaced,
    asks: replaced !== undefined || (!preferences.data?.collection && !preferences.data?.former_collections?.length && (list.data?.length ?? 0) > 1),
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

/**
 * For every form that changes a collection or names what lies in it: the one that it was opened for, `start`, or else the
 * one that was open then; null is none. The form keeps it whatever is opened behind it, also under a new name, and saves only there.
 * `isGone`: it was deleted. The server refuses it; no other one is taken. `scripts/form-collection.test.mjs` finds a
 * form that asks for the open collection instead.
 */
export function useFormCollection(start?: string | null): { file: string | null | undefined; isGone: boolean } {
  const { file: opened, files } = useOpenCollection();
  const [first, setFirst] = useState(start === undefined ? opened : start);
  if (first === undefined && opened !== undefined) setFirst(opened);
  const file = first && fileNow(first);
  return { file, isGone: Boolean(file && files && !files.includes(file)) };
}
