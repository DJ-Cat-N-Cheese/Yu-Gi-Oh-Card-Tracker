import { queryOptions } from "@tanstack/react-query";

import type { KnownRate } from "./currency";

// Stands in until feat/exchange-rates is merged; that branch brings this file and the route.
export const rateQuery = (currency: string, date: string) => queryOptions({
  queryKey: ["purchases", "rate", currency, date],
  queryFn: async ({ signal }): Promise<{ rate: KnownRate | null }> => {
    const answer = await fetch(`/api/v1/exchange-rates/${currency}?date=${date}`, { signal });
    if (!answer.ok) throw new Error("no rate");
    return (await answer.json()) as { rate: KnownRate | null };
  },
});
