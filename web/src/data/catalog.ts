import { keepPreviousData, type QueryClient, queryOptions, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useEffect, useMemo, useState } from "react";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import { together } from "./allCollections";
import { collectionKey } from "./keys";
import { buildLibrary, type Library, type Sources } from "./library";
import type { ServerHits } from "./query/search";

const FOREVER = { staleTime: Infinity, gcTime: Infinity } as const;

/** The versions of now. Everything below follows from it, so refreshing this one refreshes all. */
export const manifestQuery = queryOptions({
  queryKey: ["app", "manifest"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/app/manifest", { signal })),
  staleTime: 60_000,
  refetchInterval: 5 * 60_000,
});

const cardsQuery = (version: string) =>
  queryOptions({
    queryKey: ["content", "cards", version],
    queryFn: ({ signal }) => take(api.GET("/api/v1/app/catalog/{version}/cards", { params: { path: { version } }, signal })),
    ...FOREVER,
  });

const printingsQuery = (version: string) =>
  queryOptions({
    queryKey: ["content", "printings", version],
    queryFn: ({ signal }) => take(api.GET("/api/v1/app/catalog/{version}/printings", { params: { path: { version } }, signal })),
    ...FOREVER,
  });

const pricesQuery = (version: string) =>
  queryOptions({
    queryKey: ["content", "prices", version],
    queryFn: ({ signal }) => take(api.GET("/api/v1/app/prices/{version}", { params: { path: { version } }, signal })),
    ...FOREVER,
  });

const vocabularyQuery = (version: string) =>
  queryOptions({
    queryKey: ["content", "vocabulary", version],
    queryFn: ({ signal }) => take(api.GET("/api/v1/app/vocabulary", { signal })),
    ...FOREVER,
  });

/** Card texts of one language, in the order of the cards. Load it when the first text is shown, not before. */
export const textsQuery = (version: string, language = "en") =>
  queryOptions({
    queryKey: ["content", "texts", version, language],
    queryFn: ({ signal }) =>
      take(api.GET("/api/v1/app/catalog/{version}/texts", { params: { path: { version }, query: { language } }, signal })),
    ...FOREVER,
  });

/** Every stack of a collection. The browser sends the revision it has, so an unchanged one costs no transfer. */
export const collectionQuery = (file: string) =>
  queryOptions({
    queryKey: collectionKey(file),
    queryFn: ({ signal }) => take(api.GET("/api/v1/collections/{filename}/compact", { params: { path: { filename: file } }, signal })),
  });

/** After a version ended on the server, the next answer has to come from a new manifest. */
export function refreshAfterVersionChange(client: QueryClient, error: unknown): void {
  if (error instanceof ApiError && error.code === "version_changed") void client.invalidateQueries({ queryKey: manifestQuery.queryKey });
}

/**
 * Whether a part only failed because its version ended, and the manifest has not said yet what comes instead: it is on
 * its way then, and not a failure to show.
 */
export function isReplaced(part: { error: Error | null; errorUpdatedAt: number }, manifest: { error: Error | null; dataUpdatedAt: number }): boolean {
  return part.error instanceof ApiError && part.error.code === "version_changed" && !manifest.error && manifest.dataUpdatedAt < part.errorUpdatedAt;
}

export interface LibraryState {
  /** Undefined until catalog and collection are there. While newer data loads, the last one stays. */
  library: Library | undefined;
  /** Why there is none. Failed prices are not a reason: then `pricesError` is set and cards show without prices. */
  error: Error | null;
  pricesError: Error | null;
  retry: () => void;
}

/** The catalog joined with a collection, or with several as one; without a file, the catalog alone. */
export function useLibrary(source?: string | readonly string[]): LibraryState {
  const files = typeof source === "string" ? [source] : (source ?? []);
  const client = useQueryClient();
  const manifest = useQuery(manifestQuery);
  const versions = manifest.data;
  const enabled = versions !== undefined;
  const catalog = versions?.catalog.version ?? "";
  const cards = useQuery({ ...cardsQuery(catalog), enabled, placeholderData: keepPreviousData });
  const printings = useQuery({ ...printingsQuery(catalog), enabled, placeholderData: keepPreviousData });
  const vocabulary = useQuery({ ...vocabularyQuery(versions?.vocabulary ?? ""), enabled, placeholderData: keepPreviousData });
  const prices = useQuery({ ...pricesQuery(versions?.prices.version ?? ""), enabled, placeholderData: keepPreviousData });
  const collections = useQueries({ queries: files.map(collectionQuery) });
  const collection = allOf(collections.map(({ data }) => data));

  const failed = [cards, printings, vocabulary, prices].find(({ error }) => error)?.error;
  useEffect(() => refreshAfterVersionChange(client, failed), [client, failed]);

  const failure = (part: Parameters<typeof isReplaced>[0] & { data: unknown }) => (part.data === undefined && !isReplaced(part, manifest) ? part.error : null);
  const pricesError = failure(prices);

  const library = useJoined({
    cards: cards.data,
    printings: printings.data,
    vocabulary: vocabulary.data,
    prices: prices.data ?? (pricesError ? "failed" : undefined),
    collection,
    complete: files.length === 0 || collection !== undefined,
  });
  const needed = [manifest, cards, printings, vocabulary, ...collections];
  const error = needed.map(failure).find((one) => one !== null) ?? null;
  return {
    library,
    error: library ? null : error,
    pricesError,
    retry: () => [...needed, prices].filter((query) => query.isError).forEach((query) => void query.refetch()),
  };
}

type Collection = NonNullable<Sources["collection"]>;

let joined: { from: readonly Collection[]; all: Collection } | undefined;

/** Undefined until all are there. One stays itself, because its stacks can be changed. The same result as long as they are the same. */
function allOf(collections: readonly (Collection | undefined)[]): Collection | undefined {
  const from = collections.filter((one) => one !== undefined);
  if (from.length < collections.length || from.length < 2) return from.length < collections.length ? undefined : from[0];
  if (joined?.from.length !== from.length || from.some((one, at) => one !== joined?.from[at])) joined = { from, all: together(from) };
  return joined.all;
}

type Parts = Partial<Sources> & { complete: boolean };

let last: { sources: Sources; library: Library } | undefined;

/** Joining takes some milliseconds, so all parts of a page share the last result. */
function join(sources: Sources): Library {
  if (!last || (Object.keys(sources) as (keyof Sources)[]).some((key) => sources[key] !== last?.sources[key])) {
    last = { sources, library: buildLibrary(sources) };
  }
  return last.library;
}

type CatalogParts = Pick<Sources, "cards" | "printings" | "prices">;

/**
 * The parts of a new catalog come one after the other. Until all are there, the last whole one stays with its prices:
 * a page that went away for that time would lose what is typed on it. Prices that failed are not waited for.
 */
export function wholeCatalog(before: CatalogParts | undefined, { cards, printings, prices }: Partial<CatalogParts>): CatalogParts | undefined {
  const fits = (catalog: Sources["printings"]) => prices === "failed" || prices?.catalog === catalog.version;
  if (cards && printings && cards.version === printings.version) {
    const same = before?.cards === cards && before.printings === printings;
    if (fits(printings)) return same && before.prices === prices ? before : { cards, printings, prices };
    if (!before) return { cards, printings, prices: undefined };
  }
  return before;
}

let whole: CatalogParts | undefined;
const nowWhole = (parts: Partial<CatalogParts>) => (whole = wholeCatalog(whole, parts));

function useJoined({ cards, printings, vocabulary, prices, collection, complete }: Parts): Library | undefined {
  return useMemo(() => {
    const catalog = nowWhole({ cards, printings, prices });
    if (!catalog || !vocabulary || !complete) return undefined;
    return join({ ...catalog, vocabulary, collection });
  }, [cards, printings, vocabulary, prices, collection, complete]);
}

const SEARCH_WAIT_MS = 120;

/**
 * What only the server finds: typing errors, names in other languages, card texts. Own hits do not wait for it;
 * pass the result to `evaluate` when it is there. The hits of the last text are never shown for the next one.
 */
export function useServerHits(text: string, language = "en"): ServerHits | undefined {
  const wanted = useDeferredValue(text.trim());
  const [query, setQuery] = useState(wanted);
  useEffect(() => {
    const timer = setTimeout(() => setQuery(wanted), SEARCH_WAIT_MS);
    return () => clearTimeout(timer);
  }, [wanted]);
  const { data } = useQuery({
    queryKey: ["app", "search", query, language],
    queryFn: ({ signal }) => take(api.GET("/api/v1/app/search", { params: { query: { q: query.slice(0, 100), language } }, signal })),
    enabled: query.length > 2,
    staleTime: 60_000,
  });
  return useMemo(() => (data && query === text.trim() ? new Map(data.hits.map((hit) => [hit.card_id, hit.score])) : undefined), [data, query, text]);
}
