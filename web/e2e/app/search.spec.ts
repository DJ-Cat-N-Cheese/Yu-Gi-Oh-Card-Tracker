import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, isPhone, openSignedIn } from "./helpers";

const NAME = "Find a card, set or page";
async function openSearch(page: Page) {
  await page.locator(".top").getByRole("button", { name: /^(Search|Find a card)/ }).filter({ visible: true }).click();
  const field = page.getByRole("combobox", { name: NAME });
  await expect(field).toBeVisible();
  return field;
}

test("finds a card, a set and a page, and opens them", async ({ page }) => {
  await openSignedIn(page, "/");
  let field = await openSearch(page);
  await field.fill("azure knight");
  const options = page.getByRole("option");
  await expect(options.first()).toContainText("Azure Knight");
  await expect(options.first()).toContainText("owned");
  await expectAccessible(page);
  await field.press("ArrowDown");
  await field.press("ArrowUp");
  await field.press("Enter");
  await expect(page).toHaveURL(/\/cards\/\d+$/);
  await expect(page.getByRole("dialog")).toBeHidden();

  field = await openSearch(page);
  await field.fill("DS12");
  await page.getByRole("option", { name: "Demo Set 12" }).click();
  await expect(page).toHaveURL(/\/sets\/DS12$/);

  field = await openSearch(page);
  await field.fill("purchases");
  await field.press("Enter");
  await expect(page).toHaveURL(/\/money\/purchases$/);
});

test("finds a page by what it is for and by its older name", async ({ page }) => {
  await openSignedIn(page, "/");
  const field = await openSearch(page);
  for (const [text, name] of [["csv", "Import"], ["audit", "History"], ["Bulk Add", "Add by hand"]] as const) {
    await field.fill(text);
    await expect(page.getByRole("option", { name, exact: true })).toBeVisible();
  }
});

test("finds a card in spite of a typing error, and says if there is nothing", async ({ page }) => {
  await openSignedIn(page, "/");
  const field = await openSearch(page);
  await field.fill("crimsn oracle");
  await expect(page.getByRole("option").first()).toContainText("Crimson Oracle");
  await field.fill("zzzz qqqq");
  await expect(page.getByText('Nothing found for "zzzz qqqq"')).toBeVisible();
  await expect(page.getByRole("option")).toHaveCount(0);
});

test("opens with the keys, also while a field has the focus", async ({ page }) => {
  test.skip(isPhone(page), "For keyboards");
  await openSignedIn(page, "/dev/components?part=fields");
  await page.getByLabel("Name", { exact: true }).focus();
  await page.keyboard.press("ControlOrMeta+k");
  await expect(page.getByRole("combobox", { name: NAME })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByLabel("Name", { exact: true })).toBeFocused();
});

test("without a card list it says why and pages can still be found", async ({ page }) => {
  await page.route("**/api/v1/app/catalog/**", (route) => route.fulfill({ status: 500, json: { detail: "The card list could not be read." } }));
  await openSignedIn(page, "/");
  const field = await openSearch(page);
  await field.fill("settings");
  await expect(page.getByRole("option", { name: "Settings" })).toBeVisible();
  await expect(page.getByRole("dialog")).toContainText("The card list could not be read.", { timeout: 15_000 });
});

test("catalog, prices and collection of the server come together in the browser", async ({ page }) => {
  await openSignedIn(page, "/dev/components?part=library");
  await expect(page.getByRole("list", { name: "Figures" })).toContainText(/€.*3\d\d copies/); // library.spec adds some
  const wall = page.getByRole("list", { name: "Library" });
  const first = wall.getByRole("listitem").first();
  await expect(first).toContainText(/Amber Beast \d+/);
  await expect(first.locator(".price")).toContainText("€");
  await expect.poll(() => first.locator("img").evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
  await expectAccessible(page);
});
