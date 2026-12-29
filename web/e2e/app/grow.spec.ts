import { expect } from "@playwright/test";

import { test } from "../quiet";
import { openSignedIn, ownCollection } from "./helpers";

/**
 * While the browser waits for the new page of a view transition it draws nothing, and gives up only after 4 s. WebKit
 * on Linux did that now and then between a tile and the page of its card (#681). Here the new page never says that it
 * is there.
 */
test("a picture that grows into its page does not stop the page for seconds", async ({ page }) => {
  await ownCollection(page, "Growing", [{ card_id: 1024, set_code: "DS18-EN024", rarity: "Common" }]);
  await page.addInitScript(() => {
    const start = document.startViewTransition?.bind(document);
    if (!start) return;
    document.startViewTransition = ((update: () => Promise<void>) => {
      const began = performance.now();
      const transition = start(async () => {
        void update();
        // The next frame is only drawn once the browser lets go of the page.
        requestAnimationFrame(() => Object.assign(window, { stoodStill: performance.now() - began }));
        await new Promise(() => undefined);
      });
      return transition;
    }) as typeof document.startViewTransition;
  });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await openSignedIn(page, "/cards");
  await page.locator("#content .wall:not(.wall--measure) a.tile-open").first().click();
  await expect(page).toHaveURL(/\/cards\/\d+/);
  await expect.poll(() => page.evaluate(() => (window as unknown as { stoodStill?: number }).stoodStill)).toBeDefined();
  expect(await page.evaluate(() => (window as unknown as { stoodStill: number }).stoodStill)).toBeLessThan(2500);
  await expect(page.locator("#content h1")).toBeVisible();
  expect(errors).toEqual([]);
});
