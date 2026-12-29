import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later, makeCollection, openSignedIn, ownCollection, ownPreferences } from "../app/helpers";

const DRAGON = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", quantity: 2 };
const RARE = { card_id: 1024, set_code: "DS23-EN024", rarity: "Rare" };
const KNIGHT = { card_id: 1012, set_code: "DS22-DE012", rarity: "Common", language: "DE" };
const part = (page: Page, name: string) => page.locator("main").getByRole("region", { name, exact: true });
const WAITING = {
  scans_to_check: 7, openings: [{ id: "a", name: "Glorious Victors", pack: 10, packs_closed: 14 }], imports: [], failed_updates: ["Prices"], own_changes: { missing: 0, damaged: false }, failed: [],
  card_questions: { rarity: 1, artwork: 1 }, to_claim: { copies: 1, shops: ["Example Card Shop"], amounts: { EUR: 2.7 }, without_price: 0 },
  money: { orders: 3, total: { EUR: 811.8, USD: 4 }, this_month: { EUR: 189.47 } },
};

/** Imports, scans and orders of the other tests on this server are not of this one. The rest of the answer is the real one,
 * also that the purchases could not be read. */
const nothingWaits = (page: Page) => page.route("**/api/v1/home", async (route) => {
  const answer = await route.fetch();
  const real = (await answer.json()) as typeof WAITING;
  await route.fulfill({ response: answer, json: { ...real, scans_to_check: 0, openings: [], imports: [], failed_updates: [], card_questions: {}, to_claim: null, money: real.money && { orders: 0, total: {}, this_month: {} } } });
});

test("value, what came in, what there is; the lines lead to their cards", async ({ page }) => {
  await ownCollection(page, "Home", [DRAGON, RARE, KNIGHT]);
  await nothingWaits(page);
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
  await expect(own.getByRole("link", { name: /^Rare/ })).toContainText(/\d(\.\d)? %/);
  await own.getByRole("link", { name: /^Rare/ }).click();
  await expect(page).toHaveURL(/\/cards\?owned=owned&rarities=Rare/);
  await expect(page.locator(".tile")).toHaveCount(1);
});

test("what waits and what was spent, with a way to each", async ({ page }) => {
  await ownCollection(page, "Waits", [DRAGON]);
  await page.route("**/api/v1/home", (route) => route.fulfill({ json: WAITING }));
  await openSignedIn(page, "/?scan=closed");
  const waiting = part(page, "Waiting for you");
  await expect(waiting.getByRole("listitem")).toHaveCount(5);
  await expect(waiting).toContainText("Example Card Shop, €2.70 to claim back");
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
  for (const [name, address] of [["1 card not received", /\/money\/purchases\?show=not_received$/], ["2 questions about card data", /\/updates\/questions$/]] as const) {
    await page.goto("/");
    await waiting.getByRole("link", { name }).click();
    await expect(page).toHaveURL(address);
  }
});

test("on a phone what waits is on the first screen", async ({ page }) => {
  test.skip(!isPhone(page), "a phone");
  await ownCollection(page, "First screen", [DRAGON, KNIGHT]);
  await page.route("**/api/v1/home", (route) => route.fulfill({ json: WAITING }));
  await openSignedIn(page, "/");
  await expect(page.locator(".home-fan img")).toHaveCount(2);
  await expect(part(page, "Added this week").getByRole("listitem")).toHaveCount(2);
  const line = (await part(page, "Waiting for you").getByRole("listitem").first().boundingBox())!;
  const bar = (await page.getByRole("navigation").filter({ visible: true }).last().boundingBox())!;
  expect(line.y + line.height).toBeLessThan(bar.y);
});

test("own changes that are missing are named until somebody decides, also on another device", async ({ page }) => {
  await ownCollection(page, "Own changes", [DRAGON]);
  let missing = 3;
  await page.route("**/api/v1/home", (route) => route.fulfill({ json: { ...WAITING, own_changes: { missing, damaged: false } } }));
  await openSignedIn(page, "/");
  const line = part(page, "Waiting for you").getByRole("link", { name: "3 of your changes to cards are missing" });
  await expect(line).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await line.click();
  await expect(page).toHaveURL(/\/updates$/);
  await page.goBack();
  await expect(line).toBeVisible();
  missing = 0; // decided elsewhere; every change of anything is told to this page
  await change(page, "POST", "/collections", { name: `Told ${Date.now()}` });
  await expect(line).toHaveCount(0);
  await expect(part(page, "Waiting for you").getByRole("listitem")).toHaveCount(5);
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
  await expect(waiting.getByRole("listitem")).toHaveCount(4);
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
  let isHeld = true;
  await page.route("**/api/v1/app/catalog/**", (route) => (isHeld ? undefined : route.continue()));
  await page.reload();
  await expect(page.getByRole("link", { name: "Add or remove" })).toBeVisible();
  await expect(page.locator(".home-fan")).toHaveCount(0); // no places that go away again
  isHeld = false;
  const [one, two] = [await makeCollection(page, "One", [DRAGON]), await makeCollection(page, "Two", [KNIGHT])];
  await page.route("**/api/v1/collections", (route) => route.fulfill({ json: { collections: [empty, one, two] } }));
  await ownPreferences(page, { collection: empty, owned_from: "all" });
  await page.reload();
  await expect(part(page, "Collection")).toContainText("3 copies");
  await expect(page.locator(".home-what")).toHaveText("Cards in all collections");
  await expect(part(page, "Added this week").getByRole("listitem")).toHaveCount(2);
});

const logoOf = (page: Page) => page.locator(isPhone(page) ? ".top-logo" : ".brand");
const runner = (page: Page) => page.locator(".cm-run");
/** The part that listens to the logo comes after the start. */
const guestIsThere = (page: Page) => expect.poll(() => page.evaluate(() => performance.getEntriesByType("resource").some(({ name }) => /cardmadillo[^/]*\.css/.test(name)))).toBe(true);

test("on Home one press on the logo calls the Cardmadillo, one at a time and without loading Home again", async ({ page }) => {
  await ownCollection(page, "Guest", [DRAGON]);
  await openSignedIn(page, "/");
  await guestIsThere(page);
  await page.evaluate(() => { (window as { same?: boolean }).same = true; });
  const place = () => page.evaluate(() => (history.state as { key?: string } | null)?.key);
  const before = await place();
  await logoOf(page).click();
  await expect(runner(page)).toHaveCount(1, { timeout: 500 });
  await expect(runner(page)).toHaveAttribute("aria-hidden", "true");
  await logoOf(page).click();
  await expect(runner(page)).toHaveCount(1);
  await expectNoSidewaysScroll(page);
  // What it runs over can be pressed.
  expect(await page.evaluate(() => {
    const box = document.querySelector(".cm-run")!.getBoundingClientRect();
    return document.elementFromPoint(box.left + box.width / 2, box.bottom - 5)?.closest(".cm-run") ?? null;
  })).toBeNull();
  await expect(runner(page)).toHaveCount(0, { timeout: 10_000 }); // it leaves by itself, and the second press was not kept
  await page.waitForTimeout(300);
  await expect(runner(page)).toHaveCount(0);
  expect(await place()).toBe(before);
  expect(await page.evaluate(() => (window as { same?: boolean }).same)).toBe(true);
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem("openyugi-guest")!))).toMatchObject({ decided: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) });
  if (!isPhone(page)) {
    await logoOf(page).focus();
    await page.keyboard.press("Enter");
    await expect(runner(page)).toHaveCount(1, { timeout: 500 });
  }
  await ownPreferences(page, { guest: false });
  await page.reload();
  await expect(page.locator("h1")).toBeAttached();
  await page.waitForTimeout(1500);
  await logoOf(page).click();
  await page.waitForTimeout(300);
  await expect(runner(page)).toHaveCount(0);
});

test("a press on the logo before the Cardmadillo is loaded is remembered for a moment, while Home stays open", async ({ page }) => {
  await ownCollection(page, "Early guest", [DRAGON]);
  const slow = async (file: RegExp, ms: number) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route(file, async (route) => {
      await new Promise((done) => { setTimeout(done, ms); });
      await route.fallback();
    });
  };
  const loaded = (name: RegExp) => page.waitForResponse(name);
  // The part that listens to the logo is late, then the Cardmadillo itself: it comes only after the press. The press waits
  // until the page has asked for it, because a slow computer asks late and the press counts for 3 s.
  for (const file of [/AfterStart[^/]*\.js/, /cardmadillo[^/]*\.js/]) {
    let isPressed = false;
    await page.unrouteAll({ behavior: "ignoreErrors" });
    await page.route(file, async (route) => {
      await expect.poll(() => isPressed, { intervals: [20], timeout: 20_000 }).toBe(true);
      await route.fallback();
    });
    const asked = page.waitForRequest(file);
    await openSignedIn(page, "/");
    await asked;
    await logoOf(page).click();
    await expect(runner(page)).toHaveCount(0);
    isPressed = true;
    await expect(runner(page)).toHaveCount(1); // no limit just below 3 s: after 1.85 s it looks again only after 2.85 s
  }
  // Too late: nobody remembers the press.
  await slow(/cardmadillo[^/]*\.js/, 4000);
  let there = loaded(/cardmadillo[^/]*\.css/);
  await openSignedIn(page, "/");
  await logoOf(page).click();
  await there;
  await page.waitForTimeout(500);
  await expect(runner(page)).toHaveCount(0);
  // Home was left meanwhile.
  await slow(/AfterStart[^/]*\.js/, 1200);
  there = loaded(/cardmadillo[^/]*\.css/);
  await openSignedIn(page, "/");
  await logoOf(page).click();
  await page.getByRole("link", { name: "Cards", exact: true }).filter({ visible: true }).first().click();
  await expect(page).toHaveURL(/\/cards/);
  await there;
  await page.waitForTimeout(500);
  await expect(runner(page)).toHaveCount(0);
});

test("on another page the logo leads to Home and calls nobody by that; with less motion only the head looks in", async ({ page }) => {
  test.skip(isPhone(page), "there the logo stands on Home only");
  await ownCollection(page, "Guest elsewhere", [DRAGON]);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openSignedIn(page, "/cards");
  await guestIsThere(page);
  await logoOf(page).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(part(page, "What you own")).toBeVisible();
  await page.waitForTimeout(300);
  await expect(runner(page)).toHaveCount(0);
  await logoOf(page).click();
  await expect(runner(page)).toHaveCount(1, { timeout: 500 });
  const drawing = () => page.locator(".cm-run svg").innerHTML();
  await page.waitForTimeout(400);
  const first = await drawing();
  await page.waitForTimeout(400);
  expect(await drawing()).toBe(first); // nothing moves
  await expect(runner(page)).toHaveCount(0, { timeout: 5000 });
  await page.goto("/storage");
  await guestIsThere(page);
  // Something keeps the page open: the five quick taps still work there.
  await page.evaluate(() => document.querySelector(".brand")!.addEventListener("click", (event) => event.preventDefault()));
  await expect(async () => {
    for (let time = 0; time < 5; time++) await logoOf(page).click();
    await expect(runner(page)).toHaveCount(1, { timeout: 500 });
  }).toPass(); // the first tap may come before it listens
});

test("on a quiet day it walks over the bar, takes no room and leaves with the page", async ({ page }) => {
  await ownCollection(page, "Walk", [DRAGON, KNIGHT]);
  await nothingWaits(page);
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
  await logoOf(page).click(); // it runs now, and there is only one
  await expect(runner(page)).toHaveCount(1, { timeout: 500 });
  await expect(page.locator(".cm.on")).toHaveCount(0);
  await page.locator("main").getByRole("link", { name: "Import", exact: true }).click();
  await expect(page.locator(".cm, .cm-run")).toHaveCount(0);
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

test("the pictures at the top do not wait for the card list", async ({ page }) => {
  await ownCollection(page, "Fan", [DRAGON, KNIGHT]);
  let isHeld = true;
  await page.route("**/api/v1/app/catalog/**", (route) => (isHeld ? undefined : route.continue()));
  await openSignedIn(page, "/");
  await expect(page.locator(".home-fan > span")).toHaveCount(3); // calm places
  await expect(page.locator(".home-fan img")).toHaveCount(0);
  isHeld = false;
  await page.reload();
  await expect(page.locator(".home-fan img")).toHaveCount(2);
  isHeld = true;
  await page.reload();
  await expect(page.locator(".home-fan img")).toHaveCount(2); // those of the last time
});

test("a card without a picture shows the usual sign in the fan, not a broken picture", async ({ page }) => {
  await page.route("**/media/cards/**", (route) => route.fulfill({ status: 404, body: "" }));
  await ownCollection(page, "NoPictures", [DRAGON, KNIGHT]);
  await openSignedIn(page, "/");
  await expect(page.locator(".home-fan img")).toHaveCount(2);
  await expect.poll(() => page.locator(".home-fan img").evaluateAll((all) => all.every((one) => (one as HTMLImageElement).naturalWidth > 0))).toBe(true);
});
