import { type QueryClient, queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";

export type Session = components["schemas"]["SessionState"] & {
  /** Why nobody is signed in, if this page knows. */
  ended?: "expired" | "signed-out";
};

const KEY = ["session"];

export const sessionQuery = queryOptions({
  queryKey: KEY,
  queryFn: async ({ signal, client }): Promise<Session> => {
    const session = await take(api.GET("/api/v1/session", { signal }));
    const before = client.getQueryData<Session>(KEY);
    if (session.signed_in) {
      if (before?.ended === "expired") refreshData(client); // signed in again in another tab
      return session;
    }
    return { ...session, ended: before?.signed_in ? "expired" : before?.ended };
  },
});

export function useSession() {
  return useQuery(sessionQuery);
}

/** The server no longer knows this browser. The open page stays as it is, behind the sign-in window. */
export function sessionExpired(client: QueryClient): void {
  client.setQueryData<Session>(KEY, (session) => (session?.signed_in === false ? session : { signed_in: false, ended: "expired" }));
}

const isData = { predicate: (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== KEY[0] };
const forgetData = (client: QueryClient): void => client.removeQueries(isData);
const refreshData = (client: QueryClient): void => void client.invalidateQueries(isData);

export function useSignIn() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (credentials: components["schemas"]["SignInRequest"]) =>
      take(api.POST("/api/v1/session", { body: credentials })),
    onSuccess: async (session) => {
      await client.cancelQueries(); // a late "not signed in" from before must not count any more
      const again = client.getQueryData<Session>(KEY)?.ended === "expired";
      client.setQueryData<Session>(KEY, session);
      if (again) refreshData(client);
      else forgetData(client);
    },
  });
}

export function useSignOut() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => take(api.DELETE("/api/v1/session")),
    onSuccess: () => {
      client.setQueryData<Session>(KEY, { signed_in: false, ended: "signed-out" });
      forgetData(client);
    },
  });
}
