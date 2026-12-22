import { QueryClient } from "@tanstack/react-query";
import { expect, test } from "vitest";

import { type Job, jobsQuery, takeJob } from "./jobs";

const job = (kind: string, state: Job["state"], done = 0): Job => ({ id: `${kind}-1`, kind, title: kind, state, done, counts: {}, can_cancel: true });
const shown = (client: QueryClient) => client.getQueryData(jobsQuery.queryKey)?.jobs.map(({ kind, state, done }) => `${kind} ${state} ${done}`);

test("news of a job takes the place of what was known, and what runs stands first", () => {
  const client = new QueryClient();
  expect(takeJob(client, job("pictures", "running"))).toBe(false);
  expect(shown(client)).toBeUndefined(); // nobody has asked yet, so the first answer brings it
  client.setQueryData(jobsQuery.queryKey, { jobs: [job("backup", "done"), job("pictures", "failed")] });
  takeJob(client, job("pictures", "running", 3));
  expect(shown(client)).toEqual(["pictures running 3", "backup done 0"]);
  takeJob(client, job("prices", "running"));
  expect(takeJob(client, job("prices", "done", 9))).toBe(true);
  expect(shown(client)).toEqual(["pictures running 3", "prices done 9", "backup done 0"]);
});
