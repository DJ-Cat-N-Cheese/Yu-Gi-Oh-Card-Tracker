import { type QueryClient, queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { forgetRecent } from "./recent";
import { refreshAll } from "./refresh";

export type Session = components["schemas"]["SessionState"] & {
  /** The session ended while the page was open. `username` is still the one it belonged to. */
  expired?: boolean;
  /** Somebody has just signed in with the form of this page. */
  fresh?: boolean;
};

const NOBODY: Session = { signed_in: false, default_password: false };
const KEY = ["session"] as const;

/** Loads the page anew. Nothing of the person before stays: no data, no typed text, no change that is still waiting. */
function startOver(): void {
  forgetRecent();
  location.reload();
}
/** An answer was refused, and the server was not asked since who is signed in. */
let refused = false;
const isSomebodyElse = (before: Session | undefined, now: Session): boolean => Boolean(before?.username && before.username !== now.username);

export const sessionQuery = queryOptions({
  queryKey: KEY,
  queryFn: async ({ signal, client }): Promise<Session> => {
    const session = await take(api.GET("/api/v1/session", { signal }));
    const before = client.getQueryData<Session>(KEY);
    const wasRefused = refused;
    refused = false;
    if (!session.signed_in) forgetRecent(); // the next one here may be somebody else
    if (!session.signed_in) return before?.signed_in ? { ...before, signed_in: false, expired: true } : (before ?? session);
    // Signed in again in another tab.
    if (before && isSomebodyElse(before, session)) {
      startOver();
      return before;
    }
    if (before?.expired || wasRefused) void refreshAll(client); // what was refused is loaded again
    return session;
  },
});

export function useSession() {
  return useQuery(sessionQuery);
}

/** Only the gate owns the timer. Query pauses it in hidden tabs. A live socket alone cannot renew the cookie. */
export function useSessionGate() {
  return useQuery({
    ...sessionQuery,
    refetchInterval: ({ state }) => (state.data?.signed_in ? 60 * 60 * 1000 : false),
  });
}

const SHORTEST_PAUSE_MS = 1_000;
const LONGEST_PAUSE_MS = 60_000;
let checkedAt = -Infinity;
let pause = 0;
let check: ReturnType<typeof setTimeout> | undefined;

/**
 * An answer was refused. That may be out of date, because another tab has just signed in anew; so the server is asked
 * first. Only if it no longer knows this browser, the sign-in window comes, and the open page stays as it is behind it.
 * After every refusal it is asked, but with longer and longer pauses, or two answers that disagree would go round in
 * circles.
 */
export function sessionExpired(client: QueryClient): void {
  refused = true;
  if (check !== undefined) return;
  const now = performance.now();
  if (now - checkedAt > LONGEST_PAUSE_MS) pause = 0;
  check = setTimeout(() => {
    check = undefined;
    checkedAt = performance.now();
    pause = Math.min(Math.max(SHORTEST_PAUSE_MS, pause * 2), LONGEST_PAUSE_MS);
    void client.invalidateQueries({ queryKey: KEY });
  }, Math.max(0, checkedAt + pause - now));
}

export function useSignIn() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (credentials: components["schemas"]["SignInRequest"]) =>
      take(api.POST("/api/v1/session", { body: credentials })),
    onSuccess: async (session) => {
      await client.cancelQueries(); // a late "not signed in" from before must not count any more
      tell("signed-in");
      const before = client.getQueryData<Session>(KEY);
      if (isSomebodyElse(before, session)) return startOver(); // until then the window stays in front of the page
      client.setQueryData<Session>(KEY, { ...session, fresh: true });
      if (before?.expired) void refreshAll(client);
    },
  });
}

/** The answer of the server after the account was changed. */
export const setSession = (client: QueryClient, session: Session): void => void client.setQueryData<Session>(KEY, session);

/** Between the tabs of this browser: a sign-out on purpose counts for all of them, and so does signing in. */
const tabs = new BroadcastChannel("openyugi-session");
// oxlint-disable-next-line unicorn/require-post-message-target-origin -- a channel only reaches its own origin
const tell = (news: "signed-in" | "signed-out"): void => tabs.postMessage(news);

export function listenToOtherTabs(client: QueryClient): void {
  tabs.addEventListener("message", ({ data }) => {
    if (data === "signed-out") leave(client);
    else void client.invalidateQueries({ queryKey: KEY });
  });
}

function leave(client: QueryClient): void {
  forgetRecent();
  const session = client.getQueryData<Session>(KEY);
  if (!session?.signed_in && !session?.expired) return; // the sign-in page is open already
  client.setQueryData<Session>(KEY, NOBODY);
  startOver();
}

export function useSignOut() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => take(api.DELETE("/api/v1/session")),
    onSuccess: () => {
      tell("signed-out");
      leave(client);
    },
  });
}
