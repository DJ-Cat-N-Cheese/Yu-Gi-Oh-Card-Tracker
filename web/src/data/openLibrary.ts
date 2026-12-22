import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import { ApiError } from "../api/errors";
import { type LibraryState, useLibrary } from "./catalog";
import { collectionsQuery, type OpenCollection, useOpenCollection } from "./openCollection";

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
