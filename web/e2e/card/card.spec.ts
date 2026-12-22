import { expect, type Page, test } from "@playwright/test";

import { expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn, ownCollection } from "../app/helpers";
import { addScan, CARD, printingsOf, type TestPrinting } from "./helpers";

const [BLUE, GREEN, RED] = ["#33a", "#3a3", "#a33"];
const strip = (page: Page, of: "card" | "printing") => page.getByRole("group", { name: `Pictures of this ${of}` }).getByRole("button");
const copies = (page: Page) => page.getByRole("list", { name: "My copies" });
const done = (page: Page, text: string | RegExp) => expect(page.getByText(text).first()).toBeVisible();
const at = ({ set_code: code, rarity }: TestPrinting) => `/cards/${CARD}?${new URLSearchParams({ code, rarity })}`;
const big = (page: Page) => page.locator(".card-gallery-big img");
const more = async (page: Page, entry: string) => {
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: entry }).click();
};

/** Two English copies in a binder, a German one of the same line, and one of another printing, each with a scan. */
async function start(page: Page): Promise<{ first: TestPrinting; german: TestPrinting; second: TestPrinting }> {
  await openSignedIn(page, "/");
  const [first, second] = (await printingsOf(page, CARD)) as [TestPrinting, TestPrinting];
  const german = { ...first, set_code: first.set_code.replace("-EN", "-DE") };
  await ownCollection(page, "Card", [
    { card_id: CARD, ...first, language: "EN", storage_location: "Blue Binder", quantity: 2 },
    { card_id: CARD, ...german, language: "DE", condition: "Played" },
    { card_id: CARD, ...second, language: "EN" },
  ], ["Blue Binder", "Red Binder"]);
  return { first, german, second };
}

test("the catalog picture opens, never an own scan, and all scans of the card are there", async ({ page }) => {
  const { first, german } = await start(page);
  const scans = [await addScan(page, { card_id: CARD, ...first, colour: RED! }), await addScan(page, { card_id: CARD, ...german, language: "DE", colour: GREEN!, quality: "poor", quality_reason: "blurry" })];
  await page.goto(`/cards/${CARD}`);
  await expect(strip(page, "card").first()).toHaveAccessibleName("Catalog picture");
  await expect(strip(page, "card").first()).toHaveAttribute("aria-pressed", "true");
  await expect(big(page)).toHaveAttribute("src", /\/media\/cards\//);
  for (const scan of scans) await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
  await page.locator(`.card-gallery-strip button:has(img[src*="${scans[1]}"])`).click();
  await expect(big(page)).toHaveAttribute("src", new RegExp(scans[1]!));
  await expect(page.getByRole("figure").first()).toContainText("Blurry");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("the view of a printing shows scans of exactly this printing", async ({ page }) => {
  const { first, german, second } = await start(page);
  const own = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  const others = [await addScan(page, { card_id: CARD, ...german, language: "DE", colour: GREEN! }), await addScan(page, { card_id: CARD, ...second, colour: BLUE! })];
  await page.goto(at(first));
  await expect(page.locator(`.card-gallery-strip img[src*="${own}"]`)).toHaveCount(1);
  await expect(big(page)).toHaveAttribute("src", /\/media\/cards\//);
  for (const other of others) await expect(page.locator(`img[src*="${other}"]`)).toHaveCount(0);
  // The German copy is another printing, although the catalog lists both as one.
  await copies(page).getByRole("button", { name: german.set_code }).first().click();
  await expect(page.locator(`.card-gallery-strip img[src*="${others[0]}"]`)).toHaveCount(1);
  await expect(page.locator(`img[src*="${own}"]`)).toHaveCount(0);
  await page.getByRole("button", { name: "Show all printings" }).click();
  for (const scan of [own, ...others]) await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
});

test("a scan can be compared, moved to another copy, deleted and brought back", async ({ page }) => {
  const { first, second } = await start(page);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await page.goto(at(first));
  await page.locator(`.card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  const viewer = page.getByRole("dialog").filter({ has: page.locator(".card-viewer") });
  await expect(viewer.locator(".card-viewer-two img")).toHaveCount(2);
  await expectAccessible(page, "[role=dialog]");
  await viewer.getByRole("button", { name: "Other copy" }).click();
  await viewer.getByText(second.set_code).click();
  await viewer.getByRole("button", { name: "Move the scan" }).click();
  await done(page, /^Scan moved to/);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await done(page, "Undone");
  await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`).first()).toBeAttached();
  await page.keyboard.press("Escape");
  await expect(page.locator(".card-viewer")).toHaveCount(0);
  await page.locator(`main .card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  await viewer.getByRole("button", { name: "Delete" }).click();
  await done(page, /^Scan deleted/);
  await expect(page.locator(`img[src*="${scan}"]`)).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(viewer).toHaveCount(0);
  await more(page, "Deleted scans");
  await page.getByRole("dialog").getByRole("button", { name: /Bring .*back|back/i }).first().click();
  await done(page, "Scan is back");
});

test("copies are edited in place, with one Undo", async ({ page }) => {
  const { first } = await start(page);
  await page.goto(`/cards/${CARD}`);
  const row = copies(page).getByRole("listitem").filter({ hasText: first.set_code }).first();
  await expect(row).toContainText("Blue Binder");
  await row.getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Storage").selectOption("Red Binder");
  await form.getByLabel("Condition").selectOption("Good");
  await expectAccessible(page, "[role=dialog]");
  await form.getByRole("button", { name: "Save copy" }).click();
  await done(page, "Moved 2 copies to Red Binder");
  await expect(copies(page)).toContainText("Red Binder");
  await expect(copies(page)).toContainText("GD");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(copies(page)).toContainText("Blue Binder");
  await expect(copies(page)).not.toContainText("Red Binder");
});

test("the printings can be searched, and a copy added to one", async ({ page }) => {
  const { first, second } = await start(page);
  await page.goto(`/cards/${CARD}`);
  await page.getByRole("tab", { name: /^Printings/ }).click();
  await expect(page).toHaveURL(/tab=printings/);
  await page.getByRole("button", { name: `Add a copy of ${second.set_code}` }).first().click();
  const form = page.getByRole("dialog", { name: "Add copy" });
  await expect(form.getByLabel("Printing")).toContainText(second.set_code);
  await expect(form.getByLabel("1st edition")).not.toBeChecked();
  // Another one opened while the window is still closing: it is about that printing, not the one before.
  await form.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: `Add a copy of ${first.set_code}` }).first().dispatchEvent("click");
  await expect(form.getByLabel("Printing")).toContainText(first.set_code);
  expect(await form.getByLabel("Printing").evaluate((field: HTMLSelectElement) => field.selectedOptions[0]!.text)).toContain(first.set_code);
  await form.getByRole("button", { name: "Cancel" }).click();
  await expect(form).toHaveCount(0);
  await page.getByRole("tab", { name: "Card text" }).click();
  await expect(page.getByRole("tabpanel", { name: "Card text" })).toContainText("Card number");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("an own price, a deck and a correction are sent as entered", async ({ page }) => {
  const { first } = await start(page);
  await page.goto(at(first));
  // The answers are held back here, as all tests share one catalog.
  let sent: Record<string, unknown> = {};
  for (const path of ["**/api/v1/prices/points", `**/api/v1/db/cards/${CARD}`]) {
    await page.route(path, async (route) => {
      if (route.request().method() === "GET") return route.fallback();
      sent = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({ json: {} });
    });
  }
  await more(page, "Enter a price");
  const price = page.getByRole("dialog", { name: "Enter a price" });
  await price.getByRole("button", { name: "Save price" }).click();
  await expect(price.getByText("Enter an amount, for example 12.50")).toBeVisible();
  await price.getByLabel("Price for one copy").fill("12,50");
  await price.getByRole("button", { name: "Save price" }).click();
  await done(page, "Price saved");
  expect(sent).toMatchObject({ price: 12.5, currency: "EUR", source: "manual", subject: { kind: "variant", card_id: `${CARD}` } });

  await more(page, "Correct card");
  const correct = page.getByRole("dialog", { name: "Correct card" });
  await correct.getByLabel("Card text").fill("A corrected text.");
  await correct.getByRole("button", { name: "Save", exact: true }).click();
  await done(page, "Card corrected");
  expect(sent).toEqual({ desc: "A corrected text." });

  await page.getByRole("button", { name: "Add to deck" }).click();
  await expect(page.getByRole("dialog", { name: "Add to deck" })).toContainText(/Deck|There is no deck yet/);
  await expectAccessible(page, "[role=dialog]");
});

test("back closes a window and keeps the page", async ({ page }) => {
  test.skip(!isPhone(page), "the phone's back button");
  await start(page);
  await page.goto(`/cards/${CARD}`);
  await more(page, "Add artwork");
  await expect(page.getByRole("dialog", { name: "Add artwork" })).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
});
