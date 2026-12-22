import { useQueries } from "@tanstack/react-query";
import { useCallback } from "react";

import { collectionQuery } from "./catalog";
import { useOpenCollection } from "./openCollection";

export interface Elsewhere {
  file: string;
  copies: number;
}

/** The copies of a card in the other collections, the most first. Undefined until all of them are loaded. */
export function useCopiesElsewhere(card: number, file: string | undefined): Elsewhere[] | undefined {
  const { files = [] } = useOpenCollection();
  const others = files.filter((other) => other !== file);
  return useQueries({
    queries: others.map((other) => ({ ...collectionQuery(other), enabled: file !== undefined })),
    combine: useCallback((all: { data?: Awaited<ReturnType<NonNullable<ReturnType<typeof collectionQuery>["queryFn"]>>> | undefined; isPending: boolean }[]) => {
      if (all.some(({ isPending }) => isPending)) return undefined;
      return all
        .flatMap(({ data }) => (data ? [{ file: data.file, copies: data.entries.card_id.reduce((sum, id, stack) => (id === card ? sum + data.entries.quantity[stack]! : sum), 0) }] : []))
        .filter(({ copies }) => copies > 0)
        .toSorted((a, b) => b.copies - a.copies);
    }, [card]),
  });
}
