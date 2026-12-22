import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later, makeCollection, openSignedIn, ownCollection, ownPreferences } from "../app/helpers";

const DRAGON = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", quantity: 2 };
const RARE = { card_id: 1024, set_code: "DS23-EN024", rarity: "Rare" };
const KNIGHT = { card_id: 1012, set_code: "DS22-DE012", rarity: "Common", language: "DE" };
const part = (page: Page, name: string) => page.locator("main").getByRole("region", { name, exact: true });
const WAITING = {
  scans_to_check: 7, openings: [{ id: "a", name: "Glorious Victors", pack: 10, packs_closed: 14 }], imports: [], failed_updates: ["Prices"], failed: [],
  money: { orders: 3, total: { EUR: 811.8, USD: 4 }, this_month: { EUR: 189.47 } },
};

test("value, what came in, what there is; the lines lead to their cards", async ({ page }) => {
  await ownCollection(page, "Home", [DRAGON, RARE, KNIGHT]);
  await openSignedIn(page, "/");
  await expect(page.locator(".home-value")).toContainText("€");
  await expect(page.locator(".home-fan img")).toHaveCount(2);
  await expect.poll(() => page.locator(".home-fan img").evaluateAll((all) => all.every((one) => (one as HTMLImageElement).naturalWidth > 0))).toBe(true);
  await expect(part(page, "Collection")).toContainText("4 copies");
  await expect(part(page, "Added this week").getByRole("listitem")).toHaveCount(3);
  await expect(part(page, "Added this week").getByRole("link", { name: "All 4 copies" })).toBeVisible();
  await expect(part(page, "Waiting for you")).toContainText("Everything is done");
  await expect(part(page, "Money")).toContainText("No purchases yet");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  const own = part(page, "What you own");
  await own.getByRole("radio", { name: "Language" }).check();
  await expect(own.getByRole("group", { name: "Language" })).toContainText("German");
  await own.getByRole("radio", { name: "Rarity" }).check();
  await own.getByRole("link", { name: /^Rare/ }).click();
  await expect(page).toHaveURL(/\/cards\?owned=owned&rarities=Rare/);
  await expect(page.locator(".tile")).toHaveCount(1);
});

test("what waits and what was spent, with a way to each", async ({ page }) => {
  await ownCollection(page, "Waits", [DRAGON]);
  await page.route("**/api/v1/home", (route) => route.fulfill({ json: WAITING }));
  await openSignedIn(page, "/?scan=closed");
  const waiting = part(page, "Waiting for you");
  await expect(waiting.getByRole("listitem")).toHaveCount(3);
  await expect(waiting).toContainText("Glorious Victors, 14 packs still closed");
  await expect(part(page, "Money")).toContainText("€811.80 + $4.00");
  await expect(page.locator(".home-facts")).toContainText("€189.47 bought this month");
  await expect(page.getByText("The scan page was closed.")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.getByText("The scan page was closed.")).toHaveCount(0);
  await waiting.getByRole("link", { name: "7 scans to check" }).click();
  await expect(page).toHaveURL(/\/review$/);
});

test("on a slow line the page can be used at once, and a part that fails does not hide the rest", async ({ page }) => {
  await ownCollection(page, "Slow", [DRAGON]);
  const answer = later();
  let fails = true;
  await page.route("**/api/v1/home", async (route) => {
    await answer.promise;
    await (fails ? route.fulfill({ status: 500, json: {} }) : route.fulfill({ json: { ...WAITING, scans_to_check: null, failed: ["scans_to_check"] } }));
  });
  await openSignedIn(page, "/");
  await expect(page.locator(".home-value")).toContainText("€");
  await expect(page.locator("main").getByRole("link", { name: "Scan cards" })).toBeVisible();
  answer.resolve();
  const waiting = part(page, "Waiting for you");
  await expect(waiting).toContainText("could not be loaded");
  fails = false;
  await waiting.getByRole("button", { name: "Try again" }).click();
  await expect(waiting).toContainText("Not known at the moment: the scans to check.");
  await expect(waiting).not.toContainText("Everything is done");
  await expect(waiting.getByRole("listitem")).toHaveCount(2);
});

test("copies from another device show up, and go again when they are removed", async ({ page }) => {
  const file = await ownCollection(page, "Devices", [DRAGON]);
  await openSignedIn(page, "/");
  await expect(part(page, "Collection")).toContainText("2 copies");
  const path = `/collections/${encodeURIComponent(file)}/batch`;
  await change(page, "POST", path, { operations: [{ op: "add", quantity: 3, card_id: KNIGHT.card_id, set_code: KNIGHT.set_code, rarity: KNIGHT.rarity }] });
  await expect(part(page, "Collection")).toContainText("5 copies");
  await expect(part(page, "Added this week").getByRole("listitem")).toHaveCount(2);
  await expect(part(page, "Added this week").getByRole("link", { name: "All 5 copies" })).toBeVisible();
});

test("without cards it says how to begin; all collections count together", async ({ page }) => {
  const empty = await ownCollection(page, "Empty");
  await openSignedIn(page, "/");
  await expect(page.getByText("No cards yet")).toBeVisible();
  await expect(part(page, "What you own")).toHaveCount(0);
  await expectAccessible(page);
  const [one, two] = [await makeCollection(page, "One", [DRAGON]), await makeCollection(page, "Two", [KNIGHT])];
  await page.route("**/api/v1/collections", (route) => route.fulfill({ json: { collections: [empty, one, two] } }));
  await ownPreferences(page, { collection: empty, owned_from: "all" });
  await page.reload();
  await expect(part(page, "Collection")).toContainText("3 copies");
  await expect(page.locator(".home-what")).toHaveText("Cards in all collections");
  await expect(part(page, "Added this week").getByRole("listitem")).toHaveCount(2);
});

test("five quick taps on the logo call the Cardmadillo; one setting keeps it away", async ({ page }) => {
  await ownCollection(page, "Guest", [DRAGON]);
  await openSignedIn(page, "/");
  const logo = page.locator(isPhone(page) ? ".top-logo" : ".brand");
  const tap = async () => { for (let time = 0; time < 5; time++) await logo.click(); };
  await expect(async () => {
    await tap();
    await expect(page.locator(".cm-run")).toHaveCount(1, { timeout: 500 });
  }).toPass();
  await expect(page.locator(".cm-run")).toHaveAttribute("aria-hidden", "true");
  await expectNoSidewaysScroll(page);
  await expect(page.locator(".cm-run")).toHaveCount(0, { timeout: 10_000 }); // it leaves by itself
  await ownPreferences(page, { guest: false });
  await page.reload();
  await expect(page.locator("h1")).toBeAttached();
  await page.waitForTimeout(1500);
  await tap();
  await expect(page.locator(".cm-run")).toHaveCount(0);
});

test("on a quiet day it walks over the bar, takes no room and leaves with the page", async ({ page }) => {
  await ownCollection(page, "Walk", [DRAGON, KNIGHT]);
  await page.addInitScript(() => {
    localStorage.setItem("openyugi-guest", JSON.stringify({ since: "2026-01-01", marks: {} }));
    Math.random = () => 0.1;
  });
  await openSignedIn(page, "/");
  await expect(part(page, "What you own")).toBeVisible();
  await expect(part(page, "Waiting for you")).toContainText("Everything is done");
  await expect(part(page, "Added this week").getByRole("listitem")).toHaveCount(2);
  await expect(part(page, "Money")).toContainText("No purchases yet");
  await page.locator(".home-kinds").evaluate((bar) => bar.scrollIntoView({ block: "center" }));
  const before = await page.evaluate(() => document.documentElement.scrollHeight);
  await expect(page.locator(".cm.on")).toHaveCount(1, { timeout: 20_000 });
  expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(before);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.locator("main").getByRole("link", { name: "Import" }).click();
  await expect(page.locator(".cm")).toHaveCount(0);
});

test("what is only known as a price of the card stands beside the value and never in it", async ({ page }) => {
  const file = await ownCollection(page, "General", [DRAGON, { ...KNIGHT, storage_location: "Box" }], ["Box"]);
  await page.route("**/app/prices/*", async (route) => {
    const answer = await route.fetch();
    const prices = (await answer.json()) as { states: string[]; state: number[]; cents: (number | null)[] };
    await route.fulfill({ response: answer, json: { ...prices, states: [...prices.states, "card"], cents: prices.cents.map(() => 750), state: prices.state.map(() => prices.states.length) } });
  });
  await openSignedIn(page, "/");
  await expect(page.locator(".home-value")).toHaveText("No prices");
  await expect(page.locator(".home-facts")).toContainText("≈ €22.50 for 3 copies with only a card price");
  await expectNoSidewaysScroll(page);
  for (const address of ["/cards", "/storage", "/storage/Box"]) {
    await page.goto(address);
    await expect(page.locator(".figures"), `${address} of ${file}`).toContainText("No price");
    await expect(page.locator(".figures")).toContainText(address === "/storage/Box" ? "≈ €7.50 card price" : "≈ €22.50 card price");
    await expect(page.locator("main")).not.toContainText("€0.00");
    await expectNoSidewaysScroll(page);
    await expectAccessible(page);
    // "No price" is one line, and the arrow stays beside the first line of the figures.
    expect(await page.locator("main .total").evaluateAll((all) => all.every((one) => one.getClientRects().length === 1 && one.getBoundingClientRect().height < 40))).toBe(true);
    const more = page.locator(".figures-more");
    if (address === "/cards") expect(Math.abs((await more.boundingBox())!.y - (await page.locator(".figures").boundingBox())!.y)).toBeLessThan(12);
    await page.screenshot({ path: `test-results/look-general${address.replaceAll("/", "-")}-${test.info().project.name}.png` });
  }
});
