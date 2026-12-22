import { expect, type Page } from "@playwright/test";

import { signIn } from "./app/helpers";
import { test as base } from "./quiet";

/**
 * All tests share one server, and some of what it has is there only once. So one test at a time has it: whoever can
 * create the collection called `name`. Use it in a fixture of its own, so the waiting does not count as time of the test.
 */
export async function alone(page: Page, name: string, run: () => Promise<void>): Promise<void> {
  await signIn(page);
  const headers = { "X-OpenYuGi-Client": "web" };
  await expect(async () => {
    expect((await page.request.post("/api/v1/collections", { data: { name }, headers })).ok()).toBe(true);
  }).toPass({ timeout: 600_000, intervals: [500] });
  await run();
  await page.request.delete(`/api/v1/collections/${encodeURIComponent(name)}.json`, { headers });
}
export const WAITS = { auto: true, timeout: 620_000 } as const;

export const CHOICE = "Tests of the open collection";
/** For tests with the real choices of the server (`PATCH /preferences` with a collection) instead of `ownPreferences`. */
export const test = base.extend<{ choice: void }>({ choice: [({ page }, use) => alone(page, CHOICE, use), WAITS] });
