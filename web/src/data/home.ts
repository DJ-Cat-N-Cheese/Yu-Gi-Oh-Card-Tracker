import { type QueryClient, queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { reload } from "./refresh";

/** What waits and what was spent. Every change of anything can be about it, and "history" is loaded again after each. */
export const homeQuery = queryOptions({
  queryKey: ["history", "home"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/home", { signal })),
});

/** Scanned cards are not in the history until they are saved. Home only asks again if its number is another one. */
export function toReviewNow(client: QueryClient, number: number): void {
  const { queryKey } = homeQuery;
  if (client.getQueryData(queryKey)?.scans_to_check !== number || client.isFetching({ queryKey }) > 0) void reload(client, { queryKey });
}
