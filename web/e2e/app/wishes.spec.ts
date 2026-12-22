import { expect, type Page, test } from "@playwright/test";

import { expectAccessible, isPhone, makeCollection, openSignedIn, ownCollection } from "./helpers";

const DRAGON = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", quantity: 2 };
const cards = (page: Page) => page.locator("#content").getByRole("link");

test("a tile opens its page and back, with Tab reaching Back and nothing of the list", async ({ page, browserName }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await ownCollection(page, "Grows", [DRAGON]);
  await openSignedIn(page, "/cards");
  const tile = cards(page).first();
  const address = await tile.getAttribute("href");
  await tile.click();
  await expect(page.locator(".grown")).toBeVisible();
  await expect(page.locator(`#content a[href="${address}"]`)).toHaveCount(0); // the list is not under it
  if (isPhone(page)) {
    const back = page.getByRole("button", { name: "Back" });
    await expect(page.locator("#content h1")).toBeFocused();
    for (let step = 0; step < 12 && !(await back.evaluate((button) => button === document.activeElement)); step++) await page.keyboard.press(browserName === "webkit" ? "Alt+Shift+Tab" : "Shift+Tab") /* Safari goes to buttons with Alt */;
    await expect(back).toBeFocused();
    await page.keyboard.press("Enter");
  } else await page.goBack();
  await expect(page.locator(`#content a[href="${address}"]`)).toBeFocused();
  expect(errors).toEqual([]);
});

test("the page of a card starts to load when the finger goes down", async ({ page }) => {
  await ownCollection(page, "Ahead", [DRAGON]);
  await openSignedIn(page, "/cards");
  const tile = cards(page).first();
  await expect(tile).toBeVisible();
  const large = page.waitForRequest(/size=large/);
  await tile.dispatchEvent("pointerdown", { button: 0, pointerType: "touch" });
  await large;
  await expect(page).toHaveURL(/\/cards$/);
});

test("the quick search shows what was searched and opened last, until it is cleared", async ({ page }) => {
  await ownCollection(page, "Ahead", [DRAGON]);
  await openSignedIn(page, "/cards");
  const open = () => page.locator(".top").getByRole("button", { name: isPhone(page) ? "Search" : /Find a card/ }).click();
  await cards(page).first().click();
  const name = (await page.locator("#content h1").textContent())!;
  await open();
  const search = page.getByRole("combobox", { name: /Find a card/ });
  await search.fill("collection");
  await page.getByRole("option", { name: "Collection" }).click();
  await open();
  const window = page.getByRole("dialog");
  await expect(window.getByRole("option", { name })).toBeVisible();
  await expectAccessible(page);
  await window.getByRole("option", { name: "collection", exact: true }).click();
  await expect(search).toHaveValue("collection");
  await search.fill("");
  await window.getByRole("option", { name: "Clear" }).click();
  await expect(window.getByRole("option")).toHaveCount(0);
  await expect(window.getByText("Type a name, a set code or a page.")).toBeVisible();
});

test("all collections count together, and nothing can be changed there", async ({ page }) => {
  await ownCollection(page, "Wishes", [DRAGON]);
  const second = await makeCollection(page, "Second", [{ ...DRAGON, quantity: 3 }]);
  await openSignedIn(page, "/cards");
  await expect(page.locator(".tile .count")).toContainText("2");
  const name = (await page.locator(".tile .name").textContent())!;
  await page.getByRole("searchbox", { name: "Search" }).fill(name); // there are many cards in the collections of the other tests
  const chooser = page.locator(".chooser").getByRole("button");
  await chooser.click();
  await page.getByRole("menuitemcheckbox", { name: "All collections" }).click();
  await expect(chooser).toHaveAccessibleName("Collection: All collections");
  const tile = page.locator(".tile", { has: page.locator('a[href*="/cards/1024"]') }).filter({ hasText: "DS18-EN024" }); // other tests have other printings
  await expect.poll(async () => Number(await tile.locator(".count span[aria-hidden]").textContent())).toBeGreaterThanOrEqual(5);
  // The page of a card is about one collection again.
  await tile.getByRole("link").click();
  await expect(page.locator(".grown")).toBeVisible();
  if (!isPhone(page)) await expect(chooser).not.toHaveAccessibleName("Collection: All collections");
  await page.goBack();
  await chooser.click();
  await page.getByRole("menuitemcheckbox", { name: second.replace(".json", "") }).click();
  await expect(tile.locator(".count")).toContainText("3");
});

test("without a connection a change says so at once and nothing is sent", async ({ page, context }) => {
  await ownCollection(page, "Wishes", [DRAGON]);
  await openSignedIn(page, "/cards/1024");
  const copies = page.getByRole("list", { name: "My copies" });
  const more = copies.getByRole("button", { name: "One more" });
  await expect(more).toBeVisible();
  await context.setOffline(true);
  await expect(page.getByText("Connection lost, trying again")).toBeVisible();
  await more.click();
  await expect(page.getByText("No connection. Nothing was changed.").first()).toBeVisible();
  await context.setOffline(false);
  await expect(page.getByText("Connection lost, trying again")).toBeHidden({ timeout: 15_000 });
  await page.getByRole("button", { name: "Try again" }).first().click();
  await expect(copies.getByRole("textbox")).toHaveValue("3");
});

test("a card pressed right after typing opens, and the search is there on the way back", async ({ page }) => {
  await ownCollection(page, "Typed", [DRAGON]);
  await openSignedIn(page, "/cards");
  const name = (await page.locator(".tile .name").textContent())!;
  await page.route("**/assets/CardPage*", async (route) => {
    await new Promise((done) => setTimeout(done, 600)); // longer than the address waits
    await route.continue();
  });
  const search = page.getByRole("searchbox", { name: "Search" });
  await search.fill(name);
  await cards(page).first().click();
  await expect(page).toHaveURL(/\/cards\/1024/);
  await page.goBack();
  await expect(search).toHaveValue(name);
});
