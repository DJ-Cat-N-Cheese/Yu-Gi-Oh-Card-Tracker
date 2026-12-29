import type { Page } from "@playwright/test";

import { change, expectAccessible } from "../app/helpers";
import { emptySession, expect, scanned, test } from "../scan/session";
import { dialog, noSealed, opened, openingsNow, product, productsNow } from "./helpers";

const undo = (page: Page) => page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Undo", exact: true }).first();
const sealed = async (page: Page) => (await productsNow(page)).map(({ stock }) => stock.sealed).toSorted();

let file = "";
test.beforeEach(async ({ page }) => {
  file = await emptySession(page, "More of sealed");
  await noSealed(page);
});
test.afterEach(({ page }) => noSealed(page));

test("a case is unpacked into its displays, and packed again by undo", async ({ page }) => {
  const display = await product(page, "Inner Box", { copies: 0 });
  await product(page, "Big Case", { type: "case", set_codes: [], packs_per_box: null, cards_per_pack: null, fixed_count: null, boxes_per_case: 12, contains_product_id: display, total: "600.00" });
  await page.goto("/sealed");
  await page.getByRole("button", { name: /^Unpack.*Big Case/ }).click();
  await expect(dialog(page).getByText(/12 closed displays/)).toBeVisible();
  await dialog(page).getByRole("button", { name: "Unpack", exact: true }).click();
  await expect.poll(() => sealed(page)).toEqual([0, 12]);
  await undo(page).click();
  await expect.poll(() => sealed(page)).toEqual([0, 1]);
});

test("closed packs are taken out and put back; at the end each one gets its own answer", async ({ page }) => {
  const id = await opened(page, "Pack Box", { packs_per_box: 5 });
  await page.goto(`/sealed/openings/${id}`);
  const more = page.getByRole("button", { name: "More about Pack Box" });
  const closed = async () => (await openingsNow(page))[0]?.packs.unopened;
  await more.click();
  await page.getByRole("menuitem", { name: /^Take closed packs out/ }).click();
  await dialog(page).getByRole("button", { name: "One more" }).click();
  await dialog(page).getByRole("button", { name: "Take out 2 packs" }).click();
  await expect.poll(closed).toBe(3);
  await more.click();
  await page.getByRole("menuitem", { name: /^Put packs back/ }).click();
  await dialog(page).getByRole("button", { name: "Put back 1 pack" }).click();
  await expect.poll(closed).toBe(4);
  await scanned(page, { number: 12 }, { number: 28 });
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  const left = dialog(page).getByRole("group", { name: "The 3 closed packs" });
  await expect(left.getByRole("status")).toHaveText("3");
  await left.getByRole("textbox", { name: "Lost" }).fill("1");
  await left.getByRole("textbox", { name: "Lost" }).press("Enter"); // takes over the number, but does not finish yet
  await expect(left.getByRole("status")).toHaveText("2");
  await left.getByRole("group", { name: "Sold" }).getByRole("button", { name: "One more" }).click();
  await expect(left.getByRole("status")).toHaveText("1");
  await left.getByRole("textbox", { name: "Given away" }).fill("7"); // more than there are: said, not changed
  await left.getByRole("textbox", { name: "Given away" }).press("Enter");
  await expect(left.getByText("Enter a whole number from 0 to 1")).toBeVisible();
  await expect(left.getByRole("status")).toHaveText("1");
  await left.getByRole("textbox", { name: "Given away" }).fill("1");
  await left.getByRole("textbox", { name: "Given away" }).press("Enter");
  await expect(left.getByRole("status")).toHaveText("0");
  await left.getByRole("group", { name: "Given away" }).getByRole("button", { name: "One less" }).click();
  await expectAccessible(page);
  await dialog(page).getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page)).toBeVisible(); // the price is missing
  await dialog(page).getByRole("textbox", { name: /^Sold for/ }).fill("9,50");
  await dialog(page).getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(async () => (await openingsNow(page))[0]?.status).toBe("finished");
  expect((await productsNow(page)).map(({ stock }) => [stock.sealed, stock.sold, stock.gone]).toSorted()).toEqual([[0, 0, 0], [2, 1, 1]]);
  await more.click();
  await page.getByRole("menuitem", { name: /^Open again/ }).click();
  await expect(page.getByRole("button", { name: "Finish", exact: true })).toBeVisible();
});

test("name and packs are changed; it was not opened after all, and undo opens it again", async ({ page }) => {
  const id = await opened(page, "Wrongly Open");
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("button", { name: "More about Wrongly Open" }).click();
  await page.getByRole("menuitem", { name: /^Change/ }).click();
  await dialog(page).getByRole("textbox", { name: "Name", exact: true }).fill("Better Name");
  await dialog(page).getByRole("textbox", { name: "Packs", exact: true }).fill("3");
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("heading", { name: "Better Name", level: 1 })).toBeVisible();
  expect(await openingsNow(page)).toMatchObject([{ name: "Better Name", packs: { unopened: 3 } }]);
  await page.getByRole("button", { name: "More about Better Name" }).click();
  await page.getByRole("menuitem", { name: /^It was not opened/ }).click();
  await expect(page).toHaveURL(/\/sealed$/);
  await expect.poll(() => openingsNow(page)).toEqual([]);
  expect(await sealed(page)).toEqual([1]);
  await undo(page).click();
  await expect.poll(async () => (await openingsNow(page)).length).toBe(1);
});

test("the value of a pulled card is entered by hand", async ({ page }) => {
  const id = await opened(page, "Value Box");
  await scanned(page, { number: 12 });
  await page.goto(`/sealed/openings/${id}/cards`);
  await page.getByRole("button", { name: /^Change / }).first().click();
  await page.getByRole("menuitem", { name: "Wrong printing or value" }).click();
  await dialog(page).getByLabel("Value on the opening day").selectOption("own");
  await dialog(page).getByRole("textbox", { name: "Value", exact: true }).fill("7,25");
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("list", { name: "Cards of pack 1" })).toContainText("€7.25");
  await undo(page).click();
  await expect(page.getByRole("list", { name: "Cards of pack 1" })).not.toContainText("€7.25");
});

test("the cards in every copy are listed, and ticked off instead of scanned", async ({ page }) => {
  await product(page, "Fixed Deck", { type: "structure_deck", packs_per_box: null, cards_per_pack: null, fixed_count: 4 });
  await page.goto("/sealed");
  await page.getByRole("button", { name: "More about Fixed Deck" }).click();
  await page.getByRole("menuitem", { name: "Cards in every copy" }).click();
  // Its set has far more cards than lie in a copy, so none is ticked beforehand.
  await expect(dialog(page).getByText("0 of 4 cards")).toBeVisible();
  for (const at of [0, 1, 2, 3]) await dialog(page).getByRole("checkbox").nth(at).check({ force: true });
  await expect(dialog(page).getByText("4 of 4 cards")).toBeVisible();
  await dialog(page).getByRole("button", { name: "Save the list" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await page.getByRole("button", { name: /^Open it.*Fixed Deck/ }).click();
  await dialog(page).getByRole("button", { name: "Open, scan later" }).click();
  await expect(page.getByRole("region", { name: "In every copy" })).toBeVisible();
  await page.getByRole("region", { name: "In every copy" }).getByRole("button").first().click();
  await dialog(page).getByRole("button", { name: "Add to the collection" }).click();
  await expect.poll(async () => (await openingsNow(page))[0]?.cards.recorded).toBeGreaterThan(0);
});

test("a storage of the old kind becomes a product only when somebody says so", async ({ page }) => {
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/storage`, { name: "Old Display", type: "Sealed Product", set_code: "DS22" });
  await page.goto("/sealed");
  const old = page.getByRole("list", { name: "Storages of the old kind" });
  await expect(old).toContainText("Old Display");
  expect(await sealed(page)).toEqual([]);
  await page.getByRole("button", { name: /^Move to Sealed.*Old Display/ }).click();
  await dialog(page).getByRole("button", { name: "Move to Sealed" }).click();
  await expect.poll(() => sealed(page)).toEqual([1]);
  await expect(old).toHaveCount(0);
});

test("the photo of an old storage comes along; a picture is replaced, removed and brought back", async ({ page }) => {
  const buffer = await (await page.request.get("/media/cards/1001")).body();
  const picture = (name: string) => ({ name, mimeType: "image/png", buffer });
  const storage = `/api/v1/collections/${encodeURIComponent(file)}/storage`;
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/storage`, { name: "Old Display", type: "Sealed Product", set_code: "DS22" });
  const sent = await page.request.post(`${storage}/Old%20Display/image`, { headers: { "X-OpenYuGi-Client": "web" }, multipart: { file: picture("old.png") } });
  expect(sent.ok(), await sent.text()).toBe(true);
  await page.goto("/sealed");
  await page.getByRole("button", { name: /^Move to Sealed.*Old Display/ }).click();
  await expect(dialog(page)).toContainText("Its photo comes along.");
  await dialog(page).getByRole("button", { name: "Move to Sealed" }).click();
  const shown = page.locator(".sealed-tile .product-picture img");
  await expect(shown).toHaveAttribute("src", /\/image\?v=Old-Display/);
  await expect.poll(() => shown.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
  const before = await shown.getAttribute("src");
  const menu = async (entry: string) => {
    await page.getByRole("button", { name: "More about Old Display" }).click();
    await page.getByRole("menuitem", { name: entry }).click();
  };
  await menu("Change picture");
  await dialog(page).locator("input[type=file]").setInputFiles(picture("new.png"));
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect(shown).not.toHaveAttribute("src", before!);
  await menu("Change picture");
  await dialog(page).getByRole("button", { name: "Remove picture" }).click();
  await expect(page.locator(`.sealed-tile img[src*="/image?v="]`)).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Messages" }).getByText("Removed the picture of Old Display")).toBeVisible();
  await undo(page).click();
  await expect(shown).toHaveAttribute("src", /\/image\?v=/);
  await menu("Change picture");
  await expect(dialog(page).getByRole("img", { name: "The present one" })).toBeVisible();
});

test("a price nobody else has is entered by hand, and one copy is marked as sold from the product", async ({ page }) => {
  const name = `Own Price Box ${Date.now()}`;
  await product(page, name, { copies: 2, total: "20.00" });
  await page.goto("/sealed");
  const more = page.getByRole("button", { name: `More about ${name}` });
  await more.click();
  await page.getByRole("menuitem", { name: "Enter a price" }).click();
  const price = dialog(page);
  await price.getByRole("button", { name: "Save price" }).click();
  await expect(price.getByText(/^Enter an amount/).first()).toBeVisible();
  await expectAccessible(page);
  await price.getByLabel("Price for one closed copy").fill("35,50");
  await price.getByRole("button", { name: "Save price" }).click();
  await expect(price).toBeHidden();
  const tile = page.getByRole("article").filter({ hasText: name });
  await expect(tile).toContainText("35.50");
  await more.click();
  await page.getByRole("menuitem", { name: "Mark as sold" }).click();
  const sale = page.getByRole("dialog", { name: "Add entry" });
  await expect(sale.getByRole("radio", { name: "Sold", exact: true })).toBeChecked();
  await expect(sale.getByLabel("Product").locator("option:checked")).toHaveText(name);
  await sale.getByLabel("Received", { exact: true }).fill("40");
  await expect(sale.getByText("bought", { exact: false }).first()).toBeVisible();
  await expectAccessible(page);
  await sale.getByRole("button", { name: "Save sale" }).click();
  await expect(sale).toBeHidden();
  await expect(page).toHaveURL(/\/sealed\?product=/);
  await expect(page.getByRole("tab", { name: "Sold 1" })).toBeVisible();
  expect((await productsNow(page)).map(({ stock }) => [stock.sealed, stock.sold])).toEqual([[1, 1]]);
  await undo(page).click();
  await expect.poll(() => sealed(page)).toEqual([2]);
  await more.click();
  await page.getByRole("menuitem", { name: "Mark as sold" }).click();
  await sale.getByRole("button", { name: "Cancel" }).click();
  await expect(page).toHaveURL(/\/sealed\?product=/);
  await more.click();
  await page.getByRole("menuitem", { name: "Mark as sold" }).click();
  await expect(sale).toBeVisible();
  await page.goBack(); // closes the window, and the address is the one of the page that shows then
  await expect(sale).toBeHidden();
  await expect(page).toHaveURL(/\/sealed\?product=/);
  await page.reload();
  await expect(tile).toContainText("35.50");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await more.click();
  await page.getByRole("menuitem", { name: "Change", exact: true }).click();
  await dialog(page).getByLabel("Name", { exact: true }).fill(`Renamed ${name}`);
  await dialog(page).getByRole("button", { name: /^Save/ }).click();
  await expect(tile).toContainText(`Renamed ${name}`);
  await expect(tile).toContainText("35.50"); // the price goes with the product
});

test("a number that comes to fit when another one goes down is what is shown and saved", async ({ page }) => {
  await emptySession(page, "Limit");
  await noSealed(page);
  const id = await opened(page, "Limit Box", { packs_per_box: 4 });
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  const left = dialog(page).getByRole("group", { name: "The 4 closed packs" });
  await left.getByRole("textbox", { name: "Sold" }).fill("3");
  await left.getByRole("textbox", { name: "Sold" }).press("Enter");
  await left.getByRole("textbox", { name: "Lost" }).fill("2");
  await left.getByRole("textbox", { name: "Lost" }).press("Tab"); // the field is left with what does not fit
  await expect(left.getByText("Enter a whole number from 0 to 1")).toBeVisible();
  const fewer = left.getByRole("group", { name: "Sold" }).getByRole("button", { name: "One less" });
  for (let at = 0; at < 3; at++) await fewer.click();
  await expect(left.getByRole("textbox", { name: "Lost" })).toHaveValue("2");
  await expect(left.locator("output")).toHaveText("2"); // kept closed
  await dialog(page).getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(async () => (await productsNow(page)).map(({ stock }) => [stock.sealed, stock.gone]).toSorted()).toEqual([[0, 0], [2, 2]]);
});
