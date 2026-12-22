import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";

/** When each card and each printing of a collection was changed last. */
export const lastChangesQuery = (file: string) =>
  queryOptions({
    queryKey: ["history", "last-changes", file],
    queryFn: ({ signal }) => take(api.GET("/api/v1/collections/{filename}/last-changes", { params: { path: { filename: file } }, signal })),
  });

/** Whether every change has reached the history. */
export const historyStatusQuery = queryOptions({
  queryKey: ["history", "status"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/history/status", { signal })),
  refetchInterval: 60_000,
});
