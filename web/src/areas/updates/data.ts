import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import type { Once } from "../../data/change";

export type UpdateStatus = components["schemas"]["UpdateStatus"];
export type UpdateJob = components["schemas"]["UpdateJob"];
export type CatalogQuestion = components["schemas"]["CatalogQuestion"];
export type RepairQuestion = components["schemas"]["RepairQuestion"];

export const QUESTIONS = "/updates/questions";
const ALL_QUESTIONS = 5000;

export const statusQuery = queryOptions({ queryKey: ["updates", "status"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates", { signal })) });
export const catalogQuery = queryOptions({ queryKey: ["updates", "catalog"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog", { signal })) });
/** What was not taken over and not asked about, for whoever wants to know. */
export const leftOutQuery = queryOptions({
  queryKey: ["updates", "left-out"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/left-out", { params: { query: { limit: 5000 } }, signal })),
});
export type LeftOut = components["schemas"]["LeftOut"];
/** All of them: an answer for a whole group names every question it is about. */
export const questionsQuery = queryOptions({
  queryKey: ["updates", "questions"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/updates/catalog/questions", { params: { query: { limit: ALL_QUESTIONS } }, signal }))).items,
});
export const repairQuery = queryOptions({ queryKey: ["updates", "repair"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/repair", { signal })) });
export const runsQuery = queryOptions({ queryKey: ["updates", "runs"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/runs", { signal })) });
export const repairsQuery = queryOptions({ queryKey: ["updates", "repairs"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/repairs", { signal })) });
/** What the official ban lists changed, and downloads of them that were refused. */
export const banListsQuery = queryOptions({ queryKey: ["updates", "ban-lists"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/ban-lists", { signal })) });
/** The last look for card pictures; `ended` makes it new after each run. */
export const picturesQuery = (ended: string | null | undefined) =>
  queryOptions({ queryKey: ["images", "sync", ended ?? null], queryFn: ({ signal }) => take(api.GET("/api/v1/images/sync", { signal })) });
export const LOOK_FOR_PICTURES = {
  send: (body: { dry_run: boolean; high_res: boolean }, once: Once) => take(api.POST("/api/v1/images/sync", { body: { ...body, yugipedia: true, konami: true, wait: false }, headers: once })),
  refreshes: ["jobs"] as const,
};
/** What a download of everything for offline use would load; `ended` makes it new after each run. */
export const offlineQuery = (ended: string | null | undefined) =>
  queryOptions({ queryKey: ["images", "offline", ended ?? null], queryFn: ({ signal }) => take(api.GET("/api/v1/images/offline", { signal })) });
/** How many scans there are, and how many of them nobody could match to a printing. */
export const scansQuery = (ended: string | null | undefined) =>
  queryOptions({
    queryKey: ["updates", "scans", ended ?? null],
    queryFn: async ({ signal }) => {
      const count = async (query: { state?: "open"; limit: number }) => (await take(api.GET("/api/v1/card-scans", { params: { query }, signal }))).total;
      const [all, open] = await Promise.all([count({ limit: 1 }), count({ state: "open", limit: 1 })]);
      return { all, open };
    },
  });
