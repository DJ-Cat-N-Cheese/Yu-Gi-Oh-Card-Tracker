import { expect, type Page, type Route } from "@playwright/test";

import { test } from "../quiet";
import { change, later, makeCollection, openSignedIn, ownCollection, type TestCopy } from "./helpers";

// What somebody chose or typed stays and keeps its meaning, whatever arrives from elsewhere in the meantime.

/** Printings of card 1024 that the catalog does not know; they stand behind all others, in the order of the collection. */
const unknown = (number: number): TestCopy => ({ card_id: 1024, set_code: `ZZ0${number}-EN001`, rarity: "Common" });
const WIZARD: TestCopy = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common" };
const form = (page: Page) => page.getByRole("dialog", { name: "Add copy" });
const chosen = (page: Page, field: string) => form(page).getByLabel(field).evaluate((select: HTMLSelectElement) => select.selectedOptions[0]!.text);
const addCopy = async (page: Page) => {
  await openSignedIn(page, "/cards/1024");
  await page.getByRole("button", { name: "Add copy" }).click();
};
const remove = (page: Page, file: string, copy: TestCopy) =>
  change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "set", ...copy, quantity: 0 }] });
const codes = async (page: Page, file: string) => {
  const { entries } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { set_code: string[]; quantity: number[] } };
  const copies: Record<string, number> = {};
  entries.set_code.forEach((code, row) => (copies[code] = (copies[code] ?? 0) + entries.quantity[row]!));
  return copies;
};

test("Add copy saves the printing that was chosen, also if the list changes meanwhile", async ({ page }) => {
  const file = await ownCollection(page, "Moved", [unknown(1), unknown(2), unknown(3)]);
  await addCopy(page);
  await form(page).getByLabel("Printing").selectOption("ZZ02-EN001, Common");
  await remove(page, file, unknown(1));
  await expect(form(page).getByLabel("Printing").locator("option", { hasText: "ZZ01" })).toHaveCount(0);
  expect(await chosen(page, "Printing")).toBe("ZZ02-EN001, Common");
  await form(page).getByRole("button", { name: "Add", exact: true }).click();
  await expect(form(page)).toHaveCount(0);
  expect(await codes(page, file)).toEqual({ "ZZ02-EN001": 2, "ZZ03-EN001": 1 });
});

test("a printing that is gone is no longer chosen, and nothing is added in its place", async ({ page }) => {
  const file = await ownCollection(page, "Gone", [unknown(1), unknown(2)]);
  await addCopy(page);
  await form(page).getByLabel("Printing").selectOption("ZZ01-EN001, Common");
  await remove(page, file, unknown(1));
  await expect.poll(() => chosen(page, "Printing")).toBe("Choose a printing");
  await form(page).getByRole("button", { name: "Add", exact: true }).click();
  await expect(form(page)).toContainText("Choose the printing you have");
  expect(await codes(page, file)).toEqual({ "ZZ02-EN001": 1 });
});

test("Add copy says into which collection, and that does not change by itself", async ({ page }) => {
  const second = await makeCollection(page, "Other", [], ["Green Box"]);
  const file = await ownCollection(page, "Target", [], ["Red Box"]);
  await addCopy(page);
  expect(await chosen(page, "Collection")).toBe(file.replace(".json", ""));
  await form(page).getByLabel("Printing").selectOption({ index: 1 });
  // Another device opens another collection, and this page asks again.
  await page.evaluate((collection) => fetch("/api/v1/preferences", { method: "PATCH", body: JSON.stringify({ collection }), headers: { "Content-Type": "application/json", "X-OpenYuGi-Client": "web" } }), second);
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
  });
  await page.waitForTimeout(100);
  await page.evaluate(() => {
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
  });
  await page.waitForTimeout(500);
  expect(await chosen(page, "Collection")).toBe(file.replace(".json", ""));
  await form(page).getByRole("button", { name: "Add", exact: true }).click();
  await expect(form(page)).toHaveCount(0);
  expect([Object.keys(await codes(page, file)).length, Object.keys(await codes(page, second)).length]).toEqual([1, 0]);
});

test("Add copy into another collection offers its storages", async ({ page }) => {
  const second = await makeCollection(page, "Second", [], ["Green Box"]);
  const file = await ownCollection(page, "First", [WIZARD], ["Red Box"]);
  await addCopy(page);
  await form(page).getByLabel("Storage").selectOption("Red Box");
  await form(page).getByLabel("Collection").selectOption(second.replace(".json", ""));
  await expect(form(page).getByLabel("Storage").locator("option")).toHaveText(["No storage", "Green Box"]);
  await form(page).getByLabel("Printing").selectOption({ index: 1 });
  await form(page).getByLabel("Storage").selectOption("Green Box");
  await form(page).getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.locator(".toast")).toContainText(`1 copy added to Green Box, ${second.replace(".json", "")}`);
  expect([await codes(page, file), Object.keys(await codes(page, second)).length]).toEqual([{ "DS18-EN024": 1 }, 1]);
});

test("a new catalog takes away neither the page nor what is typed", async ({ page }) => {
  await page.clock.install();
  await ownCollection(page, "Catalog", [WIZARD]);
  type Json = Record<string, unknown> & { version: string };
  const old: Record<string, Json> = {};
  const NEW = "f".repeat(16);
  let isNew = false;
  const printings = later();
  await page.route("**/api/v1/app/manifest", async (route) => {
    const answer = await route.fetch();
    const manifest = (await answer.json()) as { catalog: { version: string }; prices: { version: string } };
    if (isNew) manifest.catalog.version = manifest.prices.version = NEW;
    await route.fulfill({ json: manifest });
  });
  const part = (name: string, renewed: (content: Json) => Json, after?: Promise<void>) => async (route: Route) => {
    if (!route.request().url().includes(NEW)) {
      const answer = await route.fetch();
      old[name] = (await answer.json()) as Json;
      return route.fulfill({ json: old[name] });
    }
    await after;
    await route.fulfill({ json: renewed(structuredClone(old[name]!)) });
  };
  await page.route("**/app/catalog/*/cards", part("cards", (content) => ({ ...content, version: NEW })));
  // The new catalog lists one more printing, before all others.
  const first = (content: Json, values: Record<string, unknown>) => {
    for (const [column, value] of Object.entries(values)) (content[column] as unknown[]).unshift(value);
    return content;
  };
  await page.route("**/app/catalog/*/printings", part("printings", (content) => ({ ...first(content, { card: 23, set: 0, rarity: 0, code: "NEW1-EN001", image: null }), version: NEW }), printings.promise));
  await page.route("**/app/prices/*", part("prices", (content) => ({ ...first(content, { cents: null, state: 0, low: null, high: null, date: null }), version: NEW, catalog: NEW })));
  await addCopy(page);
  await form(page).getByLabel("Printing").selectOption({ index: 2 });
  const before = await chosen(page, "Printing");
  await form(page).getByLabel("Condition").selectOption("Good");
  isNew = true;
  const asked = page.waitForRequest(`**/app/catalog/${NEW}/printings`);
  await page.clock.fastForward(6 * 60_000); // the page asks for the versions every 5 minutes
  await asked;
  await page.waitForTimeout(300);
  await expect(form(page).getByLabel("Condition")).toHaveValue("Good");
  printings.resolve();
  await expect(form(page).getByLabel("Printing").locator("option", { hasText: "NEW1" })).toHaveCount(1);
  expect(await chosen(page, "Printing")).toBe(before);
  await expect(form(page).getByLabel("Condition")).toHaveValue("Good");
});

test("back closes the window, and only then the page", async ({ page }) => {
  await ownCollection(page, "Way back", [WIZARD, { ...WIZARD, card_id: 1012, set_code: "DS22-EN012" }]);
  await openSignedIn(page, "/cards");
  const link = page.locator(".tile-open", { hasText: "Azure Wizard 24" });
  await link.click();
  await page.getByRole("button", { name: "Add copy" }).click();
  await expect(form(page)).toBeVisible();
  await page.evaluate(() => history.back());
  await expect(form(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/cards\/1024/);
  await expect(page.getByRole("button", { name: "Add copy" })).toBeFocused();
  const more = page.locator("#content").getByRole("button", { name: "More", exact: true });
  await more.click();
  await expect(page.getByRole("menu")).toBeVisible();
  await page.evaluate(() => history.back());
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(page).toHaveURL(/\/cards\/1024/);
  await page.evaluate(() => history.back());
  await expect(page).toHaveURL(/\/cards$/);
  await expect(link).toBeFocused();
});

const row = (page: Page) => page.getByRole("list", { name: "My copies" }).getByRole("listitem").first();
const tab = (page: Page, copies: number) => page.getByRole("tab", { name: `My copies ${copies}` });

test("Ctrl+Z takes back the same as the small Undo, and never the Undo itself", async ({ page }) => {
  await ownCollection(page, "Undo", [{ ...WIZARD, quantity: 3 }]);
  await openSignedIn(page, "/cards/1024");
  for (const now of [4, 5, 6]) {
    await row(page).getByRole("button", { name: "One more" }).click();
    await expect(tab(page, now)).toBeVisible();
  }
  await page.keyboard.press("ControlOrMeta+z");
  await expect(tab(page, 3)).toBeVisible();
  await row(page).getByRole("button", { name: "One more" }).click();
  await expect(tab(page, 4)).toBeVisible();
  await row(page).getByRole("button", { name: "Undo" }).click();
  await expect(tab(page, 3)).toBeVisible();
  await page.keyboard.press("ControlOrMeta+z");
  await page.waitForTimeout(500);
  await expect(tab(page, 3)).toBeVisible();
  await page.locator("#content").getByRole("button", { name: "More", exact: true }).click();
  await expect(page.getByRole("menuitem", { name: "Undo last" })).toBeDisabled();
});

test("the last copy is removed and the answer is lost: the row stays until it is known", async ({ page }) => {
  const file = await ownCollection(page, "Last copy", [WIZARD]);
  await openSignedIn(page, "/cards/1024");
  let lost = false;
  await page.route("**/entries?response=summary", async (route) => {
    if (lost) return route.continue();
    lost = true;
    await route.fetch();
    await expect(page.getByRole("tab", { name: "My copies 0" })).toBeVisible(); // the news of it comes first
    await route.abort("connectionreset");
  });
  await row(page).getByRole("button", { name: "One less" }).click();
  await expect(page.getByText("Trying again is safe")).toBeVisible();
  await expect(row(page).getByRole("textbox")).toHaveValue("0");
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByText(/^You have no copy of this card( here)?\.$/)).toBeVisible();
  await page.locator(".toast", { hasText: "removed" }).getByRole("button", { name: "Undo" }).click();
  await expect(tab(page, 1)).toBeVisible();
  expect(await codes(page, file)).toEqual({ "DS18-EN024": 1 });
});

test("a number that was typed is saved, also when back is pressed without leaving the field", async ({ page }) => {
  const file = await ownCollection(page, "Typed", [WIZARD]);
  await openSignedIn(page, "/cards");
  await page.locator(".tile-open").first().click();
  await row(page).getByRole("textbox").fill("9");
  await page.goBack();
  await expect(page.locator(".tile .count")).toContainText("9");
  expect(await codes(page, file)).toEqual({ "DS18-EN024": 9 });
});

test("the open tab is still open after a reload", async ({ page }) => {
  await ownCollection(page, "Tab", [WIZARD]);
  await openSignedIn(page, "/cards/1024");
  await page.getByRole("tab", { name: "Card text" }).click();
  await expect(page).toHaveURL(/tab=text/);
  await page.reload();
  await expect(page.getByRole("tab", { name: "Card text" })).toHaveAttribute("aria-selected", "true");
  await page.getByRole("tab", { name: "Printings 3" }).click();
  await page.getByRole("list", { name: "Printings" }).getByRole("button", { name: /DS23-EN024/ }).first().click();
  await expect(page).toHaveURL(/code=DS23-EN024.*tab=printings/);
});

test("both views say the same number of printings", async ({ page }) => {
  await ownCollection(page, "Counted", [WIZARD, { ...WIZARD, card_id: 1012, set_code: "DS22-EN012" }]);
  for (const view of ["cards", "printings"]) {
    await openSignedIn(page, `/cards?view=${view}`);
    await expect(page.getByRole("radio", { name: "2 cards" })).toBeAttached();
    await expect(page.getByRole("radio", { name: "2 printings" })).toBeAttached();
  }
});
