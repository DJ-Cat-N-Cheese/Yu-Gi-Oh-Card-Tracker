import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, openSignedIn, ownPreferences, signIn } from "../app/helpers";

declare const process: { env: Record<string, string | undefined>; platform: string; pid: number }; // no Node types are installed

/**
 * With 10,800 copies, each action has to stay under a limit (#741). The limits are several times what was measured, so
 * that a slow shared machine does not fail by chance; they find a page that became far slower. See docs/Architecture.md.
 * WebKit on Linux paints without a graphics card, and has three times as long, as for every test.
 */
const LIMITS_MS = { open: 6000, search: 3000, filter: 3000, scroll: 3000, card: 3000, storage: 6000 };
const factor = (browser: string) => (browser === "webkit" && process.platform === "linux" ? 3 : 1);

const tiles = (page: Page) => page.locator(".wall:not(.wall--measure) .tile");

// The server is shared: a collection of this size would slow down, and change, what other tests see.
let made: string | undefined;
test.afterEach(async ({ page }) => {
  if (made) await change(page, "DELETE", `/collections/${encodeURIComponent(made)}`, undefined);
  made = undefined;
});

test("the pages stay fast with 10,800 copies in five storages", async ({ page, browserName }) => {
  test.setTimeout(120_000);
  const name = `Large ${test.info().project.name} ${process.pid}`;
  await signIn(page);
  const answer = await page.request.post(`/e2e/large?name=${encodeURIComponent(name)}`, { timeout: 60_000 });
  made = `${name}.json`;
  expect(await answer.json()).toBe(10_800);
  await ownPreferences(page, { collection: `${name}.json` });
  const took: string[] = [];
  const measure = async (what: keyof typeof LIMITS_MS, act: () => Promise<unknown>) => {
    const limit = LIMITS_MS[what] * factor(browserName);
    const start = Date.now();
    await act();
    const time = Date.now() - start;
    took.push(`${what} ${time} ms`);
    expect(time, `${what}, limit ${limit} ms`).toBeLessThan(limit);
  };
  const shown = { timeout: LIMITS_MS.open * 3 };

  await measure("open", async () => {
    await openSignedIn(page, "/cards");
    await expect(page.getByRole("list", { name: "Figures" })).toContainText("10,800 copies", shown);
    await expect(tiles(page).first()).toBeVisible(shown);
  });
  await measure("scroll", async () => {
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await expect(tiles(page).filter({ hasText: /DS/ }).last()).toBeInViewport(shown);
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect(tiles(page).first()).toBeInViewport(shown);
  });
  await measure("search", async () => {
    await page.getByRole("searchbox", { name: "Search", exact: true }).fill("azure wizard 24");
    await expect(tiles(page).first()).toContainText("Azure Wizard 24", shown);
  });
  await measure("card", async () => {
    await tiles(page).first().click();
    await expect(page.getByRole("heading", { level: 1, name: "Azure Wizard 24" })).toBeVisible(shown);
  });
  await page.goBack();
  await expect(tiles(page).first()).toBeVisible(shown);
  await measure("filter", async () => {
    await page.getByRole("searchbox", { name: "Search", exact: true }).fill("");
    await page.locator("main").getByRole("button", { name: "More filters", exact: true }).click();
    const panel = page.getByRole("dialog", { name: "Filters" });
    await panel.getByText("The card itself").click();
    const attack = panel.getByRole("group", { name: "Attack (ATK)" }).getByRole("textbox");
    await attack.first().fill("2000");
    await attack.first().press("Tab");
    await panel.getByRole("button", { name: /^Show [\d,]+ printings$/ }).click();
    await expect(tiles(page).first()).toBeVisible(shown);
  });
  await measure("storage", async () => {
    await page.goto("/storage");
    await expect(page.locator("main").getByText("Box 3").first()).toBeVisible(shown);
  });
  test.info().annotations.push({ type: "speed", description: took.join(", ") });
  console.log(`${test.info().project.name}: ${took.join(", ")}`);
});
