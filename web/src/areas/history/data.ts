import { infiniteQueryOptions, keepPreviousData, queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { weekStarts } from "./words";

export const FILTERS = ["added", "removed", "moved", "changed", "bought", "sold", "opened", "banlists", "decks", "updates"] as const;
export type EventFilter = (typeof FILTERS)[number];
export type EventDetail = components["schemas"]["HistoryEventDetail"];

/** Without a filter only what is about cards, unless `everything`; a filter always has all that it names. */
export const eventsQuery = (collection: string | null | undefined, kind: EventFilter | undefined, everything: boolean) =>
  infiniteQueryOptions({
    queryKey: ["history", "events", collection, kind ?? (everything ? "everything" : "cards")],
    queryFn: ({ signal, pageParam }) =>
      take(api.GET("/api/v1/history/events", { params: { query: { ...(collection && { collection }), ...(kind ? { kind } : !everything && { view: "cards" as const }), ...(pageParam && { before: pageParam }) } }, signal })),
    initialPageParam: "",
    getNextPageParam: ({ next }) => next ?? undefined,
    enabled: collection !== undefined,
    placeholderData: keepPreviousData,
  });

export const eventQuery = (id: string) =>
  queryOptions({
    queryKey: ["history", "event", id],
    queryFn: ({ signal }) => take(api.GET("/api/v1/history/events/{event_id}", { params: { path: { event_id: id } }, signal })),
  });

export const weeksQuery = (collection: string | null | undefined) =>
  queryOptions({
    queryKey: ["history", "weeks", collection],
    queryFn: ({ signal }) =>
      take(api.GET("/api/v1/history/totals", { params: { query: { start: weekStarts().map((day) => day.toISOString()), ...(collection && { collection }) } }, signal })),
    enabled: collection !== undefined,
    placeholderData: keepPreviousData,
  });

export const PAGE = 50;
export const LOG_FILTERS = ["entity_type", "entity_id", "actor", "source", "action", "since", "until"] as const;
export type LogFilter = (typeof LOG_FILTERS)[number];
/** What the address of the log can hold besides the page. The names are those of the server and of the old page. */
export const LOG_PARAMS = [...LOG_FILTERS, "q", "correlation_id"] as const;
export type LogQuestion = Partial<Record<(typeof LOG_PARAMS)[number], string>>;

const isDay = (value: string | undefined): value is string => value !== undefined && /^\d{4}-\d\d-\d\d$/.test(value);

/** The first and last moment of a day here; the server counts in UTC. */
function moments({ since, until, ...rest }: LogQuestion): LogQuestion {
  const last = isDay(until) ? new Date(`${until}T23:59:59.999`) : undefined;
  return {
    ...rest,
    ...(since && { since: isDay(since) ? new Date(`${since}T00:00`).toISOString() : since }),
    ...(until && { until: last ? last.toISOString() : until }),
  };
}

export const logQuery = (question: LogQuestion, page: number) =>
  queryOptions({
    queryKey: ["history", "log", question, page],
    queryFn: ({ signal }) => take(api.GET("/api/v1/history", { params: { query: { ...moments(question), limit: PAGE, offset: (page - 1) * PAGE } }, signal })),
    placeholderData: keepPreviousData,
  });

/** How many there are in all. Asked for by itself: in a large log that takes longer than the page. */
export const logCountQuery = (question: LogQuestion) =>
  queryOptions({
    queryKey: ["history", "log-count", question],
    queryFn: async ({ signal }) => (await take(api.GET("/api/v1/history", { params: { query: { ...moments(question), limit: 1, with_total: true } }, signal }))).total,
  });
