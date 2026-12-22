import type { QueryClient, QueryFilters } from "@tanstack/react-query";

import type { QueryArea } from "./keys";

/** Loads again what the page shows of this. An answer that is still on its way may be from before, so it does not count. */
export async function reload(client: QueryClient, filters: QueryFilters): Promise<void> {
  await client.cancelQueries(filters);
  await client.invalidateQueries(filters);
}

/** The history shows every change, so it always belongs to it. */
export function refresh(client: QueryClient, areas: readonly QueryArea[]): Promise<void> {
  const changed = new Set<string>([...areas, "history"]);
  return reload(client, { predicate: ({ queryKey: [area] }) => changed.has(area) });
}

/** After a time without news. What was loaded under its version stays, unless it failed. */
export function refreshAll(client: QueryClient): Promise<void> {
  return reload(client, { predicate: ({ queryKey: [area], state }) => area !== "session" && (area !== "content" || state.status === "error") });
}
