import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";

export type Preferences = components["schemas"]["Preferences"];

export const preferencesQuery = queryOptions({
  queryKey: ["preferences"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/preferences", { signal })),
});

/** The last choices, the same on every device. Undefined until they are loaded. */
export function usePreferences(): Preferences | undefined {
  return useQuery(preferencesQuery).data;
}

const merged = (old: Preferences, changes: Preferences): Preferences => ({
  ...old,
  ...changes,
  cards: { ...old.cards, ...changes.cards },
  decks: { ...old.decks, ...changes.decks },
  sets: { ...old.sets, ...changes.sets },
  new_copies: { ...old.new_copies, ...changes.new_copies },
  choices: { ...old.choices, ...changes.choices },
});

/** The storages used last, with this one in front; for `remember({ recent_storages: ... })`. */
export const withStorage = (before: Preferences | undefined, storage: string): string[] =>
  [storage, ...(before?.recent_storages ?? []).filter((one) => one !== storage)].slice(0, 3);

/**
 * Remembers a choice: `remember({ cards: { owned: true } })`. Shown at once. If the server refuses, the choice
 * still holds on this page and is only not remembered, which is no reason to interrupt anyone.
 */
export function useRememberChoice() {
  const client = useQueryClient();
  const { mutate } = useMutation({
    mutationFn: (changes: Preferences) => take(api.PATCH("/api/v1/preferences", { body: changes })),
    scope: { id: "preferences" }, // one after the other, so the last choice wins
    onMutate: async (changes) => {
      await client.cancelQueries({ queryKey: preferencesQuery.queryKey });
      client.setQueryData(preferencesQuery.queryKey, (old) => (old ? merged(old, changes) : old));
    },
  });
  return mutate;
}
