import { expect, type Locator, type Page } from "@playwright/test";

import { expectAccessible, expectNoSidewaysScroll, openSignedIn } from "../app/helpers";
import { draftOf, makeImport, ownFile } from "../import/draft";
import { copiesIn } from "../scan/session";
import { test } from "../quiet";
import { entriesOf, entryOf, line, message, ownName, record, send } from "./helpers";

/** Names, numbers and days are invented. */
const purchase = (seller: string, reference?: string) => `${reference ? `Purchase #${reference}\n` : ""}Arrived 09.11.2026 12:10
Seller - ${seller}
Unpaid: 03.11.2026 14:02 Paid: 04.11.2026 09:15 Sent: 06.11.2026 17:30 Arrived: 09.11.2026 12:10
Contents 5 articles
Article Value 11,50 EUR
Shipping 1,45 EUR
Total 12,95 EUR
Yugioh Singles:
2 Crimson Dragon 3 003 EN NM DS13 UR 3,00 EUR
2 Emerald Dragon 5 005 EN NM DS15 STR 2,20 EUR
1 Frozen Dragon 6 006 EN NM DS16 C 1,10 EUR
`;
let orders = 0;
const numbered = () => `${1_700_000_000 + (Date.now() % 90_000_000) + orders++}`;
const button = (place: Page | Locator, name: string | RegExp) => place.getByRole("button", { name, exact: typeof name === "string" });
const dialog = (page: Page, name: string) => page.getByRole("dialog", { name, exact: true });
const rows = (page: Page) => page.getByRole("region", { name: "Rows" }).getByRole("listitem");
const items = (page: Page) => page.getByRole("list", { name: "Items" }).getByRole("listitem");
const seen = (place: Locator) => place.filter({ visible: true }).first();

test("an order whose cards are partly there: found, added, missing, and a refund beside the line", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "There", [
    { card_id: 1003, set_code: "DS13-EN003", rarity: "Ultra Rare", variant_id: "v3-0", quantity: 2, storage_location: "Binder A" },
    { card_id: 1005, set_code: "DS15-EN005", rarity: "Starlight Rare", variant_id: "v5-0", quantity: 1, storage_location: "Binder A" },
  ], ["Binder A"]);
  const seller = ownName("Kartenhaus Nord");
  const id = await makeImport(page, file, purchase(seller));
  await page.goto(`/import/${id}`);
  const [crimson, emerald, frozen] = ["Crimson Dragon 3", "Emerald Dragon 5", "Frozen Dragon 6"].map((name) => rows(page).filter({ hasText: name })) as [Locator, Locator, Locator];
  await expect(page.getByText("3 of 5 cards are in your collection already, without a price.")).toBeVisible();
  await expect(page.getByRole("radio", { name: "Add these cards" })).toBeChecked(); // suggested, never chosen
  await button(page, "Enter the order number").click();
  const reference = numbered();
  await dialog(page, "Order number").getByLabel("Order number").fill(reference);
  await button(dialog(page, "Order number"), "Keep").click();
  await expect(page.getByText(reference, { exact: true })).toBeVisible();

  await page.getByRole("radio", { name: /^They are already in my collection/ }).check();
  await expect(crimson).toContainText("2 of 2 found in Binder A");
  await expect(emerald).toContainText("1 of 2 found in Binder A");
  await button(emerald, "Add it: Emerald Dragon 5").click();
  await expect(emerald).toContainText("1 of 2 found in Binder A, 1 will be added");
  await expect(frozen).toContainText("Not found");

  await button(rows(page), "Frozen Dragon 6").click();
  await dialog(page, "Frozen Dragon 6").getByRole("radio", { name: "Missing", exact: true }).check();
  await dialog(page, "Frozen Dragon 6").getByRole("checkbox", { name: "Not back yet" }).check();
  await button(dialog(page, "Frozen Dragon 6"), "Done").click();
  await expect(frozen).toContainText("Missing");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await button(frozen, "Create refund for Frozen Dragon 6").click();
  await expect(dialog(page, "Create refund").getByLabel("Money back")).toHaveValue("1.10");
  await expectAccessible(page, "[role=dialog]");
  await button(dialog(page, "Create refund"), "Create").click();
  await button(frozen, "€1.10 back for Frozen Dragon 6, change").click();
  await button(dialog(page, "Refund"), "Remove refund").click();
  await button(frozen, "Create refund for Frozen Dragon 6").click();
  await button(dialog(page, "Create refund"), "Create").click();
  await expect(button(frozen, "€1.10 back for Frozen Dragon 6, change")).toBeVisible();
  await expectAccessible(page);
  const { saves } = await draftOf(page, id);
  await expect(page.getByText(/to claim back/)).toHaveCount(0);
  expect([(await send<{ money: { paid: string } }>(page, "GET", `/imports/${id}`)).money.paid, saves.cards, saves.prices]).toEqual(["11.85", 1, 2]);

  await seen(page.getByRole("button", { name: "Save: 1 card added, prices for 3 cards" })).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4);
  const [entry] = (await entriesOf(page, reference)).entries;
  expect(await entryOf(page, entry!.id)).toMatchObject({ refunded: "1.10", total: "12.95" });
  await button(page, "Undo import").click();
  await expect.poll(() => copiesIn(page, file)).toBe(3);
});

test("a parcel that was not complete: missing, and the money for it, on the page of the purchase", async ({ page }) => {
  const id = await record(page, { type: "buy", counterparty: ownName("Papierdrache"), lines: [line(147, 2, "8.00", { expected: 2 }), line(148, 1, "3.00", { expected: 1 })] });
  await openSignedIn(page, `/money/purchases/${id}`);
  const first = items(page).first();
  await expect(first).toContainText("2 on the way");
  await expect(button(items(page), /missing$/)).toHaveCount(0); // nothing came yet
  await button(page, "Arrived").click();
  const arrived = dialog(page, "What arrived?");
  await arrived.getByRole("textbox", { name: /7, of 2$/ }).fill("1");
  await button(arrived, "Save").click();
  await button(first, /missing$/).click();
  const missing = page.getByRole("dialog", { name: /is missing$/ });
  await expect(missing.getByLabel("Money back", { exact: true })).toHaveValue("4.00");
  await expectAccessible(page, "[role=dialog]");
  await missing.getByRole("checkbox", { name: "Not back yet" }).check();
  await button(missing, "Save").click();
  await expect(first).toContainText("1 of 2 missing");
  await expect(first).not.toContainText("on the way");
  await expectAccessible(page);

  await button(first, /^Create refund/).click();
  await expect(dialog(page, "Create refund").getByLabel("Money back")).toHaveValue("4.00");
  await button(dialog(page, "Create refund"), "Create").click();
  await expect(message(page).getByText("Order changed").first()).toBeVisible();
  await button(first, /^€4\.00 back/).click();
  await dialog(page, "Refund").getByLabel("Money back").fill("3.50");
  await button(dialog(page, "Refund"), "Done").click();
  await expect(button(first, /^€3\.50 back/)).toBeVisible();
  expect(await entryOf(page, id)).toMatchObject({ refunded: "3.50", not_received: 0 }); // nothing is owed any more
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await button(first, /^€3\.50 back/).click();
  await button(dialog(page, "Refund"), "Remove refund").click();
  await expect(button(first, /^Create refund/)).toBeVisible();
  expect(await entryOf(page, id)).toMatchObject({ refunded: "0.00", not_received: 1 }); // still missing
});

test("an order that was saved without its number is asked about, and only gets what is new", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Number");
  const [seller, reference] = [ownName("Kartenhaus Sued"), numbered()];
  await page.goto(`/import/${await makeImport(page, file, purchase(seller))}`);
  await seen(button(page, "Import 5 copies")).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  await page.goto(`/import/${await makeImport(page, file, purchase(seller, reference))}`);
  await expect(page.getByText(/^This looks like the order of 4 November 2026, saved without a number\. Add the number\?/)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);
  await expectAccessible(page);
  await button(page, "Add to that order").click();
  await expect(page.getByText(/^Added to the order\. Its cards/)).toBeVisible();
  const { entries } = await entriesOf(page, seller);
  expect(await Promise.all(entries.map(async (entry) => (await entryOf(page, entry.id)).reference))).toEqual([reference]);
  expect(await copiesIn(page, file)).toBe(5);
});
