import { type QueryClient, queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";

export type Job = components["schemas"]["JobOut"];

/**
 * What runs in the background, and the last run of every kind. The live channel keeps it up to date, so a page only
 * asks for it: `useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === "image_sync")`.
 */
export const jobsQuery = queryOptions({
  queryKey: ["jobs", "list"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/jobs", { signal })),
});

export const isRunning = ({ state }: Pick<Job, "state">): boolean => state === "waiting" || state === "running" || state === "paused";

/** News of a job. True if it has ended. There is one run of each kind. */
export function takeJob(client: QueryClient, job: Job): boolean {
  client.setQueryData(jobsQuery.queryKey, (old) => {
    if (!old) return old;
    const others = old.jobs.filter(({ kind }) => kind !== job.kind);
    return { jobs: isRunning(job) ? [job, ...others] : [...others.filter(isRunning), job, ...others.filter((one) => !isRunning(one))] };
  });
  return !isRunning(job);
}
