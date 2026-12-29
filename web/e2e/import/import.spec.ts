import { expect as plain, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later, openSignedIn, signIn } from "../app/helpers";
import { copiesIn } from "../scan/session";
import { draftOf, makeImport, order, ownFile, rowsOf, TABLE } from "./draft";

declare const Buffer: { from: (text: string) => never }; // no Node types are installed

/** All tests share one server. */
const expect = plain.configure({ timeout: 15_000 });
const rows = (page: Page) => page.getByRole("list", { name: "Rows" }).getByRole("listitem");
const message = (page: Page) => page.getByRole("region", { name: "Messages" });
let numbers = 0;
const reference = () => `${Date.now()}${numbers++}`.slice(-9);
const saveButton = (page: Page, name: string | RegExp) => page.getByRole("button", { name }).filter({ visible: true }).first();

test("a file is read, looked at, saved, and the save can be undone", async ({ page }) => {
  const file = await ownFile(page, "File", [], ["Blue Binder"]);
  await page.goto("/import");
  await expect(page.getByRole("heading", { name: "Import", level: 1 })).toBeVisible();
  await expectAccessible(page);
  await page.locator('input[type="file"]').setInputFiles({ name: "cards.csv", mimeType: "text/csv", buffer: Buffer.from(TABLE) });
  await expect(page).toHaveURL(/\/import\/imp-/);
  await expect(page.getByRole("heading", { name: "cards.csv", level: 1 })).toBeVisible();
  await page.getByLabel("Save to").selectOption(file);
  await expect(page.getByText("4 rows read: 1 to decide.")).toBeVisible();
  await expect(page.getByText("1 row to check")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  expect(await copiesIn(page, file)).toBe(0);
  await saveButton(page, "Import 4 copies").click();
  await expect(message(page).getByText("4 copies added. 1 row left to decide")).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4);
  await message(page).getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect.poll(() => copiesIn(page, file)).toBe(0);
  await expect(saveButton(page, "Import 4 copies")).toBeVisible();
});

test("a price that can be read in two ways is asked, in the row and in its field", async ({ page }) => {
  const id = await makeImport(page, await ownFile(page, "Price", [], ["Blue Binder"]), TABLE);
  await page.goto(`/import/${id}/rows?part=check`);
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText("Which price?");
  await page.getByRole("button", { name: /^Emerald Dragon 5/ }).first().click();
  const dialog = page.getByRole("dialog", { name: "Emerald Dragon 5" });
  await expect(dialog.getByText("can be read in two ways")).toBeVisible();
  const price = dialog.getByLabel("Price per copy");
  await expect(price).toHaveValue("");
  await price.fill("1.500");
  await expect(dialog.getByRole("button", { name: "€1.50" })).toBeVisible();
  await dialog.getByRole("button", { name: "Keep", exact: true }).click(); // not certain: nothing is sent
  await expect(dialog).toBeVisible();
  expect((await rowsOf(page, id))[1]).toMatchObject({ unit_amount: null });
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "€1.50" }).click();
  await dialog.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(dialog).toBeHidden();
  expect((await rowsOf(page, id))[1]).toMatchObject({ unit_amount: "1.50" });
});

test("rows: search, leave out, change together, decide by hand", async ({ page }) => {
  const file = await ownFile(page, "Rows", [], ["Blue Binder", "Red Box"]);
  const id = await makeImport(page, file, TABLE);
  await page.goto(`/import/${id}/rows`);
  await expect(rows(page)).toHaveCount(4);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByLabel("Card, code or line").fill("crimson");
  await expect(rows(page)).toHaveCount(1);
  await page.reload(); // the address knows it
  await expect(rows(page)).toHaveCount(1);
  await page.getByRole("checkbox", { name: "Crimson Dragon 3" }).click(); // the server confirms it
  await expect(rows(page)).toContainText("Left out");
  await page.getByRole("button", { name: /^All 4/ }).click();
  await page.getByLabel("Card, code or line").fill("");
  await expect(saveButton(page, "Import 2 copies")).toBeVisible();
  await page.getByRole("button", { name: "Change all 4" }).click();
  const together = page.getByRole("dialog", { name: "Change 4 rows" });
  await together.getByLabel("Storage").selectOption("Red Box");
  await together.getByRole("button", { name: "Change", exact: true }).click();
  await expect(together).toBeHidden();
  expect((await rowsOf(page, id)).map(({ target_storage: storage }) => storage)).toEqual(expect.arrayContaining(["Red Box"]));

  await rows(page).filter({ hasText: "Nobody Knows" }).getByRole("button", { name: "Find the card" }).click();
  const dialog = page.getByRole("dialog", { name: "Nobody Knows This 1" });
  await dialog.getByRole("combobox", { name: "Card", exact: true }).fill("Frozen Dragon 6");
  await page.getByRole("option", { name: "Frozen Dragon 6", exact: true }).click();
  await dialog.getByLabel("Printing").selectOption({ index: 1 });
  await dialog.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(dialog).toBeHidden();
  await saveButton(page, "Import 3 copies").click();
  await expect(page.getByText("Imported: 3 rows")).toBeVisible();
  await expect(page.getByText("1 row left out")).toBeVisible();
  expect(await copiesIn(page, file)).toBe(3);
  await page.getByRole("button", { name: "Undo import" }).click();
  await expect(message(page).getByText(/^Undone: /).first()).toBeVisible();
  expect(await copiesIn(page, file)).toBe(0);
});

test("an order: what is unclear is decided, missing copies are not counted", async ({ page }) => {
  const file = await ownFile(page, "Order");
  const id = await makeImport(page, file, order(reference()));
  await page.goto(`/import/${id}`);
  await expect(page.getByRole("heading", { name: "Cardmarket order", level: 1 })).toBeVisible();
  await expect(page.getByText("€164.00").filter({ visible: true }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Import|Save)/ })).toHaveCount(0); // not before everything is decided
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await rows(page).filter({ hasText: "Hollow Dragon 4" }).getByRole("button", { name: /DS14-EN004/ }).click();
  await expect(rows(page).filter({ hasText: "Hollow Dragon 4" }).getByText("Which printing?")).toHaveCount(0); // the row gets shorter and those below move
  await rows(page).filter({ hasText: "Booster Box" }).getByRole("button", { name: "New product" }).click();
  await rows(page).filter({ hasText: "Unknown Thing" }).getByRole("button", { name: "Find the card" }).click();
  await page.getByRole("dialog", { name: "Unknown Thing" }).getByRole("button", { name: "Leave out" }).click();
  await expect(rows(page).filter({ hasText: "Unknown Thing" })).toContainText("Left out");
  await rows(page).getByRole("button", { name: "Hollow Dragon 4" }).click();
  const hollow = page.getByRole("dialog", { name: "Hollow Dragon 4" });
  await hollow.getByRole("radio", { name: "Missing", exact: true }).check();
  await hollow.getByRole("checkbox", { name: "Not back yet" }).check();
  await hollow.getByRole("button", { name: "Done" }).click();
  await expect(rows(page).filter({ hasText: "Hollow Dragon 4" })).toContainText("Missing");
  await expect(rows(page).getByRole("button", { name: "Create refund for Hollow Dragon 4" })).toBeVisible();
  await expect(page.getByText(/to claim back/).filter({ visible: true }).first()).toBeVisible();
  await rows(page).getByRole("button", { name: "Crimson Dragon 3" }).click();
  const dialog = page.getByRole("dialog", { name: "Crimson Dragon 3" });
  await dialog.getByRole("radio", { name: "Missing", exact: true }).check();
  await dialog.getByRole("button", { name: "One less" }).click();
  await expect(dialog.getByLabel("Money back", { exact: true })).toHaveValue("3.00");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(dialog).toBeHidden();
  await expect(rows(page).filter({ hasText: "Crimson Dragon 3" })).toContainText("1 of 2 missing");
  await expect(rows(page).getByRole("button", { name: "€3.00 back for Crimson Dragon 3, change" })).toBeVisible();
  const { saves } = await draftOf(page, id);
  expect(saves).toMatchObject({ cards: 1, sealed: 3 });
  await saveButton(page, "Import 4 copies").click(); // one card and three boxes
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(1);
});

test("a save whose answer was lost is made once", async ({ page }) => {
  const file = await ownFile(page, "Lost", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  let tries = 0;
  await page.route("**/commit", async (route) => {
    if (tries++ > 0) return route.fallback();
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.goto(`/import/${id}`);
  await saveButton(page, "Import 4 copies").click();
  await page.getByRole("button", { name: "Try again" }).first().click();
  await expect(message(page).getByText(/4 copies added/)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4);
});

for (const [name, address] of [["the import", ""], ["all rows", "/rows"]] as const) {
  test(`a save whose answer was lost can be tried again after the page of ${name} knows that it is saved`, async ({ page }) => {
    const file = await ownFile(page, "Known", [], ["Blue Binder"]);
    const id = await makeImport(page, file, "Name;Set code;Rarity;Quantity\nCrimson Dragon 3;DS13-EN003;Ultra Rare;2\n");
    let tries = 0;
    await page.route("**/commit", async (route) => {
      if (tries++ > 0) return route.fallback();
      await route.fetch();
      return route.abort("connectionreset");
    });
    await page.goto(`/import/${id}${address}`);
    await saveButton(page, "Import 2 copies").click();
    await expect(saveButton(page, "Import 2 copies")).toBeHidden();
    await expect(page.getByText("Trying again is safe: nothing is done twice.")).toBeVisible();
    await expect(page.getByText("Look before you do it again")).toHaveCount(0);
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(message(page).getByText(/2 copies added/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
    expect(tries).toBe(2);
    expect(await copiesIn(page, file)).toBe(2);
  });
}

test("another device changed the import or the collection meanwhile: nothing is saved unseen", async ({ page }) => {
  const file = await ownFile(page, "Meanwhile", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  await page.route("**/commit", async (route) => {
    await change(page, "PATCH", `/imports/${id}/rows/1`, { quantity: 7 });
    await route.fallback();
  }, { times: 1 });
  await page.goto(`/import/${id}`);
  await saveButton(page, "Import 4 copies").click();
  await expect(page.getByRole("alert").filter({ hasText: "changed somewhere else" })).toBeVisible();
  expect(await copiesIn(page, file)).toBe(0);
  await saveButton(page, "Import 9 copies").click();
  await expect(message(page).getByText(/9 copies added/)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(9);
});

test("Undo in the list is only for the import as it was shown", async ({ page, browser }) => {
  const file = await ownFile(page, "Two devices", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  await change(page, "PATCH", `/imports/${id}/rows/4`, { exclude: true });
  await page.goto(`/import/${id}`);
  await saveButton(page, "Import 4 copies").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  const other = await (await browser.newContext()).newPage();
  await signIn(other);
  await other.routeWebSocket(/\/live/, () => undefined); // this one hears nothing
  await other.goto("/import");
  const row = other.getByRole("list", { name: "Last imports" }).getByRole("listitem").filter({ has: other.locator(`a[href="/import/${id}"]`) });
  await expect(row).toBeVisible();
  await page.getByRole("button", { name: "Undo import" }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(0);
  await saveButton(page, "Import 4 copies").click();
  await expect.poll(() => copiesIn(page, file)).toBe(4);
  await row.getByRole("button", { name: /^Undo/ }).click();
  await expect(other.getByRole("alert").filter({ hasText: "changed somewhere else" })).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4); // the later save stands
  await other.context().close();
});

test("replacing says what goes", async ({ page }) => {
  const file = await ownFile(page, "Replace", [{ card_id: 1006, set_code: "DS16-EN006", rarity: "Common", quantity: 3 }], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  await change(page, "PATCH", `/imports/${id}/rows/4`, { exclude: true });
  await page.goto(`/import/${id}`);
  await page.getByLabel("What to do").selectOption("replace");
  await expect(page.getByText(/3 copies will be removed/)).toBeVisible();
  await page.getByRole("button", { name: "View what goes" }).click();
  await expect(page.getByRole("dialog", { name: "What goes" }).getByRole("listitem")).toContainText("Frozen Dragon 6");
  await page.getByRole("dialog", { name: "What goes" }).getByRole("button", { name: "Close" }).last().click();
  await saveButton(page, "Replace 3 copies").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4);
});

test("a table whose columns nobody knows is read after they are chosen", async ({ page }) => {
  const file = await ownFile(page, "Columns");
  const id = await makeImport(page, file, "Aaa;Bbb;Ccc\nCrimson Dragon 3;DS13-EN003;2\nEmerald Dragon 5;DS15-EN005;1\n", {}, "cards.csv");
  await page.goto(`/import/${id}`);
  await page.getByRole("link", { name: "Choose the columns" }).click();
  // The file is seen before anything is chosen, and the choices can be read.
  const first = page.getByRole("region", { name: "First rows" });
  await expect(first).toContainText("Aaa");
  await expect(first).toContainText("DS15-EN005");
  expect(await page.getByLabel("Name", { exact: true }).evaluate((select: HTMLSelectElement) => {
    const style = getComputedStyle(select);
    const pen = document.createElement("canvas").getContext("2d")!;
    pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    return select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - pen.measureText("Not in the file").width;
  })).toBeGreaterThan(2);
  await page.getByLabel("Name", { exact: true }).selectOption("Aaa");
  await page.getByLabel("Set code").selectOption("Bbb");
  await page.getByLabel("Copies", { exact: true }).selectOption("Ccc");
  await expect(page.getByRole("region", { name: "First rows" })).toContainText("DS13-EN003");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Read all 2 rows" }).click();
  await expect(saveButton(page, "Import 3 copies")).toBeVisible();
});

test("text can be pasted; what cannot be read says so; an import can be thrown away", async ({ page }) => {
  await ownFile(page, "Paste");
  await page.goto("/import");
  await page.getByRole("button", { name: "Paste text" }).click();
  const dialog = page.getByRole("dialog", { name: "Paste text" });
  await dialog.getByRole("button", { name: "Read it" }).click();
  await expect(dialog.getByText("Paste the text first")).toBeVisible();
  await dialog.getByRole("textbox").fill("3 Crimson Dragon 3\n1 Emerald Dragon 5");
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "Read it" }).click();
  await expect(page).toHaveURL(/\/import\/imp-/);
  await page.getByRole("button", { name: "Discard" }).click();
  await page.getByRole("dialog", { name: "Discard this import?" }).getByRole("button", { name: "Discard" }).click();
  await expect(page).toHaveURL(/\/import$/);
  await page.locator('input[type="file"]').setInputFiles({ name: "broken.pdf", mimeType: "application/pdf", buffer: Buffer.from("no pdf") });
  await expect(page.getByRole("alert").filter({ hasText: "Not saved" })).toBeVisible();
});

test("the keyboard reaches a row, its number and Save", async ({ page }) => {
  test.skip(isPhone(page), "keys");
  const file = await ownFile(page, "Keyboard", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  await page.goto(`/import/${id}/rows`);
  const number = page.getByRole("spinbutton", { name: "Copies of Crimson Dragon 3" }).or(page.getByRole("textbox", { name: "Copies of Crimson Dragon 3" })).first();
  await number.focus();
  await number.fill("5");
  await page.keyboard.press("Enter");
  await expect(saveButton(page, "Import 7 copies")).toBeEnabled();
  await saveButton(page, "Import 7 copies").focus();
  await page.keyboard.press("Enter");
  await expect(message(page).getByText(/7 copies added/)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(7);
});

test("an undo whose answer was lost takes back one save, not the one before", async ({ page }) => {
  const file = await ownFile(page, "Lost undo", [{ card_id: 1006, set_code: "DS16-EN006", rarity: "Common", quantity: 3 }], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  await change(page, "PATCH", `/imports/${id}/rows/4`, { exclude: true });
  await page.goto(`/import/${id}`);
  await saveButton(page, "Import 4 copies").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  let tries = 0;
  await page.route("**/api/v1/undo", async (route) => {
    if (tries++ > 0) return route.fallback();
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.getByRole("button", { name: "Undo import" }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(3);
  await expect(message(page).getByText(/^Undone: /).first()).toBeVisible();
  expect(tries).toBe(2);
  await expect(saveButton(page, "Import 4 copies")).toBeVisible();
  expect(await copiesIn(page, file)).toBe(3);
});

test("changes that follow each other fast all count, and the other device sees them", async ({ page, browser }) => {
  const id = await makeImport(page, await ownFile(page, "Fast", [], ["Blue Binder"]), TABLE);
  const other = await (await browser.newContext()).newPage();
  await signIn(other);
  await other.goto(`/import/${id}/rows`);
  await expect(rows(other)).toHaveCount(4);
  await page.route(`**/imports/${id}/rows/*`, async (route) => {
    await new Promise((done) => { setTimeout(done, 400); });
    await route.fallback();
  });
  await page.goto(`/import/${id}/rows`);
  const more = (name: string) => rows(page).filter({ hasText: name }).getByRole("button", { name: "One more" });
  await more("Crimson Dragon 3").click();
  await more("Emerald Dragon 5").click();
  await more("Crimson Dragon 3").click();
  await expect(saveButton(page, "Import 7 copies")).toBeEnabled();
  expect((await rowsOf(page, id)).map(({ quantity }) => quantity)).toEqual([4, 2, 1, 1]);
  await expect(saveButton(other, "Import 7 copies")).toBeVisible();
  await other.context().close();
});

test("choices made while the one before is on its way all count", async ({ page }) => {
  const [first, second] = [await ownFile(page, "First"), await ownFile(page, "Second")];
  const id = await makeImport(page, first, TABLE);
  await page.route(`**/api/v1/imports/${id}?*`, async (route) => {
    if (route.request().method() === "PATCH") await new Promise((done) => { setTimeout(done, 600); });
    await route.fallback();
  });
  await page.goto(`/import/${id}`);
  const [target, mode] = [page.getByLabel("Save to"), page.getByLabel("What to do")];
  await target.selectOption(second);
  await mode.selectOption("subtract");
  await mode.selectOption("replace");
  await expect(target).toHaveValue(second, { timeout: 300 });
  await expect(mode).toHaveValue("replace", { timeout: 300 });
  await expect.poll(async () => (await draftOf(page, id)).options).toMatchObject({ collection: second, mode: "replace" });
  await expect(target).toHaveValue(second);
  await expect(mode).toHaveValue("replace");
});

test("a damaged import can be thrown away", async ({ page }) => {
  await signIn(page);
  let there = ["imp-000000000000"];
  await page.route("**/api/v1/imports", (route) => route.fulfill({ json: { imports: [], unreadable: there } }));
  await page.route("**/api/v1/imports/imp-000000000000", (route) => {
    there = [];
    return route.fulfill({ status: 204 });
  });
  await page.goto("/import");
  const damaged = page.getByRole("list", { name: "Damaged" });
  await expect(damaged).toContainText("cannot be opened");
  await damaged.getByRole("button", { name: "Discard" }).click();
  await expect(damaged).toBeHidden();
});

const entriesIn = async (page: Page, file: string) => ((await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}`)).json()) as { cards: { variants: { entries: Record<string, unknown>[] }[] }[] }).cards.flatMap(({ variants }) => variants.flatMap(({ entries }) => entries));

test("an order for cards that are there: prices and dates are filled in, chosen on the page, in every storage", async ({ page }) => {
  const own = { card_id: 1003, set_code: "DS13-EN003", rarity: "Ultra Rare", variant_id: "v3-0", image_id: 1003, first_edition: true };
  const file = await ownFile(page, "Prices", [{ ...own, quantity: 1, storage_location: "Blue Binder", purchase_price: 9 }, { ...own, quantity: 1 }], ["Blue Binder"]);
  const id = await makeImport(page, file, order(reference()));
  for (const row of [2, 3, 4, 5]) await change(page, "PATCH", `/imports/${id}/rows/${row}`, { exclude: true });
  await page.goto(`/import/${id}`);
  await page.getByRole("radio", { name: /^They are already in my collection/ }).check();
  await expect(rows(page).first()).toContainText("2 of 2 found in Blue Binder and no storage");
  await page.getByRole("switch", { name: /^Also replace/ }).click(); // of the copy that has one
  await expect(page.getByText("1 copy gets the new price.")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await saveButton(page, "Fill in prices for 2 cards").click();
  await expect(message(page).getByText("prices for 2 cards filled in")).toBeVisible();
  expect(await entriesIn(page, file)).toMatchObject([{ quantity: 1, purchase_price: 3, purchase_date: "2026-11-03" }, { quantity: 1, purchase_price: 3 }]);
  await page.getByRole("button", { name: "Undo import" }).click();
  await expect.poll(async () => (await entriesIn(page, file)).map(({ purchase_price: price }) => price)).toEqual([9, null]);
});

test("replacing prices stays with the copies of the order, and the page asks which ones are meant", async ({ page }) => {
  const own = { card_id: 1003, set_code: "DS13-EN003", rarity: "Ultra Rare", variant_id: "v3-0", image_id: 1003, first_edition: true };
  const file = await ownFile(page, "Whose", [{ ...own, quantity: 3, storage_location: "Blue Binder", purchase_price: 9 }, { ...own, quantity: 4, purchase_price: 1 }], ["Blue Binder"]);
  const id = await makeImport(page, file, order(reference()));
  for (const row of [2, 3, 4, 5]) await change(page, "PATCH", `/imports/${id}/rows/${row}`, { exclude: true });
  await page.goto(`/import/${id}`);
  await page.getByRole("radio", { name: /^They are already in my collection/ }).check();
  await page.getByRole("switch", { name: "Also replace prices that are there" }).click();
  await expect(rows(page).first()).toContainText("2 of 2 found in Blue Binder or no storage. Which ones are they?");
  await expect(page.getByText(/it is not clear which cards are meant/)).toBeVisible();
  await expectNoSidewaysScroll(page);
  await rows(page).first().getByRole("button", { name: /those in Blue Binder/ }).click();
  await expect(page.getByRole("switch", { name: "Also replace the price of 2 cards that have one" })).toBeChecked();
  await expect(page.getByText("2 copies get the new price.")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await saveButton(page, "Fill in prices for 2 cards").click();
  await expect(message(page).getByText("prices for 2 cards filled in")).toBeVisible();
  expect((await entriesIn(page, file)).map(({ quantity, purchase_price: price }) => [quantity, price])).toEqual([[3, 5], [4, 1]]); // (9 + 3 + 3) / 3
});

test("copies from two slots can both be named for the new price", async ({ page }) => {
  const own = { card_id: 1003, set_code: "DS13-EN003", rarity: "Ultra Rare", variant_id: "v3-0", image_id: 1003, first_edition: true, storage_location: "Blue Binder" };
  const file = await ownFile(page, "Slots", [{ ...own, quantity: 1, storage_position: "1/1", purchase_price: 9 }, { ...own, quantity: 1, storage_position: "1/2", purchase_price: 1 }, { ...own, quantity: 1, purchase_price: 2 }], ["Blue Binder"]);
  const id = await makeImport(page, file, order(reference()), { mode: "prices_only", overwrite_prices: true });
  for (const row of [2, 3, 4, 5]) await change(page, "PATCH", `/imports/${id}/rows/${row}`, { exclude: true });
  await page.goto(`/import/${id}`);
  const first = rows(page).first();
  await expect(first).toContainText("Which ones are they?");
  await expectNoSidewaysScroll(page);
  await page.route(`**/api/v1/imports/${id}/rows/*`, async (route) => { // the second press comes while the first is on its way
    if (route.request().method() === "PATCH") await new Promise((done) => { setTimeout(done, 600); });
    await route.fallback();
  });
  await first.getByRole("button", { name: /those in Blue Binder, slot 1\/1/ }).click();
  await first.getByRole("button", { name: /those in Blue Binder, no slot/ }).click();
  await saveButton(page, "Fill in prices for 2 cards").click();
  await expect(message(page).getByText("prices for 2 cards filled in")).toBeVisible();
  expect((await entriesIn(page, file)).map(({ purchase_price: price }) => price).toSorted()).toEqual([1, 3, 3]);
});

test("prices in another currency are not lost without a word", async ({ page }) => {
  const file = await ownFile(page, "Currency");
  const id = await makeImport(page, file, 'Name,Set code,Rarity,Quantity,Price\nCrimson Dragon 3,DS13-EN003,Ultra Rare,1,"1,50"\nEmerald Dragon 5,DS15-EN005,Starlight Rare,1,$3.00\n');
  await page.goto(`/import/${id}`);
  await expect(page.getByText("Some prices have no currency sign.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);
  await expectAccessible(page);
  await page.getByRole("region", { name: "Before you save" }).getByLabel("Prices without a sign are in").selectOption("EUR");
  await expect(page.getByText("1 price in USD. What was it worth?")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Use this rate" }).click();
  await expect(page.getByText("Enter a rate, for example 1.08")).toBeVisible();
  await expect(page.getByRole("textbox", { name: "USD for 1 €" })).toBeFocused();
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Leave empty" }).click();
  await expect(page.getByText("1 price in USD: will stay empty.")).toBeVisible();
  await expect(saveButton(page, "Import 2 copies")).toBeVisible();
  await page.getByRole("textbox", { name: "USD for 1 €" }).fill("1,25");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("textbox", { name: "USD for 1 €" })).toBeHidden();
  await saveButton(page, "Import 2 copies").click();
  await expect(message(page).getByText(/2 copies added/)).toBeVisible();
  expect((await entriesIn(page, file)).map(({ purchase_price: price }) => price).toSorted()).toEqual([1.5, 2.4]);
});

const twoCurrencies = (day: string) => `Name;Set code;Rarity;Quantity;Price;Purchase date;Comment\nCrimson Dragon 3;DS13-EN003;Ultra Rare;1;2400,00 PLN;${day};${reference()}\nEmerald Dragon 5;DS15-EN005;Starlight Rare;1;2400,00 JPY;${day};\n`;

test("a rate that is being typed stays when another device enters the one of another currency", async ({ page }) => {
  test.slow(); // two whole imports
  const file = await ownFile(page, "Two currencies");
  const elsewhere = (id: string, details: object) => change(page, "PATCH", `/imports/${id}`, { order: details });
  const before = page.getByRole("region", { name: "Before you save" });
  const field = (currency: string) => before.getByRole("textbox", { name: `${currency} for 1 €` });

  const missing = await makeImport(page, file, twoCurrencies("2019-05-01")); // a day without rates
  await page.goto(`/import/${missing}`);
  await field("PLN").fill("5");
  await elsewhere(missing, { missing_rates: { JPY: "0.00625" } });
  await expect(field("JPY")).toBeHidden();
  await expect(field("PLN")).toHaveValue("5");
  await before.getByRole("button", { name: "Use this rate" }).click();
  await expect(before).toContainText("1 € = 5 PLN");

  for (const [currency, per_eur] of [["PLN", "4"], ["JPY", "160"]]) await change(page, "PUT", `/exchange-rates/${currency}/2026-11-03`, { per_eur });
  const known = await makeImport(page, file, twoCurrencies("2026-11-03"));
  await page.goto(`/import/${known}`);
  await before.getByRole("button", { name: "Enter a rate" }).click();
  await field("PLN").fill("5");
  await elsewhere(known, { rates: { JPY: "0.00625" } });
  await expect(field("JPY")).toBeHidden();
  await expect(field("PLN")).toHaveValue("5");
  await before.getByRole("button", { name: "Use this rate" }).click();
  await expect(before).toContainText("1 € = 5 PLN");
  await before.getByRole("button", { name: "Use the rate of the day" }).click();
  await expect(before).toContainText("1 € = 4 PLN");
  await expect(field("PLN")).toBeHidden(); // it opens only when somebody asks for it
});

test("the rate of an order goes with its day, also after another detail was changed", async ({ page }) => {
  const file = await ownFile(page, "Rate");
  for (const [day, per_eur] of [["2026-11-02", "1.6"], ["2026-11-03", "1.5"]]) {
    await page.request.put(`/api/v1/exchange-rates/CAD/${day}`, { data: { per_eur }, headers: { "X-OpenYuGi-Client": "web" } });
  }
  const id = await makeImport(page, file, order(reference()));
  const rate = async () => ((await (await page.request.get(`/api/v1/imports/${id}`)).json()) as { order: object }).order;
  await page.request.patch(`/api/v1/imports/${id}`, { data: { order: { currency: "CAD" } }, headers: { "X-OpenYuGi-Client": "web" } });
  await page.goto(`/import/${id}`);
  await page.getByText("Order details").first().click();
  const field = page.getByLabel("CAD for 1 €");
  await expect(field).toHaveValue("1.5");
  const keep = page.getByRole("button", { name: "Keep these details" });
  await page.getByLabel("Seller").fill("Other Cards");
  await keep.click();
  await expect.poll(rate).toMatchObject({ seller: "Other Cards", fx_source: "hand", fx_day: "2026-11-03" });
  await expect(page.getByLabel("Seller")).toHaveValue("Other Cards");
  await page.getByLabel("Date", { exact: true }).fill("2.11.2026");
  await expect(field).toHaveValue("1.6");
  await keep.click();
  await expect.poll(rate).toMatchObject({ date: "2026-11-02", fx_rate: "0.625", fx_source: "hand", fx_day: "2026-11-02" });
});

test("each row of a table takes the rate of its own day, and the page says which", async ({ page }) => {
  const file = await ownFile(page, "Days");
  await page.request.put("/api/v1/exchange-rates/CAD/2026-11-03", { data: { per_eur: "1.5" }, headers: { "X-OpenYuGi-Client": "web" } });
  const id = await makeImport(page, file, `Name;Set code;Rarity;Quantity;Price;Purchase date;Comment\nCrimson Dragon 3;DS13-EN003;Ultra Rare;1;3,00 CAD;2026-11-03;${reference()}\nEmerald Dragon 5;DS15-EN005;Starlight Rare;1;3,20 CAD;;\n`);
  await page.goto(`/import/${id}`);
  const before = page.getByRole("region", { name: "Before you save" });
  await expect(before).toContainText("1 price in CAD, with the rate of 3 November 2026: 1 € = 1.5 CAD");
  await expect(before).toContainText("1 price in CAD without a date, so today's rate is used: 1 € = 1.6 CAD");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await before.getByRole("button", { name: "Enter a rate" }).click();
  await before.getByLabel("CAD for 1 €").fill("2");
  await before.getByRole("button", { name: "Use this rate" }).click();
  await expect(before).toContainText("2 prices in CAD, with the rate you entered: 1 € = 2 CAD");
  await before.getByRole("button", { name: "Use the rate of the day" }).click();
  await expect(before).toContainText("without a date");
  await page.goto(`/import/${id}/rows`);
  await expect(rows(page).filter({ hasText: "Crimson" })).toContainText("1 € = 1.5 CAD on 3 November 2026");
  await expect(rows(page).filter({ hasText: "Emerald" })).toContainText("1 € = 1.6 CAD today, no date");
  await expectNoSidewaysScroll(page);
  await page.goto(`/import/${id}`);
  await saveButton(page, "Import 2 copies").click();
  await expect(message(page).getByText(/2 copies added/)).toBeVisible();
  expect((await entriesIn(page, file)).map(({ purchase_price: price }) => price)).toEqual([2, 2]);
});

test("a rate entered for prices without one leaves the others the rate of their day", async ({ page }) => {
  const file = await ownFile(page, "Some without");
  // A currency of its own: the other tests know rates of the others.
  await page.request.put("/api/v1/exchange-rates/NOK/2026-11-03", { data: { per_eur: "12" }, headers: { "X-OpenYuGi-Client": "web" } });
  const id = await makeImport(page, file, `Name;Set code;Rarity;Quantity;Price;Purchase date;Comment\nCrimson Dragon 3;DS13-EN003;Ultra Rare;1;24,00 NOK;2026-11-03;${reference()}\nEmerald Dragon 5;DS15-EN005;Starlight Rare;1;24,00 NOK;2019-05-01;\n`);
  await page.goto(`/import/${id}`);
  const before = page.getByRole("region", { name: "Before you save" });
  await expect(before).toContainText("1 price in NOK. What was it worth?");
  const field = before.getByRole("textbox", { name: "NOK for 1 €" });
  await expect(field).toHaveAccessibleDescription(/Only for the prices without a rate\. The others keep the rate of their day\./);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await field.fill("6");
  await before.getByRole("button", { name: "Use this rate" }).click();
  await before.getByRole("button", { name: "Change the entered rate" }).click();
  await field.fill("8");
  await before.getByRole("button", { name: "Use this rate" }).click();
  await expect(before).toContainText("1 price in NOK, with the rate you entered: 1 € = 8 NOK");
  await expect(before).toContainText("1 price in NOK, with the rate of 3 November 2026: 1 € = 12 NOK");
  await saveButton(page, "Import 2 copies").click();
  await expect(message(page).getByText(/2 copies added/)).toBeVisible();
  expect((await entriesIn(page, file)).map(({ purchase_price: price }) => price).toSorted()).toEqual([2, 3]);
});

test("a backup brings back prices too, and the page says so", async ({ page }) => {
  const own = { card_id: 1003, set_code: "DS13-EN003", rarity: "Ultra Rare", variant_id: "v3-0", image_id: 1003, quantity: 2 };
  const file = await ownFile(page, "Backup", [own], ["Blue Binder"]);
  const there = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}`)).json()) as { cards: { variants: { entries: Record<string, unknown>[] }[] }[] };
  Object.assign(there.cards[0]!.variants[0]!.entries[0]!, { purchase_price: 55, priced_quantity: 1, purchase_date: "2020-05-05", market_value: 70, storage_position: "P1-S2" });
  Object.assign(there, { storage_definitions: [] });
  const id = await makeImport(page, file, JSON.stringify(there), {}, "backup.json");
  await page.goto(`/import/${id}`);
  await page.getByLabel("What to do").selectOption("replace");
  await expect(page.getByText("Entries with other values")).toBeVisible();
  await expect(page.getByText("1 storage is not in the file. It stays, empty.")).toBeVisible();
  await saveButton(page, "Replace 2 copies").click();
  await expect(message(page).getByText("1 entry changed, 1 empty storage kept")).toBeVisible();
  expect(await entriesIn(page, file)).toMatchObject([{ quantity: 2, purchase_price: 55, priced_quantity: 1, purchase_date: "2020-05-05", market_value: 70, storage_position: "P1-S2" }]);
});

test("a day that can be read in two ways is entered; the same file again is told; the focus goes to the heading", async ({ page }) => {
  const file = await ownFile(page, "Again");
  const text = `Name;Set code;Rarity;Quantity;Purchase date;Comment\nCrimson Dragon 3;DS13-EN003;Ultra Rare;1;03/11/2026;${reference()}\n`;
  const known = ["collections", "preferences"].map((part) => page.waitForResponse((answer) => new URL(answer.url()).pathname === `/api/v1/${part}`));
  await page.goto("/import");
  for (const answer of known) await (await answer).finished(); // only then the page knows which one is open; a file that comes before asks for it
  await page.locator('input[type="file"]').setInputFiles({ name: "again.csv", mimeType: "text/csv", buffer: Buffer.from(text) });
  await expect(page).toHaveURL(/\/import\/imp-/);
  await expect(page.getByLabel("Save to")).toHaveValue(file); // the collection that is open
  await page.getByRole("link", { name: "Check", exact: true }).click();
  await rows(page).getByRole("button", { name: /^Crimson Dragon 3/ }).first().click();
  const dialog = page.getByRole("dialog", { name: "Crimson Dragon 3" });
  await expect(dialog.getByText("can be read in two ways")).toBeVisible();
  await dialog.getByLabel("Bought on").fill("3.11.2026");
  await dialog.getByLabel("Market price").fill("4,20");
  await dialog.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(dialog).toBeHidden();
  await saveButton(page, "Import 1 copy").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  expect(await entriesIn(page, file)).toMatchObject([{ purchase_date: "2026-11-03", market_value: 4.2 }]);
  await page.goto("/import");
  await page.locator('input[type="file"]').setInputFiles({ name: "again.csv", mimeType: "text/csv", buffer: Buffer.from(text) });
  await expect(page.getByText(/^This file was imported already, on /)).toBeVisible();
  await expect(page.getByRole("link", { name: "View it" })).toBeVisible();
  await page.goto("/import");
  await page.locator('input[type="file"]').setInputFiles({ name: "cards.xlsx", mimeType: "application/octet-stream", buffer: Buffer.from("PK\u0003\u0004 rest") });
  await expect(page.getByRole("alert").filter({ hasText: "save it as CSV" })).toBeVisible();
});

test("the focus goes to the heading too when the saved import is shown before the answer arrives", async ({ page }) => {
  const id = await makeImport(page, await ownFile(page, "Late answer"), `Name;Set code;Rarity;Quantity;Comment\nCrimson Dragon 3;DS13-EN003;Ultra Rare;1;${reference()}\n`);
  await page.goto(`/import/${id}`);
  let answer!: () => void;
  const held = new Promise<void>((resolve) => (answer = resolve));
  await page.route(`**/api/v1/imports/${id}/commit`, async (route) => {
    const response = await route.fetch();
    await held;
    await route.fulfill({ response });
  });
  await saveButton(page, "Import 1 copy").click();
  await expect(saveButton(page, "Import 1 copy")).toBeHidden(); // told by the live updates
  answer();
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
});

test("open rows are saved as a file, and a new collection is made for an import", async ({ page }) => {
  const id = await makeImport(page, await ownFile(page, "Open rows"), TABLE);
  await page.goto(`/import/${id}`);
  const waiting = page.waitForEvent("download");
  await page.getByRole("button", { name: "Open rows as a file" }).click();
  const saved = await waiting;
  expect(saved.suggestedFilename()).toBe("import-open.csv");
  const parts: string[] = [];
  for await (const part of await saved.createReadStream()) parts.push(`${part}`);
  expect(parts.join("").trimEnd().split("\r\n")).toEqual([expect.stringContaining("Name;Set code;Rarity;Quantity;Language;Condition;Price;Storage;Line;What is open"), expect.stringMatching(/^Nobody Knows This 1;ZZ99-EN001;.*;5;./)]);
  await page.getByLabel("Save to").selectOption({ label: "New collection" });
  const dialog = page.getByRole("dialog");
  const name = `Made here ${test.info().project.name} ${Date.now()}`;
  await dialog.getByRole("textbox").fill(name);
  await dialog.getByRole("button", { name: /^Create/ }).click();
  await expect(dialog).toBeHidden();
  await expect.poll(async () => page.getByLabel("Save to").inputValue()).toContain(name);
  await saveButton(page, "Import 4 copies").click();
  await expect.poll(() => copiesIn(page, `${name}.json`)).toBe(4);
});

test("the lines of an order that nobody could match are saved as a file, with the reason", async ({ page }) => {
  const id = await makeImport(page, await ownFile(page, "Open lines"), order(reference()));
  await page.goto(`/import/${id}`);
  const waiting = page.waitForEvent("download");
  await page.getByRole("button", { name: "Open rows as a file" }).click();
  const saved = await waiting;
  expect(saved.suggestedFilename()).toBe("import-open.txt");
  const parts: string[] = [];
  for await (const part of await saved.createReadStream()) parts.push(`${part}`);
  expect(parts.join("")).toMatch(/^# .+\n1 Unknown Thing 999 EN NM XYZ C 1,00 EUR$/m);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("the kind of a file can be said when it is not recognized", async ({ page }) => {
  await ownFile(page, "Kind", [], ["Blue Binder"]);
  await page.goto("/import");
  await page.getByLabel("Kind", { exact: true }).selectOption({ label: "Scan session" });
  const text = { name: "cards.txt", mimeType: "text/plain", buffer: Buffer.from(TABLE) };
  await page.locator('input[type="file"]').setInputFiles(text);
  await expect(page.getByRole("alert").filter({ hasText: /./ })).toBeVisible();
  await expect(page).toHaveURL(/\/import$/);
  await page.getByLabel("Kind", { exact: true }).selectOption({ label: "Table" });
  await expectAccessible(page);
  await page.locator('input[type="file"]').setInputFiles(text);
  await expect(page).toHaveURL(/\/import\/imp-/);
  await expect(page.getByText("4 rows read: 1 to decide.")).toBeVisible();
});

/** Stays on the import while something else from this tab is still being saved; `held` lets that finish. */
async function savingElsewhere(page: Page, id: string) {
  const [sent, held] = [later(), later()];
  // Something that leaves this import and its collection alone; the server itself hears nothing of it.
  await page.route("**/api/v1/settings/app", async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    const now = await route.fetch({ method: "GET", postData: "" });
    sent.resolve();
    await held.promise;
    await route.fulfill({ response: now }).catch(() => undefined);
  });
  await openSignedIn(page, "/settings?tab=general");
  const language = page.getByLabel("Language of card texts");
  const general = page.locator("summary", { hasText: "General" }); // below 900 px the part is closed
  await expect(async () => { // the part opens a moment after the page is there
    if (!(await language.isVisible())) await general.click({ timeout: 1000 });
    await expect(language).toBeVisible({ timeout: 2000 });
  }).toPass();
  await language.selectOption("de");
  await sent.promise;
  await page.evaluate((to) => {
    history.pushState({}, "", to);
    dispatchEvent(new PopStateEvent("popstate"));
  }, `/import/${id}`);
  return held;
}

test("a press on Import waits while something else from this tab is being saved", async ({ page }) => {
  const file = await ownFile(page, "Waits", [], ["Blue Binder"]);
  const held = await savingElsewhere(page, await makeImport(page, file, TABLE));
  await saveButton(page, "Import 4 copies").click();
  held.resolve();
  await expect(message(page).getByText(/4 copies added/)).toBeVisible();
});

test("a press that waited saves only into what was shown when it was made", async ({ page }) => {
  const file = await ownFile(page, "Shown", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  const held = await savingElsewhere(page, id);
  await saveButton(page, "Import 4 copies").click();
  await change(page, "POST", `/collections/${file}/batch`, { operations: [{ op: "add", quantity: 1, card_id: 1024, set_code: "DS18-EN024", rarity: "Common" }] });
  const loaded = page.waitForResponse((answer) => new URL(answer.url()).pathname === `/api/v1/imports/${id}`);
  await makeImport(page, file, TABLE); // news about imports: the page loads this one anew, with the collection as it is now
  await loaded;
  await page.waitForTimeout(200);
  held.resolve();
  await expect(page.getByRole("alert").filter({ hasText: /changed/ })).toBeVisible();
  expect(await copiesIn(page, file)).toBe(1);
});

test("a double press on Import saves once, also when the answer comes at once", async ({ page }) => {
  const file = await ownFile(page, "Twice", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  let commits = 0;
  page.on("request", (request) => { if (request.url().includes(`/imports/${id}/commit`)) commits++; });
  await page.goto(`/import/${id}`);
  // The second press comes when the page has drawn once more, and before it has heard that the first one is on its way.
  await saveButton(page, "Import 4 copies").evaluate(async (button: HTMLButtonElement) => {
    button.click();
    await new Promise<void>((drawn) => queueMicrotask(drawn));
    button.click();
  });
  await expect(message(page).getByText(/4 copies added/)).toBeVisible();
  await page.waitForTimeout(1000); // a kept press would be sent by now
  expect(commits).toBe(1);
  await expect(page.getByText("This was already saved")).toHaveCount(0);
});

test("a press while a correction of this import is on its way is not kept", async ({ page }) => {
  const file = await ownFile(page, "Refused", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  const [sent, held] = [later(), later()];
  await page.route(`**/api/v1/imports/${id}?*`, async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    sent.resolve();
    await held.promise;
    await route.fulfill({ status: 422, contentType: "application/json", body: JSON.stringify({ code: "invalid", detail: "Not this way." }) });
  });
  let commits = 0;
  page.on("request", (request) => { if (request.url().includes(`/imports/${id}/commit`)) commits++; });
  await page.goto(`/import/${id}`);
  await page.getByLabel("What to do").selectOption("replace");
  await sent.promise;
  const button = saveButton(page, "Import 4 copies");
  await expect(button).toHaveAttribute("aria-busy", "true");
  await button.dispatchEvent("click"); // by coordinates the press can land on the bar below while the page settles
  held.resolve();
  await expect(page.getByText("Not this way.")).toBeVisible();
  await expect(button).not.toHaveAttribute("aria-busy", "true");
  await page.waitForTimeout(500); // a kept press would be sent now
  expect(commits).toBe(0);
  expect(await copiesIn(page, file)).toBe(0);
});

test("a file that is chosen before the open collection is known goes into it", async ({ page }) => {
  await ownFile(page, "Early", [], []);
  const held = later();
  await page.route("**/api/v1/collections", async (route) => {
    if (route.request().method() === "GET") await held.promise;
    await route.fallback();
  });
  await openSignedIn(page, "/import");
  const sent = page.waitForRequest((request) => request.method() === "POST" && request.url().endsWith("/api/v1/imports"));
  await page.locator("input[type=file]").setInputFiles({ name: "cards.csv", mimeType: "text/csv", buffer: Buffer.from(TABLE) });
  await page.waitForTimeout(500);
  held.resolve();
  expect((await sent).postDataJSON().options?.collection).toContain("Early");
});

test("a table with one line has one row", async ({ page }) => {
  const file = await ownFile(page, "One");
  const id = await makeImport(page, file, "Aaa;Bbb\nCrimson Dragon 3;DS13-EN003\n", {}, "one.csv");
  await page.goto(`/import/${id}/columns`);
  await expect(page.getByText("one.csv, 1 row", { exact: true })).toBeVisible();
});

test("a wrong number of copies keeps the import from being saved, also on a phone", async ({ page }) => {
  const file = await ownFile(page, "Wrong", [], ["Blue Binder"]);
  const id = await makeImport(page, file, TABLE);
  await page.goto(`/import/${id}/rows`);
  await page.getByRole("textbox", { name: "Copies of Crimson Dragon 3" }).fill("1,5");
  await saveButton(page, /^Import \d+ copies/).click();
  await expect(page.getByText("Enter a whole number from 1 to 100,000")).toBeVisible();
  await expect(message(page).getByText(/added/)).toHaveCount(0);
  expect(await copiesIn(page, file)).toBe(0);
});

test("a wrong number in one row does not stop the window of another row", async ({ page }) => {
  const id = await makeImport(page, await ownFile(page, "Other row", [], ["Blue Binder"]), TABLE);
  await page.goto(`/import/${id}/rows`);
  await page.getByRole("textbox", { name: "Copies of Crimson Dragon 3" }).fill("1,5");
  await page.getByRole("button", { name: /^Hollow Dragon 4/ }).first().click();
  const window = page.getByRole("dialog", { name: "Hollow Dragon 4" });
  await window.getByLabel("Copies", { exact: true }).fill("2");
  await window.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(window).toBeHidden();
});

test("the number that keeps the import from being saved is brought into view", async ({ page }) => {
  test.skip(!isPhone(page), "the button stays beside the rows on a wider screen");
  const lines = Array.from({ length: 30 }, (_, at) => `Crimson Dragon 3;DS13-EN003;Ultra Rare;1;English;Near Mint;${at + 1},00;Blue Binder`);
  const id = await makeImport(page, await ownFile(page, "Far", [], ["Blue Binder"]), [TABLE.split("\n")[0], ...lines].join("\n"));
  await page.goto(`/import/${id}/rows`);
  await page.getByRole("textbox", { name: "Copies of Crimson Dragon 3" }).nth(12).fill("1,5");
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await saveButton(page, /^Import \d+ copies/).click();
  await expect(page.getByText("Enter a whole number from 1 to 100,000")).toBeInViewport({ ratio: 1 });
});

test("an older list of the Cards page: its price is said to be left out, without unfolding, and can be chosen", async ({ page }) => {
  const older = "name,card_id,set_code,rarity,language,condition,first_edition,quantity,storage,position,price,currency\r\n" +
    "Emerald Dragon 5,1005,DS1-EN005,Common,EN,Near Mint,false,1,,,9.50,EUR\r\n";
  const id = await makeImport(page, await ownFile(page, "Older", [], []), older);
  await page.goto(`/import/${id}`);
  await expect(page.getByText("Prices not imported: this looks like an OpenYuGi export, where the price is the market price.")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("link", { name: "Choose the column", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Columns", level: 1 })).toBeVisible();
});
