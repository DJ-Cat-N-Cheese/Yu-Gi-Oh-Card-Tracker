import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, makeCollection, openSignedIn, ownCollection, silent } from "../app/helpers";

const CARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", storage_location: "Box" };
const nameOf = (file: string) => file.replace(".json", "");
const toast = (page: Page, text: string | RegExp) => page.locator(".toast", { hasText: text });
const files = async (page: Page) => ((await (await page.request.get("/api/v1/collections")).json()) as { collections: string[] }).collections;
const chooser = (page: Page) => page.locator(".chooser").getByRole("button").first();
// Not a message on its way out: toasts are dialogs too (an "Opening …" can still be leaving when a form opens).
const dialog = (page: Page) => page.getByRole("dialog").and(page.locator(":not(.toast)"));
const task = async (page: Page, entry: string) => {
  await chooser(page).click();
  await page.getByRole("menuitem", { name: entry, exact: true }).click();
};

/** Messages fade in; half transparent their colours are others. */
const still = (page: Page) => page.evaluate(() => Promise.all(document.getAnimations().filter((one) => one.effect?.getComputedTiming().iterations !== Infinity).map((one) => one.finished.catch(() => undefined))).then(() => undefined));
/** What another device does. This page does not hear of it. */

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
  await still(page);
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

test("a new collection can get the storages of the open one, without its cards", async ({ page }) => {
  const file = await start(page);
  await task(page, "New collection");
  const name = nameOf(file).replace("Whole", "Boxed");
  await dialog(page).getByLabel("Name").fill(name);
  const copies = dialog(page).getByRole("checkbox", { name: `Copy storages from ${nameOf(file)}` });
  await expect(copies).not.toBeChecked();
  await expect(copies).toBeEnabled();
  await copies.check({ force: true });
  await still(page);
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await dialog(page).getByRole("button", { name: "Create" }).click();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${name}`);
  await expect(page.getByText("No cards yet")).toBeVisible();
  await page.goto("/storage");
  await expect(page.getByText("Box", { exact: true }).first()).toBeVisible();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${name}`);
});

test("a rename keeps the collection open, also only with other capitals, and Undo gives the old name back", async ({ page }) => {
  const file = await start(page);
  for (const name of [nameOf(file).replace("Whole", "Renamed"), nameOf(file).replace("Whole", "RENAMED")]) {
    await task(page, "Rename");
    await dialog(page).getByLabel("Name").fill(name);
    await dialog(page).getByRole("button", { name: "Rename" }).click();
    await expect(toast(page, new RegExp(`is now called ${name}`))).toBeVisible(); // with these capitals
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

test("the Delete menu item stays under the pointer when another collection goes away", async ({ page }) => {
  const other = await makeCollection(page, "Elsewhere");
  const file = await ownCollection(page, "Whole", [{ ...CARD, quantity: 3 }], ["Box"]);
  // Leave enough space for the menu to change height.
  const extra = Array.from({ length: 3 }, (_, index) => `Demo ${index}.json`);
  await page.route("**/api/v1/collections", async (route) => {
    const answer = await route.fetch();
    const { collections } = await answer.json() as { collections: string[] };
    await route.fulfill({ response: answer, json: { collections: [...extra, ...collections.filter((name) => name === other || name === file)] } });
  });
  const live = page.waitForEvent("websocket");
  await openSignedIn(page, "/cards");
  await live;
  await expect(page.locator(".figures")).toContainText("3 copies");
  await chooser(page).click();
  const item = page.getByRole("menuitem", { name: "Delete", exact: true });
  const gone = page.getByRole("menuitemcheckbox", { name: nameOf(other) });
  await expect(gone).toBeEnabled();
  await item.hover();
  await page.mouse.down();
  await change(page, "DELETE", `/collections/${encodeURIComponent(other)}`, undefined);
  await expect.poll(async () => await gone.count() > 0 && await gone.isEnabled()).toBe(false);
  await page.mouse.up();
  await expect(dialog(page)).toContainText("3 copies and 1 storage");
  await dialog(page).getByRole("button", { name: "Cancel" }).click();
  await chooser(page).click();
  await expect(item).toBeVisible();
  await expect(gone).toHaveCount(0);
  await item.focus();
  await page.keyboard.press("Enter");
  await expect(dialog(page)).toContainText("3 copies and 1 storage");
  expect(await files(page)).toContain(file);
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
  await expect(toast(page, `'${nameOf(file)}' was deleted. You are now in`)).toBeVisible();
  await expect(chooser(page)).not.toHaveAccessibleName(`Collection: ${nameOf(file)}`);
  expect(await files(page)).not.toContain(file);
  await toast(page, "was deleted").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, `Undone: '${nameOf(file)}' is back. You are now in '${nameOf(file)}'.`)).toBeVisible();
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
  // The name the page gives. WebKit on Linux writes _ for each space, whatever a page asks for.
  await page.evaluate(() => {
    const click = HTMLElement.prototype.click;
    HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
      document.documentElement.dataset.saved = this.download;
      click.call(this);
    };
  });
  const save = async (button: string) => {
    const [download] = await Promise.all([page.waitForEvent("download"), dialog(page).getByRole("button", { name: button }).click()]);
    let text = "";
    for await (const part of (await download.createReadStream()) as unknown as AsyncIterable<{ toString: (code: string) => string }>) text += part.toString("utf8");
    expect(download.suggestedFilename().replaceAll("_", " ")).toBe(await page.locator("html").getAttribute("data-saved"));
    return { name: await page.locator("html").getAttribute("data-saved"), text };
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

test("a deleted collection comes back later, under a new name if another has its own by now", async ({ page }) => {
  const file = await start(page);
  const name = nameOf(file);
  await makeCollection(page, "Other");
  await task(page, "Delete");
  await dialog(page).getByRole("button", { name: "Delete 3 copies" }).click();
  await expect(toast(page, `'${name}' was deleted.`)).toBeVisible();
  await change(page, "POST", "/collections", { name });
  await toast(page, `'${name}' was deleted.`).getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, "Cannot be undone").getByRole("button", { name: "Try again" })).toBeVisible(); // it stays
  await page.reload();
  await task(page, "Deleted collections");
  const row = dialog(page).getByRole("listitem").filter({ hasText: name });
  await expect(row).toContainText("3 copies, on");
  await expect(dialog(page)).toContainText("The last 20 are kept");
  await still(page);
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await page.screenshot({ path: `test-results/look-deleted-${test.info().project.name}.png` });
  await row.getByRole("button", { name: `Bring back ${name}` }).click();
  await expect(dialog(page).getByLabel("Name")).toHaveValue(`${name} 2`);
  await still(page);
  await expectAccessible(page, "[role=dialog]");
  await dialog(page).getByRole("button", { name: "Bring back" }).click();
  await toast(page, `${name} 2 is back`).getByRole("button", { name: "Open" }).click();
  await expect(chooser(page)).toHaveAccessibleName(`Collection: ${name} 2`);
  await expect(page.locator(".figures")).toContainText("3 copies");
});

test("never more is deleted than the button says", async ({ page }) => {
  await silent(page);
  const file = await start(page);
  await task(page, "Delete");
  const button = dialog(page).getByRole("button", { name: "Delete 3 copies" });
  await expect(button).toBeVisible();
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...CARD, quantity: 4 });
  await button.click();
  await expect(dialog(page)).toContainText("has just changed");
  expect(await files(page)).toContain(file);
  await dialog(page).getByRole("button", { name: "Delete 7 copies" }).click();
  await expect(toast(page, `'${nameOf(file)}' was deleted.`)).toBeVisible();
});

test("a name given on another device is said in the open windows, which go on with it", async ({ page }) => {
  let file = await start(page);
  for (const [entry, press] of [["Rename", "Rename"], ["Delete", "Delete 3 copies"]] as const) {
    await task(page, entry);
    const window = page.getByRole("dialog", { name: new RegExp(`^${entry} `) }); // a message with a button is a dialog too
    await expect(window.getByRole("button", { name: press, exact: true })).toBeVisible();
    const next = nameOf(file).replace(/Whole|Moved/, "Moved again");
    await change(page, "POST", `/collections/${encodeURIComponent(file)}/rename`, { new_name: next });
    await expect(window).toContainText(`${nameOf(file)} is now called ${next}`);
    file = `${next}.json`;
    if (entry === "Rename") {
      await window.getByLabel("Name").fill(nameOf(file).replace("Moved again", "Whole"));
      file = file.replace("Moved again", "Whole");
    }
    await window.getByRole("button", { name: press, exact: true }).click();
    await expect(window).toHaveCount(0);
  }
  expect(await files(page)).not.toContain(file);
});
