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
  queryFn: ({ signal }): Promise<Session> => take(api.GET("/api/v1/session", { signal })),
});

export function useSession() {
  return useQuery(sessionQuery);
}

/** Forget everything that was loaded and show the sign-in page. */
export function endSession(client: QueryClient, ended: Session["ended"]): void {
  client.setQueryData<Session>(KEY, (session) => (session?.signed_in === false ? session : { signed_in: false, ended }));
  forgetData(client);
}

function forgetData(client: QueryClient): void {
  client.removeQueries({ predicate: (query) => query.queryKey[0] !== KEY[0] });
}

export function useSignIn() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (credentials: components["schemas"]["SignInRequest"]) =>
      take(api.POST("/api/v1/session", { body: credentials })),
    onSuccess: (session) => {
      forgetData(client);
      client.setQueryData<Session>(KEY, session);
    },
  });
}

export function useSignOut() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => take(api.DELETE("/api/v1/session")),
    onSuccess: () => endSession(client, "signed-out"),
  });
}
