import { queryOptions } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import type { components } from "../../api/schema";
import { productPhoto } from "../../data/addresses";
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

/** The address of the own picture. */
export const ownPictureOf = ({ id, picture }: Product["product"]): string | undefined => (picture ? productPhoto(id, picture) : undefined);

/** A window whose buttons need its choices keeps them outside; they start fresh each time it opens. */
export function useFresh(open: boolean, reset: () => void): void {
  const [was, setWas] = useState(open);
  if (open === was) return;
  setWas(open);
  if (open) reset();
}

/** What a person can change about a product, without what the server adds. */
export function inputOf(product: Product["product"]): ProductInput {
  const { id, origin, picture, ...input } = product;
  void [id, origin, picture];
  return input;
}
export interface ProductChange { id: string; revision: string; input: ProductInput }
/** `revision` is from when the window opened, so what another device changed since is not overwritten. */
export async function saveProduct({ id, revision, input }: ProductChange, key: { "Idempotency-Key": string }) {
  try {
    return await take(api.PUT("/api/v1/sealed/products/{product_id}", { params: { path: { product_id: id }, query: { revision } }, body: input, headers: key }));
  } catch (error) {
    if (!(error instanceof ApiError) || error.code !== "revision_changed") throw error;
    const { product, seen } = error.current as { product: ProductInput; seen: { product: ProductInput } | null };
    throw new ApiError(error.status, { code: error.code, detail: changedText(seen?.product, product) });
  }
}

const SAID = { name: "Name", type: "Type", set_codes: "Set", packs_per_box: "Packs", cards_per_pack: "Cards per pack", fixed_count: "Cards besides the packs", boxes_per_case: "Displays in it", contains_product_id: "Which display", fixed_cards: "Cards in every copy", note: "Note", stored_in: "Where it is stored" } as const satisfies Partial<Record<keyof ProductInput, string>>;
/** What another device made of it, in one line. */
export function changedText(seen: ProductInput | undefined, now: ProductInput): string {
  const changed = (Object.keys(SAID) as (keyof typeof SAID)[]).filter((name) => seen && JSON.stringify(seen[name] ?? null) !== JSON.stringify(now[name] ?? null)).map((name) => {
    const value = now[name];
    return name === "name" || typeof value === "number" ? `${SAID[name]}: ${value}` : SAID[name];
  });
  return `Changed on another device${changed.length > 0 ? ` (${changed.join(", ")})` : ""}. Close this and look again.`;
}
