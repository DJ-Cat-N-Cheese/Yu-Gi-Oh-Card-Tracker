import { expect, type Locator, type Page } from "@playwright/test";

import { expectAccessible, expectNoSidewaysScroll, openSignedIn } from "../app/helpers";
import { draftOf, makeImport, ownFile } from "../import/draft";
import { test } from "../quiet";
import { entriesOf, entryOf, line, message, ownName, product, record, send } from "./helpers";

declare const process: { pid: number }; // no Node types are installed

/** The layout of a downloaded purchase that arrived. Names, numbers and days are invented. */
const purchase = (reference: string, seller: string) => `Purchase #${reference}
Arrived 09.11.2026 12:10
Seller - ${seller}
Unpaid: 03.11.2026 14:02 Paid: 04.11.2026 09:15 Sent: 06.11.2026 17:30 Arrived: 09.11.2026 12:10
Contents 4 articles
Article Value 9,30 EUR
Shipping 1,45 EUR
Total 10,75 EUR
Yugioh Singles:
2 Crimson Dragon 3 003 EN NM DS13 UR 3,00 EUR
1 Emerald Dragon 5 005 EN NM DS15 STR 2,20 EUR
1 Frozen Dragon 6 006 EN NM DS16 C 1,10 EUR
`;
let orders = 0;
/** By the process, not by the clock: tests that run at the same time must not have the same order. */
const numbered = () => `1${`${process.pid % 100_000}`.padStart(5, "0")}${`${orders++}`.padStart(4, "0")}`;
const button = (place: Page | Locator, name: string | RegExp) => place.getByRole("button", { name, exact: typeof name === "string" });
const dialog = (page: Page, name: string) => page.getByRole("dialog", { name, exact: true });
const rows = (page: Page) => page.getByRole("region", { name: "Rows" }).getByRole("listitem");
const items = (place: Page | Locator) => place.getByRole("list", { name: "Items" }).getByRole("listitem");
type Copy = { code: string; language: string; quantity: number };
async function copiesIn(page: Page, file: string): Promise<Copy[]> {
  const { cards } = await send<{ cards: { variants: { set_code: string; entries: { language: string; quantity: number }[] }[] }[] }>(page, "GET", `/collections/${encodeURIComponent(file)}`);
  return cards.flatMap(({ variants }) => variants.flatMap(({ set_code: code, entries }) => entries.map(({ language, quantity }) => ({ code, language, quantity })))).toSorted((a, b) => a.code.localeCompare(b.code));
}
/** Chooses a card and its first printing. */
async function choose(page: Page, window: Locator, name: string): Promise<void> {
  await window.getByRole("combobox", { name: "Card", exact: true }).fill(name);
  await page.getByRole("option", { name, exact: true }).click();
  await window.getByLabel("Printing").selectOption({ index: 1 });
}

test("before saving: German, another card, one missing, a gift and a tip", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Changed");
  const [reference, seller] = [numbered(), ownName("Kartenhaus Nord")];
  const id = await makeImport(page, file, purchase(reference, seller));
  await page.goto(`/import/${id}`);
  await expect(button(page, "Import 4 copies")).toBeVisible();

  await button(rows(page), "Crimson Dragon 3 ×2").click();
  const crimson = dialog(page, "Crimson Dragon 3");
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await crimson.getByLabel("Language").selectOption("DE");
  await button(crimson, "Done").click();
  await expect(rows(page).filter({ hasText: "Crimson Dragon 3" })).toContainText("German instead of English");

  await button(rows(page), "Emerald Dragon 5").click();
  const emerald = dialog(page, "Emerald Dragon 5");
  await emerald.getByRole("radio", { name: "Other card", exact: true }).check();
  await button(emerald, "Done").click();
  await expect(emerald.getByRole("alert")).toContainText("Choose the card and its printing.");
  await choose(page, emerald, "Silent Dragon 2");
  await emerald.getByLabel("Note").fill("Sold out");
  await button(emerald, "Done").click();
  await expect(rows(page).filter({ hasText: "Silent Dragon 2" })).toContainText("Instead of Emerald Dragon 5. Sold out");

  await button(rows(page), "Frozen Dragon 6").click();
  const frozen = dialog(page, "Frozen Dragon 6");
  await frozen.getByRole("radio", { name: "Missing", exact: true }).check();
  await expect(frozen.getByLabel("Money back", { exact: true })).toHaveValue("1.10");
  await button(frozen, "Done").click();
  await expect(rows(page).filter({ hasText: "Frozen Dragon 6" })).toContainText("Missing");
  await expect(button(rows(page), "€1.10 back for Frozen Dragon 6, change")).toBeVisible();

  await button(page, "Add an item").click();
  const add = dialog(page, "Add an item");
  await choose(page, add, "Gilded Dragon 7");
  await add.getByLabel("Price per copy").fill("0");
  await add.getByLabel("Note").fill("A gift");
  await button(add, "Add").click();
  await expect(rows(page).filter({ hasText: "Gilded Dragon 7" })).toContainText("Added. A gift");

  await button(page, "Tip or refund").click();
  const tip = dialog(page, "Tip or refund");
  await tip.getByLabel("Amount").fill("2");
  await expect(tip).toContainText("€9.65 €11.65");
  await button(tip, "Add").click();
  const order = page.getByRole("region", { name: "Order", exact: true });
  await expect(order.getByText("€11.65")).toBeVisible();
  await expect(order.getByText("€10.75")).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  expect((await draftOf(page, id)).saves).toMatchObject({ cards: 4 });

  // Everything can be taken back again.
  await button(rows(page), "Gilded Dragon 7").click();
  await button(dialog(page, "Gilded Dragon 7"), "Take it out").click();
  await expect(rows(page).filter({ hasText: "Gilded Dragon 7" })).toHaveCount(0);

  await button(page, "Import 3 copies").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  expect(await copiesIn(page, file)).toEqual([{ code: "DS12-EN002", language: "EN", quantity: 1 }, { code: "DS13-DE003", language: "DE", quantity: 2 }]);
  const [entry] = (await entriesOf(page, reference)).entries;
  await page.goto(`/money/purchases/${entry!.id}`);
  await expect(items(page).filter({ hasText: "Crimson Dragon 3" })).toContainText("German instead of English");
  // The number the German card carries, as the window of the change reads it.
  await expect(items(page).filter({ hasText: "Crimson Dragon 3" })).toContainText("DS13-DE003");
  await expect(items(page).filter({ hasText: "Silent Dragon 2" })).toContainText("Instead of Emerald Dragon 5");
  await expect(items(page).filter({ hasText: "Frozen Dragon 6" })).toContainText(/Missing.*€1.10 back/);
  await expect(page.locator(".money-facts")).toContainText("€11.65");

  // The same file again brings nothing back.
  await page.goto(`/import/${await makeImport(page, file, purchase(reference, seller))}`);
  await expect(page.getByText("This order is recorded already. It is not added again.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);
  // Nothing else is asked of an order that is recorded: no printing, no collection, no rate.
  await expect(page.getByRole("region", { name: "Rows" })).toHaveCount(0);
  await expect(page.getByText("Where the cards go")).toHaveCount(0);
  await expect(page.getByRole("link", { name: /^View (the row|all)/ })).toBeVisible();
  // Whoever wants the cards of it all the same says so with one press.
  await button(page, "Add the cards anyway").click();
  await expect(page.getByText("The cards of this order are added, also if they are there already.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ }).first()).toBeVisible();
});

test("a saved order: one change of everything, seen before it is saved, and one Undo", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Saved");
  const reference = numbered();
  await page.goto(`/import/${await makeImport(page, file, purchase(reference, ownName("Papierdrache")))}`);
  await button(page, "Import 4 copies").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  const before = await copiesIn(page, file);
  const id = (await entriesOf(page, reference)).entries[0]!.id;
  await page.goto(`/money/purchases/${id}`);
  await button(page, "Change order").click();
  const window = dialog(page, "Change order");
  await expect(button(window, "Save")).toBeDisabled();
  await expectAccessible(page, "[role=dialog]");

  await button(items(window), "Crimson Dragon 3 ×2").click();
  const crimson = dialog(page, "Crimson Dragon 3");
  await button(crimson, "Done").click(); // nothing is different
  await button(items(window), "Crimson Dragon 3 ×2").click();
  await crimson.getByLabel("Language").selectOption("DE");
  await button(crimson, "One less").click();
  await button(crimson, "Done").click();
  await expect(items(window).filter({ hasText: "Crimson Dragon 3" })).toContainText("1 of 2: German instead of English");
  await expect(button(window, "Save 1 change")).toBeEnabled();

  await button(items(window), "Frozen Dragon 6").click();
  const frozen = dialog(page, "Frozen Dragon 6");
  await frozen.getByRole("radio", { name: "Missing", exact: true }).check();
  await button(frozen, "Done").click();
  await expect(window.locator(".money-bullets")).toContainText("1 copy not sent"); // with it the window grows, which moves the buttons
  await button(window, "Tip or refund").click();
  const money = dialog(page, "Tip or refund");
  await money.getByRole("radio", { name: "Refund", exact: true }).check();
  await money.getByLabel("Amount").fill("1");
  await money.getByLabel("Note").fill("Bent sleeve");
  await button(money, "Add").click();
  await expect(button(window, "Save 3 changes")).toBeEnabled();
  await expect(window).toContainText("€10.75 €8.65");
  await expect(window.locator(".money-bullets")).toContainText("1 copy not sent");
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  expect(await copiesIn(page, file)).toEqual(before); // only looked at
  await button(window, "Save 3 changes").click();
  await expect(message(page).getByText("Order changed")).toBeVisible();
  await expect(items(page).filter({ hasText: "Frozen Dragon 6" })).toContainText("Missing");
  await expect(page.locator(".money-facts")).toContainText("€8.65");
  await expect(page.locator(".money-large")).toHaveText("−€8.65€10.75 ordered");
  await expectAccessible(page);
  expect(await copiesIn(page, file)).toEqual([{ code: "DS13-DE003", language: "DE", quantity: 1 }, { code: "DS13-EN003", language: "EN", quantity: 1 }, { code: "DS15-EN005", language: "EN", quantity: 1 }]);
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(items(page).filter({ hasText: "Frozen Dragon 6" })).not.toContainText("Missing");
  expect(await copiesIn(page, file)).toEqual(before);
});

for (const [where, isSaved] of [["another order", true], ["the same order", false]] as const) {
  test(`${where} is changed elsewhere while somebody looks at the preview: Save ${isSaved ? "still saves" : "is refused and says so"}`, async ({ page }) => {
    const id = await record(page, { type: "buy", counterparty: ownName("Shop"), lines: [line(5, 2, "6.40")] });
    const changed = isSaved ? await record(page, { type: "buy", counterparty: ownName("Elsewhere"), lines: [line(1, 1, "2.00")] }) : id;
    await openSignedIn(page, `/money/purchases/${id}`);
    await button(page, "Change order").click();
    const window = dialog(page, "Change order");
    await button(items(window), /^Emerald Dragon 5/).click();
    const emerald = dialog(page, "Emerald Dragon 5");
    await emerald.getByRole("radio", { name: "Missing", exact: true }).check();
    await button(emerald, "One less").click();
    await button(emerald, "Done").click();
    const save = button(window, "Save 1 change");
    await expect(save).toBeEnabled();

    // The preview is asked again because of the other change, and its answer takes long.
    let [asked, answer] = [0, () => undefined as void];
    const answered = new Promise<void>((done) => (answer = done));
    await page.route("**/api/v1/money/orders/change", async (route) => {
      if (!(route.request().postDataJSON() as { token?: string }).token) {
        asked++;
        await answered;
      }
      await route.continue();
    });
    const refund = { order: { id: changed }, changes: [{ do: "refund", amount: "0.50", date: "2026-12-01", line: null, note: "Elsewhere" }], answers: {} };
    const { preview } = await send<{ preview: { token: string } }>(page, "POST", "/money/orders/change", refund);
    await send(page, "POST", "/money/orders/change", { ...refund, token: preview.token });
    await expect.poll(() => asked).toBeGreaterThan(0);
    await expect(window.locator(".money-bullets")).toContainText("1 copy not sent");
    await expect(save).toBeEnabled({ timeout: 1000 });
    await save.click();
    if (isSaved) {
      await expect(message(page).getByText("Order changed")).toBeVisible();
      await expect(window).toHaveCount(0);
    } else {
      await expect(window).toContainText("Something is different from what the preview showed. Nothing was saved");
      await expect(message(page).getByText("Order changed")).toHaveCount(0);
    }
    expect((await entryOf(page, id)).refunded).toBe(isSaved ? "3.20" : "0.50"); // for the missing copy, or only what came back elsewhere
    answer();
    if (isSaved) return;
    await expect(window).toContainText("€5.90 €2.70"); // the preview has the other change
    await save.click();
    await expect(message(page).getByText("Order changed")).toBeVisible();
    expect((await entryOf(page, id)).refunded).toBe("3.70");
  });
}

for (const place of ["Change order", "Create refund"] as const) {
  test(`${place}: if the answer is lost, only the same request can be sent again, and it is done once`, async ({ page }) => {
    const id = await record(page, { type: "buy", counterparty: ownName("Shop"), lines: [line(5, 3, "9.60")] });
    const isOrder = place === "Change order";
    if (!isOrder) {
      const missing = { order: { id }, changes: [{ do: "remove", line: "1", quantity: 1, refund: null, date: "2026-12-01", note: "" }], answers: {} };
      const { preview } = await send<{ preview: { token: string } }>(page, "POST", "/money/orders/change", missing);
      await send(page, "POST", "/money/orders/change", { ...missing, token: preview.token });
    }
    await openSignedIn(page, `/money/purchases/${id}`);
    await page.getByRole("button", { name: isOrder ? place : /^Create refund for/ }).click();
    const window = dialog(page, place);
    if (isOrder) {
      await button(items(window), /^Emerald Dragon 5/).click();
      const emerald = dialog(page, "Emerald Dragon 5");
      await emerald.getByRole("radio", { name: "Missing", exact: true }).check();
      await button(emerald, "One less").click();
      await button(emerald, "One less").click();
      await button(emerald, "Done").click();
    }

    const sent: (string | undefined)[] = [];
    let previews = 0;
    await page.route("**/api/v1/money/orders/change", async (route) => {
      if (!(route.request().postDataJSON() as { token?: string }).token) {
        await route.continue();
        if (sent.length > 0) previews++;
        return;
      }
      sent.push(route.request().headers()["idempotency-key"]);
      const response = await route.fetch(); // it is saved
      await (sent.length === 1 ? route.abort("connectionreset") : route.fulfill({ response }));
    });
    const save = button(window, isOrder ? /^Save \d/ : "Create");
    await save.click();
    await expect(window).toContainText("Trying again is safe");
    expect((await entryOf(page, id)).refunded).toBe("3.20");
    await expect.poll(() => previews).toBeGreaterThan(0); // now with the same change on top of the saved one
    await page.waitForTimeout(500);
    await expect(save).toBeDisabled();
    if (isOrder) {
      await button(window, "Tip or refund").click(); // something else in the window makes no new change of it either
      const money = dialog(page, "Tip or refund");
      await money.getByLabel("Amount").fill("1");
      await button(money, "Add").click();
      await expect(window).toContainText("Trying again is safe");
      await page.waitForTimeout(500);
      await expect(save).toBeDisabled();
    }
    await button(window, "Try again").click();
    await expect(message(page).getByText("Order changed")).toBeVisible();
    await expect(window).toHaveCount(0);
    expect(sent).toHaveLength(2);
    expect(sent[0]).toBe(sent[1]);
    expect((await entryOf(page, id)).refunded).toBe("3.20");
  });
}

test("a copy that was sold is asked about, and nothing is guessed", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(5, 2, "6.40")] });
  await record(page, { type: "sell", counterparty: shop, date: "2026-11-20", lines: [line(5, 1, "9.00", { sources: [{ lot: `${id}:1`, quantity: 1 }] })] });
  await openSignedIn(page, `/money/purchases/${id}`);
  await button(page, "Change order").click();
  const window = dialog(page, "Change order");
  await button(items(window), /^Emerald Dragon 5/).click();
  const emerald = dialog(page, "Emerald Dragon 5");
  await emerald.getByRole("radio", { name: "Missing", exact: true }).check();
  await button(emerald, "Done").click();
  await expect(button(window, "Save 1 change")).toBeDisabled();
  await expect(window.locator(".note--warn")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await button(window, "Change only the 1, with 3.20 EUR back").click();
  await expect(button(window, "Save 1 change")).toBeEnabled();
  expect((await entryOf(page, id)).not_received).toBe(0);
});

test("a recorded order, read again from a page that says it is on its way: both buttons still work", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Way");
  const [reference, seller] = [numbered(), ownName("Unterwegs")];
  await page.goto(`/import/${await makeImport(page, file, purchase(reference, seller))}`);
  await button(page, "Import 4 copies").click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  const onItsWay = purchase(reference, seller).replace("Arrived 09.11.2026 12:10", "Sent 06.11.2026 17:30").replace("Arrived: 09.11.2026 12:10", "Not yet arrived");

  for (const name of ["Add the cards anyway", "Only fill in prices"]) {
    const id = await makeImport(page, file, onItsWay);
    await page.goto(`/import/${id}`);
    await button(page, name).click();
    // Whoever takes the cards or their prices has them: nothing is said about copies on their way.
    await expect.poll(async () => (await draftOf(page, id)).options).toMatchObject({ record_purchase: false, arrived: true });
    expect((await draftOf(page, id)).block_reason ?? "").not.toMatch(/on their way|have arrived/);
  }
});

test("deleting an order says what stays, sealed products too", async ({ page }) => {
  await openSignedIn(page, "/import");
  const file = await ownFile(page, "Boxes");
  const [reference, name] = [numbered(), ownName("Crate")];
  const box = await product(page, name);
  const text = purchase(reference, ownName("Kistenhaus")).replace("Contents 4", "Contents 8") + `Yugioh Boosters:\n3 ${name} EN DS10 sealed 50,00 EUR\nSleeves:\n1 50 Test Sleeves EN TSLV new 2,00 EUR\n`;
  await page.goto(`/import/${await makeImport(page, file, text)}`);
  await expect(rows(page)).toHaveCount(5);
  // Another run's product has nearly the same name; then the row asks which one is meant.
  if (await button(rows(page), name).count()) await button(rows(page), name).click();
  await button(page, /^Import \d/).click();
  await expect(page.getByText(/^Imported: /)).toBeVisible();
  const stock = async () => (await send<{ products: { product: { id: string }; stock: { sealed: number } }[] }>(page, "GET", "/sealed/products")).products.find((one) => one.product.id === box)!.stock.sealed;
  expect(await stock()).toBe(3);
  await page.goto(`/money/purchases/${(await entriesOf(page, reference)).entries[0]!.id}`);
  await button(page, "Delete").click();
  const window = dialog(page, "Delete this order?");
  await expect(window.getByRole("radio", { name: /Keep the cards and sealed products/ })).toBeChecked();
  await expect(window).toContainText("4 cards and 3 sealed products stay, their cost becomes unknown");
  await expect(window).toContainText("4 cards and 3 sealed products leave");
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await button(window, "Delete order").click();
  await expect(window).toHaveCount(0);
  await expect.poll(stock).toBe(3);
});

/** The window "Change order" with a change whose sums are still on their way. */
async function sumsHeld(page: Page) {
  const id = await record(page, { type: "buy", counterparty: ownName("Held"), lines: [line(5, 1, "2.00"), line(6, 1, "1.00")] });
  await openSignedIn(page, `/money/purchases/${id}`);
  await button(page, "Change order").click();
  const window = dialog(page, "Change order");
  await button(items(window), /^Frozen Dragon 6/).click();
  const frozen = dialog(page, "Frozen Dragon 6");
  await frozen.getByRole("radio", { name: "Missing", exact: true }).check();
  let release!: () => void;
  const held = new Promise<void>((done) => { release = done; });
  await page.route("**/api/v1/money/orders/change", async (route) => {
    await held;
    await route.fallback();
  });
  await button(frozen, "Done").click();
  const tip = button(window, "Tip or refund");
  await tip.click({ trial: true }); // the window is at rest
  const answer = async () => {
    const come = page.waitForResponse("**/api/v1/money/orders/change");
    release();
    await (await come).finished();
    await page.waitForTimeout(150); // so that the page could have shown it
  };
  return { window, tip, answer, sums: window.locator(".money-outcome") };
}

test("sums that come during a press leave the button under it, and are shown afterwards", async ({ page }) => {
  const { window, tip, answer, sums } = await sumsHeld(page);
  await tip.hover();
  await page.mouse.down();
  await page.waitForTimeout(200); // a pressed button is a little smaller
  const before = await tip.boundingBox();
  await answer();
  expect(await tip.boundingBox()).toEqual(before);
  await expect(sums).toHaveCount(0);
  await page.mouse.up();
  const money = dialog(page, "Tip or refund");
  await expect(money).toBeVisible();
  await button(money, "Back").click();
  await expect(sums).toContainText("1 copy not sent");
  await expect(button(window, "Save 1 change")).toBeEnabled();
});

test("sums that come during a press that ends elsewhere are shown once it is over", async ({ page }) => {
  const { window, answer, sums } = await sumsHeld(page);
  const heading = (await window.getByRole("heading", { name: "Change order" }).boundingBox())!;
  await page.mouse.move(heading.x + 5, heading.y + 5);
  await page.mouse.down();
  await answer();
  await page.mouse.move(heading.x + 60, heading.y + 8);
  await page.mouse.up();
  await expect(sums).toContainText("1 copy not sent");
  await expect(button(window, "Save 1 change")).toBeEnabled();
});
