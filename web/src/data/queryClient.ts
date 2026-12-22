import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";

import { onConnectionRestored } from "../api/connection";
import { ApiError } from "../api/errors";
import { refreshAll } from "./refresh";
import { listenToOtherTabs, sessionExpired, sessionQuery } from "./session";

function onError(error: unknown): void {
  if (error instanceof ApiError && error.status === 401) sessionExpired(queryClient);
}

export const queryClient: QueryClient = new QueryClient({
  queryCache: new QueryCache({ onError }),
  mutationCache: new MutationCache({ onError }),
  defaultOptions: {
    // "always": the server may be on this machine, so a device without internet still asks it.
    // No retries: the connection is watched in api/connection.ts, and an ApiError will not change by itself.
    queries: { networkMode: "always", retry: false, staleTime: 30_000 },
    // A change is never repeated on its own: the first try may have arrived.
    mutations: { networkMode: "always", retry: false },
  },
});

listenToOtherTabs(queryClient);
onConnectionRestored(() => {
  void queryClient.invalidateQueries({ queryKey: sessionQuery.queryKey });
  void refreshAll(queryClient);
});
