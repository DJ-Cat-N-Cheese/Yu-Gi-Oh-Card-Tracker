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

const CHOICE = "Tests of the open collection";
/** The open collection of the server for one test. The one before is open again afterwards: other tests go by it. */
export const aloneWithChoice = (page: Page, run: () => Promise<void>): Promise<void> => alone(page, CHOICE, async () => {
  const { collection, owned_from } = (await (await page.request.get("/api/v1/preferences")).json()) as Record<string, unknown>;
  await run();
  const answer = await page.request.patch("/api/v1/preferences", { data: { collection, owned_from }, headers: { "X-OpenYuGi-Client": "web" } });
  expect(answer.ok(), await answer.text()).toBe(true);
});
/** For tests with the real choices of the server (`PATCH /preferences` with a collection) instead of `ownPreferences`. */
export const test = base.extend<{ choice: void }>({ choice: [({ page }, use) => aloneWithChoice(page, use), WAITS] });
