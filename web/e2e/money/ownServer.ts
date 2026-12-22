import { expect, type Page } from "@playwright/test";

import { test as quiet } from "../quiet";

/**
 * Every test gets a server and files of its own, which it may damage; see scenes.py. The addresses of the pages and of
 * the shared helpers follow `baseURL`.
 */
export const test = quiet.extend({
  baseURL: async ({ baseURL, playwright }, give) => {
    const shared = await playwright.request.newContext({ baseURL: baseURL!, extraHTTPHeaders: { "X-OpenYuGi-Client": "web" } });
    const { address, port } = (await (await shared.post("/e2e/money/server")).json()) as { address: string; port: number };
    try {
      await expect.poll(async () => (await shared.get(`${address}/api/v1/session`).catch(() => null))?.status(), { timeout: 40_000 }).toBe(200);
      await give(address);
    } finally {
      await shared.delete(`/e2e/money/server/${port}`);
      await shared.dispose();
    }
  },
});

type Scene = "drop" | "cut" | "unreadable" | "newer" | "disk-full" | "changed-meanwhile" | "old-orders" | "lose-pdf";
/** Something happens to the real files of this test's server. */
export async function scene(page: Page, name: Scene, given: Record<string, string> = {}): Promise<void> {
  const answer = await page.request.post(`/e2e/money/${name}?${new URLSearchParams(given)}`, { headers: { "X-OpenYuGi-Client": "web" } });
  expect(answer.ok(), `${name}: ${answer.ok() ? "" : await answer.text()}`).toBe(true);
}
