import { type QueryClient, queryOptions, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";

import { api, take } from "../api/client";
import { ApiError, ConnectionError, messageOf } from "../api/errors";
import type { LiveEvent } from "../api/live";
import type { components } from "../api/schema";
import { say } from "../ui/say";
import { useChange } from "./change";
import { setLastUndo } from "./lastUndo";
import type { Library, Rarity } from "./library";
import { useLive } from "./live";
import { refresh } from "./refresh";
import { newKey } from "./tries";

/* What the pages for scanning and for the open questions both need. */
type Schemas = components["schemas"];
export type ScanSession = Schemas["ScanSessionOut"];
/** One scanned card. */
export type Item = Schemas["ScanItemOut"];

/** This page, as the server knows it. New with every load, because the counting of placements starts again too. */
export const DEVICE = newKey();

export const sessionQuery = queryOptions({
  queryKey: ["scan", "session"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, signal })),
});

/** Everything that is not saved yet, in the order of scanning. */
export const itemsQuery = queryOptions({
  queryKey: ["scan", "items"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/scan/items", { params: { query: { limit: 5000 } }, signal }))).items,
});

/**
 * Keeps list and questions up to date with what the server tells. Many events in a row lead to one request after the
 * other, never to one that is cut off each time by the next event.
 */
export function useScanNews(listener: (event: LiveEvent) => void = () => undefined): void {
  const client = useQueryClient();
  const loading = useRef(false);
  const again = useRef(false);
  const load = async () => {
    if (loading.current) {
      again.current = true;
      return;
    }
    loading.current = true;
    do {
      again.current = false;
      await Promise.all((["scan", "review"] as const).map((area) => client.invalidateQueries({ queryKey: [area] })));
      // oxlint-disable-next-line typescript/no-unnecessary-condition -- an event may have come in the meantime
    } while (again.current);
    loading.current = false;
  };
  useLive("scan", (event) => {
    listener(event);
    void load();
  });
}

/** Takes one step of the list back. It is named by its id, because another card may have been scanned since. */
export async function takeBack(client: QueryClient, id: string, done = "Undone", key = newKey()): Promise<void> {
  try {
    await take(api.POST("/api/v1/scan/session/undo", { body: { id }, headers: { "Idempotency-Key": key } }));
    say(done);
  } catch (error) {
    if (error instanceof ApiError && error.code === "already_done") say(done);
    else if (error instanceof ConnectionError) say("Not undone, the connection is lost.", { bad: true, action: { label: "Try again", run: () => void takeBack(client, id, done, key) } });
    else say(`Cannot be undone. ${messageOf(error)}`, { bad: true });
  }
  void refresh(client, ["scan", "review"]);
}

/** Says what was done to the list and offers to take it back. */
export function sayStep(client: QueryClient, text: string, id: string | null | undefined): void {
  if (!id) return void say(text);
  const undo = () => void takeBack(client, id);
  setLastUndo(undo);
  say(text, { undo });
}

/** The edition is one question for the whole session: the answer also counts for the cards that wait and for the next ones. */
export function useEditionForAll() {
  const client = useQueryClient();
  return useChange({
    send: (first: boolean, once) => take(api.PATCH("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, body: { same_for_all: { first_edition: first } }, headers: once })),
    refreshes: ["scan", "review"],
    onSaved: (session) => sayAnswered(client, session),
  });
}

/** A setting for all cards may have answered some that waited. */
export function sayAnswered(client: QueryClient, session: ScanSession | undefined): void {
  const step = session?.undo.find(({ id }) => id === session.undo_id);
  if (step) sayStep(client, step.summary, step.id);
}

export const cardsOf = (count: number): string => `${count.toLocaleString("en-US")} ${count === 1 ? "card" : "cards"}`;

/** The rarity with its short form; the name alone while the catalog is loading. */
export function rarityOf(library: Library | undefined, name: string | null): Rarity | undefined {
  if (!name) return undefined;
  const wanted = name.toLowerCase();
  return library?.rarities.find(({ label }) => label.toLowerCase() === wanted) ?? { label: name, short: name, known: true };
}
