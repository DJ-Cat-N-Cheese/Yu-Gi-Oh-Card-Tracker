import { type QueryClient, queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { newKey } from "../../data/tries";
import type { QueryArea } from "../../data/keys";
import { setLastUndo } from "../../data/lastUndo";
import { refresh } from "../../data/refresh";
import { say } from "../../ui/say";

export type ImportResult = components["schemas"]["PriceImportResult"];

/** What shows prices: the catalog and the chart, sums of collections and purchases. */
export const PRICES_IN: readonly QueryArea[] = ["app", "collections", "decks", "purchases", "sealed", "updates"];

export const importsQuery = queryOptions({
  queryKey: ["updates", "price-imports"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/prices/imports", { signal })),
});

export const prices = (count: number): string => `${count.toLocaleString("en-US")} ${count === 1 ? "price" : "prices"}`;

export type Wanted = { day: string | null; overwrite: boolean } & (
  | { from: "file"; files: File[]; daily: boolean; offers: boolean }
  | { from: "address"; address: string; daily: boolean; offers: boolean }
  | { from: "cards" }
);

export function sendImport(wanted: Wanted, once: Record<string, string>): Promise<ImportResult> {
  const { day, overwrite } = wanted;
  if (wanted.from === "cards") return take(api.POST("/api/v1/prices/imports/ygoprodeck", { body: { day, overwrite }, headers: once }));
  const { daily, offers } = wanted;
  if (wanted.from === "address") return take(api.POST("/api/v1/prices/imports/address", { body: { address: wanted.address, day, overwrite, daily, offers }, headers: once }));
  const form = new FormData();
  for (const file of wanted.files) form.append("file", file);
  for (const [name, value] of Object.entries({ overwrite, daily, offers, ...(day && { day }) })) form.append(name, String(value));
  return take(api.POST("/api/v1/prices/imports", { body: form as never, headers: once }));
}

export const undoImport = (id: string, once: Record<string, string>) =>
  take(api.POST("/api/v1/prices/imports/{import_id}/undo", { params: { path: { import_id: id } }, headers: once }));

export const undoneWords = (kept: number): string => (kept > 0 ? `Undone. ${prices(kept)} changed since, so ${kept === 1 ? "it stays" : "they stay"}` : "Undone");

/** For the message and for "Undo last", which also work after the page was left. Taking back twice does no harm. */
export function undoLater(client: QueryClient, id: string): () => void {
  const key = newKey();
  const undo = (): void => {
    undoImport(id, { "Idempotency-Key": key }).then(
      ({ kept }) => say(undoneWords(kept)),
      (error: unknown) => say(`Not undone. ${messageOf(error)}`, { bad: true, action: { label: "Try again", run: undo } }),
    ).finally(() => void refresh(client, PRICES_IN));
  };
  setLastUndo(undo);
  return undo;
}
