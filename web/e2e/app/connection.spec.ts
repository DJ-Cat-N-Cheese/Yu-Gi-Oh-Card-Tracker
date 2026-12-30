import { expect } from "@playwright/test";

import { test } from "../quiet";
import { openSignedIn, ownCollection } from "./helpers";

const LINE = "Connection lost, trying again";

test("the line appears when the server is gone, and the page goes on by itself", async ({ page, context }) => {
  await openSignedIn(page, "/cards");
  await context.setOffline(true);
  await expect(page.getByText(LINE)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Collection" })).toBeVisible(); // what is there stays
  await context.setOffline(false);
  await expect(page.getByText(LINE)).toBeHidden({ timeout: 15_000 });
});

test("the line appears also if the server still answered when the browser said it is offline", async ({ page }) => {
  await openSignedIn(page, "/cards");
  let asked = 0;
  await page.route("**/api/v1/session", (route) => (asked++ === 0 ? route.fallback() : route.abort("connectionrefused")));
  await page.evaluate(() => {
    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });
    window.dispatchEvent(new Event("offline"));
  });
  await expect(page.getByText(LINE)).toBeVisible();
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

test("what was not saved is still said after the page was loaded anew by itself", async ({ page, context }) => {
  await ownCollection(page, "Left", [{ card_id: 1024, set_code: "DS18-EN024", rarity: "Common", quantity: 2 }]);
  await openSignedIn(page, "/cards/1024");
  const more = page.getByRole("list", { name: "My copies" }).getByRole("button", { name: "One more" });
  await expect(more).toBeVisible();
  await page.route("**/entries?*", (route) => route.abort("connectionreset"));
  await more.click();
  await expect(page.getByRole("alert").filter({ hasText: "nothing is done twice" })).toBeVisible();
  await context.setOffline(true);
  await page.evaluate(() => { Object.assign(window, { before: true }); });
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByRole("heading", { name: "This page could not be loaded" })).toBeVisible();
  const message = page.getByRole("alert").filter({ hasText: "Look before you do it again" });
  await expect(message).toBeVisible();
  await context.setOffline(false);
  await expect(page.getByRole("heading", { level: 1, name: "Decks" })).toBeVisible({ timeout: 15_000 });
  expect(await page.evaluate(() => "before" in window)).toBe(false); // it was loaded anew
  await expect(message).toBeVisible();
});

test("the menu stays when Home cannot be loaded either", async ({ page }) => {
  await openSignedIn(page, "/decks");
  await expect(page.getByRole("heading", { level: 1, name: "Decks" })).toBeVisible();
  await page.route("**/{api,assets}/**", (route) => route.abort("connectionrefused"));
  const notes = page.waitForEvent("requestfailed", (request) => /\/assets\/StartNotes-.*\.js$/.test(request.url()));
  await page.getByRole("link", { name: /^(OpenYuGi, home|Home)$/ }).filter({ visible: true }).first().click();
  await notes; // the notes above Home are a file of their own
  await page.waitForTimeout(500); // nothing shows when the failure has arrived
  await expect(page.getByRole("heading", { name: "This page could not be loaded" })).toBeVisible();
  await expect(page.getByText(LINE)).toBeVisible();
  await expect(page.getByRole("link", { name: "Decks" }).filter({ visible: true })).toBeVisible();
});
