import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";

/** Whether every change has reached the history. */
export const historyStatusQuery = queryOptions({
  queryKey: ["history", "status"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/history/status", { signal })),
  refetchInterval: 60_000,
});
