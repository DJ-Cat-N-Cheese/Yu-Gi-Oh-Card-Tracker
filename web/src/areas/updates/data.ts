import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";

export type UpdateStatus = components["schemas"]["UpdateStatus"];
export type UpdateJob = components["schemas"]["UpdateJob"];
export type CatalogQuestion = components["schemas"]["CatalogQuestion"];
export type RepairQuestion = components["schemas"]["RepairQuestion"];

export const QUESTIONS = "/updates/questions";
const ALL_QUESTIONS = 5000;

export const statusQuery = queryOptions({ queryKey: ["updates", "status"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates", { signal })) });
export const catalogQuery = queryOptions({ queryKey: ["updates", "catalog"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog", { signal })) });
/** All of them: an answer for a whole group names every question it is about. */
export const questionsQuery = queryOptions({
  queryKey: ["updates", "questions"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/updates/catalog/questions", { params: { query: { limit: ALL_QUESTIONS } }, signal }))).items,
});
export const repairQuery = queryOptions({ queryKey: ["updates", "repair"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/repair", { signal })) });
export const runsQuery = queryOptions({ queryKey: ["updates", "runs"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/runs", { signal })) });
export const repairsQuery = queryOptions({ queryKey: ["updates", "repairs"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/repairs", { signal })) });
