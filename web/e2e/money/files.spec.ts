import { expect as plain, type Page } from "@playwright/test";

import type { components } from "../../src/api/schema";
import { expectAccessible, expectNoSidewaysScroll, isPhone, makeCollection, openSignedIn, signIn } from "../app/helpers";
import { line, list, message, record, row, send } from "./helpers";
import { scene, test } from "./ownServer";

/** Real answers to real files. Each test has a server of its own, so names need not be unique here. */
type Schemas = components["schemas"];
const expect = plain.configure({ timeout: 20_000 });
test.describe.configure({ timeout: 90_000 });
const button = (page: Page, name: string | RegExp) => page.getByRole("button", { name, exact: typeof name === "string" }).filter({ visible: true }).first();
const item = (page: Page, shop: string) => list(page).locator("li:not(.money-open)").filter({ hasText: shop });
const status = (page: Page) => send<Schemas["LedgerStatus"]>(page, "GET", "/ledger/status");
const buy = (page: Page, shop: string, card: number) => record(page, { type: "buy", counterparty: shop, lines: [line(card, 1, "1.00")] });
async function three(page: Page): Promise<void> {
  for (const [at, shop] of ["First Shop", "Second Shop", "Third Shop"].entries()) await buy(page, shop, at + 1);
}

test("a line that is gone from the file: the history brings it back", async ({ page }) => {
  await three(page);
  await scene(page, "drop", { line: "2" });
  await openSignedIn(page, "/money/purchases");
  await expect(page.getByText("A part of your purchases and sales cannot be read.")).toBeVisible();
  await expectAccessible(page);
  await page.getByRole("link", { name: "Look at it" }).click();
  await expect(page.getByText(/Line 2 of the file cannot be read/)).toBeVisible();
  await expect(page.getByRole("checkbox", { name: /I accept/ })).toHaveCount(0); // nothing is lost
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await button(page, "Repair").click();
  await expect(message(page).getByText("Purchases and sales repaired")).toBeVisible();
  await expect(page.getByText("Everything adds up.")).toBeVisible();
  expect(await status(page)).toMatchObject({ state: "ok", entries: 3 });
  await page.goto("/money/purchases");
  await expect(row(page, "Second Shop")).toBeVisible();
});

test("a line that nobody can read: the owner chooses, and accepts what is given up", async ({ page }) => {
  await three(page);
  await scene(page, "cut", { keep: "2" });
  await buy(page, "Other Shop", 4);
  await scene(page, "unreadable", { line: "3" });
  await openSignedIn(page, "/money/check");
  await button(page, "Repair").click();
  await expect(page.getByText("Tick that you accept what is given up.")).toBeVisible();
  const choice = page.getByLabel("Which one is right for line 3?");
  await expect(choice.getByRole("option")).toHaveCount(3);
  await choice.selectOption({ index: 1 });
  await expect(page.getByText("Cannot be proven:")).toBeVisible();
  await expectAccessible(page);
  await page.getByRole("checkbox", { name: /I accept/ }).check({ force: true });
  await button(page, "Repair").click();
  await expect(message(page).getByText("Purchases and sales repaired")).toBeVisible();
  // What was not chosen is not thrown away either: the history still offers it.
  await expect(page.getByText("1 entry is missing here")).toBeVisible();
  await button(page, "Leave them out").click();
  await expect(page.getByText("Everything adds up.")).toBeVisible();
  expect(await status(page)).toMatchObject({ state: "ok", entries: 3 });
});

test("only what stands before the damage is kept, if that is chosen", async ({ page }) => {
  await three(page);
  await scene(page, "unreadable", { line: "2" });
  await openSignedIn(page, "/money/check");
  await page.getByRole("radio", { name: /Keep only what stands before the damage/ }).check({ force: true });
  await page.getByText("I accept that the entries").click(); // as a finger does, not forced: that can hit the bar over it
  await expect(page.getByRole("checkbox", { name: /I accept/ })).toBeChecked();
  await button(page, "Repair").click();
  await expect(message(page).getByText("Purchases and sales repaired")).toBeVisible();
  await page.goto("/money/purchases");
  await expect(row(page, "First Shop")).toBeVisible();
  await expect(list(page).getByRole("listitem")).toHaveCount(1);
});

test("entries that an older copy of the file does not have are brought back, or left out", async ({ page }) => {
  await three(page);
  await scene(page, "cut", { keep: "1" });
  await openSignedIn(page, "/money");
  await expect(page.getByText("2 entries are missing here")).toBeVisible();
  await page.getByRole("link", { name: "Look at it" }).click();
  await expectAccessible(page);
  await button(page, "Bring them back").click();
  await expect(message(page).getByText("2 entries brought back")).toBeVisible();
  await expect.poll(async () => await status(page)).toMatchObject({ state: "ok", entries: 3 });

  await scene(page, "cut", { keep: "1" });
  await page.goto("/money/check");
  await button(page, "Leave them out").click();
  await expect(message(page).getByText("Left out. The history still has them.")).toBeVisible();
  await expect(page.getByText("Everything adds up.")).toBeVisible();
  expect(await status(page)).toMatchObject({ state: "ok", entries: 1 });
});

test("a file of a newer version is left alone and says what to do", async ({ page }) => {
  await buy(page, "First Shop", 1);
  await scene(page, "newer");
  for (const address of ["/money", "/money/purchases", "/money/check"]) {
    await openSignedIn(page, address);
    await expect(page.getByText(/saved by a newer version of OpenYuGi/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Repair" })).toHaveCount(0);
  }
  await expectAccessible(page);
});

for (const [choice, entries] of [["Keep it", 1], ["Take it back", 0]] as const) {
  test(`a change that was interrupted waits for a decision: ${choice}`, async ({ page }) => {
    const file = await makeCollection(page, "Sale");
    await send(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", card_id: 1002, variant_id: "v2-0", set_code: "DS12-EN002", rarity: "Super Rare", quantity: 3 }] });
    await scene(page, "disk-full", { file });
    const sale = { type: "sell", date: "2026-11-02", counterparty: "Buyer", lines: [line(2, 1, "9.00", { unknown_quantity: 1 })], apply_to: { collection: file, entries: null } };
    const answer = await page.request.post("/api/v1/ledger/transactions", { data: sale, headers: { "X-OpenYuGi-Client": "web" } });
    expect(answer.status()).toBe(503);
    await scene(page, "changed-meanwhile", { file });
    await openSignedIn(page, "/money/purchases");
    await expect(page.getByText("A change was interrupted:")).toBeVisible();
    await button(page, "Decide").click();
    const window = page.getByRole("dialog", { name: "Keep this change?" });
    await expect(window).toContainText("changed in the meantime");
    await expectAccessible(page, "[role=dialog]");
    await window.getByRole("button", { name: choice }).click();
    await expect(message(page).getByText("Decided")).toBeVisible();
    await expect(page.getByText("A change was interrupted:")).toHaveCount(0);
    expect((await send<Schemas["EntriesOut"]>(page, "GET", "/money/entries?type=sell")).total).toBe(entries);
    const { cards } = await send<{ cards: { variants: { entries: { quantity: number }[] }[] }[] }>(page, "GET", `/collections/${encodeURIComponent(file)}`);
    expect(cards[0]!.variants[0]!.entries[0]!.quantity).toBe(8); // as the owner left it: 3 and 5 more
  });
}

test("orders of the older list: shown, moved, taken back", async ({ page }) => {
  await signIn(page);
  await scene(page, "old-orders");
  await openSignedIn(page, "/money/purchases");
  await expect(page.getByText(/older orders are not in Profit and loss yet/)).toBeVisible();
  await expect(item(page, "Fictional undone")).toContainText("import undone");
  await expect(item(page, "Fictional nodate")).toContainText("not counted");
  await button(page, "See what happens").click();
  const window = page.getByRole("dialog", { name: "Take over older orders" });
  const look = window.getByRole("region", { name: "Please look" });
  await expect(look).toContainText("Fictional unknown");
  await expect(look).toContainText("Fictional dollar");
  await window.getByText("New sealed products (1)").click();
  await expect(window.getByText("Fictional Booster Box")).toBeVisible();
  await window.getByText(/^Bought, but not in a collection/).click();
  await expect(window.getByText(/Card 299|299/).first()).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await window.getByRole("button", { name: /^Take over \d+ orders$/ }).click();
  await expect(message(page).getByText("Older orders taken over")).toBeVisible();
  await expect(page.getByText(/older orders are not in Profit and loss yet/)).toHaveCount(0);
  await expect(row(page, "Fictional plain")).toBeVisible();
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByText(/older orders are not in Profit and loss yet/)).toBeVisible();
});

test("an older order without items is corrected without any; a new entry needs one", async ({ page }) => {
  await signIn(page);
  await scene(page, "old-orders");
  await openSignedIn(page, "/money/purchases");
  await row(page, "Fictional empty").click();
  await button(page, "Edit").click();
  const window = page.getByRole("dialog", { name: /Edit/ });
  await window.getByLabel("Seller").fill("Fictional corner shop");
  await window.getByRole("button", { name: "Add another item" }).click(); // tried, and taken away again
  await window.getByRole("button", { name: "Remove", exact: true }).click();
  await window.getByRole("button", { name: /^Save/ }).click();
  await expect(message(page).getByText("Changes saved")).toBeVisible();
  await expect(item(page, "Fictional corner shop")).toContainText("not counted");
  await expect(item(page, "Fictional corner shop")).toContainText("7.50");
});

test("an order of the older list: its day, note, sealed line and document; it is changed and gets a date", async ({ page }) => {
  await signIn(page);
  await scene(page, "old-orders");
  await openSignedIn(page, "/money/purchases");
  await row(page, "Fictional plain").click();
  await expect(list(page).getByText("Well packed")).toBeVisible();
  await expect(list(page).getByText("6 Oct 2025")).toBeVisible();
  const saved = page.waitForEvent("download");
  await button(page, "PDF: a.pdf").click();
  expect((await saved).suggestedFilename()).toBe("a.pdf");
  await scene(page, "lose-pdf");
  await button(page, "PDF: a.pdf").click();
  await expect(message(page).getByText("a.pdf could not be opened. The file is not there any more.")).toBeVisible();
  await row(page, "Fictional plain").click();

  await row(page, "Fictional sealed").click();
  await expect(list(page).getByText("Fictional Booster Box").first()).toBeVisible();
  await row(page, "Fictional sealed").click();

  await row(page, "Fictional nodate").click();
  // The message about the document stays until it is closed. The last buttons can still be scrolled out from under it.
  await expect(message(page).getByRole("dialog")).toBeVisible();
  await button(page, "Delete").evaluate(() => globalThis.scrollTo(0, document.documentElement.scrollHeight));
  const clear = async () => (await message(page).getByRole("dialog").boundingBox())!.y - (await button(page, "Delete").evaluate((element) => element.getBoundingClientRect().bottom));
  if (isPhone(page)) await expect.poll(clear).toBeGreaterThanOrEqual(0);
  await button(page, "Edit").click();
  const window = page.getByRole("dialog", { name: /Edit/ });
  await window.getByLabel("Ordered", { exact: true }).fill("1.11.2025");
  await window.getByLabel("Received", { exact: true }).fill("4.11.2025");
  await window.getByLabel("Notes").fill("Found the letter");
  await window.getByRole("button", { name: /^Save/ }).click();
  await expect(message(page).getByText("Changes saved")).toBeVisible();
  await expect(item(page, "Fictional nodate")).toContainText("1 Nov 2025");
  await expect(item(page, "Fictional nodate")).not.toContainText("not counted");
  await expect(list(page).getByText("Found the letter")).toBeVisible();
  await expect(list(page).getByText("4 Nov 2025")).toBeVisible();

  await row(page, "Fictional undone").click();
  await expect(list(page).getByText(/counts nowhere/)).toBeVisible();
  await button(page, "Delete").click();
  const asks = page.getByRole("dialog", { name: "Delete this order?" });
  await expect(asks).toContainText("only the note goes");
  await asks.getByRole("button", { name: "Delete order" }).click();
  await expect(row(page, "Fictional undone")).toHaveCount(0);
  await message(page).getByRole("dialog", { name: "Deleted: Fictional undone" }).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(row(page, "Fictional undone")).toBeVisible();
});
