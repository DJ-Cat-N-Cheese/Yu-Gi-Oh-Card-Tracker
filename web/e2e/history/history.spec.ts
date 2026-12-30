import { expect, type Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn, ownCollection } from "../app/helpers";
import { test } from "../quiet";

declare const process: { env: Record<string, string | undefined>; platform: string }; // no Node types are installed

const path = (file: string) => `/collections/${encodeURIComponent(file)}`;
const copy = (number: number, quantity = 1, storage_location?: string) => ({ card_id: 1000 + number, set_code: `LAN-EN${String(number).padStart(3, "0")}`, rarity: "Common", quantity, ...(storage_location && { storage_location }) });
const add = (page: Page, file: string, ...copies: ReturnType<typeof copy>[]) => change(page, "POST", `${path(file)}/batch`, { operations: copies.map((one) => ({ op: "add", not_in_catalog: true, ...one })) });
const days = (page: Page) => page.getByRole("region", { name: /^Today/ });
async function shot(page: Page, name: string, fullPage = false): Promise<void> {
  if (fullPage) await page.evaluate(() => window.scrollTo(0, 0)); // else what lies outside at the top is in the picture
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${test.info().project.name}.png`, fullPage });
}

test("shows what happened, and undoes it", async ({ page }) => {
  const file = await ownCollection(page, "History", [], ["Box", "Binder"]);
  await add(page, file, copy(1, 2, "Box"), copy(2, 1, "Box"), copy(3, 1, "Binder"), copy(5), copy(6), copy(7), copy(8), copy(9), copy(10), copy(11));
  const { quantity, ...moved } = copy(1, 2, "Box");
  await change(page, "POST", `${path(file)}/entries/move`, { entry: moved, to_storage: "Binder", quantity });
  await openSignedIn(page, "/history");
  await expect(page.getByRole("heading", { name: /Last 12 weeks \+11 cards, −0 cards/ })).toBeVisible();
  await expect(page.getByText("This week: 11 added, 0 removed")).toBeAttached();
  await expect(days(page).getByRole("button", { name: /^Moved 2 .* to Binder$/ })).toBeVisible();
  const added = days(page).getByRole("button", { name: "Added 11 cards" });
  await expect(added).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "history", true);

  await added.click();
  const window = page.getByRole("dialog", { name: "Added 11 cards" });
  await expect(window.getByRole("listitem")).toHaveCount(10);
  await expect(window.getByRole("button", { name: "Undo" })).toBeEnabled();
  await shot(page, "history-window");
  await window.getByRole("button", { name: "Close" }).first().click();

  await days(page).getByRole("button", { name: /^Moved 2 .* to Binder$/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Undo" }).click();
  await expect(days(page).getByRole("button", { name: /^Undone, / })).toBeVisible();
  await expect(days(page).getByRole("listitem").filter({ has: page.getByRole("button", { name: /^Moved 2 .* to Binder$/ }) })).toContainText("Undone, ");
});

test("the number behind the pictures of an undone entry can be read", async ({ page }) => {
  const file = await ownCollection(page, "Undone", [], []);
  const answer = await page.request.post(`/api/v1${path(file)}/batch?response=summary`, { headers: { "X-OpenYuGi-Client": "web" }, data: { operations: Array.from({ length: 30 }, (_, at) => ({ op: "add", not_in_catalog: true, ...copy(at + 1) })) } });
  await change(page, "POST", "/undo", { operation_id: ((await answer.json()) as { undo_id: string }).undo_id });
  await openSignedIn(page, "/history");
  const entry = days(page).getByRole("listitem").filter({ has: page.getByRole("button", { name: "Added 30 cards" }) }).filter({ hasText: "Undone, " });
  await expect(entry.first()).toContainText(/\+\d+/);
  await expectAccessible(page);
  await shot(page, "history-undone");
});

test("the window says what came, went, moved and changed, copy by copy", async ({ page }) => {
  const file = await ownCollection(page, "Copies", [], ["Box", "Binder"]);
  const { quantity: _, ...first } = copy(1, 3, "Box");
  await add(page, file, copy(1, 3, "Box"), copy(2, 2, "Box"));
  const second = { ...first, card_id: 1002, set_code: "LAN-EN002" };
  await change(page, "POST", `${path(file)}/batch`, { operations: [
    { op: "add", not_in_catalog: true, ...copy(3, 2), condition: "Good", language: "DE", first_edition: true, storage_location: "Binder" }, { op: "remove", entry: second, quantity: 1 },
    { op: "move", entry: first, to_storage: "Binder", quantity: 1 }, { op: "edit", entry: first, copies: 1, changes: { condition: "Played" } },
  ] });
  await openSignedIn(page, "/history");
  const entry = days(page).getByRole("listitem").filter({ has: page.getByRole("button", { name: "Added 7 cards, removed 1" }) }); // both steps, done one after the other
  await expect(entry).toContainText(/\+7 added.*−1 removed.*1 moved.*1 changed/);
  await shot(page, "history-parts", true);
  await entry.getByRole("button").click();
  await page.getByRole("dialog").getByRole("button", { name: "Added 2 cards, removed 1" }).click();
  const window = page.getByRole("dialog", { name: "Added 2 cards, removed 1" });
  const rows = (name: string) => window.getByRole("region", { name: new RegExp(`^${name} `) }).getByRole("listitem");
  await expect(window.getByRole("heading", { name: "Added +2 cards" })).toBeVisible();
  await expect(window.getByRole("heading", { name: "Removed −1 card" })).toBeAttached();
  await expect(rows("Added")).toContainText(/^\+2.*LAN-EN003.*Common.*Good.*1st edition.*Storage: Binder$/);
  await expect(rows("Added")).toContainText("German");
  await expect(rows("Removed")).toContainText(/^−1.*LAN-EN002.*Near Mint.*Storage: Box$/);
  await expect(rows("Moved")).toContainText(/^1×.*LAN-EN001.*from Storage: Box.*to Storage: Binder/);
  await expect(rows("Changed")).toContainText(/^1×.*LAN-EN001.*from .*Near Mint.*to .*Played.*Storage: Box$/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "history-copies");
  await rows("Changed").scrollIntoViewIfNeeded();
  await shot(page, "history-copies-below");
});

test("what is not about cards comes with the switch, which is remembered", async ({ page }) => {
  await ownCollection(page, "Switch");
  const name = `Hidden ${test.info().project.name} ${Date.now() % 100_000}`;
  await change(page, "POST", "/decks", { name, main: [1001], extra: [], side: [] });
  await openSignedIn(page, "/history");
  const everything = page.getByRole("switch", { name: "Show everything" });
  const deck = page.getByRole("button", { name: `Created the deck ${name}` });
  await expect(everything).not.toBeChecked();
  await expect(page.getByText(/^[\d,]+ more under “Show everything”: .*deck change/)).toBeVisible();
  await expect(deck).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Updates", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Decks", exact: true }).click();
  await expect(page.getByRole("button", { name: /^Created (the deck|\d+ decks)/ }).first()).toBeVisible(); // a filter shows what it names
  await page.getByRole("button", { name: "All", exact: true }).click();
  await everything.click();
  await expect(page.getByRole("button", { name: /^Created (the deck|\d+ decks)/ }).first()).toBeVisible();
  await expect(page.getByText(/more under “Show everything”/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Updates", exact: true })).toBeVisible();
  await shot(page, "history-everything", true);
  await page.reload();
  await expect(everything).toBeChecked();
  await everything.click(); // other tests share the account
  await expect(everything).not.toBeChecked();
});

test("an import of 500 cards opens at once", async ({ page }) => {
  const file = await ownCollection(page, "Large", [], ["Box"]);
  const conditions = ["Near Mint", "Good", "Played", "Excellent", "Poor"];
  const operations = Array.from({ length: 500 }, (_, at) => ({ op: "add", not_in_catalog: true, ...copy(1 + (at % 20), 1, "Box"), condition: conditions[at % 5], storage_position: `Row ${at}` }));
  await change(page, "POST", `${path(file)}/batch`, { operations });
  await openSignedIn(page, "/history");
  await page.getByRole("button", { name: "Added 500 cards" }).click();
  const window = page.getByRole("dialog", { name: "Added 500 cards" });
  await expect(window.getByRole("listitem")).toHaveCount(500);
  const took = await window.evaluate(async (box) => {
    const started = performance.now();
    box.closest("[class*=dialog], .sheet")!.scrollTop = 20_000;
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
    return performance.now() - started;
  });
  expect(took).toBeLessThan(process.platform === "linux" ? 2_000 : 500); // the shared machines on GitHub took up to 703 ms
});

test("filters stand in the address, and what follows each other is one entry", async ({ page }) => {
  const file = await ownCollection(page, "Fold");
  await add(page, file, copy(1));
  await change(page, "POST", "/decks", { name: `Between ${file.replace(".json", "")}`, main: [1001], extra: [], side: [] });
  for (const number of [2, 3]) await add(page, file, copy(number));
  await openSignedIn(page, "/history");
  // Not Opened, Bought or Sold: those belong to every collection, and other tests make some.
  await page.getByRole("button", { name: "Moved", exact: true }).click();
  await expect(page).toHaveURL(/show=moved/);
  await expect(page.getByText("Nothing under Moved yet")).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "Show all" }).click();
  await expect(page).not.toHaveURL(/show=/);
  // Decks belong to every collection too: the one between the three parts them, but not under Added.
  await page.getByRole("button", { name: "Added", exact: true }).click();
  await days(page).getByRole("button", { name: "Added 3 cards" }).click();
  const steps = page.getByRole("dialog", { name: "Added 3 cards" });
  await expect(steps.getByRole("listitem")).toHaveCount(3);
  await steps.getByRole("button").filter({ hasText: /^Added / }).first().click();
  await page.getByRole("dialog").getByRole("button", { name: "Undo" }).click();
  await expect(days(page).getByRole("button", { name: "Added 2 cards" })).toBeVisible();
  // News from elsewhere come by themselves.
  await add(page, file, copy(8, 40));
  await expect(page.getByRole("heading", { name: /\+43 cards, −1 card/ })).toBeVisible();
});

test("small changes to a deck are one row with its cover cards", async ({ page }) => {
  await ownCollection(page, "Row");
  const name = `Row ${test.info().project.name} ${Date.now() % 100_000}`;
  await change(page, "POST", "/deck-folders", { path: `Shop ${name}`, color: "#5e86dc" });
  await change(page, "POST", "/decks", { name, main: [1001, 1002, 1003], extra: [], side: [] });
  for (const notes of ["a", "b", "c"]) await change(page, "PATCH", `/decks/${encodeURIComponent(name)}.ydk/metadata`, { notes });
  await openSignedIn(page, "/history?show=decks");
  const changed = page.getByRole("listitem").filter({ has: page.getByRole("button", { name: `Changed the deck ${name} 3 times` }) });
  await expect(changed.locator("img, i")).toHaveCount(3);
  await expect(page.getByRole("button", { name: `Created the folder Shop ${name}`, exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Changed the folder/ }).filter({ hasText: name })).toHaveCount(0);
  await shot(page, "history-decks", true);
  await changed.getByRole("button").click();
  await expect(page.getByRole("dialog", { name: `Changed the deck ${name} 3 times` }).getByRole("listitem")).toHaveCount(3);
});

test("a deleted deck comes back", async ({ page }) => {
  await ownCollection(page, "Deck");
  const name = `Tide ${test.info().project.name} ${Date.now() % 100_000}`; // it stays, so a second run needs another
  await change(page, "POST", "/decks", { name, main: [1001, 1002], extra: [], side: [] });
  await page.request.delete(`/api/v1/decks/${encodeURIComponent(name)}.ydk`, { headers: { "X-OpenYuGi-Client": "web" } });
  await openSignedIn(page, "/history?show=decks");
  await page.getByRole("button", { name: `Deleted the deck ${name}`, exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Undo" }).click();
  await expect(page.getByRole("button", { name: `Undone: deleted the deck ${name}`, exact: true })).toBeVisible();
  expect((await page.request.get(`/api/v1/decks/${encodeURIComponent(name)}.ydk`)).status()).toBe(200);
});

test("the full log: search, filters, before and after", async ({ page }) => {
  const file = await ownCollection(page, "Log");
  const name = file.replace(".json", "");
  await add(page, file, copy(1));
  await add(page, file, copy(1, 2));
  await openSignedIn(page, `/history?entity_type=collection&entity_id=${encodeURIComponent(file)}`);
  await expect(page).toHaveURL(/\/history\/log\?/); // an address of the old page
  const entries = page.getByRole(isPhone(page) || page.viewportSize()!.width < 1000 ? "list" : "table", { name: "Entries" });
  await expect(entries.getByRole("button")).toHaveCount(3);
  await expect(page.getByRole("button", { name: new RegExp(`^Which one: ${name}$`) })).toBeVisible(); // the filter, without .json
  await expect(page.getByText(/^1 to 3 of 3, log size/)).toBeVisible();
  await expect(entries).toContainText("1 → 3");
  await expect(entries).toContainText(name);
  await entries.getByRole("button").first().click();
  await expect(entries.getByText("Quantity", { exact: true })).toBeVisible();
  await expect(entries.locator("del")).toHaveText("1");
  await expect(entries.locator("ins")).toHaveText("3");
  await expect(entries.getByText("First edition")).toHaveCount(0);
  await shot(page, "log-changed");
  await entries.getByRole("button", { name: "Show all fields" }).click();
  await expect(entries.getByText("First edition")).toBeVisible();
  await entries.getByText("More details").click();
  await expect(entries.getByText("quantity: 3")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "log", true);
  await entries.getByRole("button", { name: "Everything done together" }).click();
  await expect(page).toHaveURL(/correlation_id=/);
  await expect(entries.locator("button[aria-expanded]")).toHaveCount(1);
  await page.goBack();
  await expect(page.getByText(/^1 to 3 of 3/)).toBeVisible();

  await page.getByRole("searchbox", { name: "Search all entries" }).fill("created collection");
  await expect(page.getByText(/^1 to 1 of 1/)).toBeVisible();
  await page.getByRole("button", { name: "Filters", exact: true }).click();
  const form = page.getByRole("dialog", { name: "Filters" });
  await form.getByLabel("From").fill("2026-12-02");
  await form.getByLabel("Until").fill("2026-12-01");
  await expect(form.getByText("This is before the first day.")).toBeVisible();
  await shot(page, "log-filters");
  await form.getByLabel("From").fill("2020-01-02");
  await form.getByLabel("Until").fill("2020-01-03");
  await form.getByRole("button", { name: "Show" }).click();
  await expect(page.getByText("No entry matches")).toBeVisible();
  await page.getByRole("button", { name: "Clear until" }).click();
  await expect(page.getByText(/^1 to 1 of 1/)).toBeVisible();
});

test("older entries follow page by page", async ({ page }) => {
  const file = await ownCollection(page, "Many");
  for (let number = 0; number < 52; number++) await add(page, file, copy(1 + (number % 2)));
  await openSignedIn(page, "/history");
  await expect(page.getByRole("button", { name: "Added 40 cards" })).toBeVisible();
  await page.getByRole("button", { name: "Show older" }).click();
  await expect(page.getByRole("button", { name: "Added 52 cards" })).toBeVisible();
  await page.goto(`/history/log?action=update&entity_type=collection&entity_id=${encodeURIComponent(file)}`);
  await expect(page.getByText(/^1 to 50 of 52/)).toBeVisible();
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText(/^51 to 52 of 52/)).toBeVisible();
  await page.goBack();
  await expect(page.getByText(/^1 to 50 of 52/)).toBeVisible();
});

test("says why when it cannot be loaded", async ({ page }) => {
  await add(page, await ownCollection(page, "Broken"), copy(1));
  await page.route("**/api/v1/history/events?**", (route) => route.fulfill({ status: 503, json: { detail: "The history is busy", code: "busy" } }));
  await openSignedIn(page, "/history");
  await expect(page.getByText("The history could not be loaded")).toBeVisible();
  await page.unroute("**/api/v1/history/events?**");
  // The other tests change things all the time, and then the page tries again by itself.
  await expect(async () => {
    if (!(await days(page).isVisible())) await page.getByRole("button", { name: "Try again" }).click({ timeout: 500 });
    await expect(days(page)).toBeVisible({ timeout: 1000 });
  }).toPass();
});
