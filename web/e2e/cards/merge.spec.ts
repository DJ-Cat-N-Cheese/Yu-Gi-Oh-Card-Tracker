import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, makeCollection, openSignedIn, ownCollection } from "../app/helpers";

const CARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", storage_location: "Box" };
const nameOf = (file: string) => file.replace(".json", "");
const toast = (page: Page, text: string) => page.locator(".toast", { hasText: text });
const files = async (page: Page) => ((await (await page.request.get("/api/v1/collections")).json()) as { collections: string[] }).collections;

async function start(page: Page) {
  const first = await ownCollection(page, "First", [{ ...CARD, quantity: 1 }], ["Box"]);
  const second = await makeCollection(page, "Second", [{ ...CARD, quantity: 3 }], ["Box"]);
  const together = nameOf(first).replace("First", "Together");
  await openSignedIn(page, "/collections/merge");
  return { first, second, together };
}

test("two collections become a new one, on a slow line too; Undo takes it away and both stay", async ({ page }) => {
  const { first, second, together } = await start(page);
  const merge = page.getByRole("button", { name: "Merge", exact: true });
  await merge.click();
  await expect(page.getByLabel("Second collection")).toHaveAttribute("aria-invalid", "true");
  await page.getByLabel("Second collection").selectOption(second);
  await expect(page.getByText("In both: Box")).toBeVisible();
  await expect(page.getByText("4 copies together")).toBeVisible();
  await page.getByRole("textbox", { name: "Name of the new collection" }).fill(together);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  let sent = 0;
  await page.route("**/api/v1/collections/merge", async (route) => {
    sent++;
    await new Promise((done) => setTimeout(done, 700));
    await route.continue();
  });
  await merge.click();
  await merge.click({ force: true });
  await expect(toast(page, `${together} made, 4 copies`)).toBeVisible();
  expect(sent).toBe(1);
  await expect(page).toHaveURL(/\/cards$/);
  await expect(page.locator(".figures")).toContainText("4 copies");
  expect(await files(page)).toEqual(expect.arrayContaining([first, second, `${together}.json`]));
  await toast(page, "made").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, "Undone")).toBeVisible();
  const left = await files(page);
  expect(left).toEqual(expect.arrayContaining([first, second]));
  expect(left).not.toContain(`${together}.json`);
});

test("Undo does not take away what another device has changed since", async ({ page }) => {
  const { second, together } = await start(page);
  await page.getByLabel("Second collection").selectOption(second);
  await page.getByRole("textbox", { name: "Name of the new collection" }).fill(together);
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(toast(page, "made")).toBeVisible();
  await change(page, "POST", `/collections/${encodeURIComponent(together)}.json/batch`, { operations: [{ op: "add", quantity: 1, card_id: 1012, set_code: "DS22-DE012", rarity: "Common" }] });
  await toast(page, "made").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, "Not undone")).toBeVisible();
  expect(await files(page)).toContain(`${together}.json`);
});

test("a name that another device took meanwhile is said at the field, and nothing is lost", async ({ page }) => {
  const { second, together } = await start(page);
  await page.getByLabel("Second collection").selectOption(second);
  await page.getByRole("textbox", { name: "Name of the new collection" }).fill(together);
  await page.route("**/api/v1/collections/merge", (route) => route.fulfill({ status: 409, json: { detail: "There is a collection with this name", code: "conflict", field: "name" } }));
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(page.getByText("There is a collection with this name").first()).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Name of the new collection" })).toHaveValue(together);
  await expect(page.getByLabel("Second collection")).toHaveValue(second);
});
