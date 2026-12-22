import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import { type LibraryState, useLibrary } from "./catalog";
import { preferencesQuery, useRememberChoice } from "./preferences";

export const collectionsQuery = queryOptions({
  queryKey: ["collections", "list"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/collections", { signal }))).collections,
});

/** The file name without its ending, as every list shows it. */
export const collectionName = (file: string): string => file.replace(/\.(json|ya?ml)$/i, "");

/** Which file is open: the one chosen last if it is still there, otherwise the first. `null`: there is none. */
export function openFile(chosen: string | null | undefined, files: string[] | undefined): string | null | undefined {
  if (!files) return chosen ?? undefined; // most likely it is there, so its cards can load already
  if (chosen && files.includes(chosen)) return chosen;
  return files[0] ?? null;
}

export interface OpenCollection {
  /** undefined: not known yet. null: there is no collection. */
  file: string | null | undefined;
  /** All of them; undefined until they are loaded. */
  files: string[] | undefined;
  error: Error | null;
  choose: (file: string) => void;
}

/** The collection that is open, the same on every page and device. The only way to ask for it. */
export function useOpenCollection(): OpenCollection {
  const preferences = useQuery(preferencesQuery);
  const list = useQuery(collectionsQuery);
  const remember = useRememberChoice();
  const known = preferences.data !== undefined || preferences.isError; // without the last choice, the first one is open
  return {
    file: known ? openFile(preferences.data?.collection, list.data) : undefined,
    files: list.data,
    error: list.data ? null : list.error,
    choose: (collection) => remember({ collection }),
  };
}

export interface OpenLibrary extends LibraryState {
  open: OpenCollection;
}

/** The catalog joined with the open collection. This is what a page with cards starts from. */
export function useOpenLibrary(): OpenLibrary {
  const client = useQueryClient();
  const open = useOpenCollection();
  const state = useLibrary(open.file ?? undefined);
  const gone = state.error instanceof ApiError && state.error.status === 404;
  useEffect(() => {
    if (gone) void client.invalidateQueries({ queryKey: collectionsQuery.queryKey }); // removed a moment ago
  }, [client, gone]);
  const error = state.error ?? (open.file === undefined ? open.error : null);
  return {
    ...state,
    library: open.file === undefined ? undefined : state.library,
    error,
    retry: () => {
      state.retry();
      if (open.error) void client.invalidateQueries({ queryKey: collectionsQuery.queryKey });
    },
    open,
  };
}
