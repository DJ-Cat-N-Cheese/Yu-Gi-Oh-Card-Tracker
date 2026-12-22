import { queryOptions } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import type { components } from "../../api/schema";
import type { PriceHistory } from "../../ui/chart/types";
import type { Product } from "./words";

type Schemas = components["schemas"];
export type ProductInput = Schemas["ProductInput"];
export type OldStorage = Schemas["OldStorage"];
export type Copies = Schemas["StockInput"];

export const productsQuery = queryOptions({
  queryKey: ["sealed", "products"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/sealed/products", { signal }))).products,
});

/** What the closed products and packs cost and are worth together. */
export const figuresQuery = queryOptions({
  queryKey: ["sealed", "figures"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/ledger/results", { params: { query: { group_by: "area" } }, signal }))).lines.find(({ key }) => key === "sealed") ?? null,
});

export const oldStoragesQuery = queryOptions({
  queryKey: ["sealed", "old"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/sealed/old-storages", { signal }))).storages,
});

/** `null`: no source has said anything about it yet. */
export const historyQuery = (product: string) => queryOptions({
  queryKey: ["sealed", "history", product],
  staleTime: 600_000,
  queryFn: async ({ signal }): Promise<PriceHistory | null> => {
    try {
      const history = await take(api.GET("/api/v1/prices/history", { params: { query: { item: `sealed:${product}` } }, signal }));
      if (Array.isArray(history)) return null;
      return { ...history, events: history.events.map((event) => ({ ...event, amount: event.amount === null ? null : Number(event.amount) })) };
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  },
});

export const proposalQuery = (product: string) => queryOptions({
  queryKey: ["sealed", "proposal", product],
  queryFn: ({ signal }) => take(api.GET("/api/v1/sealed/products/{product_id}/contents-proposal", { params: { path: { product_id: product } }, signal })),
});

/** A window whose buttons need its choices keeps them outside; they start fresh each time it opens. */
export function useFresh(open: boolean, reset: () => void): void {
  const [was, setWas] = useState(open);
  if (open === was) return;
  setWas(open);
  if (open) reset();
}

/** What a person can change about a product, without what the server adds. */
export function inputOf(product: Product["product"]): ProductInput {
  const { id, origin, ...input } = product;
  void [id, origin];
  return input;
}
const same = (a: ProductInput, b: ProductInput) => JSON.stringify(sorted(a)) === JSON.stringify(sorted(b));
const sorted = (input: ProductInput) => Object.entries(input).filter(([, value]) => value !== null && value !== "" && !(Array.isArray(value) && value.length === 0)).toSorted(([a], [b]) => (a < b ? -1 : 1));

/** The server replaces a product as a whole and knows no revision, so what another device changed meanwhile is looked for first. */
export async function saveProduct(id: string, seen: ProductInput, wanted: ProductInput, key: { "Idempotency-Key": string }) {
  const { product } = await take(api.GET("/api/v1/sealed/products/{product_id}", { params: { path: { product_id: id } } }));
  const now = inputOf(product);
  if (!same(now, seen) && !same(now, wanted)) throw new ApiError(409, { code: "revision_changed", detail: "This product was changed on another device. Look at it again." });
  return take(api.PUT("/api/v1/sealed/products/{product_id}", { params: { path: { product_id: id } }, body: wanted, headers: key }));
}
