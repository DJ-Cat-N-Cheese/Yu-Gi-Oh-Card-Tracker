import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, isPhone, openSignedIn } from "./helpers";

const NAME = "Find a card, set, deck or page";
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

test("a part of a page is found by its name and opens", async ({ page }) => {
  await openSignedIn(page, "/");
  let field = await openSearch(page);
  await field.fill("exchange");
  await page.getByRole("option", { name: "Updates, Exchange rates" }).click();
  await expect(page.getByRole("list", { name: "Exchange rates today" })).toBeVisible();
  await expect(page.locator("main summary", { hasText: "Exchange rates" })).toBeInViewport({ ratio: 1 });

  field = await openSearch(page);
  await field.fill("backup");
  await page.getByRole("option", { name: "Settings, Backup" }).click();
  await expect(page.locator("main").getByRole("heading", { name: "Backup", exact: true })).toBeVisible();
  await expect(page.locator("main").getByRole("button", { name: /Download/ }).or(page.locator("main").getByRole("link", { name: /Download/ })).first()).toBeVisible();
});

test("finds a deck by its name and its folder, with the keys and by hand", async ({ page }) => {
  const folder = `Quick ${test.info().project.name} ${Date.now()}`;
  await openSignedIn(page, "/");
  await change(page, "POST", "/deck-folders", { path: folder, color: "#5e86dc", description: "" });
  for (const name of ["Quillfeather Storm", "Second Quillfeather"]) await change(page, "POST", "/decks", { name, folder, main: [1001], extra: [], side: [] });
  let field = await openSearch(page);
  await field.fill(`${folder} quillf`);
  const options = page.getByRole("option");
  await expect(options).toHaveCount(2);
  await expect(page.getByRole("group", { name: "Decks" })).toContainText(folder);
  await expect(options.first()).toContainText("Quillfeather Storm");
  await expectAccessible(page);
  await field.press("ArrowDown");
  await field.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/decks/${encodeURIComponent(folder)}/Second%20Quillfeather$`));
  await expect(page.getByRole("dialog")).toBeHidden();
  field = await openSearch(page);
  await field.fill(`${folder} storm`);
  await options.first().click();
  await expect(page).toHaveURL(/\/Quillfeather%20Storm$/);
});

test("a deck with exactly the typed name comes before the cards, so Enter opens it", async ({ page }) => {
  const folder = `Exact ${test.info().project.name} ${Date.now()}`;
  await openSignedIn(page, "/");
  await change(page, "POST", "/deck-folders", { path: folder, color: "#5e86dc", description: "" });
  await change(page, "POST", "/decks", { name: "Wizard", folder, main: [1001], extra: [], side: [] });
  const field = await openSearch(page);
  const groups = page.locator(".search-group");
  await field.fill("wizar"); // not the whole name: cards first, as before
  await expect(groups.first()).toHaveText("Cards");
  await expect(groups).toContainText(["Cards", "Decks"]);
  await field.fill("wizard");
  await expect(groups).toContainText(["Decks", "Cards"]);
  await field.press("Enter");
  await expect(page).toHaveURL(/\/decks\/.*Wizard$/);
});

test("more decks than it shows are named, with a way to them, also in another script", async ({ page }) => {
  await openSignedIn(page, "/");
  const folder = `All ${test.info().project.name} ${Date.now()}`;
  await change(page, "POST", "/deck-folders", { path: folder, color: "#5e86dc", description: "" });
  const word = `青眼${Date.now()}`;
  const names = ["one", "two", "three", "four", "five"].map((number) => `${word} ${number}`);
  for (const name of names) await change(page, "POST", "/decks", { name, folder, main: [1001], extra: [], side: [] });
  await page.reload();
  const field = await openSearch(page);
  await field.fill(`${word} two`);
  await expect(page.getByRole("option", { name: `${word} two` })).toBeVisible();
  await expect(page.getByRole("option", { name: /^All/ })).toHaveCount(0);
  await field.fill(word);
  await expect(page.getByRole("option", { name: new RegExp(`^${word}`) })).toHaveCount(4);
  await page.getByRole("option", { name: "All 5 decks" }).click();
  await expect(page).toHaveURL(new RegExp(`/decks\\?q=${encodeURIComponent(word)}$`));
  await expect(page.getByText(`${word} two`, { exact: true })).toBeVisible();
});

test("without the decks it says so, and the rest is found", async ({ page }) => {
  await page.route("**/api/v1/decks", (route) => route.fulfill({ status: 500, json: { detail: "No." } }));
  await openSignedIn(page, "/");
  const field = await openSearch(page);
  await field.fill("azure knight");
  await expect(page.getByRole("option").first()).toContainText("Azure Knight");
  await expect(page.getByText("The decks could not be loaded.")).toBeVisible();
});

test("finds a page by what it is for and by its older name", async ({ page }) => {
  await openSignedIn(page, "/");
  const field = await openSearch(page);
  for (const [text, name] of [["csv", "Import"], ["audit", "History"], ["Bulk Add", "Add or remove"], ["by hand", "Add or remove"]] as const) {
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
  await expect(page.getByRole("option", { name: "Settings", exact: true })).toBeVisible();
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
