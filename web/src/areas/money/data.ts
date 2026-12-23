import { infiniteQueryOptions, keepPreviousData, type QueryClient, queryOptions, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { collectionName } from "../../data/openCollection";
import { sayDone } from "../../data/undo";
import { say } from "../../ui/say";
import { copies, titleOf } from "./words";

export type Schemas = components["schemas"];
export type Entry = Schemas["EntryRow"];
export type EntryDetail = Schemas["EntryDetail"];
export type EntryLine = Schemas["LineDetail"];
export type EntryInput = Schemas["EntryInput"];
export type RecordInput = Schemas["RecordInput"];
export type Results = Schemas["ResultsOut"];
export type ResultLine = Schemas["ResultLineOut"];
export type Opening = Schemas["OpeningOut"];
export type Product = Schemas["SealedProduct"];
export type OldOrders = Schemas["OldOrdersOut"];
export type Repair = Schemas["RepairOut"];

/** The banner of every page says it already: the entries cannot be read, or a newer version wrote them. */
export const isTold = (error: unknown): boolean => error instanceof ApiError && (error.code === "ledger_damaged" || error.code === "ledger_newer");
/** Why something could not be loaded, without what only a programmer understands. */
export const reasonOf = (error: unknown): string => (isTold(error) ? "Your purchases and sales cannot be read." : messageOf(error));

export const SHOWS = ["buy", "sell", "expense", "adjust", "not_received", "unknown"] as const;
export type Show = (typeof SHOWS)[number];
export interface Filter {
  show: Show | null;
  platform: string | null;
  from: string | null;
  to: string | null;
  /** Id of `sellersQuery`. */
  seller?: string | null;
  q: string;
}

const PAGE = 50;
/** `limit` for a single look at the totals. */
export const entriesQuery = ({ show, platform, from, to, seller = null, q }: Filter, limit = PAGE) => infiniteQueryOptions({
  queryKey: ["purchases", "entries", show, platform, from, to, seller, q, limit],
  queryFn: ({ signal, pageParam }) => {
    const only = show === "not_received" || show === "unknown" ? show : undefined;
    const type = only || !show ? undefined : (show as Entry["type"]);
    return take(api.GET("/api/v1/money/entries", { params: { query: { type, only, platform, from, to, seller, q: q.trim() || undefined, limit, offset: pageParam } }, signal }));
  },
  initialPageParam: 0,
  getNextPageParam: ({ total }, pages) => {
    const there = pages.reduce((sum, { entries }) => sum + entries.length, 0);
    return there < total ? there : undefined;
  },
  placeholderData: keepPreviousData,
});

export type Seller = Schemas["SellerOut"];
export const sellersQuery = queryOptions({
  queryKey: ["purchases", "sellers"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/money/sellers", { signal })),
});

const entryKey = (id: string) => ["purchases", "entry", id] as const;
export const entryQuery = (id: string) => queryOptions({
  queryKey: entryKey(id),
  queryFn: ({ signal }) => take(api.GET("/api/v1/money/entries/{entry_id}", { params: { path: { entry_id: id } }, signal })),
});

export const documentAddress = (id: string, number: number): string => `/api/v1/money/entries/${encodeURIComponent(id)}/documents/${number}`;

export type SaleQuestion = {
  item: string; date: string; quantity: number; amount: string | null; costs: string | null; currency: string; fx_rate: string | null;
  language: string | null; without: string | null; collection: string | null;
};
export const saleOptionsQuery = (question: SaleQuestion) => queryOptions({
  queryKey: ["purchases", "sale-options", question],
  queryFn: ({ signal }) => take(api.GET("/api/v1/money/sale-options", { params: { query: question }, signal })),
  // While an amount is typed the choices stay. Those of another card or collection never do.
  placeholderData: (before, query) => {
    const asked = query?.queryKey[2] as SaleQuestion | undefined;
    return asked?.item === question.item && asked.collection === question.collection && asked.date === question.date && asked.quantity === question.quantity && asked.language === question.language ? before : undefined;
  },
});

export const openingsQuery = queryOptions({
  queryKey: ["sealed", "openings", "all"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/openings", { params: { query: { status: "all" } }, signal }))).openings,
});

export const GROUPS = ["area", "product", "opening", "set", "item", "month"] as const;
export type Group = (typeof GROUPS)[number];
export interface ResultFilter {
  from: string | null;
  to: string | null;
  collection: string | null;
}
export const resultsQuery = (by: Group, { from, to, collection }: ResultFilter, q = "", limit = 25) => queryOptions({
  queryKey: ["purchases", "results", by, from, to, collection, q, limit],
  queryFn: ({ signal }) => take(api.GET("/api/v1/ledger/results", {
    params: { query: {
      group_by: by, from, to, q: q.trim() || undefined, limit, ...(collection !== null && { collection: [collection], held_only: true }),
      ...(by === "month" ? { sort: "key", direction: "desc" } : by !== "area" && { sort: collection !== null ? "held_value" : from || to ? "money_out" : "result", direction: "desc" }),
    } },
    signal,
  })),
  placeholderData: keepPreviousData,
});
export const valueHistoryQuery = (file: string) => queryOptions({
  queryKey: ["collections", file, "value-history"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/collections/{filename}/value-history", { params: { path: { filename: file } }, signal }))).points,
});

export const statusQuery = queryOptions({
  queryKey: ["purchases", "status"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/ledger/status", { signal })),
});
export const pendingQuery = queryOptions({
  queryKey: ["purchases", "pending"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/operations/pending", { signal }))).operations.filter(({ problem }) => problem !== null),
});
export const balanceQuery = queryOptions({
  queryKey: ["purchases", "balance"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/ledger/balance", { signal })),
});
export const oldOrdersQuery = queryOptions({
  queryKey: ["purchases", "old-orders"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/ledger/old-orders", { signal })),
});
export type RepairChoice = { mode: Repair["mode"]; include_later: boolean; choose: string[] };
export const repairQuery = (choice: RepairChoice) => queryOptions({
  queryKey: ["purchases", "repair", choice],
  queryFn: ({ signal }) => take(api.GET("/api/v1/ledger/repair", { params: { query: choice }, signal })),
  placeholderData: keepPreviousData,
});

/** The entry was deleted elsewhere: trying again cannot help, and what the page shows is loaded anew. */
export const isGone = (error: unknown): boolean => error instanceof ApiError && error.status === 404;
async function ofEntry<T>(answer: Promise<T>): Promise<T> {
  try {
    return await answer;
  } catch (error) {
    if (!(error instanceof ApiError) || !isGone(error)) throw error;
    throw new ApiError(404, { code: "item_changed", detail: GONE }, error.answersKey ? new Headers({ "Idempotency-Replayed": "true" }) : undefined);
  }
}
export const GONE = "This entry was deleted in the meantime.";

const MONEY = ["purchases", "sealed", "collections"] as const;

type Done = { operation_id?: string | null; warnings?: string[] };
/** The message with Undo, and what the owner should know besides. */
export function sayMoney(client: QueryClient, text: string, done: Done | undefined): void {
  sayDone(client, text, { undo_id: done?.operation_id ?? null });
  done?.warnings?.forEach((warning) => say(warning, { stays: true }));
}

export function useRecord(onDone: () => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ body, again }: { body: RecordInput; again: boolean }, once) =>
      take(api.POST("/api/v1/ledger/transactions", { params: { query: { allow_duplicate: again } }, body, headers: once })),
    refreshes: MONEY,
    onSaved: (done, { body }) => {
      sayMoney(client, body.type === "sell" ? "Sale saved" : body.type === "buy" ? "Purchase saved. No cards were added." : "Expense saved", done);
      onDone();
    },
  });
}

/** Two names are one seller, or are not; or a joined seller is taken apart again. */
export function useSellers() {
  const client = useQueryClient();
  return useChange({
    send: (step: { join: string[]; name: string } | { apart: string[] } | { separate: string }, once) => take(
      "join" in step ? api.POST("/api/v1/money/sellers/join", { body: { sellers: step.join, name: step.name }, headers: once })
        : "apart" in step ? api.POST("/api/v1/money/sellers/apart", { body: { sellers: step.apart }, headers: once })
          : api.POST("/api/v1/money/sellers/{seller_id}/separate", { params: { path: { seller_id: step.separate } }, headers: once })),
    refreshes: MONEY,
    onSaved: (done, step) => {
      if (done) client.setQueryData(sellersQuery.queryKey, done.sellers);
      sayMoney(client, "join" in step ? `Joined as ${step.name}` : "apart" in step ? "They stay different sellers" : "Taken apart", done);
    },
  });
}

export function useCorrect(id: string, onDone: () => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ body, revision, again }: { body: EntryInput; revision: number | null; again: boolean }, once) =>
      ofEntry(take(api.PUT("/api/v1/money/entries/{entry_id}", { params: { path: { entry_id: id }, query: { revision, allow_duplicate: again } }, body, headers: once }))),
    refreshes: MONEY,
    onSaved: (done) => {
      if (done) client.setQueryData(entryKey(id), done.entry);
      sayMoney(client, "Changes saved", done);
      onDone();
    },
  });
}

export function useArrived(entry: Entry, onDone: () => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ body, revision }: { body: { received_on: string; lines: Record<string, number>; collection: string | null }; revision: number | null }, once) =>
      ofEntry(take(api.POST("/api/v1/money/entries/{entry_id}/arrived", { params: { path: { entry_id: entry.id }, query: { revision } }, body, headers: once }))),
    refreshes: MONEY,
    onSaved: (done, { body: { lines, collection } }) => {
      // At once: the next question, "Something went wrong", may be opened before the entry is loaded again.
      if (done) client.setQueryData(entryKey(entry.id), done.entry);
      sayMoney(client, `${copies(Object.values(lines).reduce((sum, one) => sum + one, 0))} arrived${collection ? `, the cards are in ${collectionName(collection)}` : ""}`, done);
      onDone();
    },
  });
}

/** Copies of a purchase that never came, were lost or were paid back. */
export function useReport(onDone: () => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ body, revision }: { body: RecordInput; revision: number | null; words: string }, once) =>
      ofEntry(take(api.POST("/api/v1/ledger/transactions", { params: { query: { revision } }, body, headers: once }))),
    refreshes: MONEY,
    onSaved: (done, { words }) => {
      sayMoney(client, words, done);
      onDone();
    },
  });
}

export function useRemove(entry: Entry, onDone: () => void) {
  const client = useQueryClient();
  const isOrder = entry.type === "buy";
  return useChange({
    send: async ({ cards, prices = false }: { cards: boolean; prices?: boolean }, once): Promise<Done> => ofEntry<Done>(isOrder
      ? take(api.DELETE("/api/v1/purchases/{order_id}", { params: { path: { order_id: entry.id }, query: { remove_cards: cards, release_sales: true, restore_prices: prices } }, headers: once }))
      : take(api.DELETE("/api/v1/ledger/transactions/{transaction_id}", { params: { path: { transaction_id: entry.id } }, headers: once }))),
    refreshes: MONEY,
    onSaved: (done) => {
      sayMoney(client, `Deleted: ${titleOf(entry)}`, done);
      onDone();
    },
  });
}

type OrderChanges = { changes: Schemas["OrderChange"][]; answers: Record<string, string> };
/** What the changes would do to the order, the collection and the money, in words. Nothing is saved. */
export const orderPreviewQuery = (id: string, { changes, answers }: OrderChanges) => queryOptions({
  queryKey: ["purchases", "order-changes", id, changes, answers],
  queryFn: async ({ signal }) => (await take(api.POST("/api/v1/money/orders/change", { body: { order: { id }, changes, answers }, signal }))).preview,
  enabled: changes.length > 0,
  gcTime: 0,
  retry: false,
});

/** `token`: of the preview somebody saw. Exactly that is saved, or nothing. */
export function useChangeOrder(entry: Entry, onDone: () => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ changes, answers, token }: OrderChanges & { token: string }, once) =>
      ofEntry(take(api.POST("/api/v1/money/orders/change", { body: { order: { id: entry.id }, changes, answers, token }, headers: once }))),
    refreshes: MONEY,
    onSaved: (done) => {
      if (done?.result) client.setQueryData(entryKey(entry.id), done.result.entry);
      sayMoney(client, "Order changed", done?.result ?? undefined);
      onDone();
    },
  });
}
