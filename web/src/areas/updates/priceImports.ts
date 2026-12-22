import { keepPreviousData, type QueryClient, queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { failedText, newKey } from "../../data/tries";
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

/** `after`: the end of the last run, because the server then can say what became of each page. */
/** The kind of the job that loads them. */
export const PAGES = "price_pages";
export const linkedPagesQuery = (after?: string | null) => queryOptions({
  queryKey: ["updates", "price-pages", after ?? null],
  placeholderData: keepPreviousData,
  queryFn: ({ signal }) => take(api.GET("/api/v1/prices/imports/pages", { signal })),
});

/** `currency`: said by the person, for a file that does not name one. */
interface Reading {
  daily: boolean;
  offers: boolean;
  currency?: "EUR";
}
export type Wanted = { day: string | null; overwrite: boolean } & (
  | ({ from: "file"; files: File[] } & Reading)
  | ({ from: "address"; address: string } & Reading)
  | { from: "cards" }
);

export function sendImport(wanted: Wanted, once: Record<string, string>): Promise<ImportResult> {
  const { day, overwrite } = wanted;
  if (wanted.from === "cards") return take(api.POST("/api/v1/prices/imports/ygoprodeck", { body: { day, overwrite }, headers: once }));
  const { daily, offers, currency } = wanted;
  if (wanted.from === "address") return take(api.POST("/api/v1/prices/imports/address", { body: { address: wanted.address, day, overwrite, daily, offers, ...(currency && { currency }) }, headers: once }));
  const form = new FormData();
  for (const file of wanted.files) form.append("file", file);
  for (const [name, value] of Object.entries({ overwrite, daily, offers, ...(day && { day }), ...(currency && { currency }) })) form.append(name, String(value));
  return take(api.POST("/api/v1/prices/imports", { body: form as never, headers: once }));
}

export const undoImport = (id: string, once: Record<string, string>) =>
  take(api.POST("/api/v1/prices/imports/{import_id}/undo", { params: { path: { import_id: id } }, headers: once }));

export const undoneWords = (kept: number): string => (kept > 0 ? `${prices(kept)} changed since and ${kept === 1 ? "stays" : "stay"}. The rest is undone` : "Undone");

/** For the message and for "Undo last", which also work after the page was left. Taking back twice does no harm. */
export function undoLater(client: QueryClient, id: string): () => void {
  const key = newKey();
  const undo = (): void => {
    undoImport(id, { "Idempotency-Key": key }).then(
      ({ kept }) => say(undoneWords(kept)),
      (error: unknown) => say(failedText(error, "Not undone"), { bad: true, action: { label: "Try again", run: undo } }),
    ).finally(() => void refresh(client, PRICES_IN));
  };
  setLastUndo(undo);
  return undo;
}
