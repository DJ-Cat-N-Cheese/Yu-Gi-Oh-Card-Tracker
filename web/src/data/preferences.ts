import { type QueryClient, queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import type { components } from "../api/schema";
import { sessionExpired } from "./session";
import { choosing, page } from "./whichOpen";

export type Preferences = components["schemas"]["Preferences"];

/** Choices without an answer yet. They hold here whatever the server says meanwhile, and go to it as soon as it answers. */
let unsaved: Preferences | undefined;
let sending: Promise<void> | undefined;
/** What the request on its way carries. */
let onItsWay: Preferences | undefined;
/** Of the latest choice, for sending it again. */
let chooser: QueryClient | undefined;
/** Answers that are on their way may be from before a choice that was saved meanwhile. */
let asking = 0;
let savedMeanwhile: Preferences | undefined;

export const preferencesQuery = queryOptions({
  queryKey: ["preferences"],
  queryFn: async ({ signal, client }) => {
    asking++;
    try {
      const stored = await take(api.GET("/api/v1/preferences", { signal }));
      const files = client.getQueryData<string[]>(LIST);
      const now = [savedMeanwhile, unsaved].reduce<Preferences>((old, changes) => (changes ? changed(old, changes, files) : old), stored);
      void send(client);
      return now;
    } finally {
      if (--asking === 0) savedMeanwhile = undefined;
    }
  },
});
/** `collectionsQuery`, which starts from this file. */
const LIST = ["collections", "list"] as const;

/** The last choices, the same on every device. Undefined until they are loaded. */
export function usePreferences(): Preferences | undefined {
  return useQuery(preferencesQuery).data;
}

const merged = (old: Preferences, changes: Preferences): Preferences => ({
  ...old,
  ...changes,
  cards: { ...old.cards, ...changes.cards },
  decks: { ...old.decks, ...changes.decks },
  sets: { ...old.sets, ...changes.sets },
  new_copies: { ...old.new_copies, ...changes.new_copies },
  choices: { ...old.choices, ...changes.choices },
});

/** With what the server keeps about the collections that were open before. */
function changed(old: Preferences, changes: Preferences, files: readonly string[] | undefined): Preferences {
  const next = merged(old, changes);
  return changes.collection && changes.collection !== old.collection ? { ...next, ...choosing(old, changes.collection, files) } : changes.collection ? { ...next, replaced_collection: null } : next;
}

/** One after the other, so the last choice wins. What is lost on the way goes along with the next one. */
function send(client: QueryClient): Promise<void> {
  if (!sending && unsaved) sending = sendAll(client).finally(() => (sending = undefined));
  return sending ?? Promise.resolve();
}
async function sendAll(client: QueryClient): Promise<void> {
  const now = unsaved;
  if (!now) return;
  let isDone = true;
  onItsWay = now;
  try {
    await take(api.PATCH("/api/v1/preferences", { body: now, keepalive: true })); // also if the page is left right after it
    if (now.collection) void client.invalidateQueries({ queryKey: ["scan", "session"] }); // scanned cards may go there
    if (asking > 0) savedMeanwhile = savedMeanwhile ? merged(savedMeanwhile, now) : now;
  } catch (error) {
    // If the server refuses, the choice still holds on this page and is only not remembered: no reason to interrupt anyone.
    isDone = error instanceof ApiError && error.status < 500 && error.status !== 401; // after signing in again it is sent
    if (error instanceof ApiError && error.status === 401) sessionExpired(client);
  }
  onItsWay = undefined;
  if (unsaved !== now) return sendAll(client);
  if (isDone) unsaved = undefined;
}

/** A choice made while the one before it is on its way waits for that answer, and the page may be gone before it comes. */
export function sendBeforeLeaving(): void {
  if (!unsaved || !onItsWay || unsaved === onItsWay) return; // one that failed is only kept: another device may have chosen since
  void api.PATCH("/api/v1/preferences", { body: unsaved, keepalive: true }).catch(() => {});
}
if (typeof window !== "undefined") window.addEventListener("pagehide", sendBeforeLeaving);

/** Before a scan is sent: the server has to know which collection was opened on this page, or the card goes to another
 * one. Fails as long as it does not; what waits is tried again. */
export async function collectionIsSaved(): Promise<void> {
  if (!unsaved?.collection || !chooser) return;
  await send(chooser);
  if (unsaved?.collection) throw new Error("The collection is not saved yet");
}

/** The storages used last, with this one in front; for `remember({ recent_storages: ... })`. */
export const withStorage = (before: Preferences | undefined, storage: string): string[] =>
  [storage, ...(before?.recent_storages ?? []).filter((one) => one !== storage)].slice(0, 3);

/** Remembers a choice: `rememberChoice(client, { cards: { owned: true } })`. Shown at once. */
export function rememberChoice(client: QueryClient, changes: Preferences): void {
  if (changes.collection) page.chosen = changes.collection;
  chooser = client;
  client.setQueryData(preferencesQuery.queryKey, (old) => old && changed(old, changes, client.getQueryData<string[]>(LIST)));
  unsaved = unsaved ? merged(unsaved, changes) : changes;
  void send(client);
}

/** `remember({ cards: { owned: true } })`, see `rememberChoice`. */
export function useRememberChoice(): (changes: Preferences) => void {
  const client = useQueryClient();
  return useCallback((changes) => rememberChoice(client, changes), [client]);
}
