import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, isPhone, later, makeCollection, openSignedIn, ownCollection } from "./helpers";

const WIZARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common" };
const row = (page: Page) => page.getByRole("listitem").filter({ has: page.locator(".stepper") }).first();
const undo = (page: Page) => row(page).getByRole("button", { name: "Undo" });

test("the small Undo waits while the keyboard is on it, and then goes", async ({ page }) => {
  await ownCollection(page, "Undo waits", [WIZARD]);
  await page.clock.install();
  await openSignedIn(page, "/cards/1024");
  await row(page).getByRole("button", { name: "One more" }).focus();
  await page.keyboard.press("Enter");
  await expect(undo(page)).toBeVisible();
  await page.clock.runFor(12_000);
  await expect(undo(page)).toBeVisible();
  await page.getByRole("heading", { level: 1 }).focus();
  await page.mouse.move(2, 2);
  await page.clock.runFor(4000);
  await expect(undo(page)).toBeVisible(); // the rest of its 8 seconds
  await page.clock.runFor(6000);
  await expect(undo(page)).toHaveCount(0);
});

test("without an answer the focus goes to Try again, and back when it is known", async ({ page }) => {
  await ownCollection(page, "Focus back", [WIZARD]);
  await openSignedIn(page, "/cards/1024");
  let lose = true;
  await page.route("**/entries?response=summary", async (route) => {
    if (!lose) return route.continue();
    lose = false;
    await route.fetch();
    await route.abort("connectionreset");
  });
  const more = row(page).getByRole("button", { name: "One more" });
  await more.focus();
  await page.keyboard.press("Enter");
  const again = page.getByRole("button", { name: "Try again", exact: true });
  await expect(again).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(again).toHaveCount(0);
  await expect(more).toBeFocused();
});

test("a message waits while somebody types", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=windows");
  await page.getByRole("button", { name: "Remove one" }).click();
  const message = page.locator(".toast", { hasText: "1 copy removed" });
  await expect(message).toBeVisible();
  await page.mouse.move(2, 2);
  await page.evaluate(() => {
    (document.activeElement as HTMLElement).blur();
    setInterval(() => document.body.dispatchEvent(new Event("input", { bubbles: true })), 1000);
  });
  await page.clock.runFor(15_000);
  await expect(message).toBeVisible();
});

test("a message ends by itself after its time", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=windows");
  await page.getByRole("button", { name: "Remove one" }).click();
  const message = page.locator(".toast", { hasText: "1 copy removed" });
  await expect(message).toBeVisible();
  await page.mouse.move(2, 2);
  await page.clock.runFor(6000);
  await expect(message).toBeVisible();
  await page.clock.runFor(3000);
  await expect(message).toHaveCount(0);
});

test("after 15 seconds without an answer it can be asked again", async ({ page }) => {
  await ownCollection(page, "Hangs", [WIZARD]);
  let hang = true;
  await page.route("**/compact", (route) => (hang ? undefined : route.continue()));
  await page.clock.install();
  await openSignedIn(page, "/cards");
  await expect(page.locator(".loading")).toBeAttached();
  await page.clock.runFor(16_000);
  await expect(page.getByText("This could not be loaded yet. Nothing is lost.")).toBeVisible();
  await expectAccessible(page);
  hang = false;
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.locator(".tile")).toHaveCount(1);
});

test("while another collection opens, the old one is paler", async ({ page }) => {
  const other = await makeCollection(page, "Pale other", [{ ...WIZARD, quantity: 3 }]);
  await ownCollection(page, "Pale one", [WIZARD]);
  await openSignedIn(page, "/cards");
  await expect(page.locator(".tile")).toHaveCount(1);
  const { promise: wait, resolve: answer } = later();
  await page.route("**/compact", async (route) => {
    await wait;
    await route.continue();
  });
  await page.getByRole("button", { name: /^Collection: Pale one/ }).click();
  await page.getByRole("menuitemcheckbox", { name: other.replace(".json", "") }).click();
  await expect(page.locator(".page--old")).toHaveCSS("opacity", "0.6");
  answer();
  await expect(page.locator(".page--old")).toHaveCount(0);
  await expect(page.locator(".tile .count")).toContainText("3");
  if (!isPhone(page)) await expect(page.locator(".page")).toHaveCSS("opacity", "1");
});
