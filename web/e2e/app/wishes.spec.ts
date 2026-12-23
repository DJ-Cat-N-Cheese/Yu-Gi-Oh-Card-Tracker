import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, isPhone, later, makeCollection, openSignedIn, ownCollection, ownPreferences } from "./helpers";

const DRAGON = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", quantity: 2 };
const cards = (page: Page) => page.locator("#content").getByRole("link");

test("a tile opens its page and back, with Tab reaching Back and nothing of the list", async ({ page, browserName }) => {
  const errors: string[] = [];
  // WebKit reports it when a list measures itself once more in the next frame. Nothing is lost or seen.
  page.on("pageerror", ({ message }) => message.startsWith("ResizeObserver loop completed") || errors.push(message));
  await ownCollection(page, "Grows", [DRAGON]);
  await openSignedIn(page, "/cards");
  const tile = cards(page).first();
  const address = await tile.getAttribute("href");
  await tile.click();
  await expect(page.locator(".grown")).toBeVisible();
  await expect(page.locator(`#content a[href="${address}"]`)).toHaveCount(0); // the list is not under it
  if (isPhone(page)) {
    const back = page.getByRole("button", { name: "Back to Collection", exact: true });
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
  await expect(page).toHaveURL(/\/cards\/1024/); // before, it is the heading of the list
  const name = (await page.locator("#content h1").textContent())!;
  // What remembers it is loaded once the page is quiet, a moment after the first one of a visit.
  await expect.poll(() => page.evaluate(() => localStorage.getItem("openyugi-recent"))).toContain("1024");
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

test("a page that comes late does not take the focus from the search that was opened meanwhile", async ({ page }) => {
  const arrives = later();
  await page.route("**/assets/CardPage*", async (route) => {
    await arrives.promise;
    return route.continue();
  });
  await ownCollection(page, "Ahead", [DRAGON]);
  await openSignedIn(page, "/cards");
  await cards(page).first().click();
  await page.locator(".top").getByRole("button", { name: isPhone(page) ? "Search" : /Find a card/ }).click();
  const search = page.getByRole("combobox", { name: /Find a card/ });
  await search.fill("coll");
  arrives.resolve();
  await expect(page).toHaveURL(/\/cards\/1024/);
  await expect(page.locator("#content h1")).not.toHaveText("Collection");
  await page.keyboard.type("ection");
  await expect(search).toHaveValue("collection");
  await expect(search).toBeFocused();
});

test("all collections count together, and nothing can be changed there", async ({ page }) => {
  const first = await ownCollection(page, "Wishes", [DRAGON]);
  const second = await makeCollection(page, "Second", [{ ...DRAGON, quantity: 3 }]);
  await page.route("**/api/v1/collections", (route) => route.fulfill({ json: { collections: [first, second] } })); // not those of the other tests
  await openSignedIn(page, "/cards");
  await expect(page.locator(".tile .count")).toContainText("2");
  const chooser = page.locator(".chooser").getByRole("button");
  await chooser.click();
  await page.getByRole("menuitemcheckbox", { name: "All collections" }).click();
  await expect(chooser).toHaveAccessibleName("Collection: All collections");
  const tile = page.locator(".tile");
  await expect(tile.locator(".count")).toContainText("5");
  // The page of a card is about one collection again.
  await tile.getByRole("link").click();
  await expect(page.locator(".grown")).toBeVisible();
  if (!isPhone(page)) await expect(chooser).not.toHaveAccessibleName("Collection: All collections");
  // It says how many copies the others have, and leads there; the list goes on counting all.
  await page.getByRole("button", { name: `3 in ${second.replace(".json", "")}` }).click();
  await expect(page.getByRole("tab", { name: "My copies 3" })).toBeVisible();
  await page.goBack();
  await expect(tile.locator(".count")).toContainText("5");
  await chooser.click();
  await page.getByRole("menuitemcheckbox", { name: second.replace(".json", "") }).click();
  await expect(tile.locator(".count")).toContainText("3");
});

test("Ctrl+Z right after a press takes back this press, not an older change", async ({ page }) => {
  const other = { ...DRAGON, card_id: 1002, set_code: "DS12-EN002", rarity: "Super Rare", quantity: 5 };
  const file = await ownCollection(page, "Fast", [DRAGON, other]);
  const numbers = async () => {
    const answer = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}`)).json()) as { cards: { variants: { entries: { quantity: number }[] }[] }[] };
    return answer.cards.flatMap(({ variants }) => variants.flatMap(({ entries }) => entries.map(({ quantity }) => quantity))).toSorted();
  };
  const more = page.getByRole("list", { name: "My copies" }).getByRole("button", { name: "One more" });
  await openSignedIn(page, "/cards/1024");
  await more.click();
  await expect.poll(numbers).toEqual([3, 5]);
  await page.getByRole("link", { name: "Cards", exact: true }).first().click();
  await page.locator('main a[href^="/cards/1002"]').first().click();
  await more.click();
  await page.keyboard.press("ControlOrMeta+z");
  await expect(page.locator(".toast").filter({ hasText: "Undone" })).toBeVisible();
  expect(await numbers()).toEqual([3, 5]);
  await page.keyboard.press("ControlOrMeta+z"); // now the older one
  await expect.poll(numbers).toEqual([2, 5]);
});

test("without a connection a change says so at once and nothing is sent", async ({ page, context }) => {
  await ownCollection(page, "Wishes", [DRAGON]);
  await openSignedIn(page, "/cards/1024");
  const copies = page.getByRole("list", { name: "My copies" });
  const more = copies.getByRole("button", { name: "One more" });
  await expect(more).toBeVisible();
  // One request without an answer already says "Connection lost". Nothing more is sent once the question after it had none either.
  const asked = page.waitForEvent("requestfailed", (request) => request.url().endsWith("/api/v1/session"));
  await context.setOffline(true);
  await asked;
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

test("from all collections the page of a card opens with the one that has it, and Undo names it", async ({ page }) => {
  const other = { ...DRAGON, card_id: 1002 };
  const alpha = await ownCollection(page, "Alpha", [other]);
  const beta = await makeCollection(page, "Beta", [{ ...DRAGON, quantity: 5 }]);
  await page.route("**/api/v1/collections", (route) => route.fulfill({ json: { collections: [alpha, beta] } }));
  await openSignedIn(page, `/cards/${DRAGON.card_id}`);
  await expect(page.getByRole("tab", { name: "My copies 0" })).toBeAttached(); // opened by itself it is about the open one
  await page.goto("/cards");
  const chooser = page.locator(".chooser").getByRole("button");
  await chooser.click();
  await page.getByRole("menuitemcheckbox", { name: "All collections" }).click();
  await page.locator(".tile").filter({ has: page.locator(".count", { hasText: "5" }) }).getByRole("link").first().click();
  await expect(page.getByRole("tab", { name: "My copies 5" })).toBeVisible();
  const name = beta.replace(".json", "");
  await expect(page.locator(".card-where")).toContainText(`In ${name}`);
  const saved = page.waitForResponse((answer) => answer.request().method() !== "GET" && answer.url().includes(encodeURIComponent(beta)));
  await page.getByRole("list", { name: "My copies" }).getByRole("button", { name: "One less" }).click();
  await expect(page.getByRole("tab", { name: "My copies 4" })).toBeVisible();
  await saved;
  await page.goBack();
  await expect(page.locator(".tile .count", { hasText: "4" })).toBeVisible();
  await page.keyboard.press("ControlOrMeta+z");
  await expect(page.locator(".toast", { hasText: `Undone in ${name}` })).toBeVisible();
});

test("the window for a copy follows the page to the collection that has the card, and nothing is chosen by looking", async ({ page }) => {
  const alpha = await ownCollection(page, "Alpha", [{ ...DRAGON, card_id: 1002 }]);
  const beta = await makeCollection(page, "Beta", [{ ...DRAGON, quantity: 5 }]);
  await ownPreferences(page, { collection: alpha, owned_from: "all" });
  await page.route("**/api/v1/collections", (route) => route.fulfill({ json: { collections: [alpha, beta] } }));
  await page.route(`**/collections/${encodeURIComponent(beta)}/compact*`, async (route) => {
    await new Promise((done) => setTimeout(done, 2000));
    await route.continue().catch(() => undefined);
  });
  await openSignedIn(page, `/cards/${DRAGON.card_id}?code=DS18-EN024&rarity=Common`);
  await page.locator("main").getByRole("button", { name: "Add copy" }).first().click();
  const into = page.getByRole("dialog", { name: "Add copy" }).getByLabel("Collection");
  await expect(into).toHaveValue(alpha);
  await expect(into).toHaveValue(beta);
  await page.keyboard.press("Escape");
  const { collection } = (await page.evaluate(async () => (await fetch("/api/v1/preferences")).json())) as { collection: string };
  expect(collection).not.toBe(beta);
});
