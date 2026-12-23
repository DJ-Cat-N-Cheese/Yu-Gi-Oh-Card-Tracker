import { expect } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, isPhone, makeCollection, openSignedIn, ownCollection } from "./helpers";

const PLACES = [
  ["/", "Home"], ["/cards", "Collection"], ["/storage", "Storage"], ["/sealed", "Sealed products"], ["/sets", "Sets"],
  ["/scan", "Scan"], ["/review", "Review"], ["/add", "Add or remove"], ["/import", "Import"],
  ["/decks", "Decks"], ["/playtest", "Playtest"], ["/money", "Profit and loss"], ["/money/purchases", "Purchases and sales"],
  ["/history", "History"], ["/updates", "Updates"], ["/catalog", "Card catalog"], ["/settings", "Settings"],
] as const;

test("every place opens at its address, without errors or requests to other sites", async ({ page, baseURL }) => {
  const problems: string[] = [];
  // WebKit says this of a request that the next page cut off. Requests to other sites are seen below.
  const cutOff = /^Fetch API cannot load [^]* due to access control checks/;
  // The invented sets have no pictures, and the pages show a stand-in. Every other failed answer counts, with its address.
  const noPicture = /\/media\/(sets|cards)\/[^/]+$/;
  page.on("console", (message) => message.type() === "error" && !cutOff.test(message.text()) && !(/status of 404/.test(message.text()) && noPicture.test(message.location().url)) && problems.push(message.text()));
  page.on("response", (answer) => answer.status() >= 400 && !(answer.status() === 404 && noPicture.test(answer.url())) && problems.push(`${answer.status()} ${answer.url()}`));
  page.on("pageerror", (error) => !cutOff.test(String(error)) && problems.push(String(error)));
  page.on("request", (request) => !/^(data|blob):/.test(request.url()) && !request.url().startsWith(baseURL ?? "?") && problems.push(request.url()));
  // The same of a file: only if the browser itself broke it off, and not if the server gave no file.
  const brokenOff = new Set<string>();
  page.on("requestfailed", (request) => /cancell?ed|ERR_ABORTED/i.test(request.failure()?.errorText ?? "") && brokenOff.add(request.url()));
  const isBrokenOff = (problem: string) => brokenOff.has(/Unable to preload CSS for (\S+)$/.exec(problem)?.[1] ?? "");
  await openSignedIn(page, "/");
  for (const [address, title] of PLACES) {
    await page.goto(address);
    await expect(page.getByRole("heading", { level: 1, name: title, exact: true })).toBeVisible();
    await expect(page).toHaveTitle(`${title} - OpenYuGi`);
  }
  expect(problems.filter((problem) => !isBrokenOff(problem))).toEqual([]);
});

test("the menu leads everywhere", async ({ page }) => {
  await openSignedIn(page, "/");
  const menu = page.getByRole("navigation", { name: "Main" }).filter({ visible: true });
  await expect(menu).toHaveCount(1);
  if (isPhone(page)) {
    await expect(menu.getByRole("link")).toHaveText(["Home", "Cards", "", "Decks", "More"]);
    await menu.getByRole("link", { name: "Scan" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Scan" })).toBeVisible();
    await menu.getByRole("link", { name: "More" }).click();
    await page.getByRole("main").getByRole("link", { name: "Purchases" }).click();
  } else {
    await menu.getByRole("link", { name: "Money" }).click();
    const wide = (page.viewportSize()?.width ?? 0) >= 1100;
    const pages = wide ? menu : page.getByRole("navigation", { name: "Money" });
    await pages.getByRole("link", { name: "Purchases" }).click();
  }
  const heading = page.getByRole("heading", { level: 1, name: "Purchases" });
  await expect(heading).toBeFocused(); // keyboard and screen reader move with the page
  await page.goBack();
  await expect(heading).toBeHidden();
});

test("the skip link leads to the content", async ({ page, browserName }) => {
  test.skip(browserName === "webkit", "Safari moves to links with Option+Tab only");
  await openSignedIn(page, "/");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#content")).toBeFocused();
});

test("addresses from before the move", async ({ page }) => {
  await openSignedIn(page, "/storage?location=Blue%20Binder");
  await expect(page).toHaveURL(/\/storage\/Blue%20Binder$/);
  await page.goto("/collection");
  await expect(page).toHaveURL(/\/cards$/);
  await page.goto("/decks?deck=Blue-Eyes.ydk&group=Demo");
  await expect(page).toHaveURL(/\/decks\/Demo\/Blue-Eyes$/);
});

test("an unknown address and a page that fails keep the menu", async ({ page }) => {
  await openSignedIn(page, "/nothing/here");
  await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
  await page.getByRole("link", { name: "Go to Home" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Home" })).toBeVisible();

  await page.route("**/assets/DecksPage-*.js", (route) => route.fulfill({ status: 404, body: "" }));
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "This page could not be loaded" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Reload the page" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main" }).filter({ visible: true })).toHaveCount(1);
});

test("a history that cannot be written is reported on every page", async ({ page }) => {
  await page.route("**/api/v1/history/status", (route) => route.fulfill({ json: { healthy: false, pending: 3, failures: 3, storage: {} } }));
  await openSignedIn(page, "/cards");
  await expect(page.getByRole("alert").filter({ hasText: /./ })).toContainText("3 history entries are waiting to be written");
});

test("a phone lying down gets the menu at the side", async ({ page }) => {
  await openSignedIn(page, "/cards");
  await page.setViewportSize({ width: 667, height: 375 });
  await expect(page.locator(".side")).toBeVisible();
  await expect(page.locator(".tabbar")).toBeHidden();
  await page.setViewportSize({ width: 390, height: 430 }); // upright with the keyboard open
  await expect(page.locator(".tabbar")).toBeVisible();
});

test("components: long names, touch targets, access", async ({ page }) => {
  await openSignedIn(page, "/dev/components");
  await expectNoSidewaysScroll(page);
  if (isPhone(page)) {
    const small = await page.evaluate(() =>
      [...document.querySelectorAll("a, button, .check, .switch, .input")]
        .filter((element) => element.checkVisibility() && !element.classList.contains("skip"))
        // The link of a row covers the row; a tick box in a tile belongs to the whole tile.
        .filter((element) => (element.closest(".row:has(.row-link), .tile-open") ?? element).getBoundingClientRect().height < 44)
        .map((element) => element.outerHTML.slice(0, 100)),
    );
    expect(small).toEqual([]);
  }
  await expectAccessible(page);
});

test("access: sign-in, a page, More", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("h1")).toBeVisible();
  await expectAccessible(page);
  for (const address of ["/cards", "/more"]) {
    await openSignedIn(page, address);
    await expectAccessible(page);
    await expectNoSidewaysScroll(page);
  }
});

test("on a phone the title stands once, in the bar, and a page below the menu has a way back", async ({ page }) => {
  test.skip(!isPhone(page), "Only there the bar has the title");
  await openSignedIn(page, "/decks");
  const title = page.locator(".top-title");
  await expect(title).toHaveText("Decks");
  const heading = page.getByRole("heading", { level: 1 });
  await expect.poll(async () => (await heading.boundingBox())?.width).toBeLessThan(2);
  await expect(page.locator(".subtabs").filter({ visible: true })).toHaveCount(1); // beside it the chooser, if there are several collections

  await page.goto("/decks/Demo");
  await expect(page.locator(".subtabs, .chooser").filter({ visible: true })).toHaveCount(0);
  await expect(title).toHaveText(await heading.innerText());
  await page.getByRole("button", { name: "Back to All decks", exact: true }).click(); // nothing before it: to its list
  await expect(page).toHaveURL(/\/decks$/);
  await expect(heading).toBeFocused();

  await page.goto("/cards/1001"); // the picture comes first, so its name stands below it too
  await expect.poll(async () => (await heading.boundingBox())?.width).toBeGreaterThan(50);
});

test("an old bookmark of a storage opens its collection, storage and place", async ({ page }) => {
  const other = await makeCollection(page, "Bookmarked");
  const last = await ownCollection(page, "Opened last");
  await page.route("**/api/v1/collections", (route) => route.fulfill({ json: { collections: [last, other] } }));
  await openSignedIn(page, `/storage?location=Blue%20Binder&position=P3-S5&collection=${encodeURIComponent(other)}`);
  await expect(page).toHaveURL(/\/storage\/Blue%20Binder\?at=P3-S5$/);
  await page.goto("/cards");
  await expect(page.getByRole("button", { name: `Collection: ${other.replace(".json", "")}` })).toBeVisible();
});
