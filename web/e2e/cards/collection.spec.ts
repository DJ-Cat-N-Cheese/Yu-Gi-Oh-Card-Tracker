import { expect, type Page, test } from "@playwright/test";

import { expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn, ownCollection, type TestCopy } from "../app/helpers";
import { addScan } from "../card/helpers";

// Card 1024 is "Azure Wizard 24": DS18-EN024 Common, DS23-EN024 Rare, DS12-EN024 Super Rare.
const WIZARD: TestCopy = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", language: "EN", condition: "Near Mint", first_edition: false };
const RARE: TestCopy = { ...WIZARD, set_code: "DS23-EN024", rarity: "Rare" };
const KNIGHT: TestCopy = { card_id: 1012, set_code: "DS22-DE012", rarity: "Common", language: "DE", condition: "Good", first_edition: true };
const tiles = (page: Page) => page.locator(".wall:not(.wall--measure) .tile");
const lines = (page: Page) => page.getByRole("list", { name: "Copies", exact: true }).getByRole("listitem");
const button = (page: Page, name: string) => page.locator("main").getByRole("button", { name, exact: true });
const choose = async (page: Page, menu: string, entry: string | RegExp) => {
  await button(page, menu).click();
  await page.getByRole("menu").getByText(entry).click();
  await expect(page.getByRole("menu")).toHaveCount(0);
};
const start = async (page: Page, name: string, copies: TestCopy[], storages: string[] = []) => {
  await ownCollection(page, name, copies, storages);
  await openSignedIn(page, "/cards");
};

test("as a list every kind of copy has a line with its place, and the choice stays", async ({ page }) => {
  await start(page, "List", [{ ...WIZARD, quantity: 2, storage_location: "Blue" }, { ...WIZARD, condition: "Played" }, KNIGHT], ["Blue"]);
  await expect(tiles(page)).toHaveCount(2);
  await choose(page, "What is shown", "List");
  await expect(lines(page)).toHaveCount(3);
  await expect(lines(page).filter({ hasText: "Blue" })).toContainText("2 copies");
  await expect(lines(page).filter({ hasText: "PL" })).toContainText("DS18-EN024");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await expect(page.locator("main .price-amount").first()).toBeVisible();
  await choose(page, "What is shown", "Prices and value");
  await expect(page.locator("main .price-amount")).toHaveCount(0);
  await expect(page.getByRole("list", { name: "Figures" })).toHaveText(/^4 copies/);
  await page.reload();
  await expect(lines(page)).toHaveCount(3);
  await expect(page.locator("main .price-amount")).toHaveCount(0);
  await lines(page).filter({ hasText: "Azure Knight 12" }).getByRole("link").first().click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Azure Knight 12");
});

test("own scans are on the tiles only if that was chosen, and only for exactly this printing", async ({ page }) => {
  await start(page, "Scans", [WIZARD, RARE]);
  const own = await addScan(page, { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", colour: "#a33" });
  const other = await addScan(page, { card_id: 1024, set_code: "DS12-EN024", rarity: "Super Rare", colour: "#3a3" });
  await page.reload();
  const common = tiles(page).filter({ hasText: "DS18-EN024" });
  await expect(common).toContainText(/\d+ scans? of your own copies/);
  await expect(page.locator("main img[src*='card-scans']")).toHaveCount(0);
  await choose(page, "What is shown", "My scans");
  await expect(common.locator(`img[src*="${own}"]`)).toHaveCount(1);
  await expect(tiles(page).filter({ hasText: "DS23-EN024" }).locator("img[src*='/media/cards/']")).toHaveCount(1);
  await expect(page.locator(`main img[src*="${other}"]`)).toHaveCount(0);
  await page.getByRole("radio", { name: "1 card", exact: true }).click({ force: true });
  await expect(tiles(page)).toHaveCount(1);
  await expect(page.locator("main img[src*='card-scans']")).toHaveCount(0); // a card as such is no printing
});

test("every filter is in one window, says what it does and goes away one by one", async ({ page }) => {
  await start(page, "Filters", [{ ...WIZARD, storage_location: "Blue" }, RARE, KNIGHT], ["Blue"]);
  await button(page, "More filters").click();
  const panel = page.getByRole("dialog", { name: "Filters" });
  await panel.getByText("My copies").click();
  await panel.getByRole("button", { name: "1st edition", exact: true }).click();
  await expect(panel.getByRole("button", { name: "Show 1 printing" })).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await panel.getByRole("button", { name: "Show 1 printing" }).click();
  await expect(tiles(page)).toHaveCount(1);
  await expect(page).toHaveURL(/first|edition/i);
  await button(page, "More filters").click();
  await panel.getByRole("button", { name: "Clear 1" }).click();
  await panel.getByRole("button", { name: "Show 3 printings" }).click();
  await expect(tiles(page)).toHaveCount(3);
});

test("the figures open into what they consist of, and a line leads to its cards", async ({ page }) => {
  await start(page, "Parts", [{ ...WIZARD, quantity: 3 }, RARE, KNIGHT]);
  await button(page, "What this consists of").click();
  const parts = page.getByRole("dialog", { name: "What this consists of" });
  await expect(parts.getByRole("button", { name: /Common 4 copies/ })).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await parts.getByRole("button", { name: /German 1 copy/ }).click();
  await expect(parts).toHaveCount(0);
  await expect(tiles(page)).toHaveCount(1);
});

test("several are moved to a new storage and removed, each with one Undo and without a question", async ({ page }) => {
  await start(page, "Several", [{ ...WIZARD, quantity: 2 }, RARE, KNIGHT], ["Blue"]);
  await choose(page, "More", "Select several");
  for (const name of ["DS18-EN024", "DS23-EN024"]) await tiles(page).filter({ hasText: name }).getByRole("checkbox").check();
  const bar = page.getByRole("group", { name: "Selection" });
  await expect(bar).toContainText("3 copies");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await bar.getByRole("button", { name: "Move", exact: true }).click();
  const move = page.getByRole("dialog", { name: "Move 3 copies to" });
  await move.getByRole("button", { name: "New storage" }).click();
  await move.getByRole("button", { name: "Create and move here" }).click();
  await expect(move.getByText("Enter a name")).toBeVisible();
  await move.getByLabel("Name").fill("Trade box");
  await move.getByRole("button", { name: "Create and move here" }).click();
  await expect(page.getByText("Moved 3 copies to Trade box").first()).toBeVisible();
  await expect(bar).toHaveCount(0);
  await choose(page, "What is shown", "List");
  await expect(lines(page).filter({ hasText: "Trade box" })).toHaveCount(2);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(lines(page).filter({ hasText: "Trade box" })).toHaveCount(0);

  await page.getByRole("button", { name: "Select all" }).first().click();
  await expect(bar).toContainText("4 copies");
  await bar.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByText("4 copies removed").first()).toBeVisible();
  await expect(lines(page)).toHaveCount(0);
  // The message before may still be there; the newest one is for this change.
  await page.locator(".toast").filter({ hasText: "4 copies removed" }).getByRole("button", { name: "Undo" }).click();
  await expect(lines(page)).toHaveCount(3);
});

test("what is shown can be saved as CSV and JSON", async ({ page }) => {
  await start(page, "Export", [{ ...WIZARD, quantity: 2, storage_location: "=Blue" }, KNIGHT], ["=Blue"]);
  await page.getByRole("searchbox", { name: "Search", exact: true }).fill("wizard");
  await expect(tiles(page)).toHaveCount(1);
  const files: string[] = [];
  for (const kind of ["CSV", "JSON"]) {
    const wait = page.waitForEvent("download");
    await choose(page, "More", `Export as ${kind}`);
    let text = "";
    for await (const part of (await (await wait).createReadStream()) as unknown as AsyncIterable<{ toString: (code: string) => string }>) text += part.toString("utf8");
    files.push(text);
  }
  const [csv, json] = files;
  expect(csv!.trim().split("\r\n")).toHaveLength(2);
  expect(csv).toContain("Azure Wizard 24,1024,DS18-EN024,Common,EN,Near Mint,false,2,'=Blue,");
  expect(JSON.parse(json!)).toEqual([expect.objectContaining({ name: "Azure Wizard 24", quantity: 2, storage: "=Blue" })]);
});

test("the mouse resting on a small picture shows it large beside it", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await start(page, "Large", [WIZARD, KNIGHT]);
  await choose(page, "What is shown", "List");
  const large = page.locator(".large-picture");
  await lines(page).filter({ hasText: "Azure Wizard 24" }).hover();
  await expect(large).toHaveAttribute("src", "/media/cards/1024?size=large");
  const box = (await large.boundingBox())!;
  expect(box.x >= 0 && box.y >= 0 && box.y + box.height <= page.viewportSize()!.height).toBe(true);
  await page.mouse.move(2, 2);
  await expect(large).toHaveCount(0);
});
