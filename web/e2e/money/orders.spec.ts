import { expect, type Page } from "@playwright/test";

declare const process: { pid: number }; // no Node types are installed

import { expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn } from "../app/helpers";
import { makeImport, ownFile } from "../import/draft";
import { test } from "../quiet";
import { entriesOf, entryOf, line, list, message, ownName, record, row, send } from "./helpers";

/** The layout of a downloaded purchase. Names, numbers and days are invented. No other test may scan these two cards: a
 * scanned card that is still on its way in an order is asked about, and all tests share one server. */
const purchase = (reference: string, seller: string, state: "sent" | "arrived" | "paid") => `Purchase #${reference}
${{ paid: "Paid 04.11.2026 09:15", sent: "Sent 06.11.2026 17:30", arrived: "Arrived 09.11.2026 12:10" }[state]}
Seller - ${seller}
Erika Beispiel
Musterweg 12a
00000 Musterstadt
Germany
Unpaid: 03.11.2026 14:02 Paid: 04.11.2026 09:15 ${state === "paid" ? "Not yet sent" : "Sent: 06.11.2026 17:30"} ${state === "arrived" ? "Arrived: 09.11.2026 12:10" : "Not yet arrived"}
Contents 4 articles
Article Value 6,20 EUR
Shipping 1,45 EUR
Total 7,65 EUR
${state === "paid" ? "" : "Tracking Code LX000000000DE\n"}Yugioh Singles:
2 Crimson Serpent 171 171 EN NM DS21 UR First Edition 3,00 EUR
2 Hollow Serpent 172 172 EN EX DS22 SCR 0,10 EUR
`;
let orders = 0;
const numbered = () => `2${`${process.pid % 100_000}`.padStart(5, "0")}${`${orders++}`.padStart(4, "0")}`; // by the process: tests run at the same time
const aside = (page: Page) => page.getByRole("region", { name: "Order", exact: true });

const quantities = (part: unknown): number =>
  Array.isArray(part) ? part.reduce<number>((sum, one) => sum + quantities(one), 0)
    : part !== null && typeof part === "object" ? Object.entries(part).reduce((sum, [key, value]) => sum + (key === "quantity" ? Number(value) : quantities(value)), 0) : 0;
const copiesIn = async (page: Page, file: string) => quantities(await send(page, "GET", `/collections/${encodeURIComponent(file)}`));

test("an order on its way waits, and its cards come with the parcel", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Way");
  const [reference, seller] = [numbered(), ownName("Kartenhaus Nord")];
  const id = await makeImport(page, file, purchase(reference, seller, "sent"));
  await page.goto(`/import/${id}`);
  await expect(page.getByRole("heading", { level: 1, name: "Cardmarket order" })).toBeVisible();
  const order = aside(page);
  await expect(order.getByText("6 November 2026, 17:30")).toBeVisible();
  await expect(order.getByRole("switch", { name: "The parcel has arrived" }).or(order.getByRole("checkbox", { name: "The parcel has arrived" }))).not.toBeChecked();
  await expect(order.getByText("The cards wait until you mark the parcel as arrived")).toBeVisible();
  await expect(page.getByText("Musterweg")).toHaveCount(0);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Save the order" }).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  const [entry] = (await entriesOf(page, reference)).entries;
  expect(entry!.on_the_way).toBe(4);
  expect(await copiesIn(page, file)).toBe(0);

  await page.goto(`/money/purchases?q=${reference}`);
  await row(page, seller).click();
  const steps = page.getByRole("list", { name: "Way of this order" });
  await expect(steps.getByRole("listitem")).toHaveText([/^Ordered.*14:02$/, /^Paid.*09:15$/, /^Sent.*17:30$/, /^Arrivednot yet$/]);
  await expect(page.getByText(/Sent after 2 days, on the way for \d+ days, tracking LX000000000DE/)).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Arrived", exact: true }).click();
  const window = page.getByRole("dialog", { name: "What arrived?" });
  await expect(window.getByLabel(/^Put the cards into Way/)).toBeChecked();
  await window.getByRole("button", { name: "Save" }).click();
  await expect(message(page).getByText(/4 copies arrived, the cards are in Way/)).toBeVisible();
  await expect(steps.getByRole("listitem").last()).not.toHaveText(/not yet/);
  expect(await copiesIn(page, file)).toBe(4);
  await message(page).getByRole("button", { name: "Undo" }).first().click();
  await expect(steps.getByRole("listitem").last()).toHaveText(/not yet/);
  expect(await copiesIn(page, file)).toBe(0);
});

test("an imported order can take its cards along when it is deleted", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Gone");
  const reference = numbered();
  await page.goto(`/import/${await makeImport(page, file, purchase(reference, ownName("Kartenhaus Nord"), "arrived"))}`);
  await page.getByRole("button", { name: /^Import 4 copies/ }).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4);
  const [entry] = (await entriesOf(page, reference)).entries;
  await page.goto(`/money/purchases/${entry!.id}`);
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  const window = page.getByRole("dialog", { name: "Delete this order?" });
  await expect(window.getByRole("radio", { name: /Keep the cards/ })).toBeChecked();
  await window.getByRole("radio", { name: /Remove the cards too/ }).check();
  await expect(window.getByText("4 copies leave the collection")).toBeVisible();
  await expectAccessible(page);
  await window.getByRole("button", { name: "Delete order" }).click();
  await expect(window).toHaveCount(0);
  await expect.poll(() => copiesIn(page, file)).toBe(0);
  await message(page).getByRole("button", { name: "Undo" }).first().click();
  await expect.poll(() => copiesIn(page, file)).toBe(4);
  expect((await entriesOf(page, reference)).entries).toHaveLength(1);
});

test("a deleted order whose cards stayed is known again, and its cards come twice only if somebody says so", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Known");
  const reference = numbered();
  const text = purchase(reference, ownName("Kartenhaus Nord"), "arrived");
  const read = () => send<{ id: string; revision: number; base: string }>(page, "POST", "/imports", { text, options: { collection: file } });
  const first = await read();
  await send(page, "POST", `/imports/${first.id}/commit`, { revision: first.revision, base: first.base });
  const [entry] = (await entriesOf(page, reference)).entries;
  await send(page, "DELETE", `/purchases/${entry!.id}?remove_cards=false`);
  await send(page, "DELETE", `/imports/${first.id}`);
  expect(await copiesIn(page, file)).toBe(4);

  const second = await read();
  await page.goto(`/import/${second.id}`);
  await expect(page.getByText("You had this order before and deleted it. Its cards were kept.")).toBeVisible();
  await expect(page.getByRole("radio", { name: /They are already in my collection/ })).toBeChecked();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await page.getByText("Add these cards a second time").click();
  await expect(page.getByText("The cards of this order are added, also if they are there already.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import 4 copies/ }).filter({ visible: true }).first()).toBeVisible();
  await page.getByText("They are already in my collection").click();
  await page.getByRole("button", { name: /^(Fill in|Save the order)/ }).filter({ visible: true }).first().click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await copiesIn(page, file)).toBe(4);
});

test("deleting an order offers to take back the prices it gave to cards that were there", async ({ page }) => {
  await openSignedIn(page, "/import");
  const own = { card_id: 1171, set_code: "DS21-EN171", rarity: "Ultra Rare", variant_id: "v171-0", image_id: 1171, first_edition: true };
  const file = await ownFile(page, "Prices", [{ ...own, quantity: 3 }]);
  const prices = async () => JSON.stringify(await send(page, "GET", `/collections/${encodeURIComponent(file)}`)).match(/"(purchase_price|priced_quantity)":[^,}]*/g);
  const before = await prices();
  const reference = numbered();
  const id = await makeImport(page, file, purchase(reference, ownName("Kartenhaus Nord"), "arrived"), { mode: "prices_only" });
  await send(page, "PATCH", `/imports/${id}/rows/2`, { exclude: true });
  await page.goto(`/import/${id}`);
  await page.getByRole("button", { name: /^Fill in prices for 2 cards/ }).filter({ visible: true }).first().click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await prices()).not.toEqual(before);
  const [entry] = (await entriesOf(page, reference)).entries;
  await page.goto(`/money/purchases/${entry!.id}`);
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  const window = page.getByRole("dialog", { name: "Delete this order?" });
  const back = window.getByRole("switch", { name: "Take back the price it gave to 2 copies you had before" });
  await expect(back).not.toBeChecked();
  await expectAccessible(page);
  await back.click();
  await window.getByRole("button", { name: "Delete order" }).click();
  await expect(window).toHaveCount(0);
  await expect.poll(prices).toEqual(before);
});

test("the same order again brings its new dates, and never its cards", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Again");
  const [reference, seller] = [numbered(), ownName("Papierdrache")];
  await page.goto(`/import/${await makeImport(page, file, purchase(reference, seller, "paid"))}`);
  await page.getByRole("button", { name: "Save the order" }).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();

  await page.goto(`/import/${await makeImport(page, file, purchase(reference, seller, "arrived"))}`);
  const order = aside(page);
  await expect(order.getByText(/New in this document: sent 6 November 2026, 17:30; arrived 9 November 2026, 12:10; tracking LX000000000DE/)).toBeVisible();
  if (isPhone(page)) await expect(page.getByText(`The order ${reference} is already recorded.`).filter({ visible: true }).last()).toBeInViewport();
  await expect(order.getByText("The parcel has arrived")).toHaveCount(0);
  await order.getByRole("button", { name: "Add them to the order" }).click();
  await expect(page.getByText(/^Added to the order\. Its cards/)).toBeVisible();
  await page.getByRole("link", { name: "Show the order" }).click();
  await expect(page.getByRole("list", { name: "Way of this order" }).getByRole("listitem").last()).toHaveText(/12:10/);
  await expect(page.getByText("4 copies are still marked as on the way.")).toBeVisible();
  expect((await entriesOf(page, reference)).entries).toHaveLength(1);
  expect(await copiesIn(page, file)).toBe(0);

  // Once more, and without recording a purchase: only with a clear yes.
  await page.goto(`/import/${await makeImport(page, file, purchase(reference, seller, "arrived"), { record_purchase: false, arrived: true })}`);
  await expect(order.getByText("They are not added again.")).toBeVisible();
  const add = page.getByRole("button", { name: /^Import 4 copies/ });
  await expect(add).toHaveCount(0);
  await order.getByRole("button", { name: "Add them anyway" }).click();
  await expect(order.getByText("The cards of this order are added, also if they are there already.")).toBeVisible();
  await expect(add).toBeVisible();
});

test("paid, sent and the tracking code are written by hand", async ({ page }) => {
  await openSignedIn(page, "/money");
  const seller = ownName("Papierdrache");
  const id = await record(page, { type: "buy", counterparty: seller, lines: [line(3, 1, "2.00")] });
  await page.goto(`/money/purchases/${id}`);
  await page.getByRole("button", { name: "More for this entry" }).click();
  await page.getByRole("menuitem", { name: /^Edit/ }).click();
  const window = page.getByRole("dialog", { name: "Edit order" });
  await window.getByLabel("Sent", { exact: true }).fill("30.10.2026");
  await window.getByLabel("Paid on", { exact: true }).fill("2.11.2026");
  await expect(window.getByText("This is before the order")).toBeVisible();
  await window.getByLabel("Sent", { exact: true }).fill("3.11.2026");
  await window.getByText("More", { exact: true }).click();
  await window.getByLabel("Tracking code").fill("LX000000000DE");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await window.getByRole("button", { name: "Save", exact: true }).click();
  await expect(window).toBeHidden();
  await expect(page.getByRole("list", { name: "Way of this order" }).getByRole("listitem")).toHaveText([/^Ordered1 Nov 2026$/, /^Paid2 Nov 2026$/, /^Sent3 Nov 2026$/, /^Arrived/]);
  await expect(page.getByText(/tracking LX000000000DE/)).toBeVisible();
  expect((await entryOf(page, id)).moments).toMatchObject({ ordered: "2026-11-01", paid: "2026-11-02", sent: "2026-11-03", arrived: null, tracking: "LX000000000DE" });
});

test("without a collection the page says at once what is missing", async ({ page }) => {
  await openSignedIn(page, "/import");
  await page.goto(`/import/${await makeImport(page, null, purchase(numbered(), ownName("Ohne Ziel"), "arrived"))}`);
  await expect(page.getByText("Choose the collection.").filter({ visible: true }).last()).toBeInViewport();
  if (isPhone(page)) {
    await page.getByRole("button", { name: "Go there" }).click();
    await expect(aside(page).getByRole("combobox", { name: "Save to" })).toBeInViewport();
  }
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);
});

test("sellers: from Purchases, joined only when asked, and back to their orders", async ({ page }) => {
  await openSignedIn(page, "/money/purchases");
  const name = ownName("Turmspringer Cards");
  const other = name.toLowerCase().replaceAll(" ", "-");
  const base = { type: "buy", platform: "cardmarket" } as const;
  const id = await record(page, { ...base, date: "2026-11-01", counterparty: name, lines: [line(20, 2, "6.40")] });
  await record(page, { ...base, date: "2026-11-05", counterparty: name, lines: [line(21, 1, null)] });
  await record(page, { ...base, date: "2025-01-06", counterparty: other, lines: [line(22, 1, "9.35")] });
  await page.reload();
  await page.getByRole("link", { name: "Sellers", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Sellers" })).toBeVisible();
  const own = page.getByRole("main").locator("tr, li").filter({ has: page.getByRole("link", { name, exact: true }) });
  await expect(own).toContainText(isPhone(page) ? "Days unknown" : "unknown");
  await expect(own).toContainText("6.40");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  const alike = page.locator(".money-check").filter({ hasText: other });
  await expect(alike).toContainText("may be the same seller.");
  await alike.getByRole("button", { name: `Join as ${name}` }).click();
  await expect(alike).toHaveCount(0);
  await expect(own).toContainText("15.75");
  await own.getByRole("link", { name }).click();
  await expect(list(page).getByRole("listitem")).toHaveCount(3);
  await expect(page).toHaveURL(/seller=/);

  await page.goto(`/money/purchases/${id}`);
  await expect(page.getByRole("list", { name: "Way of this order" }).getByRole("listitem")).toHaveCount(4);
  await page.getByRole("main").getByRole("link", { name, exact: true }).click();
  await expect(list(page).getByRole("listitem")).toHaveCount(3);
  expect((await entryOf(page, id)).seller_id).toBeTruthy();
});

test("one answer counts for equal lines", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Equal");
  const id = await makeImport(page, file, "Paid on: 03.11.2026\nYugioh Singles:\n1 Hollow Serpent 172 172 EN NM DS22 C 3,00 EUR\n1 Hollow Serpent 172 172 EN EX DS22 C 2,00 EUR\n");
  await page.goto(`/import/${id}`);
  const equal = page.getByRole("checkbox", { name: "Also for the equal line" }).or(page.getByRole("button", { name: "Also for the equal line" }));
  await expect(equal).toHaveCount(2);
  await equal.first().click();
  await page.getByRole("main").getByRole("button", { name: /DS22.*Secret Rare/ }).first().click();
  await expect(equal).toHaveCount(0);
  await expectAccessible(page);
});
