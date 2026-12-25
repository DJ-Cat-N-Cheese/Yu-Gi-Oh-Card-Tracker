import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";

export type RepairQuestion = components["schemas"]["RepairQuestion"];
export const QUESTIONS = "/updates/questions";

/** The last correction of the card database, and what only the owner can decide. */
export const repairQuery = queryOptions({ queryKey: ["updates", "repair"], queryFn: ({ signal }) => take(api.GET("/api/v1/updates/catalog/repair", { signal })) });

/** Nothing reminds of the quiet ones; they are found in the card catalog. */
export const countOf = (groups: readonly RepairQuestion[], quiet: boolean): number =>
  groups.reduce((sum, group) => sum + (Boolean(group.quiet) === quiet ? group.entries.length : 0), 0);
