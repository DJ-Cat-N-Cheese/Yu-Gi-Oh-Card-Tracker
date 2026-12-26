import { expect, type Locator, type Page } from "@playwright/test";

import { change, makeCollection, openSignedIn } from "../app/helpers";
import { addScan } from "../card/helpers";
import { chooseKind, entriesOf, line, ownName, record } from "../money/helpers";
import { test } from "../lock";

const COPY = { card_id: 1002, variant_id: "v2-0", set_code: "DS12-EN002", rarity: "Super Rare" };
const nameOf = (file: string) => file.replace(".json", "");
const pathOf = (file: string) => `/collections/${encodeURIComponent(file)}`;
const open = (page: Page) => page.locator(".chooser-name");
/** The real choices of the server, as another device would change them. */
const choose = (page: Page, collection: string) => change(page, "PATCH", "/preferences", { collection, owned_from: "open" });

interface Entry { quantity: number; condition: string; storage_location: string | null }
async function entriesIn(page: Page, file: string): Promise<Entry[]> {
  const { cards } = (await (await page.request.get(`/api/v1${pathOf(file)}`)).json()) as { cards: { variants: { entries: Entry[] }[] }[] };
  return cards.flatMap(({ variants }) => variants.flatMap(({ entries }) => entries));
}
const copiesIn = async (page: Page, file: string) => (await entriesIn(page, file)).reduce((sum, { quantity }) => sum + quantity, 0);

async function two(page: Page): Promise<{ here: string; there: string }> {
  // The same copies in both, so that a mistake is not refused by chance.
  const [there, here] = [await makeCollection(page, "Aaa", [], ["Box"]), await makeCollection(page, "Mine", [], ["Box"])];
  for (const file of [there, here]) await change(page, "POST", `${pathOf(file)}/batch`, { operations: [{ op: "add", ...COPY, quantity: 3 }] });
  await choose(page, here);
  return { here, there };
}

/** Another device opens `file`. This page is looked at again much later, and asks the server for everything. */
async function chosenElsewhere(page: Page, file: string): Promise<void> {
  await choose(page, file);
  const asked = page.waitForResponse((response) => response.url().endsWith("/api/v1/preferences") && response.request().method() === "GET");
  await page.evaluate(() => {
    const now = Date.now.bind(Date);
    Date.now = () => now() + 120_000;
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
  });
  expect(((await (await asked).json()) as { collection: string }).collection).toBe(file);
  await page.waitForTimeout(300); // it would change now
}

async function chooseCard(page: Page, window: Locator): Promise<void> {
  await window.getByRole("combobox", { name: "Card", exact: true }).fill("Silent Dragon 2");
  await page.getByRole("option", { name: "Silent Dragon 2", exact: true }).click();
  await window.getByLabel("Printing").selectOption({ label: "DS12-EN002, Super Rare" });
}
/** Two items of one sale: the first is done, the second is being written. */
async function sale(page: Page, buyer: string): Promise<Locator> {
  await record(page, { type: "buy", date: "2026-02-12", counterparty: ownName("Shop"), lines: [line(2, 30, "30.00")] });
  await openSignedIn(page, `/money/purchases?q=${encodeURIComponent(buyer)}`);
  await page.getByRole("button", { name: "Add entry" }).first().click();
  const window = page.getByRole("dialog", { name: "Add entry" });
  await chooseKind(window, "Sold"); // the window may still be opening (WebKit)
  for (const received of ["5", "6"]) {
    await chooseCard(page, window);
    await window.getByLabel("Received", { exact: true }).fill(received);
    await expect(window.getByRole("checkbox", { name: /^Take the card out of Mine/ })).toBeChecked();
    if (received === "5") await window.getByRole("button", { name: "Add another item" }).click();
  }
  await window.getByLabel("Buyer", { exact: true }).fill(buyer);
  return window;
}

test.describe.configure({ mode: "default" }); // one after the other, so that no more than one of them waits

test("a sale takes its cards out of the collection it was written for", async ({ page }) => {
  const { here, there } = await two(page);
  const buyer = ownName("Buyer");
  const window = await sale(page, buyer);
  await chosenElsewhere(page, there);
  await expect(window.getByRole("checkbox", { name: `Take the card out of ${nameOf(here)}` })).toBeChecked();
  await window.getByRole("button", { name: "Save sale" }).click();
  await expect(window).toBeHidden();
  expect([await copiesIn(page, here), await copiesIn(page, there)]).toEqual([1, 3]);
});

test("if the collection of a sale is deleted, nothing is taken out of another one and nothing typed is lost", async ({ page }) => {
  const { here, there } = await two(page);
  await choose(page, there);
  await choose(page, here);
  const buyer = ownName("Buyer");
  const window = await sale(page, buyer);
  await change(page, "DELETE", pathOf(here), undefined);
  const note = window.getByText(`'${nameOf(here)}' was deleted or renamed, so the cards cannot be taken out of it.`);
  await expect(note).toBeVisible();
  await window.getByRole("button", { name: "Save sale" }).click();
  await expect(note).toBeVisible();
  expect((await entriesOf(page, buyer)).total).toBe(0);
  await expect(window.getByLabel("Buyer", { exact: true })).toHaveValue(buyer);
  await window.getByRole("button", { name: "Take none out" }).click();
  await expect(note).toBeHidden();
  await window.getByRole("button", { name: "Save sale" }).click();
  await expect(window).toBeHidden();
  expect((await entriesOf(page, buyer)).total).toBe(1);
  expect(await copiesIn(page, there)).toBe(3);
});

test("a sale that does not know of the deletion yet is refused, with the name", async ({ page }) => {
  const { here, there } = await two(page);
  await choose(page, there);
  await choose(page, here);
  const buyer = ownName("Buyer");
  const window = await sale(page, buyer);
  await page.route("**/api/v1/collections", (route) => route.abort());
  await page.routeWebSocket("**/api/v1/live", () => undefined);
  await page.route("**/api/v1/ledger/transactions*", async (route) => {
    await change(page, "DELETE", pathOf(here), undefined);
    await route.continue();
  }, { times: 1 });
  await window.getByRole("button", { name: "Save sale" }).click();
  await expect(window).toContainText(`collection '${nameOf(here)}' does not exist any more`);
  await expect(window.getByLabel("Buyer", { exact: true })).toHaveValue(buyer);
  expect((await entriesOf(page, buyer)).total).toBe(0);
  expect(await copiesIn(page, there)).toBe(3);
});

test("an edited copy keeps what was typed, and is saved where it lies", async ({ page }) => {
  const { here, there } = await two(page);
  await openSignedIn(page, "/cards/1002");
  await page.getByRole("button", { name: /^Edit / }).first().click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Condition").selectOption("Good");
  await chosenElsewhere(page, there);
  await expect(form.getByLabel("Condition")).toHaveValue("Good");
  await form.getByRole("button", { name: "Save copy" }).click();
  await expect(form).toHaveCount(0);
  expect((await entriesIn(page, here)).map(({ condition }) => condition)).toContain("Good");
  expect((await entriesIn(page, there)).map(({ condition }) => condition)).toEqual(["Near Mint"]);
});

test("a new storage is made in the collection it was begun for", async ({ page }) => {
  const { here, there } = await two(page);
  await openSignedIn(page, "/storage");
  await page.getByRole("button", { name: "New storage" }).first().click();
  const window = page.getByRole("dialog", { name: "New storage" });
  await window.getByLabel("Name", { exact: true }).fill("Typed");
  await chosenElsewhere(page, there);
  await expect(window.getByLabel("Name", { exact: true })).toHaveValue("Typed");
  await window.getByRole("button", { name: "Create" }).click();
  await expect(window).toHaveCount(0);
  const storages = async (file: string) => JSON.stringify(await (await page.request.get(`/api/v1${pathOf(file)}/storage`)).json());
  expect(await storages(here)).toContain("Typed");
  expect(await storages(there)).not.toContain("Typed");
});

test("no page changes its collection because another device chose one; a page that is loaded opens the last choice", async ({ page }) => {
  const { here, there } = await two(page);
  await openSignedIn(page, "/cards");
  for (const path of ["/cards", "/add", "/add/collection", "/storage", "/cards/1002"]) {
    await choose(page, here);
    await page.goto(path);
    await expect(open(page)).toHaveText(nameOf(here));
    await chosenElsewhere(page, there);
    await expect(open(page), path).toHaveText(nameOf(here));
  }
  await page.goto("/cards");
  await expect(open(page)).toHaveText(nameOf(there));
});

test("a storage is deleted, and its cards moved, in the collection of the window", async ({ page }) => {
  const { here, there } = await two(page);
  for (const file of [here, there]) await change(page, "POST", `${pathOf(file)}/batch`, { operations: [{ op: "add", ...COPY, quantity: 1, storage_location: "Box" }] });
  await openSignedIn(page, "/storage/Box");
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const window = page.getByRole("dialog", { name: "Delete Box" });
  await expect(window).toBeVisible();
  await chosenElsewhere(page, there);
  await window.getByRole("button", { name: "Delete storage" }).click();
  await expect(window).toHaveCount(0);
  const boxed = async (file: string) => (await entriesIn(page, file)).filter(({ storage_location: storage }) => storage === "Box").length;
  expect([await boxed(here), await boxed(there)]).toEqual([0, 1]);
});

test("all copies are changed in the collection the form counts", async ({ page }) => {
  const { here, there } = await two(page);
  await openSignedIn(page, "/add/collection");
  const form = page.getByRole("form", { name: "Change all 3" });
  await form.getByLabel("Condition").selectOption("Good");
  await chosenElsewhere(page, there);
  await form.getByLabel(/^Type /).fill("3");
  await form.getByRole("button", { name: /^Change 3 copies/ }).click();
  await expect.poll(async () => (await entriesIn(page, here)).map(({ condition }) => condition)).toEqual(["Good"]);
  expect((await entriesIn(page, there)).map(({ condition }) => condition)).toEqual(["Near Mint"]);
});

test("the number typed for a change of all copies stays when the collection is renamed elsewhere", async ({ page }) => {
  const { here } = await two(page);
  await openSignedIn(page, "/add/collection");
  const form = page.getByRole("form", { name: "Change all 3" });
  await form.getByLabel("Condition").selectOption("Good");
  await form.getByLabel(/^Type /).fill("3");
  const name = `${nameOf(here)} now`;
  await change(page, "POST", `/collections/${encodeURIComponent(here)}/rename`, { new_name: name });
  await expect(open(page)).toHaveText(name);
  await page.waitForTimeout(500);
  await expect(form.getByLabel(/^Type /)).toHaveValue("3");
  await form.getByRole("button", { name: /^Change 3 copies/ }).click();
  await expect.poll(async () => (await entriesIn(page, `${name}.json`)).map(({ condition }) => condition)).toEqual(["Good"]);
});

test("a scan is moved to the copy of the collection it was chosen from", async ({ page }) => {
  const { here, there } = await two(page);
  await openSignedIn(page, "/");
  const scan = await addScan(page, { card_id: COPY.card_id, set_code: COPY.set_code, rarity: COPY.rarity, colour: "#a33" });
  await page.goto("/cards/1002");
  await page.locator(`.card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  const viewer = page.getByRole("dialog").filter({ has: page.locator(".card-viewer") });
  await viewer.getByRole("button", { name: "Other copy" }).click();
  const copy = viewer.getByRole("radio", { name: new RegExp(COPY.set_code) });
  await copy.check({ force: true });
  await chosenElsewhere(page, there);
  await expect(copy).toBeChecked();
  const sent = page.waitForRequest((request) => request.method() === "PUT" && request.url().includes("/link"));
  await viewer.getByRole("button", { name: "Move the scan" }).click();
  expect((await sent).postDataJSON()).toMatchObject({ file: here });
});

for (const way of ["a tap on the card", "the button on the page of the card"]) {
  test(`a look at a card of another collection leaves nothing behind: ${way}`, async ({ page }) => {
    const mine = await makeCollection(page, "Mine", way.startsWith("the") ? [{ ...COPY, quantity: 1 }] : []);
    const other = await makeCollection(page, "Other", [{ ...COPY, quantity: 2 }]);
    await change(page, "PATCH", "/preferences", { collection: mine, owned_from: "all" });
    await openSignedIn(page, "/cards");
    await page.getByRole("searchbox").first().fill("Silent Dragon 2");
    await page.locator(".tile").getByRole("link", { name: /Silent Dragon 2$/ }).first().click();
    const where = page.locator(".card-where", { hasText: /^In / });
    if (way.startsWith("the")) {
      await expect(where).toBeVisible();
      await page.getByRole("button", { name: `2 in ${nameOf(other)}` }).click();
    }
    await page.getByRole("tab", { name: /^My copies/ }).click(); // slow WebKit may stay on "Printings"
    // The other tests may have this card in more collections, so the first one shown need not be `other`.
    await expect(where).toBeVisible();
    const shown = ((await where.locator("b").textContent()) ?? "").trim();
    expect(shown).not.toBe(way.startsWith("the") ? nameOf(mine) : "");
    if (way.startsWith("the")) expect(shown).toBe(nameOf(other));
    await page.locator("main").getByRole("button", { name: "Add copy" }).first().click();
    await expect(page.getByRole("dialog", { name: "Add copy" }).getByLabel("Collection")).toHaveValue(`${shown}.json`);
    await page.keyboard.press("Escape");
    for (const path of ["/cards", "/storage", "/scan"]) {
      await page.locator(`a[href='${path}']`).filter({ visible: true }).first().click();
      await expect(page).toHaveURL(new RegExp(`${path}$`));
      if (path === "/cards") continue; // it shows all collections here
      await expect(open(page)).toHaveText(nameOf(mine));
      await page.waitForTimeout(300);
      await expect(open(page)).toHaveText(nameOf(mine));
    }
    await expect(page.locator(".toast", { hasText: "You are now in" })).toBeHidden();
  });
}
