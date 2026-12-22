import type { Query, QueryClient, QueryFilters } from "@tanstack/react-query";

import { lastArrival } from "../api/client";
import { checkConnection, isConnectionLost } from "../api/connection";
import type { QueryArea } from "./keys";

const QUIET_MS = 15_000;
const LOST_MS = 120_000;
/** For each query that is being loaded: ends when it was loaded once more. */
const waiting = new WeakMap<Query, Promise<void>>();

/**
 * Loads again what the page shows of this. An answer that is on its way may be from before, but it is not stopped:
 * while many changes come in, a slow device would never finish. It is shown, and loaded once more afterwards.
 */
export async function reload(client: QueryClient, filters: QueryFilters): Promise<void> {
  await Promise.all(client.getQueryCache().findAll(filters).map((query) => {
    const again = () => client.invalidateQueries({ queryKey: query.queryKey, exact: true });
    if (query.state.fetchStatus !== "fetching") return again();
    const loaded = waiting.get(query) ?? ended(client, query).then(() => {
      waiting.delete(query);
      return again();
    });
    waiting.set(query, loaded);
    return loaded;
  }));
}

/** When the running load has ended, whatever came of it. One that hangs is stopped; one that is only slow is not. */
function ended(client: QueryClient, query: Query): Promise<void> {
  return new Promise((resolve) => {
    let quiet = 0;
    const stopped = client.getQueryCache().subscribe((event) => event.query === query && done());
    const timer = setInterval(() => void look(), QUIET_MS);
    async function look(): Promise<void> {
      quiet = performance.now() - lastArrival() < QUIET_MS ? 0 : quiet + QUIET_MS;
      if (quiet === 0) return;
      await checkConnection();
      // Without a server, or if one that is there says nothing for so long that the request must have been lost.
      if (isConnectionLost() || quiet >= LOST_MS) await client.cancelQueries({ queryKey: query.queryKey, exact: true });
      done();
    }
    function done(): void {
      if (query.state.fetchStatus === "fetching") return;
      clearInterval(timer);
      stopped();
      resolve();
    }
  });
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
