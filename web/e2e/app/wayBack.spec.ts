import { expect, type Page } from "@playwright/test";

import { ownDecks } from "../decks/decks";
import { line, ownName, record } from "../money/helpers";
import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn, ownCollection } from "./helpers";

/**
 * A card, a deck and every other page below one of the menu name the page somebody came from. One press leads there, to
 * the same place, whatever was done meanwhile.
 */
const WIZARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common" };
const back = (page: Page, title: string | RegExp) => page.getByRole(isPhone(page) ? "button" : "link", { name: typeof title === "string" ? `Back to ${title}` : title, exact: true });
const scrolled = (page: Page) => page.evaluate(() => window.scrollY);
const tiles = (page: Page) => page.locator("#content .wall:not(.wall--measure) .tile");

/** Scrolls until a card stands in the middle, as somebody would, and presses it. Says which one, and where the page stood. */
async function pressOneInView(page: Page): Promise<{ href: string; place: number }> {
  await expect(tiles(page).first()).toBeVisible();
  // In a long list the rows at this place come after the scroll, on a slow machine seconds after. The rows from before
  // are "visible" too, and one of those would be gone when it is pressed.
  await expect.poll(() => tiles(page).evaluateAll((all) => all.some((tile) => {
    const { top, bottom } = tile.getBoundingClientRect();
    return top < window.innerHeight && bottom > window.innerHeight / 2;
  }))).toBe(true);
  const href = await tiles(page).evaluateAll((all) => {
    const middle = window.innerHeight / 2;
    const away = (tile: Element) => Math.abs(tile.getBoundingClientRect().top + tile.getBoundingClientRect().height / 2 - middle);
    const one = all.reduce((best, tile) => (away(tile) < away(best) ? tile : best));
    one.scrollIntoView({ block: "center", behavior: "instant" });
    return one.querySelector("a.tile-open")?.getAttribute("href") ?? "";
  });
  expect(href).not.toBe("");
  const card = page.locator(`#content a.tile-open[href="${href}"]`).first();
  await card.click({ trial: true }); // it stands still, and nothing needs to be scrolled for the press
  const place = await scrolled(page);
  await card.click();
  await expect(page).toHaveURL(/\/cards\/\d+/);
  await expect(page.locator("#content h1")).toBeVisible();
  return { href, place };
}

async function addOneCopy(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Add copy" }).click();
  const window = page.getByRole("dialog", { name: "Add copy" });
  await window.getByRole("button", { name: /^Add/ }).last().click();
  await expect(window).toBeHidden();
}

test("from a set to a card, copies added, another printing: one press leads back to the same place in the set", async ({ page }) => {
  test.slow(); // WebKit on a busy machine needs seconds for each picture of a wall
  await ownCollection(page, "Way of a set", [WIZARD]);
  await openSignedIn(page, "/sets");
  await page.locator("#content a[href^='/sets/']").first().click();
  await expect(page.getByRole("searchbox", { name: "Search this set" })).toBeVisible();
  const set = (await page.locator("#content h1").textContent())!;
  const first = tiles(page).first().locator("a.tile-open");
  const firstByCode = (await first.getAttribute("href"))!;
  await page.getByRole("button", { name: "Sort: Set code" }).click();
  await page.getByRole("menu").getByText("Name", { exact: true }).click();
  await expect(page).toHaveURL(/sort=name/);
  await expect(first).not.toHaveAttribute("href", firstByCode); // the wall itself may follow later than the address
  await expect(tiles(page).nth(5)).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 700));
  await expect.poll(() => scrolled(page)).toBeGreaterThan(300);
  const address = page.url();
  const { href, place } = await pressOneInView(page);

  const way = back(page, set);
  await expect(way).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await addOneCopy(page);
  await addOneCopy(page);
  await page.getByRole("tab", { name: /^Printings/ }).click();
  await page.getByRole("tab", { name: /^My copies/ }).click();
  await way.click();
  await expect(page).toHaveURL(address);
  await expect(page.locator(`#content a[href="${href}"]`).first()).toBeInViewport();
  expect(Math.abs((await scrolled(page)) - place)).toBeLessThan(5);
  await expect(tiles(page).filter({ has: page.locator(`a[href="${href}"]`) })).toContainText("2 copies");
  await expect(back(page, "Sets")).toBeVisible();
  await back(page, "Sets").click();
  await expect(page).toHaveURL(/\/sets$/);
});

test("from the collection with many cards: the same place, search and choice are there at once", async ({ page }) => {
  test.slow();
  await ownCollection(page, "Way of cards", [WIZARD]);
  await openSignedIn(page, "/cards?owned=all&view=printings");
  await expect(tiles(page).first()).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 20_000));
  await expect.poll(() => scrolled(page)).toBeGreaterThan(15_000);
  const address = page.url();
  const { href, place } = await pressOneInView(page);
  await addOneCopy(page);
  const way = back(page, "Collection");
  // Every picture of the way back: the place is right in the first one that shows the list.
  await page.evaluate(() => {
    const seen: number[] = [];
    Object.assign(window, { seenPlaces: seen });
    const look = () => {
      if (document.querySelector("#content .cards-bar")) seen.push(window.scrollY);
      if (seen.length < 20) requestAnimationFrame(look);
    };
    requestAnimationFrame(look);
  });
  await way.click();
  await expect(page).toHaveURL(address);
  await expect(page.locator(`#content a[href="${href}"]`).first()).toBeInViewport();
  await expect.poll(() => page.evaluate(() => (window as unknown as { seenPlaces: number[] }).seenPlaces.length), { timeout: 60_000 }).toBe(20); // WebKit on a busy computer may draw one a second
  const places = await page.evaluate(() => (window as unknown as { seenPlaces: number[] }).seenPlaces);
  expect(Math.max(...places.map((one) => Math.abs(one - place)))).toBeLessThan(5);
  await expect(tiles(page).filter({ has: page.locator(`a[href="${href}"]`) })).toContainText("1 copy");
});

test("the name stays after a reload; from a link alone it is the list the page belongs to; the browser's back still works", async ({ page }) => {
  const file = await ownCollection(page, "Way of links", [{ ...WIZARD, storage_location: "Blue" }], ["Blue"]);
  await openSignedIn(page, "/cards/1024");
  await expect(back(page, "Collection")).toBeVisible();
  await back(page, "Collection").click();
  await expect(page).toHaveURL(/\/cards$/);

  await page.goto("/storage/Blue");
  await page.locator("#content a[href^='/cards/1024']").first().click();
  await expect(back(page, "Blue")).toBeVisible();
  await page.reload();
  await expect(back(page, "Blue")).toBeVisible();
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", quantity: 1, ...WIZARD }] });
  await back(page, "Blue").click();
  await expect(page).toHaveURL(/\/storage\/Blue$/);
  await page.goForward();
  await expect(page).toHaveURL(/\/cards\/1024/);
  await page.goBack();
  await expect(page).toHaveURL(/\/storage\/Blue$/);
});

test("a window closed with the browser's back does not make the page forget where it came from", async ({ page }) => {
  await ownCollection(page, "Way of a window", [WIZARD]);
  await openSignedIn(page, "/sets/DS18");
  await expect(tiles(page).first()).toBeVisible();
  const set = (await page.locator("#content h1").textContent())!;
  await tiles(page).first().locator(".tile-open").click();
  for (let time = 0; time < 2; time++) {
    await page.getByRole("button", { name: "Add copy" }).click();
    const window = page.getByRole("dialog", { name: "Add copy" });
    await expect(window).toBeVisible();
    await page.goBack();
    await expect(window).toBeHidden();
    await expect(page).toHaveURL(/\/cards\/\d+/);
    await expect(back(page, set)).toBeVisible();
  }
  await page.getByRole("tab", { name: /^Card text/ }).click();
  await back(page, set).click();
  await expect(page).toHaveURL(/\/sets\/DS18$/);
});

test("a deck, the history and a purchase are named and found again too", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"]);
  const seller = ownName("Way of a purchase");
  const id = await record(page, { type: "buy", counterparty: seller, lines: [line(24, 1, "2.00")] });
  const thereAndBack = async (address: string, title: string | RegExp, part = "[role=dialog]") => {
    await page.locator(`${part} a[href^='/cards/']`).filter({ visible: true }).first().click();
    await expect(page).toHaveURL(/\/cards\/\d+/);
    await back(page, title).click();
    await expect(page).toHaveURL(new RegExp(`${address}$`));
  };

  await openSignedIn(page, `/decks/${encodeURIComponent(folder)}/Lantern`);
  await page.locator("#content .decks-stack-open").first().click();
  await thereAndBack("/Lantern", "Lantern");

  await page.goto("/history");
  await page.getByRole("region", { name: /^Today/ }).getByRole("button", { name: /^Added 2/ }).first().click();
  await thereAndBack("/history", "History");

  await page.goto(`/money/purchases/${id}`);
  await expect(page.locator("#content h1")).toContainText(seller);
  await thereAndBack(`/money/purchases/${id}`, new RegExp(`^Back to .*${seller}`), "#content");
  await expect(back(page, "Purchases")).toBeVisible();
});

test("the plus on a card of a set, and Add cards for the set, lead back to it too; a filter set later moves nothing", async ({ page }) => {
  await ownCollection(page, "Way of the plus", [WIZARD]);
  await openSignedIn(page, "/sets/DS18");
  await expect(tiles(page).first()).toBeVisible(); // the heading has the name of the set by then
  const set = (await page.locator("#content h1").textContent())!;
  await tiles(page).filter({ hasText: "Not owned" }).first().getByRole("link", { name: /^Add / }).click();
  const window = page.getByRole("dialog", { name: "Add copy" });
  await window.getByRole("button", { name: /^Add/ }).last().click();
  await expect(window).toBeHidden();
  await back(page, set).click();
  await expect(page).toHaveURL(/\/sets\/DS18$/);

  await page.getByRole("link", { name: "Add cards" }).click();
  await expect(page).toHaveURL(/\/add\?/);
  await expect(back(page, set)).toBeVisible();
  await expectNoSidewaysScroll(page);
  await back(page, set).click();
  await expect(page).toHaveURL(/\/sets\/DS18$/);

  await page.goto("/cards"); // a page of the menu, opened for nothing
  await expect(tiles(page).first()).toBeVisible();
  await page.getByRole("searchbox", { name: "Search", exact: true }).fill("wizard");
  await expect(page).toHaveURL(/q=wizard/);
  await expect(page.getByRole(isPhone(page) ? "button" : "link", { name: /^Back to/ })).toHaveCount(0);
});

test("the keyboard reaches it, a long name is cut off, and the heading stands still", async ({ page, browserName }) => {
  test.skip(isPhone(page), "there the arrow in the bar does it");
  await ownCollection(page, "Way of keys", [WIZARD]);
  await openSignedIn(page, "/cards");
  await page.locator("#content .tile-open, #content .tile a").first().click();
  const way = back(page, "Collection");
  await expect(way).toBeVisible();
  const heading = page.locator("#content h1");
  const top = (await heading.boundingBox())!.y;
  const link = page.locator(".way-back a");
  await link.evaluate((element) => { element.lastElementChild!.textContent = "A very long name of a set that nobody could ever read in one go ".repeat(3); });
  expect((await link.boundingBox())!.width).toBeLessThanOrEqual(470);
  expect((await heading.boundingBox())!.y).toBe(top);
  await heading.focus();
  // The picture of the card and its buttons come first.
  for (let step = 0; step < 15 && !(await link.evaluate((one) => one === document.activeElement)); step++) await page.keyboard.press(browserName === "webkit" ? "Alt+Shift+Tab" : "Shift+Tab");
  await expect(link).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/cards$/);
});

test("a page of another visit in the same tab is not named, and the skip link is no step", async ({ page, browserName }) => {
  await ownCollection(page, "Way of visits", [WIZARD]);
  await openSignedIn(page, "/sets/DS18");
  await expect(tiles(page).first()).toBeVisible();
  const set = (await page.locator("#content h1").textContent())!;
  await tiles(page).first().locator(".tile-open").click();
  await expect(back(page, set)).toBeVisible();
  if (browserName !== "webkit") { // Safari moves to links with Option+Tab only
    const steps = await page.evaluate(() => window.history.length);
    await page.locator("a.skip").focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("#content")).toBeFocused();
    expect(await page.evaluate(() => window.history.length)).toBe(steps);
    expect(page.url()).not.toContain("#");
    await expect(back(page, set)).toBeVisible();
  }
  await page.goto("/history"); // typed into the same tab
  await expect(page.locator("#content h1")).toHaveText("History");
  await page.goBack();
  await expect(page).toHaveURL(/\/cards\/\d+/);
  await expect(page.locator("#content h1")).toBeVisible();
  await expect(page.getByRole(isPhone(page) ? "button" : "link", { name: /^Back to/ })).toBeVisible();
  await expect(back(page, "History")).toHaveCount(0);
  await page.goBack();
  await expect(page).toHaveURL(/\/sets\/DS18$/);
});
