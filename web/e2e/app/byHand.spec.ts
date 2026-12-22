import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, openSignedIn, ownPreferences, signIn } from "./helpers";

declare const Buffer: { from: (text: string) => never }; // no Node types are installed
declare const process: { env: Record<string, string | undefined> };

test.describe.configure({ mode: "serial" }); // one import of prices at a time

const PAGE = "/updates";
const byHand = (page: Page) => page.getByText("Do it by hand").click();
const IMPORTS = "**/api/v1/prices/imports";
let number = 0;

/** Each time another price, so that it is news for the server that all tests share. */
function guide(...more: object[]) {
  const row = { name: "Ashen Guardian 200", set_code: "DS18-EN200", rarity: "Super Rare", trend: 5 + ((Date.now() % 100_000) + number++) / 100 };
  return { mimeType: "application/json", buffer: Buffer.from(JSON.stringify({ createdAt: "2026-12-01T01:00:00+0100", priceGuides: [row, ...more] })) };
}

async function openWindow(page: Page) {
  await openSignedIn(page, PAGE);
  await byHand(page);
  await page.getByRole("button", { name: "Import prices" }).click();
  const window = page.getByRole("dialog", { name: "Import prices" });
  await expect(window).toBeVisible();
  return window;
}

const imports = async (page: Page): Promise<{ name: string; undone_at: string | null }[]> => (await page.request.get("/api/v1/prices/imports")).json();

test("prices from a file, what was left out, and the way back", async ({ page }) => {
  const window = await openWindow(page);
  await window.getByRole("button", { name: "Import", exact: true }).click();
  await expect(window.getByRole("alert").filter({ hasText: "Choose a file first" })).toBeVisible();
  const name = `guide-${Date.now()}.json`;
  await window.getByLabel("Choose files").setInputFiles({ name, ...guide({ name: "Nobody", set_code: "XXX-EN009", rarity: "Common", trend: 2 }) });
  await expect(window.getByRole("button", { name: `Remove ${name}` })).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/import.png` });
  await window.getByRole("button", { name: "Import", exact: true }).click();
  const result = page.locator(".dialog, .sheet").filter({ hasText: "1 price saved" }); // the message has the same name
  await expect(result.getByText("Nobody")).toBeVisible();
  await expect(result.getByText("1 left out")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/left.png` });
  await result.getByRole("button", { name: "Done" }).click();
  await expect(result).toBeHidden();
  await page.getByText("Last imports").first().click();
  const row = page.getByRole("listitem").filter({ hasText: name });
  await row.getByRole("button", { name: "Undo" }).click();
  await expect(row.getByText("Undone")).toBeVisible();
  expect((await imports(page)).find((one) => one.name === name)?.undone_at).toBeTruthy();
  await expectAccessible(page, "main");
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/hand.png`, fullPage: true });
  await expectNoSidewaysScroll(page);
});

test("on a slow line one press is one import; Undo stands in the message", async ({ page }) => {
  const window = await openWindow(page);
  let sent = 0;
  await page.route(IMPORTS, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    sent += 1;
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return route.continue();
  });
  const name = `slow-${Date.now()}.json`;
  await window.getByLabel("Choose files").setInputFiles({ name, ...guide() });
  const press = window.getByRole("button", { name: "Import", exact: true });
  await press.click();
  await press.click();
  await expect(press).toHaveAttribute("aria-busy", "true");
  await expect(window).toBeHidden();
  expect(sent).toBe(1);
  await page.getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(page.locator(".toast-text").filter({ hasText: "Undone" })).toBeVisible();
  expect((await imports(page)).find((one) => one.name === name)?.undone_at).toBeTruthy();
});

test("a lost answer: the same import is not made twice", async ({ page }) => {
  const window = await openWindow(page);
  let isLost = false;
  await page.route(IMPORTS, async (route) => {
    if (route.request().method() !== "POST" || isLost) return route.fallback();
    isLost = true;
    await route.fetch();
    return route.abort("connectionreset");
  });
  const name = `lost-${Date.now()}.json`;
  await window.getByLabel("Choose files").setInputFiles({ name, ...guide() });
  await window.getByRole("button", { name: "Import", exact: true }).click();
  await window.getByRole("button", { name: "Try again" }).click();
  await expect(window).toBeHidden();
  await expect(page.getByText("1 price saved").first()).toBeVisible(); // not "there already"
  expect((await imports(page)).filter((one) => one.name === name)).toHaveLength(1);
});

const table = (name: string, text: string) => ({ name, mimeType: "text/csv", buffer: Buffer.from(text) });
const fileText = (price: string, more = "") => `Name,Set Code,Rarity,Price${more && ",Date"}\nAshen Guardian 200,DS18-EN200,Super Rare,${price}${more && `,${more}`}\n`;
const nextPrice = () => (5 + ((Date.now() % 100_000) + number++) / 100).toFixed(2);

test("prices without a currency are asked about; dollars never become euros", async ({ page }) => {
  const window = await openWindow(page);
  const press = window.getByRole("button", { name: "Import", exact: true });
  await window.getByLabel("Choose files").setInputFiles(table("dollars.csv", fileText(`$${nextPrice()}`)));
  await press.click();
  await expect(window.getByText(/In US dollars, not in euros/)).toBeVisible();
  await window.getByRole("button", { name: "Remove dollars.csv" }).click();
  await window.getByLabel("Choose files").setInputFiles(table("plain.csv", fileText(nextPrice())));
  await press.click();
  await expect(window.getByText("Its columns: Name, Set Code, Rarity, Price.")).toBeVisible();
  const euros = window.getByRole("button", { name: "They are euros" });
  await expect(euros).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/currency.png` });
  await euros.click();
  await expect(window).toBeHidden();
  await expect(page.getByText("1 price saved").first()).toBeVisible();
});

test("a date that can be read in two ways is asked, and nothing saved is not called there already", async ({ page }) => {
  const window = await openWindow(page);
  const press = window.getByRole("button", { name: "Import", exact: true });
  await window.getByLabel("Choose files").setInputFiles(table("day.csv", fileText(`${nextPrice()} EUR`, "12/01/2026")));
  await press.click();
  await expect(window.getByText(/not clear which day .12\/01\/2026./)).toBeVisible();
  await window.getByRole("button", { name: "Remove day.csv" }).click();
  await window.getByLabel("Choose files").setInputFiles(table("late.csv", fileText(`${nextPrice()} EUR`, "2999-01-01")));
  await press.click();
  await expect(page.getByText("Its day is in the future").first()).toBeVisible();
  await expect(page.getByText("0 prices saved")).toBeVisible();
  await expect(page.getByText("These prices were there already")).toHaveCount(0);
});

test("linked Cardmarket pages are loaded with progress, and a refusal is said", async ({ page }) => {
  let job: object | undefined;
  await signIn(page);
  await page.route(`${IMPORTS}/pages`, (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: { pages: 12, failed: { count: job ? 1 : 0, pages: job ? [{ name: "Ashen Guardian 7", set_code: "DS18-EN007", rarity: "Common", reason: "The website answered with an error (404)." }] : [] }, loaded: { count: job ? 1 : 0, pages: job ? [{ name: "Azure Wizard 1", set_code: "DS18-EN001", rarity: "Common", reason: "2 new prices" }] : [] }, fresh: { count: 0, pages: [] } } });
    job = { id: "pages-1", kind: "price_pages", title: "Cardmarket pages", state: "failed", step: null, done: 1, total: 12, counts: { loaded: 1 }, can_cancel: true, error: "This site refuses programs.", started_at: null, ended_at: "2026-01-02T10:00:00+00:00" };
    return route.fulfill({ status: 202, json: job });
  });
  await page.route("**/api/v1/jobs", (route) => route.fulfill({ json: { jobs: job ? [job] : [] } }));
  await page.goto(PAGE);
  await byHand(page);
  await page.getByRole("button", { name: "Load 12 Cardmarket pages" }).click();
  await expect(page.getByText(/This site refuses programs/)).toBeVisible();
  await page.getByText(/^Each page/).click();
  await expect(page.getByRole("region", { name: "Loaded" })).toContainText("Azure Wizard 1");
  await expect(page.getByRole("region", { name: "Still fresh" })).toHaveCount(0);
  await expect(page.getByRole("listitem").filter({ hasText: "Ashen Guardian 7" })).toContainText("DS18-EN007, Common, The website answered with an error (404).");
});

test("an address: wrong, private, and refused by the site", async ({ page }) => {
  const window = await openWindow(page);
  await window.getByRole("radio", { name: "Address" }).check({ force: true });
  const field = window.getByRole("textbox", { name: "Address" });
  const press = window.getByRole("button", { name: "Import", exact: true });
  await field.fill("nonsense");
  await press.click();
  await expect(window.getByText("Enter an address that starts with https://")).toBeVisible();
  await field.fill("http://192.168.0.1/prices.json");
  await press.click();
  await expect(window.getByRole("alert").filter({ hasText: "Not saved" })).toBeVisible();
  await page.route(`${IMPORTS}/address`, (route) => route.fulfill({ status: 422, json: { detail: "This site refuses programs.", code: "site_refused" } }));
  await field.fill("https://prices.example/page");
  await press.click();
  await window.getByRole("button", { name: "Choose files" }).click();
  await expect(window.getByLabel("Choose files")).toBeAttached();
});

test("set pictures: started once, with progress and Stop", async ({ page }) => {
  let job = { id: "sets-1", kind: "set_pictures", title: "Set list and pictures", state: "running", step: null, done: 3, total: 40, counts: {} as Record<string, number>, can_cancel: true, error: null, ended_at: null as string | null };
  let isStarted = false;
  await signIn(page);
  await page.route("**/api/v1/jobs", (route) => route.fulfill({ json: { jobs: isStarted ? [job] : [] } }));
  await page.route("**/api/v1/images/sets", (route) => {
    expect(route.request().postDataJSON()).toEqual({ source: "ygoprodeck" });
    isStarted = true;
    return route.fulfill({ status: 202, json: job });
  });
  await page.route("**/api/v1/jobs/sets-1/cancel", (route) => {
    job = { ...job, state: "cancelled", counts: { loaded: 3, without: 1 }, ended_at: "2026-01-02T10:00:00+00:00" };
    return route.fulfill({ json: job });
  });
  await page.goto(PAGE);
  await byHand(page);
  const start = page.getByRole("region", { name: "Set pictures" }).getByRole("button", { name: "Download missing" });
  await start.click();
  await expect(page.getByText("3 of 40")).toBeVisible();
  await expect(start).toHaveAttribute("aria-busy", "true");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByText("3 new, 1 without a picture")).toBeVisible();
});

test("the sample collection opens when it is there", async ({ page }) => {
  await ownPreferences(page, {});
  await openSignedIn(page, "/dev/components?part=byHand");
  await page.getByRole("button", { name: "Create a sample collection" }).click();
  await expect(page).toHaveURL(/\/cards/);
  await expect(page.getByText(/Sample Collection.* created/).first()).toBeVisible();
  const { collections } = (await (await page.request.get("/api/v1/collections")).json()) as { collections: string[] };
  for (const file of collections.filter((one) => one.startsWith("Sample Collection"))) await change(page, "DELETE", `/collections/${encodeURIComponent(file)}`, undefined);
});
