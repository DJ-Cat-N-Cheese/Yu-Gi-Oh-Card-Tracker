import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, makeCollection, openSignedIn, ownCollection, type TestCopy } from "../app/helpers";
import { addScan } from "../card/helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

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

test("every filter on the card itself has a field, and they work together", async ({ page }) => {
  await start(page, "Card filters", [WIZARD, RARE, KNIGHT]);
  await button(page, "More filters").click();
  const panel = page.getByRole("dialog", { name: "Filters" });
  await panel.getByText("The card itself").click();
  for (const name of ["Card kind", "Attribute", "Monster category", "Type", "Level or rank", "Attack (ATK)", "Defense (DEF)", "Link rating", "Pendulum scale"]) {
    await expect(panel.getByText(name, { exact: true }).first()).toBeVisible();
  }
  const attack = panel.getByRole("group", { name: "Attack (ATK)" }).getByRole("textbox");
  await attack.first().fill("9000");
  await attack.first().press("Tab");
  await expect(panel.getByRole("button", { name: "Show 0 printings" })).toBeVisible();
  await attack.first().fill("0");
  await attack.first().press("Tab");
  await expect(panel.getByRole("button", { name: "Show 0 printings" })).toHaveCount(0);
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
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
  await expect(bar).toContainText("Tap cards to select them");
  await expect(async () => { // the message comes sliding in, and does not cover the bar
    const [message, below] = [await page.locator(".toast").first().boundingBox(), await bar.boundingBox()];
    expect(message!.y + message!.height <= below!.y || message!.y >= below!.y + below!.height).toBe(true);
  }).toPass({ timeout: 5000 });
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
  await start(page, "Export", [{ ...WIZARD, quantity: 2, storage_location: "=Blue", purchase_price: 0.75, purchase_date: "2026-05-05" }, KNIGHT], ["=Blue"]);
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
  expect(csv!.split("\r\n")[0]).toContain(",position,price_today,currency,");
  expect(csv).toContain(",0.75,");
  expect(JSON.parse(json!)).toEqual([expect.objectContaining({ name: "Azure Wizard 24", quantity: 2, storage: "=Blue", purchase_price: 0.75, purchase_date: "2026-05-05", storage_type: "Binder" })]);
});

test("the mouse resting on a line shows its card large", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await start(page, "Large", [WIZARD, KNIGHT]);
  await choose(page, "What is shown", "List");
  const large = page.locator(".card-summary-picture img");
  await lines(page).filter({ hasText: "Azure Wizard 24" }).hover();
  await expect(large).toHaveAttribute("src", "/media/cards/1024?size=large");
  const box = (await page.locator(".card-summary").boundingBox())!;
  expect(box.x >= 0 && box.y >= 0 && box.y + box.height <= page.viewportSize()!.height).toBe(true);
  await page.mouse.move(2, 2);
  await expect(large).toHaveCount(0);
});

const select = async (page: Page, look: "tiles" | "list") => {
  if (look === "list") await choose(page, "What is shown", "List");
  await choose(page, "More", "Select several");
};
const bar = (page: Page) => page.getByRole("group", { name: "Selection" });
const toast = (page: Page, text: string | RegExp) => page.locator(".toast").filter({ hasText: text });
const stored = async (page: Page, file: string) => {
  const answer = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/storage`)).json()) as { name: string; card_count: number }[];
  return answer.map((one) => one.name);
};

test("Newest is what was changed last, also by hand", async ({ page }) => {
  const file = await ownCollection(page, "Newest", [KNIGHT, WIZARD]);
  await openSignedIn(page, "/cards?sort=-changed");
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...KNIGHT, card_id: 1014, set_code: "DS13-EN014", rarity: "Ultra Rare", quantity: 1 });
  await expect(tiles(page)).toHaveCount(3);
  await expect(tiles(page).first()).toContainText("Silent Knight 14");
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...WIZARD, quantity: 1 });
  await expect(tiles(page).first()).toContainText("Azure Wizard 24");
});

test("with all collections nothing can be selected, and the list shows the copies of each", async ({ page }) => {
  await makeCollection(page, "Another", [WIZARD]);
  await ownCollection(page, "One", [WIZARD]);
  await openSignedIn(page, "/cards?q=azure%20wizard%2024");
  await select(page, "list");
  await page.locator(".chooser").getByRole("button").click();
  await page.getByRole("menuitemcheckbox", { name: "All collections" }).click();
  await expect(bar(page)).toBeHidden();
  await expect.poll(() => lines(page).count()).toBeGreaterThan(1);
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await expect(page.getByRole("menuitem", { name: /Select several/ })).toBeDisabled();
});

test("the bar for selecting is in view from the start, and the whole line ticks", async ({ page }) => {
  await start(page, "Bar", [WIZARD, KNIGHT]);
  await select(page, "list");
  await expect(bar(page)).toBeInViewport();
  await expect(bar(page)).toContainText("Tap cards to select them");
  const line = (await lines(page).first().boundingBox())!;
  for (const part of [0.5, 0.9]) await lines(page).first().click({ position: { x: line.width * part, y: line.height / 2 } }); // on and off again
  await expect(bar(page)).toContainText("Tap cards");
  await lines(page).first().click({ position: { x: line.width * 0.3, y: line.height / 2 } });
  await expect(bar(page)).toContainText("1 copy");
  await expectAccessible(page);
});

test("moving shows at once; if the server says no the cards go back and the note names the card", async ({ page }) => {
  const file = await ownCollection(page, "At once", [WIZARD], ["Blue", "Red"]);
  await openSignedIn(page, "/cards");
  await select(page, "list");
  const held: (() => void)[] = [];
  await page.route("**/batch?*", async (route) => {
    await new Promise<void>((done) => held.push(done));
    await route.continue();
  });
  const move = async (to: string) => {
    await lines(page).first().click();
    await bar(page).getByRole("button", { name: "Move", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: to, exact: true }).first().click();
  };
  await move("Blue");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(lines(page)).toContainText("Blue");
  await expect(toast(page, "Moved")).toHaveCount(0); // nothing is said before it is saved
  held.forEach((go) => go());
  await expect(toast(page, "Moved 1 copy to Blue")).toBeVisible();
  await page.unroute("**/batch?*");
  await page.route("**/batch?*", async (route) => {
    await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...WIZARD, storage_location: "Blue", quantity: 1 });
    await route.continue();
  }, { times: 1 });
  await move("Red");
  await expect(page.locator("main").getByRole("alert").filter({ hasText: "Azure Wizard 24 (DS18-EN024, Blue): There are 2 copies now, not 1" })).toBeVisible();
  await expect(lines(page)).toHaveCount(1); // the change from elsewhere may come in between
  await expect(lines(page)).toContainText("Blue");
  await expect(lines(page)).toContainText("2 copies");
});

test("a new storage goes with the undo of the move, and Ctrl+Z closes the message", async ({ page }) => {
  const file = await ownCollection(page, "Made", [WIZARD]);
  await openSignedIn(page, "/cards");
  await select(page, "list");
  await lines(page).first().click();
  await bar(page).getByRole("button", { name: "Move", exact: true }).click();
  await page.getByLabel("Name").fill("Tin");
  await page.getByRole("button", { name: "Create and move here" }).click();
  await expect(toast(page, "Moved 1 copy to Tin")).toBeVisible();
  expect(await stored(page, file)).toEqual(["Tin"]);
  await expect(page.getByRole("dialog", { name: /^Move 1 copy to/ })).toHaveCount(0); // in a window the keys belong to its fields
  await page.keyboard.press("ControlOrMeta+z");
  await expect(toast(page, "Undone")).toBeVisible();
  await expect(page.locator(".toast").filter({ hasText: /^Moved/ })).toHaveCount(0);
  expect(await stored(page, file)).toEqual([]);
  await expect(lines(page)).not.toContainText("Tin");
});

test("the search finds the copies in a storage, its place, and a part of a rarity", async ({ page }) => {
  await start(page, "Places", [{ ...WIZARD, quantity: 2, storage_location: "Quartz Case" }, { ...RARE, quantity: 3 }, KNIGHT, { ...WIZARD, set_code: "DS12-EN024", rarity: "Super Rare" }], ["Quartz Case"]);
  const search = page.locator("main").getByRole("searchbox");
  const figures = page.getByRole("list", { name: "Figures" });
  await search.fill("quartz");
  await expect(tiles(page)).toHaveCount(1);
  await expect(figures).toContainText("2 copies");
  await search.fill("supe");
  await expect(tiles(page).filter({ hasText: "DS12-EN024" })).toHaveCount(1);
  await expect(tiles(page).filter({ hasText: "DS18-EN024" })).toHaveCount(0);
});

test("from a line and from a tile to the place in the storage", async ({ page }) => {
  await start(page, "Lead", [{ ...WIZARD, quantity: 2, storage_location: "Quartz Case" }, { ...WIZARD, condition: "Played", storage_location: "Tin" }, { ...RARE, storage_location: "Tin" }, KNIGHT], ["Quartz Case", "Tin"]);
  if (!isPhone(page)) {
    // One place: there. Several: which one.
    const rare = tiles(page).filter({ hasText: "DS23-EN024" });
    await rare.hover();
    await rare.getByRole("link", { name: "Where Azure Wizard 24 is: Tin" }).click();
    await expect(page).toHaveURL(/\/storage\/Tin\?card=1024/);
    await expect(page.locator("[data-here]").first()).toBeInViewport();
    await page.goBack();
    const several = tiles(page).filter({ hasText: "DS18-EN024" });
    await several.getByRole("button", { name: "Where Azure Wizard 24 is: 2 places" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("menu").getByRole("menuitem")).toHaveCount(2);
    await page.keyboard.press("Escape");
  }
  await choose(page, "What is shown", "List");
  const line = lines(page).filter({ hasText: "Quartz Case" });
  await expectAccessible(page);
  await line.getByRole("link", { name: "Quartz Case" }).click();
  await expect(page).toHaveURL(/\/storage\/Quartz%20Case\?card=1024/);
  await expect(page.locator(".row--here")).toHaveCount(1);
});

test("type, race and level: a column of the list, on tiles only by choice, and remembered apart", async ({ page }) => {
  await start(page, "Facts", [WIZARD, KNIGHT]);
  const facts = page.locator("main .tile-facts, main .lines-facts");
  await expect(facts).toHaveCount(0);
  await choose(page, "What is shown", "Type, race and level");
  await expect(facts).toHaveCount(2);
  await expect(facts.first()).toHaveText(/\w+, \w+/);
  await expectNoSidewaysScroll(page);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/facts-tiles-${test.info().project.name}.png` });
  await choose(page, "What is shown", "List");
  const isWide = page.viewportSize()!.width >= 1400;
  await expect(facts).toHaveCount(isWide ? 2 : 0);
  if (!isWide) await choose(page, "What is shown", "Type, race and level");
  await expect(facts).toHaveCount(2);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/facts-list-${test.info().project.name}.png` });
});

test("a rarity is said in words where they fit beside the price, else in the form of Yugipedia", async ({ page }) => {
  await start(page, "Rarities", [{ ...WIZARD, card_id: 1005, set_code: "DS15-EN005", rarity: "Prismatic Collector's Rare" }, WIZARD]);
  const rare = tiles(page).filter({ hasText: "DS15-EN005" });
  await expect(rare.locator(".meta")).toContainText("No price");
  // The words lie on the short form. Without room for them they fall out of the line, which is cut off there.
  const wordsAreSeen = () => rare.locator(".stamp-fits").evaluate((box) => box.querySelector(".stamp-words > .stamp")!.getBoundingClientRect().top < box.getBoundingClientRect().bottom - 1);
  // A phone's and a tablet's tiles have no room for these words beside "No price"; those of a wide window have.
  await expect.poll(wordsAreSeen).toBe(page.viewportSize()!.width >= 1400);
  await expect(rare.locator(".stamp-fits")).toContainText("PCR");
  await expect(rare.locator(".stamp-words")).toContainText("Prismatic Collector's");
  await expect(rare.locator(".stamp-fits")).toHaveAttribute("data-tip", "Prismatic Collector's Rare");
  await expect(rare.locator(".stamp-fits .sr")).toHaveText("Prismatic Collector's Rare");
  await expect(tiles(page).filter({ hasText: "DS18-EN024" }).locator(".stamp > [aria-hidden]")).toHaveText("C");
  await choose(page, "What is shown", "List");
  await expect(lines(page).locator(".stamp > [aria-hidden]").filter({ hasText: "Prismatic Collector's" })).toBeVisible();
  await expectNoSidewaysScroll(page);
});
