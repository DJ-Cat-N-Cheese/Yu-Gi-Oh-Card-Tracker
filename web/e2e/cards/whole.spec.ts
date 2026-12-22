import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, makeCollection, openSignedIn, ownCollection } from "../app/helpers";

const CARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", storage_location: "Box" };
const nameOf = (file: string) => file.replace(".json", "");
const toast = (page: Page, text: string) => page.locator(".toast", { hasText: text });
const files = async (page: Page) => ((await (await page.request.get("/api/v1/collections")).json()) as { collections: string[] }).collections;
const chooser = (page: Page) => page.locator(".chooser").getByRole("button").first();
const dialog = (page: Page) => page.getByRole("dialog");
const task = async (page: Page, entry: string) => {
  await chooser(page).click();
  await page.getByRole("menuitem", { name: entry, exact: true }).click();
};

async function start(page: Page): Promise<string> {
  await page.mouse.move(5, 5); // a message under the pointer stays open
  const file = await ownCollection(page, "Whole", [{ ...CARD, quantity: 3 }], ["Box"]);
  await openSignedIn(page, "/cards");
  await expect(page.locator(".figures")).toContainText("3 copies");
  return file;
}

test("a new collection is made and open, and a name with other capitals is refused before anything is sent", async ({ page }) => {
  const file = await start(page);
  let sent = 0;
  page.on("request", (request) => { if (request.method() === "POST" && request.url().endsWith("/api/v1/collections")) sent++; });
  await task(page, "New collection");
  const create = dialog(page).getByRole("button", { name: "Create" });
  await create.click();
  await expect(dialog(page).getByText("Enter a name")).toBeVisible();
  await dialog(page).getByLabel("Name").fill(nameOf(file).toUpperCase());
  await create.click();
  await expect(dialog(page).getByText(`There is already ${nameOf(file)}`)).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  expect(sent).toBe(0);
  const name = nameOf(file).replace("Whole", "Fresh");
  await dialog(page).getByLabel("Name").fill(name);
  await dialog(page).getByLabel("Name").press("Enter");
  await expect(toast(page, `${name} is made and open`)).toBeVisible();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${name}`);
  await expect(page.getByText("No cards yet")).toBeVisible();
  expect(sent).toBe(1);
});

test("a rename keeps the collection open, also only with other capitals, and Undo gives the old name back", async ({ page }) => {
  const file = await start(page);
  for (const name of [nameOf(file).replace("Whole", "Renamed"), nameOf(file).replace("Whole", "RENAMED")]) {
    await task(page, "Rename");
    await dialog(page).getByLabel("Name").fill(name);
    await dialog(page).getByRole("button", { name: "Rename" }).click();
    await expect(toast(page, `is now called ${name}`)).toBeVisible();
    await expect(chooser(page)).toHaveAccessibleName(`Collection: ${name}`);
    await expect(page.locator(".figures")).toContainText("3 copies");
    await expect.poll(() => files(page)).toContain(`${name}.json`);
  }
  // The Undo of the first rename, after the second one: it finds the file under its present name.
  await toast(page, `${nameOf(file)} is now called`).getByRole("button", { name: "Undo" }).click();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${nameOf(file)}`);
  await expect.poll(() => files(page)).toContain(file);
  await page.reload();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${nameOf(file)}`);
  await expect(page.locator(".figures")).toContainText("3 copies");
});

test("deleting says what goes, and Undo brings it back and opens it again", async ({ page }) => {
  const file = await start(page);
  await task(page, "Delete");
  await expect(dialog(page)).toContainText("3 copies and 1 storage");
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await dialog(page).getByRole("button", { name: "Cancel" }).click();
  expect(await files(page)).toContain(file);
  await task(page, "Delete");
  await dialog(page).getByRole("button", { name: "Delete 3 copies" }).click();
  await expect(toast(page, `Deleted ${nameOf(file)}, 3 copies`)).toBeVisible();
  await expect(chooser(page)).not.toHaveAccessibleName(`Collection: ${nameOf(file)}`);
  expect(await files(page)).not.toContain(file);
  await toast(page, "Deleted").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, "Undone")).toBeVisible();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${nameOf(file)}`);
  await expect(page.locator(".figures")).toContainText("3 copies");
});

test("without any collection the pages say so, and the first one can be made", async ({ page }) => {
  await start(page);
  // The other tests of this server need theirs, so this page only sees none.
  let empty = true;
  await page.route("**/api/v1/collections", (route) => (empty && route.request().method() === "GET" ? route.fulfill({ json: { collections: [] } }) : route.continue()));
  for (const address of ["/", "/storage", "/sets", "/decks", "/add", "/cards"]) {
    await page.goto(address);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByText(/could not be loaded|went wrong/)).toHaveCount(0);
  }
  await expect(page.getByText("No collection yet").first()).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Create one" }).click();
  const name = `First of all ${test.info().project.name} ${Date.now()}`;
  await dialog(page).getByLabel("Name").fill(name);
  empty = false;
  await dialog(page).getByRole("button", { name: "Create" }).click();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${name}`);
});

test("the whole collection is saved as JSON with its storages, and as a table", async ({ page }) => {
  const file = await start(page);
  await task(page, "Export");
  await expect(dialog(page).getByText("Everything, JSON")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  const save = async (button: string) => {
    const [download] = await Promise.all([page.waitForEvent("download"), dialog(page).getByRole("button", { name: button }).click()]);
    let text = "";
    for await (const part of (await download.createReadStream()) as unknown as AsyncIterable<{ toString: (code: string) => string }>) text += part.toString("utf8");
    return { name: download.suggestedFilename(), text };
  };
  const all = await save("Save everything, JSON");
  expect(all.name).toBe(file);
  expect(JSON.parse(all.text)).toMatchObject({ storage_definitions: [{ name: "Box" }], cards: [{ card_id: 1024 }] });
  const table = await save("Save table, CSV");
  expect(table.name).toBe(`${nameOf(file)}.csv`);
  expect(table.text).toContain("DS18-EN024");
});

test("a deletion that the server refuses keeps the collection and says why", async ({ page }) => {
  const file = await start(page);
  await makeCollection(page, "Other");
  await page.route(`**/api/v1/collections/${encodeURIComponent(file)}`, (route) => (route.request().method() === "DELETE" ? route.fulfill({ status: 403, json: { detail: "Only the owner can do this", code: "forbidden" } }) : route.continue()));
  await task(page, "Delete");
  await dialog(page).getByRole("button", { name: "Delete 3 copies" }).click();
  await expect(dialog(page).getByText("Only the owner can do this")).toBeVisible();
  await dialog(page).getByRole("button", { name: "Cancel" }).click();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${nameOf(file)}`);
});
