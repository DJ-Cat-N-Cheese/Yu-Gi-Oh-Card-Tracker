import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import type { PriceHistory } from "../ui/chart/types";

export const productsQuery = queryOptions({
  queryKey: ["sealed", "products"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/sealed/products", { signal }))).products,
});

/** The sealed products that surely belong to a set. */
export const productsOfSetQuery = ({ code, name }: { code: string; name: string }) => queryOptions({
  queryKey: ["sealed", "of-set", code, name],
  enabled: code !== "",
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/db/sets/{set_code}/products", { params: { path: { set_code: code }, query: { name } }, signal }))).products,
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
