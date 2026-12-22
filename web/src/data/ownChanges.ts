import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";

/** The state of the file with the own changes of the card database, and what the old version left open. */
export const migrationQuery = queryOptions({
  queryKey: ["app", "migration"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/db/overlay/migration", { signal })),
  refetchInterval: ({ state }) => (state.data?.status === "running" ? 5000 : false),
});
