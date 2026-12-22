import { type QueryClient, queryOptions, useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useRef } from "react";

import { api, take } from "../../api/client";
import { ApiError, ConnectionError, messageOf } from "../../api/errors";
import type { LiveEvent } from "../../api/live";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import type { PriceValue } from "../../data/money";
import { groupOf, type Library, printingPrice, type Rarity } from "../../data/library";
import { setLastUndo } from "../../data/lastUndo";
import { useLive } from "../../data/live";
import { withoutRegion } from "../../data/setCodes";
import { newKey } from "../../data/tries";
import { say } from "../../ui/say";

type Schemas = components["schemas"];
export type Session = Schemas["ScanSessionOut"];
export type Settings = Session["settings"];
export type SettingsChange = Schemas["ScanSessionChange"];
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

export const printingsQuery = (card: number) => queryOptions({
  queryKey: ["scan", "printings", card],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/scan/printings", { params: { query: { card_id: card } }, signal }))).printings,
});

/**
 * Keeps session and list up to date with what the server tells. Many events in a row lead to one request after the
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
      const what = [sessionQuery.queryKey, itemsQuery.queryKey];
      await Promise.all(what.map((queryKey) => client.invalidateQueries({ queryKey })));
      // oxlint-disable-next-line typescript/no-unnecessary-condition -- an event may have come in the meantime
    } while (again.current);
    loading.current = false;
  };
  useLive("scan", (event) => {
    listener(event);
    void load();
  });
}

/** Saves settings at once and shows them before the answer. If the server refuses, the page shows the true ones again. */
export function useSettings(): (change: SettingsChange) => void {
  const client = useQueryClient();
  const waiting = useRef<Promise<unknown>>(Promise.resolve());
  return (change) => {
    const key = sessionQuery.queryKey;
    void client.cancelQueries({ queryKey: key });
    client.setQueryData(key, (old) => old && { ...old, settings: changed(old.settings, change) });
    // One after the other, so that the last choice wins.
    waiting.current = waiting.current.then(async () => {
      try {
        client.setQueryData(key, await take(api.PATCH("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, body: change })));
      } catch (error) {
        say(`Not saved. ${messageOf(error)}`, { bad: true });
        await client.invalidateQueries({ queryKey: key });
      }
    });
  };
}

export function changed(settings: Settings, { defaults, same_for_all, auto_slot, ...plain }: SettingsChange): Settings {
  const given = Object.fromEntries(Object.entries(plain).filter(([name, value]) => value !== undefined && (value !== null || name === "collection")));
  return {
    ...settings,
    ...given,
    defaults: { ...settings.defaults, ...(defaults as Partial<Settings["defaults"]>) },
    same_for_all: { ...settings.same_for_all, ...(same_for_all as Partial<Settings["same_for_all"]>) },
    auto_slot: { ...settings.auto_slot, ...(auto_slot as Partial<Settings["auto_slot"]>) },
  };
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
  void client.invalidateQueries({ queryKey: ["scan"] });
}

/** Says what was done to the list and offers to take it back. */
export function sayStep(client: QueryClient, text: string, id: string | null | undefined): void {
  if (!id) return void say(text);
  const undo = () => void takeBack(client, id);
  setLastUndo(undo);
  say(text, { undo });
}

const REFRESHES = ["scan", "review"] as const;

export function useItemsChange(onDone?: () => void, onNotSaved?: () => void) {
  const client = useQueryClient();
  return useChange({
    send: (body: Schemas["ScanItemsBatch"], once) => take(api.POST("/api/v1/scan/items/batch", { body, headers: once })),
    refreshes: REFRESHES,
    onSaved: (saved, { action, item_ids: ids }) => {
      const word = action === "remove" ? "removed from the session" : "changed";
      sayStep(client, `${cardsOf(ids.length)} ${word}`, saved?.undo_id);
      onDone?.();
    },
    onNotSaved: () => onNotSaved?.(),
  });
}

export function useOneMore() {
  const client = useQueryClient();
  return useChange({
    send: ({ id }: Item, once) => take(api.POST("/api/v1/scan/items/{item_id}/copy", { params: { path: { item_id: id } }, headers: once })),
    refreshes: REFRESHES,
    onSaved: (saved, { name }) => sayStep(client, `One more ${name ?? "card"}`, saved?.undo_id),
  });
}

/** For what has to be given back when the page is left or closed. */
export function useLeaving(work: () => void): void {
  const latest = useEffectEvent(work);
  useEffect(() => {
    const leave = () => latest();
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, []);
}

export const cardsOf = (count: number): string => `${count.toLocaleString("en-US")} ${count === 1 ? "card" : "cards"}`;

// ---------------------------------------------------------------- what the catalog knows about a scanned card
/** The rarity with its short form; the name alone while the catalog is loading. */
export function rarityOf(library: Library | undefined, name: string | null): Rarity | undefined {
  if (!name) return undefined;
  const wanted = name.toLowerCase();
  return library?.rarities.find(({ label }) => label.toLowerCase() === wanted) ?? { label: name, short: name, known: true };
}

/** Undefined while prices load. A printing the catalog lists in no region has no price; another one is never shown for it. */
export function priceOf(library: Library | undefined, item: Pick<Item, "card_id" | "set_code" | "rarity" | "image_id">): PriceValue | undefined {
  if (!library) return undefined;
  const card = item.card_id === null ? undefined : library.cardOf.get(item.card_id);
  const { printings, rarities, vocabulary } = library;
  const code = withoutRegion((item.set_code ?? "").toUpperCase(), vocabulary.regions);
  const same = card === undefined || !item.set_code ? [] : [...groupOf(library.printingsOfCard, card)].filter(
    (printing) => withoutRegion(printings.code[printing]!.toUpperCase(), vocabulary.regions) === code
      && rarities[printings.rarity[printing]!]!.label.toLowerCase() === item.rarity?.toLowerCase()
      && (printings.image[printing] === null || item.image_id === null || printings.image[printing] === item.image_id),
  );
  const exact = same.find((printing) => printings.code[printing] === item.set_code);
  return printingPrice(library, exact ?? same[0] ?? -1);
}
