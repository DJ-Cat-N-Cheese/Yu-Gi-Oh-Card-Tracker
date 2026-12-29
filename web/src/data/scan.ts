import { type QueryClient, queryOptions, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";

import { api, take } from "../api/client";
import { ApiError, ConnectionError, messageOf } from "../api/errors";
import type { LiveEvent } from "../api/live";
import type { components } from "../api/schema";
import { say } from "../ui/say";
import { type Once, useChange } from "./change";
import { afterSaving, savingNow, setLastUndo } from "./lastUndo";
import { rememberDone } from "./undo";
import { type Library, type Rarity, rarityNamed } from "./library";
import { useLive } from "./live";
import { refresh, reload } from "./refresh";
import { asking, withWaiting } from "./scanSettings";
import { failedText, newKey } from "./tries";

/* What the pages for scanning and for the open questions both need. */
type Schemas = components["schemas"];
export type ScanSession = Schemas["ScanSessionOut"];
/** One scanned card. */
export type Item = Schemas["ScanItemOut"];

/**
 * This tab, as the server knows it: it holds the camera, and "Undo" takes back only what it did. A reload keeps it, or
 * the page would be locked out of its own camera. It is written down only while the page is away: a tab that was
 * duplicated is another one.
 */
export const DEVICE = tabId("openyugi.scan-device");
function tabId(name: string): string {
  try {
    const id = sessionStorage.getItem(name) ?? newKey();
    sessionStorage.removeItem(name);
    window.addEventListener("pagehide", () => sessionStorage.setItem(name, id));
    window.addEventListener("pageshow", () => sessionStorage.removeItem(name));
    return id;
  } catch {
    return newKey(); // no storage in this browser, or no browser
  }
}
/** Goes with every change, so that the step belongs to this tab and to the page it was done on: `{ body, headers: mine(once) }`. */
export const mine = (once?: Once) => ({ ...once, "X-Device-Id": DEVICE, "X-Scan-Page": String(globalThis.location?.pathname).startsWith("/review") ? "review" as const : "scan" as const });

export const sessionQuery = queryOptions({
  queryKey: ["scan", "session"],
  queryFn: async ({ signal }) => {
    const asked = asking();
    return withWaiting(await take(api.GET("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, signal })), asked);
  },
});

/** Everything that is not saved yet, in the order of scanning, and what was saved by itself because a product is being opened. */
export const itemsQuery = queryOptions({
  queryKey: ["scan", "items"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/scan/items", { params: { query: { limit: 5000, filed: true } }, signal }))).items,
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

/** Takes one step of the list back. It is named by its id, because another card may have been scanned since. False: not done. */
export async function takeBack(client: QueryClient, id: string, done = "Undone", key = newKey()): Promise<boolean> {
  let isDone = true;
  try {
    await take(api.POST("/api/v1/scan/session/undo", { body: { id }, headers: mine({ "Idempotency-Key": key }) }));
    say(done);
  } catch (error) {
    isDone = error instanceof ApiError && error.code === "already_done";
    if (isDone) say(done);
    else if (error instanceof ConnectionError) say(failedText(error, "Not undone"), { bad: true, action: { label: "Try again", run: () => void takeBack(client, id, done, key) } });
    else say(`Cannot be undone. ${messageOf(error)}`, { bad: true });
  }
  void refresh(client, ["scan", "review", "sealed", "collections"]); // a card of an opened product leaves the collection with it
  return isDone;
}

/** Says what was done to the list and offers to take it back. `isSaid`: a window says both itself; Ctrl+Z still knows the step. */
export function sayStep(client: QueryClient, text: string, id: string | null | undefined, isSaid = false): void {
  if (!id) return void say(text);
  let isPressed = false;
  const undo = () => {
    if (isPressed) return; // twice in a row; if it fails, the message about that has its own "Try again"
    isPressed = true;
    void takeBack(client, id);
  };
  setLastUndo(undo);
  if (!isSaid) say(text, { undo });
}

/** `useChange` for the list of scanned cards: "Undo" may be pressed before the answer, and then means this change. */
export const useStep: typeof useChange = (options) => useChange({ ...options, send: (input, once) => savingNow(options.send(input, once)) });

const stepOf = (session: ScanSession | undefined, page: "scan" | "review") => session?.undo.find(({ scope }) => scope === page);
let undoing = false;
/**
 * Takes back the last step of the page. What is loaded may be from before the last change, so it waits for that one and
 * asks which step is the last now. One at a time, however fast somebody presses.
 */
export function undoHere(client: QueryClient, page: "scan" | "review"): void {
  if (undoing) return;
  afterSaving(() => void (async () => {
    if (undoing) return;
    undoing = true;
    try {
      await reload(client, { queryKey: sessionQuery.queryKey });
      const { status, error, data } = client.getQueryState(sessionQuery.queryKey) ?? {};
      if (status === "error") return void say(`Not undone. ${messageOf(error)}`, { bad: true }); // the last step known here may not be the last one
      const step = stepOf(data, page);
      if (!step) return;
      const { id, operation_id: save, summary, possible, reason } = step;
      if (save) rememberDone(client, [save])();
      else if (possible) await takeBack(client, id, `Undone: ${summary}`);
      else say(`${summary}: cannot be undone. ${reason}`, { bad: true });
    } finally {
      undoing = false;
    }
  })());
}

/**
 * "Undo" of a page: the last thing that was done on it and on this device, a save included. If that cannot be taken
 * back, it is not something older instead: `why` says what is in the way.
 */
export function useUndoHere(session: ScanSession | undefined, page: "scan" | "review", before?: () => void): { undo: (() => void) | undefined; tip: string | undefined } {
  const client = useQueryClient();
  const step = stepOf(session, page);
  if (!step) return { undo: undefined, tip: undefined };
  const { summary, possible, reason } = step;
  return {
    tip: possible ? summary : `${summary}. ${reason}`,
    undo: () => {
      before?.();
      undoHere(client, page);
    },
  };
}

/** "mixed": every card is asked about on its own. "ask": nothing is said yet. */
export type EditionSaid = boolean | "mixed" | "ask";
export const editionSaid = (said: EditionSaid) => ({ first_edition: typeof said === "boolean" ? said : null, mixed_editions: said === "mixed" });
/** The edition is one question for the whole session: the answer also counts for the cards that wait and for the next ones. */
export function useEditionForAll() {
  const client = useQueryClient();
  return useStep({
    send: (said: EditionSaid, once) => take(api.PATCH("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, body: { same_for_all: editionSaid(said) }, headers: mine(once) })),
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
  return library?.rarities.find(({ label }) => label.toLowerCase() === wanted) ?? rarityNamed(name, true);
}

const BUILDING_POLL_MS = 3_000;
/** The scan lab, for developers. */
export const labQuery = queryOptions({
  queryKey: ["scan", "lab"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/scan/lab", { signal })),
  refetchInterval: ({ state }) => (state.data?.building ? BUILDING_POLL_MS : false),
});
