import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ApiError } from "../api/errors";
import { type LibraryState, useLibrary } from "./catalog";
import type { Library } from "./library";
import { collectionsQuery, type OpenCollection, type OwnedFrom, useOpenCollection } from "./openCollection";

export interface OpenLibrary extends LibraryState {
  open: OpenCollection;
  /** Something else was opened, and `library` still is the one before; for `Page`. */
  isOld: boolean;
}

/**
 * The catalog joined with the open collection. This is what a page starts from that changes copies. `open.file` always
 * is the collection that `library` shows: when another one is opened, the last one stays until its cards are there.
 */
export function useOpenLibrary(): OpenLibrary {
  return useShown("open");
}

/**
 * For pages that show what somebody owns: the catalog joined with the open collection, with all of them together, or
 * with none, as chosen in the bar at the top (`COUNTS_FROM` in `app/CollectionChooser.tsx`). `open.from` says which one
 * `library` shows. With `all`, `open.file` is null and nothing can be changed; with `none` nothing says "owned".
 */
export function useOwnedLibrary(allowed: readonly OwnedFrom[] = ["open", "all", "none"]): OpenLibrary {
  const { from } = useOpenCollection();
  return useShown(allowed.includes(from) ? from : "open");
}

const NONE: readonly string[] = [];

function useShown(from: OwnedFrom): OpenLibrary {
  const client = useQueryClient();
  const chosen = useOpenCollection();
  // One object while nothing changes, so that it can be compared.
  const file = from === "open" ? chosen.file : null;
  const files = from === "all" ? chosen.files : from === "none" ? NONE : undefined;
  const isKnown = from === "open" ? file !== undefined : files !== undefined;
  const state = useLibrary(from === "open" ? (file ?? undefined) : files);
  const gone = state.error instanceof ApiError && state.error.status === 404;
  useEffect(() => {
    if (gone) void client.invalidateQueries({ queryKey: collectionsQuery.queryKey }); // removed a moment ago
  }, [client, gone]);
  const error = state.error ?? (isKnown ? null : chosen.error);
  const library = isKnown ? state.library : undefined;
  const [last, setLast] = useState<{ file: string | null; from: OwnedFrom; library: Library }>();
  if (library && last?.library !== library) setLast({ file: file ?? null, from, library });
  const shown = library || error ? undefined : last;
  return {
    ...state,
    library: library ?? shown?.library,
    error,
    retry: () => {
      state.retry();
      if (chosen.error) void client.invalidateQueries({ queryKey: collectionsQuery.queryKey });
    },
    open: shown ? { ...chosen, file: shown.file, from: shown.from } : { ...chosen, file, from },
    isOld: shown !== undefined,
  };
}
