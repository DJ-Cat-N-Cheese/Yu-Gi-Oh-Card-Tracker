import { expect, test } from "@playwright/test";

import { openSignedIn } from "./helpers";

const LINE = "Connection lost, trying again";

test("the line appears when the server is gone, and the page goes on by itself", async ({ page, context }) => {
  await openSignedIn(page, "/cards");
  await context.setOffline(true);
  await expect(page.getByText(LINE)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Collection" })).toBeVisible(); // what is there stays
  await context.setOffline(false);
  await expect(page.getByText(LINE)).toBeHidden({ timeout: 15_000 });
});

test("a page opened without a connection appears afterwards", async ({ page }) => {
  await openSignedIn(page, "/cards");
  await page.route("**/{api,assets}/**", (route) => route.abort("connectionrefused"));
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByRole("heading", { name: "This page could not be loaded" })).toBeVisible();
  await expect(page.getByText(LINE)).toBeVisible();
  await page.unroute("**/{api,assets}/**");
  await expect(page.getByRole("heading", { level: 1, name: "Decks" })).toBeVisible({ timeout: 15_000 });
});

test("the same without a network, where Safari remembers the failed files", async ({ page, context }) => {
  await openSignedIn(page, "/cards");
  await context.setOffline(true);
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByRole("heading", { name: "This page could not be loaded" })).toBeVisible();
  await context.setOffline(false);
  await expect(page.getByRole("heading", { level: 1, name: "Decks" })).toBeVisible({ timeout: 15_000 });
});

test("without a server the first page says so and opens as soon as it answers", async ({ page }) => {
  await openSignedIn(page, "/cards");
  await page.route("**/api/**", (route) => route.abort("connectionrefused"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "OpenYuGi cannot be reached" })).toBeVisible();
  await expect(page.getByText(LINE)).toBeVisible();
  await page.unroute("**/api/**");
  await expect(page.getByRole("heading", { name: "Collection" })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(LINE)).toBeHidden();
});

test("a proxy that answers for a stopped server counts as lost", async ({ page }) => {
  await openSignedIn(page, "/cards");
  await page.route("**/api/**", (route) => route.fulfill({ status: 502, contentType: "text/html", body: "Bad gateway" }));
  await page.reload();
  await expect(page.getByText(LINE)).toBeVisible();
});
