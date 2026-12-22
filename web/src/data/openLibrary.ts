import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ApiError } from "../api/errors";
import { type LibraryState, useLibrary } from "./catalog";
import type { Library } from "./library";
import { collectionsQuery, type OpenCollection, useOpenCollection } from "./openCollection";

export interface OpenLibrary extends LibraryState {
  open: OpenCollection;
  /** Another collection was opened, and `library` still is the one before; for `Page`. */
  isOld: boolean;
}

/**
 * The catalog joined with the open collection. This is what a page with cards starts from. `open.file` always is the
 * collection that `library` shows: when another one is opened, the last one stays until its cards are there.
 */
export function useOpenLibrary(): OpenLibrary {
  const client = useQueryClient();
  const open = useOpenCollection();
  const state = useLibrary(open.file ?? undefined);
  const gone = state.error instanceof ApiError && state.error.status === 404;
  useEffect(() => {
    if (gone) void client.invalidateQueries({ queryKey: collectionsQuery.queryKey }); // removed a moment ago
  }, [client, gone]);
  const error = state.error ?? (open.file === undefined ? open.error : null);
  const library = open.file === undefined ? undefined : state.library;
  const [last, setLast] = useState<{ file: string | null; library: Library }>();
  if (library && last?.library !== library) setLast({ file: open.file!, library });
  const shown = library || error ? undefined : last;
  return {
    ...state,
    library: library ?? shown?.library,
    error,
    retry: () => {
      state.retry();
      if (open.error) void client.invalidateQueries({ queryKey: collectionsQuery.queryKey });
    },
    open: shown ? { ...open, file: shown.file } : open,
    isOld: shown !== undefined,
  };
}
