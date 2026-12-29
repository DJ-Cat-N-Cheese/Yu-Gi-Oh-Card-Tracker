import { expect as plain, type Locator, type Page, type Request, type Route } from "@playwright/test";

import type { components } from "../../src/api/schema";
import { animationsDone, expectAccessible, expectNoSidewaysScroll, later, makeCollection, openSignedIn, ownPreferences, signIn } from "../app/helpers";
import { test } from "../quiet";
import { chooseKind, entriesOf, entryOf, line, list, message, ownName, product, record, row, send } from "./helpers";

type Schemas = components["schemas"];
/** All tests share one server. */
const expect = plain.configure({ timeout: 15_000 });
const button = (page: Page | Locator, name: string | RegExp) => page.getByRole("button", { name, exact: typeof name === "string" }).filter({ visible: true }).first();
const dialog = (page: Page, name: string) => page.getByRole("dialog", { name });
/** Only the entries of this test: the ledger is shared. */
const open = (page: Page, name: string) => openSignedIn(page, `/money/purchases?q=${encodeURIComponent(name)}`);

async function chooseCard(window: Locator, page: Page, { name, code, rarity }: Card): Promise<void> {
  await window.getByRole("combobox", { name: "Card", exact: true }).fill(name);
  await page.getByRole("option", { name, exact: true }).click();
  await window.getByLabel("Printing").selectOption({ label: `${code}, ${rarity}` });
}
const kind = chooseKind;

/**
 * Cards of the demo catalog that only one test buys and sells. The ledger is shared and two tests run at once: with a
 * card of another test an open sale rightly asks, because the copy it named was sold or another one was bought.
 */
const CARDS = {
  beforeFirst: { number: 144, name: "Azure Wizard 144", code: "DS10-EN144", rarity: "Common" },
  beforeSecond: { number: 145, name: "Amber Wizard 145", code: "DS11-EN145", rarity: "Rare" },
  afterFirst: { number: 146, name: "Silent Wizard 146", code: "DS12-EN146", rarity: "Super Rare" },
  afterSecond: { number: 158, name: "Silent Golem 158", code: "DS24-EN158", rarity: "Super Rare" },
  bought: { number: 150, name: "Frozen Wizard 150", code: "DS16-EN150", rarity: "Common" },
  undone: { number: 151, name: "Gilded Wizard 151", code: "DS17-EN151", rarity: "Rare" },
  elsewhere: { number: 152, name: "Ashen Wizard 152", code: "DS18-EN152", rarity: "Super Rare" },
  again: { number: 153, name: "Velvet Wizard 153", code: "DS19-EN153", rarity: "Ultra Rare" },
  places: { number: 154, name: "Iron Wizard 154", code: "DS20-EN154", rarity: "Secret Rare" },
  deleted: { number: 155, name: "Lunar Wizard 155", code: "DS21-EN155", rarity: "Starlight Rare" },
  "Try again": { number: 156, name: "Azure Golem 156", code: "DS22-EN156", rarity: "Common" },
  "Save sale": { number: 157, name: "Amber Golem 157", code: "DS23-EN157", rarity: "Rare" },
} as const;
type Card = (typeof CARDS)[keyof typeof CARDS];
const added = ({ number, code, rarity }: Card, quantity: number, storage?: string) =>
  ({ op: "add", card_id: 1000 + number, variant_id: `v${number}-0`, set_code: code, rarity, quantity, ...(storage && { storage_location: storage }) });

/** A collection with copies of this card, in "Blue Binder". */
async function withCopies(page: Page, card: Card, quantity: number): Promise<string> {
  const file = await makeCollection(page, "Sale", [], ["Blue Binder"]);
  await send(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [added(card, quantity, "Blue Binder")] });
  await ownPreferences(page, { collection: file });
  return file;
}
async function copiesIn(page: Page, file: string): Promise<number> {
  const { cards } = await send<{ cards: { variants: { entries: { quantity: number }[] }[] }[] }>(page, "GET", `/collections/${encodeURIComponent(file)}`);
  return cards.flatMap(({ variants }) => variants.flatMap(({ entries }) => entries)).reduce((sum, { quantity }) => sum + quantity, 0);
}

test("the window for a new entry stays in its place when the cards arrive", async ({ page }) => {
  const arrives = later();
  await page.route("**/api/v1/app/vocabulary", async (route) => {
    await arrives.promise;
    return route.continue();
  });
  await open(page, ownName("Nobody"));
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await expect(window.getByRole("status")).toContainText("Loading the cards");
  await page.waitForTimeout(500); // the window has come in
  const sold = window.getByRole("radio", { name: "Sold", exact: true });
  const before = await sold.boundingBox();
  arrives.resolve();
  await expect(window.getByRole("combobox", { name: "Card", exact: true })).toBeVisible();
  expect(await sold.boundingBox()).toEqual(before);
});

test("a purchase is written, opened, and taken back", async ({ page }) => {
  const shop = ownName("Shop");
  await open(page, shop);
  await expect(page.getByRole("heading", { name: "Nothing matches" })).toBeVisible();
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Bought");
  await button(window, "Save purchase").click(); // says what is missing, and saves nothing
  await expect(window.getByText("Choose the card and its printing.")).toBeVisible();
  await chooseCard(window, page, CARDS.bought);
  await window.getByLabel("Copies").fill("2");
  await window.getByLabel("Paid for all 2 copies").fill("52,40");
  await button(window, "Add another item").click();
  await kind(window, "Other");
  await window.getByLabel("Name", { exact: true }).fill("Sleeves");
  await window.getByLabel("Postage").fill("1.80");
  await window.getByLabel("Seller").fill(shop);
  await expectAccessible(page, "[role=dialog]");
  await button(window, "Save purchase").click();
  await expect(message(page).getByText("Purchase saved")).toBeVisible();
  await expect(window).toBeHidden();
  // A price nobody entered is not 0.
  await expect(list(page)).toContainText("not known");
  await expect(list(page)).toContainText("€54.20 is known");
  await row(page, shop).focus();
  await page.keyboard.press("Enter");
  await expect(list(page).getByText("€26.20 each")).toBeVisible();
  await expect(row(page, shop)).toHaveAttribute("aria-expanded", "true");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Nothing matches" })).toBeVisible();
  expect((await entriesOf(page, shop)).total).toBe(0);
});

test("an expense in another currency keeps it, and says that its rate is missing", async ({ page }) => {
  const shop = ownName("Club");
  await open(page, shop);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Expense");
  await window.getByLabel("What for").fill("Membership");
  await window.getByLabel("Paid").fill("12");
  await window.getByLabel("Seller").fill(shop);
  await window.getByText("More", { exact: true }).click();
  await window.getByLabel("Currency").selectOption("USD");
  await button(window, "Save expense").click();
  await expect(list(page)).toContainText("−$12.00");
  await expect(list(page)).toContainText("no exchange rate");
  await row(page, shop).click();
  await button(list(page), "Edit").click();
  await dialog(page, "Edit expense").getByLabel("USD for 1 €").fill("1,25");
  await button(dialog(page, "Edit expense"), "Save").click();
  await expect(message(page).getByText("Changes saved")).toBeVisible();
  await expect(list(page).getByText("€9.60")).toBeVisible();
  await expect(list(page)).not.toContainText("no exchange rate");
});

/** `fill("")` presses Delete, which finds nothing chosen if the page draws the field before in that very moment. */
const empty = (field: Locator) => expect(async () => {
  await field.fill("");
  await expect(field).toHaveValue("", { timeout: 100 });
}).toPass();

test("the exchange rate fills itself, follows the day until somebody types, and names one the wrong way round", async ({ page }) => {
  const shop = ownName("Club");
  const RATES: Record<string, string> = { "2026-11-02": "1.0412", "2026-11-03": "1.0823" };
  await page.route("**/api/v1/exchange-rates/USD?*", (route) => {
    const date = new URL(route.request().url()).searchParams.get("date")!;
    const per_eur = RATES[date];
    return route.fulfill({ json: { currency: "USD", date, rate: per_eur ? { day: date, per_eur, eur: (1 / Number(per_eur)).toFixed(12), source: "ecb" } : null } });
  });
  await open(page, shop);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Expense");
  await window.getByLabel("What for").fill("Membership");
  await window.getByLabel("Paid").fill("35");
  await window.getByLabel("Seller").fill(shop);
  await window.getByLabel("Date", { exact: true }).fill("2.11.2026");
  await window.getByText("More", { exact: true }).click();
  await window.getByLabel("Currency").selectOption("USD");
  const rate = window.getByLabel("USD for 1 €");
  await expect(rate).toHaveValue("1.0412");
  await expect(window).toContainText("European Central Bank, 2 November 2026");
  await expect(window).toContainText("$35.00 becomes €33.62");
  await window.getByLabel("Date", { exact: true }).fill("3.11.2026");
  await expect(rate).toHaveValue("1.0823");
  await rate.fill("0,92");
  await expect(window).toContainText("Is this the wrong way round? $35.00 becomes €38.04, the other way round €32.20.");
  await expect.poll(() => isFree(window.getByRole("button", { name: "Use 1.0823" }))).toBe(true);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await window.getByLabel("Date", { exact: true }).fill("2.11.2026"); // what was typed stays
  await expect(rate).toHaveValue("0,92");
  await window.getByRole("button", { name: "Use 1.0412" }).click();
  await expect(rate).toHaveValue("1.0412");
  await rate.fill("");
  await rate.blur();
  await expect(rate).toHaveValue("1.0412");
  await rate.fill("0,92"); // on purpose
  await button(window, "Save expense").click();
  await expect(list(page)).toContainText("−$35.00");
  const { entries } = await entriesOf(page, shop);
  expect(await entryOf(page, entries[0]!.id)).toMatchObject({ fx_rate: "1.0869565217", total_eur: "38.04" });
});

test("a typed rate can be taken back although the list of rates cannot be asked", async ({ page }) => {
  const shop = ownName("Club");
  await send(page, "PUT", "/exchange-rates/DKK/2026-11-16", { per_eur: "8" });
  const id = await record(page, { type: "expense", counterparty: shop, currency: "DKK", date: "2026-11-16", fx_rate: "0.2", fx_source: "typed", lines: [{ label: "Entry fee", quantity: 1, amount: "100.00" }] });
  await page.route("**/api/v1/exchange-rates/DKK?*", (route) => route.fulfill({ status: 500, json: { detail: "broken", code: "internal_error" } }));
  await page.goto(`/money/purchases/${id}`);
  await button(page, "Edit").click();
  const window = dialog(page, "Edit expense");
  const rate = window.getByLabel("DKK for 1 €");
  await expect(rate).toHaveValue("5");
  await rate.fill("");
  await rate.blur();
  await expect(window).toContainText("The rate could not be looked up", { timeout: 20_000 });
  await rate.fill("4");
  await empty(rate);
  await rate.press("Enter");
  await expect(page.getByRole("main")).toContainText("€12.50");
  expect(await entryOf(page, id)).toMatchObject({ fx_source: "hand", fx_day: "2026-11-16", total_eur: "12.50" });
});

test("without a connection the message covers nothing of the window", async ({ page, context }) => {
  const id = await record(page, { type: "expense", counterparty: ownName("Club"), lines: [{ label: "Entry fee", quantity: 1, amount: "10.00" }] });
  await page.goto(`/money/purchases/${id}`);
  await button(page, "Edit").click();
  const window = dialog(page, "Edit expense");
  await window.getByLabel("Seller").fill(ownName("Shop"));
  await context.setOffline(true);
  await button(window, "Save").click();
  await expect(page.getByText("Connection lost, trying again")).toBeVisible();
  await expect.poll(() => isFree(window.getByRole("button", { name: "Try again" }))).toBe(true);
  await context.setOffline(false);
});

test("a saved entry has the rate of its day, which goes with the day; one that was typed stays", async ({ page }) => {
  const shop = ownName("Club");
  await send(page, "PUT", "/exchange-rates/SEK/2026-11-10", { per_eur: "11.25" });
  await send(page, "PUT", "/exchange-rates/SEK/2026-11-11", { per_eur: "12.5" });
  const id = await record(page, { type: "expense", counterparty: shop, currency: "SEK", date: "2026-11-10", lines: [{ label: "Entry fee", quantity: 1, amount: "100.00" }] });
  expect(await entryOf(page, id)).toMatchObject({ fx_source: "hand", total_eur: "8.89" });
  await page.goto(`/money/purchases/${id}`);
  await expect(page.getByRole("main")).toContainText("1 € = 11.25 SEK, Entered by you");
  const window = dialog(page, "Edit expense");
  const rate = window.getByLabel("SEK for 1 €");
  await button(page, "Edit").click();
  await expect(rate).toHaveValue("11.25");
  await window.getByLabel("Date", { exact: true }).fill("11.11.2026");
  await expect(rate).toHaveValue("12.5");
  await expect(window).toContainText("SEK\u00a0100.00 becomes €8.00, until now €8.89");
  await button(window, "Save").click();
  await expect(page.getByRole("main")).toContainText("€8.00");
  await button(page, "Edit").click();
  await expect(window.getByLabel("Date", { exact: true })).toBeFocused(); // the window takes the focus a moment after it opens
  await rate.fill("12");
  await button(window, "Save").click();
  await expect(page.getByRole("main")).toContainText("€8.33");
  await button(page, "Edit").click();
  await window.getByLabel("Date", { exact: true }).fill("10.11.2026");
  await expect(rate).toHaveValue("12");
  await empty(rate); // back to that of the day, with Enter while the field is still empty
  await rate.press("Enter");
  await expect(page.getByRole("main")).toContainText("€8.89");
  expect(await entryOf(page, id)).toMatchObject({ fx_source: "hand", fx_day: "2026-11-10" });
  await button(page, "Edit").click();
  await rate.fill("");
  await rate.fill("11.25"); // the same as the list, but typed
  await button(window, "Save").click();
  await expect(page.getByRole("main")).toContainText("1 € = 11.25 SEK, entered for this order");
  await expect(page.getByRole("main")).not.toContainText("Rate on");
  expect(await entryOf(page, id)).toMatchObject({ fx_source: "typed", fx_day: null });
});

test("a window that was closed while it saved can be opened and saved again", async ({ page }) => {
  const id = await record(page, { type: "expense", counterparty: ownName("Club"), currency: "EUR", date: "2026-11-10", lines: [{ label: "Entry fee", quantity: 1, amount: "10.00" }] });
  await page.goto(`/money/purchases/${id}`);
  const window = dialog(page, "Edit expense");
  const note = window.getByLabel("Notes");
  const [asked, goesOn] = [later(), later()];
  await page.route(`**/money/entries/${id}?revision=1*`, async (route) => {
    asked.resolve();
    await goesOn.promise;
    return route.continue();
  });
  await button(page, "Edit").click();
  await window.getByText("More", { exact: true }).click();
  await note.fill("First");
  await button(window, "Save").click();
  await asked.promise;
  await button(window, "Cancel").click();
  await expect(window).toHaveCount(0);
  goesOn.resolve();
  await expect.poll(async () => (await entryOf(page, id)).note).toBe("First");
  await expect(page.getByRole("main")).toContainText("First");
  await button(page, "Edit").click();
  await expect(note).toHaveValue("First");
  await note.fill("Second");
  await button(window, "Save").click();
  await expect(window).toHaveCount(0);
  expect((await entryOf(page, id)).note).toBe("Second");
});

test("another currency takes its own rate, and the day named is that of the rate", async ({ page }) => {
  await send(page, "PUT", "/exchange-rates/NOK/2026-11-06", { per_eur: "11.5" });
  await send(page, "PUT", "/exchange-rates/DKK/2026-11-06", { per_eur: "7.5" });
  const id = await record(page, { type: "expense", counterparty: ownName("Club"), currency: "NOK", date: "2026-11-08", lines: [{ label: "Entry fee", quantity: 1, amount: "100.00" }] });
  await page.goto(`/money/purchases/${id}`);
  await expect(page.getByRole("main")).toContainText(/Rate on 6 Nov(ember)? 2026/); // the entry is from Sunday
  await button(page, "Edit").click();
  const window = dialog(page, "Edit expense");
  await expect(window).toContainText("Entered by you, 6 November 2026");
  await window.getByLabel("Currency").selectOption("DKK");
  await expect(window.getByLabel("DKK for 1 €")).toHaveValue("7.5");
  await expect(window).toContainText("DKK\u00a0100.00 becomes €13.33, until now €8.70");
  await expectAccessible(page, "[role=dialog]");
  await button(window, "Save").click();
  await expect(page.getByRole("main")).toContainText("€13.33");
  expect(await entryOf(page, id)).toMatchObject({ currency: "DKK", fx_source: "hand", fx_day: "2026-11-06", total_eur: "13.33" });
});

test("a sale names its copy, takes it out of the collection, and Undo brings both back", async ({ page }) => {
  const seller = ownName("Seller");
  const file = await withCopies(page, CARDS.undone, 2);
  await record(page, { type: "buy", date: "2026-02-12", counterparty: seller, lines: [line(CARDS.undone.number, 1, "26.00")] });
  const buyer = ownName("Buyer");
  await open(page, buyer);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Sold");
  await chooseCard(window, page, CARDS.undone);
  await window.getByLabel("Received", { exact: true }).fill("44");
  await window.getByLabel("Postage you paid").fill("1.80");
  await window.getByLabel("Fees", { exact: true }).fill("2.20");
  const choice = window.getByRole("radio", { name: new RegExp(`bought 12 Feb 2026 from ${seller}`) });
  await choice.check();
  await expect(choice).toHaveAccessibleName(/\+€14\.00$/);
  await expect(window.getByRole("checkbox", { name: /^Take the card out of Sale/ })).toBeChecked();
  await window.getByLabel("Buyer", { exact: true }).fill(buyer);
  await expectAccessible(page, "[role=dialog]");
  await button(window, "Save sale").click();
  await expect(list(page)).toContainText(`Sold: ${CARDS.undone.name}`);
  await expect(list(page)).toContainText("+€44.00");
  await expect(list(page)).toContainText("fees and postage €4.00, bought for €26.00");
  expect(await copiesIn(page, file)).toBe(1);
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(2);
  expect((await entriesOf(page, buyer)).total).toBe(0);
});

/** The server has the first new entry, but its answer is lost. */
async function loseFirstAnswer(page: Page, wait?: Promise<void>): Promise<void> {
  let tries = 0;
  await page.route("**/api/v1/ledger/transactions?*", async (route) => {
    if (tries++ > 0) return route.continue();
    await route.fetch();
    await wait;
    return route.abort();
  });
}

/** The only copy, in a new sale that is ready to be saved, and what sells it on another device. */
async function onlyCopy(page: Page, card: Card) {
  const [seller, buyer] = [ownName("Seller"), ownName("Buyer")];
  const file = await withCopies(page, card, 1);
  const bought = await record(page, { type: "buy", date: "2026-02-12", counterparty: seller, lines: [line(card.number, 1, "26.00")] });
  const lot = `${bought}:${(await entryOf(page, bought)).line_list[0]!.id}`;
  await open(page, buyer);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Sold");
  await chooseCard(window, page, card);
  await window.getByLabel("Received", { exact: true }).fill("44");
  await window.getByLabel("Buyer", { exact: true }).fill(buyer);
  await window.getByRole("radio", { name: new RegExp(`from ${seller}`) }).check(); // other tests bought this card too
  await expect(window.getByRole("checkbox", { name: /^Take the card out of Sale/ })).toBeChecked();
  /** `lot` null: nobody says which purchase, so that one stays. */
  const sellElsewhere = (from: string | null = lot) => record(page, {
    type: "sell", counterparty: buyer, lines: [line(card.number, 1, "44.00", from === null ? { unknown_quantity: 1 } : { sources: [{ lot: from, quantity: 1 }] })],
    apply_to: { collection: file, entries: [{ line: 0, quantity: 1, condition: "Near Mint", language: "EN", first_edition: false, storage: "Blue Binder", position: null }] },
  } as Parameters<typeof record>[1]);
  return { file, buyer, window, sellElsewhere };
}

test("the only copy is sold on another device: the open sale asks before it is saved, and keeps what was typed", async ({ page }) => {
  const { file, buyer, window, sellElsewhere } = await onlyCopy(page, CARDS.elsewhere);
  await sellElsewhere();
  expect(await copiesIn(page, file)).toBe(0);
  const question = window.getByRole("alert").filter({ hasText: "This copy was sold or changed meanwhile." });
  await expect(question).toBeVisible();
  await expect(window).toContainText("None of it is in Sale");
  await button(window, "Save sale").click();
  await expect(question).toBeFocused();
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  expect((await entriesOf(page, buyer)).total).toBe(1);
  await expect(window.getByLabel("Received", { exact: true })).toHaveValue("44.00");
  await expect(window.getByLabel("Buyer", { exact: true })).toHaveValue(buyer);
  await button(question, "Go on with this").click();
  await expect(question).toBeHidden();
  await button(window, "Save sale").click();
  await expect(window).toBeHidden();
  expect((await entriesOf(page, buyer)).total).toBe(2);
});

for (const next of ["Try again", "Save sale"] as const) {
  test(`a sale whose answer was lost is not taken for one of another device, and ${next} saves it once`, async ({ page }) => {
    const { file, buyer, window } = await onlyCopy(page, CARDS[next]);
    await loseFirstAnswer(page);
    // What can be sold is just being loaded again when the sale is sent, and the answer already knows of the sale.
    const isSold = later();
    const options = "**/api/v1/money/sale-options?*";
    let hold!: (request: Request) => void;
    const asked = new Promise<Request>((resolve) => { hold = resolve; }); // also if another test on this server makes the page ask at once
    await page.route(options, async (route) => {
      hold(route.request());
      await isSold.promise;
      return route.continue();
    });
    await record(page, { type: "expense", date: "2026-02-13", counterparty: ownName("Post"), lines: [{ label: "Sleeves", quantity: 1, amount: "1.00" }] });
    const loading = await asked;
    await button(window, "Save sale").click();
    await expect(button(window, "Try again")).toBeVisible();
    expect(await copiesIn(page, file)).toBe(0);
    isSold.resolve();
    await loading.response();
    await page.waitForTimeout(1000); // what is left is loaded again
    await expect(window).not.toContainText("changed meanwhile");
    await button(window, next).click();
    await expect(window).toBeHidden();
    expect((await entriesOf(page, buyer)).total).toBe(1);
  });
}

// Even with separate collections the ledger is shared. Selling a copy must not change the other test's choices.
for (const [when, earlier, second] of [["before", CARDS.beforeFirst, CARDS.beforeSecond], ["after", CARDS.afterFirst, CARDS.afterSecond]] as const) {
  test(`another item can load its purchases ${when} a sale loses its answer`, async ({ page }) => {
    const [seller, buyer] = [ownName("Seller"), ownName("Buyer")];
    const file = await withCopies(page, earlier, 2);
    await record(page, { type: "buy", date: "2026-02-12", counterparty: seller, lines: [line(earlier.number, 2, "12.00"), line(second.number, 1, "7.00")] });
    await open(page, buyer);
    await button(page, "Add entry").click();
    const window = dialog(page, "Add entry");
    await kind(window, "Sold");
    await window.getByLabel("Buyer", { exact: true }).fill(buyer);
    const choice = window.getByRole("radio", { name: new RegExp(`from ${seller}`) });
    for (const card of [earlier, second]) {
      if (card === second) await button(window, "Add another item").click();
      await chooseCard(window, page, card);
      await window.getByLabel("Received", { exact: true }).fill("10");
      await choice.check();
    }
    const answer = later();
    await loseFirstAnswer(page, answer.promise);
    await button(window, "Save sale").click();
    if (when === "after") {
      answer.resolve();
      await expect(button(window, "Try again")).toBeVisible();
    }
    // As the only line, the earlier item included the costs. With two lines it needs a fresh answer.
    await button(window, `Change ${earlier.name}`).click();
    if (when === "before") answer.resolve();
    await expect(choice).toBeVisible();
    await button(window, "Try again").click();
    await expect(window).toBeHidden();
    expect((await entriesOf(page, buyer)).total).toBe(1);
    expect(await copiesIn(page, file)).toBe(1);
  });
}

test("a line of a sale that was closed asks too when it is opened again", async ({ page }) => {
  const { buyer, window, sellElsewhere } = await onlyCopy(page, CARDS.again);
  await button(window, "Add another item").click();
  await sellElsewhere(null); // only the card is gone
  await button(window, "Remove").click(); // the second one, still empty
  await button(window, `Change ${CARDS.again.name}`).click();
  await expect(window.getByRole("alert").filter({ hasText: "This copy was sold or changed meanwhile." })).toBeVisible();
  await button(window, "Save sale").click();
  await expect(window).toBeVisible();
  expect((await entriesOf(page, buyer)).total).toBe(1);
});

test("copies in two places: the one that is chosen leaves the collection", async ({ page }) => {
  const file = await withCopies(page, CARDS.places, 2);
  await send(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [added(CARDS.places, 1)] });
  const buyer = ownName("Buyer");
  const seller = ownName("Shop");
  await record(page, { type: "buy", date: "2026-02-12", counterparty: seller, lines: [line(CARDS.places.number, 1, "3.00")] });
  await open(page, buyer);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Sold");
  await chooseCard(window, page, CARDS.places);
  await window.getByLabel("Received", { exact: true }).fill("5");
  await window.getByRole("radio", { name: new RegExp(`bought 12 Feb 2026 from ${seller}`) }).check(); // other tests sell this card too
  const place = window.getByRole("combobox", { name: "From" });
  await expect(place.getByRole("option")).toHaveCount(2);
  await place.selectOption({ label: (await place.getByRole("option", { name: /Blue Binder/ }).textContent())! });
  await window.getByLabel("Buyer", { exact: true }).fill(buyer);
  await expectAccessible(page, "[role=dialog]");
  await button(window, "Save sale").click();
  await expect(message(page).getByText("Sale saved")).toBeVisible();
  const { cards } = await send<{ cards: { variants: { entries: { quantity: number; storage_location: string | null }[] }[] }[] }>(page, "GET", `/collections/${encodeURIComponent(file)}`);
  const left = cards[0]!.variants[0]!.entries.map(({ quantity, storage_location: storage }) => `${quantity} ${storage ?? "nowhere"}`);
  expect(left.toSorted()).toEqual(["1 Blue Binder", "1 nowhere"]);
});

test("a card that arrived with an order and was taken out again is named on the order", async ({ page }) => {
  const shop = ownName("Shop");
  const file = await makeCollection(page, "Scanned");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(21, 2, "4.00", { expected: 2 })] });
  const scan = ownName("scan");
  const { set_code, rarity } = { set_code: "DS15-EN021", rarity: "Rare" };
  await send(page, "POST", "/openings/cards/scan", { source_ref: scan, collection: file, order_lot_id: `${id}:${(await entryOf(page, id)).line_list[0]!.id}`, card: { card_id: 1021, variant_id: "v21-0", name: "Card 21", set_code, rarity, language: "EN", condition: "Near Mint", first_edition: false } });
  await open(page, shop);
  await expect(list(page)).toContainText("1 on the way");
  const out = await send<Schemas["ChangeOut"]>(page, "POST", "/openings/cards/take-out", { card: scan });
  await expect(list(page)).toContainText("1 taken out again"); // without loading the page again
  await row(page, shop).click();
  await expect(list(page).getByText("1 taken out of the collection again")).toBeVisible();
  await expect(list(page).getByText(/The order still counts it as received/)).toBeVisible();
  await expectAccessible(page);
  await send(page, "POST", "/undo", { operation_id: out.operation_id });
  await expect(list(page)).not.toContainText("taken out");
});

test("Undo of a deleted order says that it was recorded again since", async ({ page }) => {
  const shop = ownName("Shop");
  const order = { type: "buy", counterparty: shop, reference: ownName("no"), lines: [line(13, 1, "5.00")] } as const;
  await record(page, { ...order, lines: [...order.lines] });
  await open(page, shop);
  await row(page, shop).click();
  await button(list(page), "Delete").click();
  await button(dialog(page, "Delete this order?"), "Delete order").click();
  await expect(message(page).getByText(`Deleted: ${shop}`)).toBeVisible();
  await record(page, { ...order, lines: [...order.lines] }); // on another device
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(message(page).getByText(/recorded again since, so it is there twice now/)).toBeVisible();
  expect((await entriesOf(page, shop)).total).toBe(2);
});

test("deleting a sale says that its card stays out of the collection", async ({ page }) => {
  const buyer = ownName("Buyer");
  const file = await withCopies(page, CARDS.deleted, 1);
  await record(page, { type: "sell", counterparty: buyer, lines: [line(CARDS.deleted.number, 1, "9.00", { unknown_quantity: 1 })], apply_to: { collection: file, entries: null } });
  expect(await copiesIn(page, file)).toBe(0);
  await open(page, buyer);
  await row(page, /^Sold/).click();
  await expect(list(page).getByText("cost not known").first()).toBeVisible();
  await button(list(page), "Delete").click();
  await expect(message(page).getByText(/the copies this entry took out do not come back/)).toBeVisible();
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(row(page, /^Sold/)).toBeVisible();
});

/** The rarer way: what the seller sent stands under Change order. */
async function editOrder(page: Page, place: Page | Locator): Promise<void> {
  await button(place, "More for this entry").click();
  await page.getByRole("menuitem", { name: /^Edit/ }).click();
}

test("an order is corrected, and never over a change from another device", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(3, 2, "14.40"), line(4, 1, "28.50")], extras: [{ kind: "fee", amount: "0.40", note: "trustee" }] });
  await open(page, shop);
  await row(page, shop).click();
  await editOrder(page, list(page));
  const window = dialog(page, "Edit order");
  await window.getByRole("button", { name: "Change Hollow Dragon 4" }).click();
  await window.getByLabel("Paid", { exact: true }).fill("20.00");
  await window.getByText("More", { exact: true }).click();
  await window.getByLabel("Notes").fill("Corrected");
  await expectNoSidewaysScroll(page);
  const elsewhere = await entryOf(page, id);
  await send(page, "PUT", `/money/entries/${id}`, { type: "buy", date: "2026-11-02", counterparty: shop, platform: elsewhere.platform, lines: elsewhere.line_list.map((one) => ({ id: one.id, item: one.item, quantity: one.quantity, amount: one.amount })), extras: elsewhere.extras });
  await expect(page.locator(".money-rows")).toContainText("2 Nov 2026"); // the page behind the form has the newer state already
  await button(window, "Save").click();
  const both = window.getByRole("alert").filter({ hasText: "changed meanwhile" });
  await expect(both.getByRole("button", { name: "Save mine" })).toBeInViewport();
  await expect(both.getByRole("listitem").filter({ hasText: "Items:" })).toContainText("€20.00");
  await expect(both.getByRole("listitem").filter({ hasText: "Date:" })).toContainText(/now 2 Nov 2026.*yours 1 Nov 2026/);
  await expect(both.getByRole("listitem").filter({ hasText: "Notes:" })).toContainText("yours Corrected");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  expect((await entryOf(page, id)).total).toBe("43.30");
  await button(window, "Use the other one").click();
  await expect(window.getByLabel("Ordered")).toHaveValue("2 November 2026");
  await window.getByRole("button", { name: "Change Hollow Dragon 4" }).click();
  await window.getByLabel("Paid", { exact: true }).fill("20.00");
  await button(window, "Save").click();
  await expect(list(page)).toContainText("−€34.80");
  expect(await entryOf(page, id)).toMatchObject({ total: "34.80", date: "2026-11-02", extras: [{ kind: "fee", amount: "0.40", note: "trustee" }] });
});

test("of two changes to the same order, mine is saved only after both were shown", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(3, 2, "14.40")] });
  await open(page, shop);
  await row(page, shop).click();
  await editOrder(page, list(page));
  const window = dialog(page, "Edit order");
  await window.getByText("More", { exact: true }).click();
  await window.getByLabel("Notes").fill("Mine");
  const { line_list: [first] } = await entryOf(page, id);
  // Another device replaces the line, so the form has one that is gone.
  await send(page, "PUT", `/money/entries/${id}`, { type: "buy", date: "2026-11-01", counterparty: shop, platform: "Cardmarket", note: "Theirs", lines: [{ item: first!.item, quantity: 1, amount: "5.00" }] });
  await expect(page.locator(".money-rows")).toContainText("−€5.00");
  await button(window, "Save").click();
  await expect(window.getByRole("listitem").filter({ hasText: "Notes:" })).toContainText(/now Theirs.*yours Mine/);
  await button(window, "Save mine").click();
  await expect(window).toBeHidden();
  expect(await entryOf(page, id)).toMatchObject({ total: "14.40", note: "Mine" });
});

/** Whether a press in its middle reaches the button, and not the bar at the end of the window. */
const isFree = (place: Locator) => place.evaluate((one) => {
  const { x, y, width, height } = one.getBoundingClientRect();
  return [0.15, 0.5, 0.85].every((part) => one.contains(document.elementFromPoint(x + width / 2, y + height * part)));
});

test("the choice after a change from another device is free of the bar and has the focus, each time", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, reference: ownName("no"), lines: [line(3, 2, "14.40"), line(4, 1, "28.50")] });
  await page.goto(`/money/purchases/${id}`);
  await editOrder(page, page);
  const window = dialog(page, "Edit order");
  await window.getByLabel("Seller").fill("My name for it");
  await window.getByLabel("Ordered").fill("30.10.2026");
  await window.getByLabel("Postage", { exact: true }).fill("1,20");
  await window.getByLabel("Fees", { exact: true }).fill("0,30");
  await window.getByLabel("Notes").fill("Mine");
  const seen = await entryOf(page, id);
  const elsewhere = (note: string) => send(page, "PUT", `/money/entries/${id}`, { type: "buy", date: "2026-11-02", counterparty: `${shop} again`, platform: "eBay", note, lines: seen.line_list.map((one) => ({ id: one.id, item: one.item, quantity: one.quantity, amount: "5.00" })), extras: [] });
  await elsewhere("Theirs");
  const both = window.getByRole("alert").filter({ hasText: "changed meanwhile" });
  for (const again of [false, true]) {
    if (again) await window.evaluate((one) => { (one.closest(".dialog") ?? one).scrollTop = 0; });
    await button(window, "Save").click();
    await expect(both).toBeFocused();
    expect(await both.getByRole("listitem").count()).toBeGreaterThanOrEqual(5);
    for (const name of ["Use the other one", "Save mine"]) await expect.poll(() => isFree(both.getByRole("button", { name }))).toBe(true);
  }
  await both.getByRole("button", { name: "Save mine" }).click();
  await expect(message(page).getByText("Changes saved")).toBeVisible();
  expect(await entryOf(page, id)).toMatchObject({ note: "Mine", counterparty: "My name for it" });
});

test("why a form was not saved is in sight above the bar", async ({ page }) => {
  await page.route("**/api/v1/ledger/transactions?*", (route) => route.fulfill({ status: 422, headers: { "Idempotency-Replayed": "false" }, json: { detail: "The file says no", code: "invalid" } }));
  await open(page, ownName("Nobody"));
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Expense");
  await window.getByLabel("What for").fill("Sleeves");
  await window.getByLabel("Paid", { exact: true }).fill("5");
  await window.getByText("More", { exact: true }).click();
  await button(window, "Save expense").click();
  await expect.poll(() => isFree(window.getByRole("button", { name: "Try again" }))).toBe(true);
});

for (const place of ["list", "page"] as const) {
  test(`an entry that was deleted elsewhere is said to be gone, on its ${place}`, async ({ page }) => {
    const shop = ownName("Shop");
    const id = await record(page, { type: "buy", counterparty: shop, lines: [line(3, 1, "4.00", { expected: 1 })] });
    if (place === "page") await openSignedIn(page, `/money/purchases/${id}`);
    else {
      await open(page, shop);
      await row(page, shop).click();
    }
    await editOrder(page, page.getByRole("main"));
    const window = dialog(page, "Edit order");
    await window.getByLabel("Seller").fill("Mine");
    await send(page, "DELETE", `/purchases/${id}?remove_cards=false&release_sales=true`);
    await button(window, "Save").click();
    const note = window.getByRole("alert").filter({ hasText: "This entry was deleted in the meantime. Nothing was changed." });
    await expect(note).toBeVisible();
    await expect(window.getByRole("button", { name: "Try again" })).toHaveCount(0);
    await expect(window.getByLabel("Seller")).toHaveValue("Mine");
    await note.getByRole("button", { name: "Close" }).click();
    await expect(window).toHaveCount(0);
    if (place === "page") {
      await expect(page.getByRole("main")).toContainText("This entry was deleted in the meantime.");
      await button(page.getByRole("main"), "OK").click();
    }
    await expect(page).toHaveURL(/\/money\/purchases(\?|$)/);
    await expect(page.getByText("This entry was deleted in the meantime.")).toHaveCount(0);
  });
}

test("the form says at its top that no cards are added, and what is missing at the field", async ({ page }) => {
  await open(page, ownName("Nobody"));
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Bought");
  await expect(window.getByText(/adds no cards/)).toBeInViewport();
  await expect(window.getByRole("link", { name: "Add cards" })).toHaveAttribute("href", "/add");
  await expect(window.getByRole("link", { name: "Import order" })).toHaveAttribute("href", "/import");
  await kind(window, "Sold");
  await expect(window.getByText("Empty: not known")).toHaveCount(0);
  await kind(window, "Other");
  await window.getByLabel("Name", { exact: true }).fill("Sleeves");
  await button(window, "Save sale").click();
  await expect(window.getByLabel("Received", { exact: true })).toHaveAttribute("aria-invalid", "true");
});

test("an order number that is already there leads to its entry", async ({ page }) => {
  const shop = ownName("Shop");
  const reference = ownName("9");
  await record(page, { type: "buy", counterparty: shop, reference, lines: [line(5, 1, "3.00")] });
  await open(page, shop);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Bought");
  await kind(window, "Other");
  await window.getByLabel("Name", { exact: true }).fill("Binder");
  await window.getByLabel("Seller").fill(shop);
  await window.getByText("More", { exact: true }).click();
  await window.getByLabel("Order number").fill(reference);
  await button(window, "Save purchase").click();
  await expect(window.getByText("This order number is already recorded.")).toBeVisible();
  await expect(window.getByRole("link", { name: "Show it" })).toHaveAttribute("href", /\/money\/purchases\/.+/);
  await button(window, "Save anyway").click();
  await expect(window).toBeHidden();
  expect((await entriesOf(page, shop)).total).toBe(2);
});

test("deleting an order: its sales stay, and an opened product is in the way", async ({ page }) => {
  const [shop, buyer] = [ownName("Shop"), ownName("Buyer")];
  const bought = await record(page, { type: "buy", counterparty: shop, lines: [line(6, 3, "9.00")] });
  const sold = await record(page, { type: "sell", counterparty: buyer, date: "2026-11-05", lines: [line(6, 1, "5.00", { sources: [{ lot: `${bought}:${(await entryOf(page, bought)).line_list[0]!.id}`, quantity: 1 }] })] });
  await open(page, shop);
  await row(page, shop).click();
  await list(page).getByText("Where these cards went (1)").click();
  await expect(list(page).getByRole("link", { name: /^Sold/ })).toHaveAttribute("href", `/money/purchases/${sold}`);
  await button(list(page), "Delete").click();
  const window = dialog(page, "Delete this order?");
  await expect(window).toContainText("1 of 3 are gone already and stay in their entries");
  await expectAccessible(page, "[role=dialog]");
  await button(window, "Delete order").click();
  await expect(message(page).getByText(`Deleted: ${shop}`)).toBeVisible();
  expect(await entryOf(page, sold)).toMatchObject({ total: "5.00", cost: null });
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(row(page, shop)).toBeVisible();
  expect(await entryOf(page, sold)).toMatchObject({ cost: "3.00" });

  const box = await product(page, ownName("Box"));
  const other = ownName("Store");
  await record(page, { type: "buy", counterparty: other, lines: [{ item: { kind: "sealed", key: box, game: "yugioh", label: "" }, quantity: 1, amount: "50.00" }] });
  const { opening } = await send<{ opening: { id: string } }>(page, "POST", "/openings", { product_id: box });
  await open(page, other);
  await row(page, other).click();
  await button(list(page), "Delete").click();
  await expect(window).toContainText("was opened");
  await expect(window.getByRole("button", { name: "Delete order" })).toHaveCount(0);
  await send(page, "DELETE", `/openings/${opening.id}`); // or the cards of the scan tests go into this product
});

test("ordered copies arrive, and one that got lost on the way brings money back", async ({ page }) => {
  const shop = ownName("Shop"); // cards that no scan test shows: Review asks about cards that are on the way
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(147, 2, "8.00", { expected: 2 }), line(148, 1, "3.00", { expected: 1 })] });
  await open(page, shop);
  await expect(list(page)).toContainText("3 on the way");
  await row(page, shop).click();
  await button(list(page), "Arrived").click();
  const arrived = dialog(page, "What arrived?");
  const first = arrived.getByRole("textbox", { name: /7, of 2$/ });
  await expect(first).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await first.fill("3");
  await button(arrived, "Save").click();
  await expect(arrived.getByText("Enter a number up to 2")).toBeVisible();
  await arrived.getByRole("textbox", { name: /7, of 2$/ }).fill("1");
  await arrived.getByRole("textbox", { name: /8, of 1$/ }).fill("0");
  await button(arrived, "Save").click();
  await expect(list(page)).toContainText("2 on the way");
  await button(list(page), "Arrived").click();
  await arrived.getByRole("textbox", { name: /8, of 1$/ }).fill("0"); // the other one is whole again
  await button(arrived, "Save").click();
  await expect(list(page)).toContainText("1 on the way");
  await button(list(page), "More for this entry").click();
  await page.getByRole("menuitem", { name: /Something went wrong/ }).click();
  const wrong = dialog(page, "Something went wrong");
  await wrong.getByLabel("Money back, if any").fill("3");
  await button(wrong, "Save").click();
  await expect(message(page).getByText(/^Missing:/)).toBeVisible();
  await expect.poll(async () => (await entryOf(page, id)).not_received).toBe(0);
  expect((await entryOf(page, id)).on_the_way).toBe(0);
});

/** An order of two items, 147 and 148, both on their way; its entry is open. */
async function twoOrdered(page: Page): Promise<{ id: string; first: string }> {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(147, 1, "8.00", { expected: 1 }), line(148, 1, "3.00", { expected: 1 })] });
  await open(page, shop);
  await row(page, shop).click();
  await expect(button(list(page), "Arrived")).toBeVisible();
  return { id, first: (await entryOf(page, id)).line_list[0]!.id };
}
async function somethingWrong(page: Page): Promise<Locator> {
  await button(list(page), "More for this entry").click();
  await page.getByRole("menuitem", { name: /Something went wrong/ }).click();
  return dialog(page, "Something went wrong");
}
/** The list has no role while a window is open. */
const behind = (page: Page) => page.locator(".money-rows");
const chosen = (window: Locator) => window.getByLabel("Which item").locator("option:checked");
const neverCame = async (page: Page, id: string) => (await entryOf(page, id)).line_list.map(({ never_came: never }) => never);

test("right after an arrival, what went wrong is asked about the item that is still on its way", async ({ page }) => {
  const { id } = await twoOrdered(page);
  await page.route(`**/api/v1/money/entries/${id}`, () => undefined); // loading the entry again takes for ever
  await button(list(page), "Arrived").click();
  const arrived = dialog(page, "What arrived?");
  await arrived.getByRole("textbox", { name: /8, of 1$/ }).fill("0");
  await button(arrived, "Save").click();
  await expect(arrived).toBeHidden();
  const wrong = await somethingWrong(page);
  await expect(chosen(wrong)).toContainText(/8$/);
  await button(wrong, "Save").click();
  await expect(message(page).getByText(/^Missing:/)).toBeVisible();
  expect(await neverCame(page, id)).toEqual([0, 1]);
});

test("what went wrong with an order that changed on another device is not saved for the wrong item", async ({ page }) => {
  const { id, first } = await twoOrdered(page);
  const arrive = () => send(page, "POST", `/money/entries/${id}/arrived`, { received_on: "2026-11-05", lines: { [first]: 1 } });
  const wrong = await somethingWrong(page);
  await expect(chosen(wrong)).toContainText(/7$/);
  await wrong.getByLabel("Money back, if any").fill("3");
  await arrive();
  await expect(behind(page)).toContainText("2 cards, 1 on the way");
  await page.waitForTimeout(500);
  await expect(chosen(wrong)).toContainText(/7$/); // not swapped under the hands of somebody who writes
  await button(wrong, "Save").click();
  await expect(wrong).toContainText("changed since it was shown");
  expect(await neverCame(page, id)).toEqual([0, 0]);
  await expect(chosen(wrong)).toContainText(/8$/);
  await expect(wrong.getByLabel("Money back, if any")).toHaveValue("3");
  await button(wrong, "Save").click();
  await expect(wrong).toBeHidden();
  expect(await neverCame(page, id)).toEqual([0, 1]);
});

test("after a refusal what is entered is held again, also in a window that is opened anew", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [147, 148, 149].map((number) => line(number, 1, "3.00", { expected: 1 })) });
  const lines = (await entryOf(page, id)).line_list;
  const arrive = async (index: number) => {
    await send(page, "POST", `/money/entries/${id}/arrived`, { received_on: "2026-11-05", lines: { [lines[index]!.id]: 1 } });
    if (index < 2) await expect(behind(page)).toContainText(`3 cards, ${2 - index} on the way`);
    else await expect(behind(page)).not.toContainText("on the way");
    await page.waitForTimeout(500);
  };
  await open(page, shop);
  await row(page, shop).click();
  const wrong = await somethingWrong(page);
  const back = wrong.getByLabel("Money back, if any");
  await back.fill("1");
  await arrive(0);
  await button(wrong, "Save").click();
  await expect(chosen(wrong)).toContainText(/8$/);
  await back.fill("2");
  await arrive(1);
  await expect(chosen(wrong)).toContainText(/8$/);
  await button(wrong, "Save").click();
  await expect(chosen(wrong)).toContainText(/9$/);
  expect(await neverCame(page, id)).toEqual([0, 0, 0]);
  await button(wrong, "Cancel").click();
  await expect(wrong).toBeHidden();
  await somethingWrong(page);
  await back.fill("3");
  await arrive(2);
  await expect(chosen(wrong)).toContainText(/9$/);
  await button(wrong, "Save").click();
  await expect(chosen(wrong)).toContainText(/7$/);
  expect(await neverCame(page, id)).toEqual([0, 0, 0]);
});

test("the item that somebody chose stays, whatever arrives meanwhile", async ({ page }) => {
  const { id, first } = await twoOrdered(page);
  const wrong = await somethingWrong(page);
  await wrong.getByLabel("Which item").selectOption({ index: 1 });
  await wrong.getByLabel("Which item").selectOption({ index: 0 });
  await send(page, "POST", `/money/entries/${id}/arrived`, { received_on: "2026-11-05", lines: { [first]: 1 } });
  await expect(behind(page)).toContainText("2 cards, 1 on the way");
  await button(wrong, "Save").click();
  await expect(wrong).toContainText("changed since it was shown");
  await expect(chosen(wrong)).toContainText(/7$/);
});

const refuse = (route: Route) => (route.request().method() === "POST" ? route.fulfill({ status: 422, headers: { "Idempotency-Replayed": "false" }, json: { detail: "The file says no", code: "invalid" } }) : route.continue());

test("a refusal that was cancelled is not shown when the window is opened again", async ({ page }) => {
  await twoOrdered(page);
  for (const address of ["**/api/v1/ledger/transactions?*", "**/api/v1/money/entries/*/arrived?*"]) await page.route(address, refuse);
  const arrived = async () => {
    await button(list(page), "Arrived").click();
    return dialog(page, "What arrived?");
  };
  for (const ask of [() => somethingWrong(page), arrived]) {
    const window = await ask();
    await button(window, "Save").click();
    await expect(window).toContainText("The file says no");
    await button(window, "Cancel").click();
    await expect(window).toBeHidden();
    await expect(button(await ask(), "Save")).toBeVisible();
    await expect(window).not.toContainText("The file says no");
    await button(window, "Cancel").click();
    await expect(window).toBeHidden();
  }
});

test("a lost answer stays when the window is closed, so the same report is not saved twice", async ({ page }) => {
  const { id } = await twoOrdered(page);
  await loseFirstAnswer(page);
  const wrong = await somethingWrong(page);
  await button(wrong, "Save").click();
  await expect(button(wrong, "Try again")).toBeVisible();
  await button(wrong, "Cancel").click();
  await expect(wrong).toBeHidden();
  await button(await somethingWrong(page), "Try again").click();
  await expect(wrong).toBeHidden();
  expect((await neverCame(page, id)).toSorted()).toEqual([0, 1]);
});

test("the filters stand in the address, and what they leave is said", async ({ page }) => {
  const shop = ownName("Shop");
  await record(page, { type: "buy", counterparty: shop, date: "2025-03-01", lines: [line(9, 1, "2.00")] });
  await record(page, { type: "sell", counterparty: shop, date: "2026-03-01", platform: "eBay", lines: [line(9, 1, "5.00", { unknown_quantity: 1 })] });
  await open(page, shop);
  await expect(list(page).getByRole("button")).toHaveCount(2);
  await button(page, "Sold").click();
  await expect(list(page).getByRole("button")).toHaveCount(1);
  await expect(page).toHaveURL(/show=sell/);
  await page.reload();
  await expect(button(page, "Sold")).toHaveAttribute("aria-pressed", "true");
  await expect(list(page).getByRole("button")).toHaveCount(1); // the page has come
  await button(page, "Everything").click();
  await button(page, "Platform").click();
  await page.getByRole("menuitemcheckbox", { name: "Cardmarket" }).click();
  await expect(list(page)).toContainText("−€2.00");
  await expect(list(page).getByRole("button")).toHaveCount(1);
  await button(page, "Date").click();
  await dialog(page, "Date").getByLabel("From").fill("1.1.2026");
  await button(dialog(page, "Date"), "Show").click();
  await button(page, "Clear filters").click();
  await expect(page).toHaveURL(/\/money\/purchases$/);
});

test("older links and the card page lead to the order", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(120, 2, "4.00")] });
  await openSignedIn(page, `/purchases?order=${id}`);
  await expect(page).toHaveURL(new RegExp(`/money/purchases/${id}$`));
  await expect(page.locator("h1")).toHaveText(shop);
  await expect(page.locator(".money-large")).toHaveText("−€4.00");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.goto("/cards/1120");
  const paid = page.getByRole("region", { name: "What you paid" });
  await expect(paid).toContainText("€4.00");
  await expect(paid).toContainText("€2.00 each");
  await paid.locator(`a[href$="${id}"]`).click(); // other browsers bought this card too, on the same server
  await expect(page.locator("h1")).toHaveText(shop);
  await page.goto("/money/purchases/nothing-here");
  await expect(page.getByRole("heading", { name: "This entry does not exist any more" })).toBeVisible();
});

test("a sum says what stands only in a total somebody entered, and Show them keeps the time", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", date: "2018-05-01", counterparty: shop, lines: [line(9, 1, "4.20"), line(10, 1, null)] });
  const { line_list: lines } = await entryOf(page, id);
  await send(page, "PUT", `/money/entries/${id}`, { type: "buy", date: "2018-05-01", counterparty: shop, platform: "card-market", stated_total: "9.99", lines: lines.map((one) => ({ id: one.id, item: one.item, quantity: 1, amount: one.amount })) });
  await open(page, shop);
  await expect(page.getByText(/€5\.79 of it stands only in totals that somebody entered/)).toBeVisible();
  await page.goto(`/money/purchases?where=Cardmarket&q=${encodeURIComponent(shop)}`); // one platform, however it is written
  await expect(list(page).getByRole("button")).toHaveCount(1);
  await page.goto("/money?from=2018-12-31&to=2018-01-01"); // the wrong way round in the address
  await expect(page.getByText(/^2018\. Prices from|^2018\. No prices/)).toBeVisible();
  await page.getByRole("link", { name: "Show them" }).click();
  await expect(page).toHaveURL(/from=2018-01-01&to=2018-12-31/);
  await expect(page.getByText(/^Money back counts on the date of the refund/)).toBeVisible();
  await expect(row(page, shop)).toBeVisible();
});

test("a lost answer is asked for again and saves only once; another device sees it at once", async ({ page, browser, baseURL }) => {
  const shop = ownName("Shop");
  const other = await browser.newContext({ baseURL: baseURL! });
  const second = await other.newPage();
  await signIn(second);
  await second.goto(`/money/purchases?q=${encodeURIComponent(shop)}`);
  await expect(second.getByRole("heading", { name: "Nothing matches" })).toBeVisible();
  await open(page, shop);
  await loseFirstAnswer(page);
  await button(page, "Add entry").click();
  const window = dialog(page, "Add entry");
  await kind(window, "Expense");
  await window.getByLabel("What for").fill("Storage boxes");
  await window.getByLabel("Paid").fill("7.50");
  await window.getByLabel("Seller").fill(shop);
  await button(window, "Save expense").click();
  await button(window, "Try again").click();
  await expect(window).toBeHidden();
  await expect(second.getByRole("list", { name: "Purchases and sales" })).toContainText("−€7.50");
  expect((await entriesOf(page, shop)).total).toBe(1);
  await other.close();
});

test("the list says when it cannot be loaded", async ({ page }) => {
  await signIn(page);
  let fails = true;
  await page.routeWebSocket("**/api/v1/live", () => undefined); // with news of another test the list would load by itself, before the press
  await page.route("**/api/v1/money/entries?*", (route) => (fails ? route.fulfill({ status: 500, json: { detail: "The server failed.", code: "internal" } }) : route.continue()));
  await page.goto("/money/purchases");
  await expect(page.getByRole("heading", { name: "Purchases and sales could not be loaded" })).toBeVisible();
  fails = false;
  await button(page, "Try again").click();
  await expect(page.getByRole("heading", { name: "Purchases and sales could not be loaded" })).toBeHidden();
});

test("orders that are only a note stay in the list and say that they count nowhere", async ({ page }) => {
  const shop = ownName("Shop");
  const id = await record(page, { type: "buy", counterparty: shop, lines: [line(12, 1, "5.00")] });
  const [answer, detail] = [await entriesOf(page, shop), await entryOf(page, id)];
  const note = { state: "undone", documents: ["order.pdf"], stated_total: "6.00", stated_difference: "1.00" } as const;
  await page.route("**/api/v1/money/entries?*", (route) => route.fulfill({ json: { ...answer, without_date: 2, entries: [{ ...answer.entries[0]!, state: "undone" }, { ...answer.entries[0]!, id: "undated", state: "no_date", date: null }] } }));
  await page.route(`**/api/v1/money/entries/${id}`, (route) => route.fulfill({ json: { ...detail, ...note } }));
  let isThere = false;
  await page.route(`**/api/v1/money/entries/${id}/documents/0`, (route) => (!isThere ? route.fulfill({ status: 404, json: { detail: "Not found", code: "not_found" } }) : route.fulfill({ body: "%PDF-1.4", headers: { "content-type": "application/pdf", "content-disposition": "attachment; filename=order.pdf" } })));
  await page.route("**/api/v1/undo", (route) => route.fulfill({ json: { operation_id: "op-2", replayed: false, warnings: ["One price could not be put back."], undone: "op-1" } }));
  await openSignedIn(page, `/money/purchases?q=${encodeURIComponent(shop)}&from=2026-01-01`);
  await expect(list(page)).toContainText("import undone");
  await expect(list(page)).toContainText("No date");
  await expect(page.getByText("2 entries without a date are not in this list.")).toBeVisible();
  await row(page, shop).first().click();
  await expect(list(page).getByText(/counts nowhere/)).toBeVisible();
  await expect(list(page).getByText("€6.00, +€1.00 beside the items")).toBeVisible();
  await button(list(page), "PDF: order.pdf").click();
  await expect(message(page).getByText(/order\.pdf could not be opened/)).toBeVisible();
  isThere = true;
  const saved = page.waitForEvent("download");
  await button(list(page), "PDF: order.pdf").click();
  expect((await saved).suggestedFilename()).toBe("order.pdf");
  await button(list(page), "Delete").click();
  const window = dialog(page, "Delete this order?");
  await expect(window).toContainText("only the note goes");
  await button(window, "Delete order").click();
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(message(page).getByText("One price could not be put back.")).toBeVisible();
});

test("the focus stays in the window when the item that had it goes", async ({ page }) => {
  await openSignedIn(page, "/money/purchases");
  await page.getByRole("button", { name: "Add entry" }).first().click();
  const window = page.getByRole("dialog", { name: "Add entry" });
  const isInside = () => window.evaluate((popup) => popup.contains(document.activeElement));
  await window.getByRole("radio", { name: "Other", exact: true }).check({ force: true });
  await window.getByLabel("Name", { exact: true }).fill("Sleeves");
  await window.getByLabel("Paid", { exact: true }).fill("5");
  await button(window, "Add another item").click();
  await expect(window.getByRole("combobox", { name: "Card", exact: true })).toBeVisible();
  await expect.poll(isInside).toBe(true);
  await button(window, "Remove").focus();
  await page.keyboard.press("Enter");
  await expect(button(window, "Change Sleeves")).toBeVisible();
  await expect.poll(isInside).toBe(true);
  await page.keyboard.press("Tab");
  expect(await isInside()).toBe(true);
});

test("what is typed right after Add another item stays", async ({ page }) => {
  await openSignedIn(page, "/money/purchases");
  await page.getByRole("button", { name: "Add entry" }).first().click();
  const window = page.getByRole("dialog", { name: "Add entry" });
  await expect(window.getByRole("combobox", { name: "Card", exact: true })).toBeVisible(); // the cards are loaded
  await window.getByRole("radio", { name: "Other", exact: true }).check({ force: true });
  await window.getByLabel("Name", { exact: true }).fill("Sleeves");
  await window.getByLabel("Paid", { exact: true }).fill("5");
  // The field that has the focus goes with the first item. The window once took the focus back in the next frame.
  await window.evaluate(async (popup) => {
    const field = () => popup.querySelector<HTMLInputElement>('input[aria-label="Card"]');
    [...popup.querySelectorAll("button")].find(({ textContent }) => textContent === "Add another item")!.click();
    for (let turn = 0; turn < 200 && !(field() && document.activeElement === popup); turn += 1) await Promise.resolve();
    field()!.focus();
    document.execCommand("insertText", false, "Silent");
    for (let frame = 0; frame < 5; frame += 1) await new Promise(requestAnimationFrame);
  });
  const card = window.getByRole("combobox", { name: "Card", exact: true });
  await expect(card).toBeFocused();
  await expect(card).toHaveValue("Silent");
  await page.keyboard.type(" Dragon 2");
  await page.getByRole("option", { name: "Silent Dragon 2", exact: true }).click();
  await expect(window.getByLabel("Printing")).toBeVisible();
});

test("the reply to a closed expense leaves the reopened form alone", async ({ page }) => {
  const shop = ownName("Club");
  const window = dialog(page, "Add entry");
  await open(page, shop);
  const [asked, release] = [later(), later()];
  await page.route("**/ledger/transactions?*", async (route) => {
    const saved = await route.fetch();
    asked.resolve();
    await release.promise;
    await route.fulfill({ response: saved });
  }, { times: 1 });
  await button(page, "Add entry").click();
  await kind(window, "Expense");
  const label = window.getByLabel("What for");
  await label.fill("Membership");
  await window.getByLabel("Paid").fill("12");
  await window.getByLabel("Seller").fill(shop);
  await button(window, "Save expense").click();
  await asked.promise;
  await button(window, "Cancel").click();
  await expect(window).toHaveCount(0);
  await button(page, "Add entry").click();
  await label.fill("Another expense");
  release.resolve();
  await expect(page.locator(".toast", { hasText: "Expense saved" })).toBeVisible();
  await animationsDone(page);
  expect(await window.isVisible()).toBe(true);
  await expect(label).toHaveValue("Another expense");
  expect((await entriesOf(page, shop)).total).toBe(1);
});

test("a purchase from another device does not come under a resting mouse", async ({ page, hasTouch }) => {
  test.skip(hasTouch, "a mouse");
  await openSignedIn(page, "/");
  const [one, two, three] = [ownName("Resting one"), ownName("Resting two"), ownName("Resting three")];
  const buy = (counterparty: string, date: string) => record(page, { type: "expense", counterparty, date, lines: [{ label: "Entry fee", quantity: 1, amount: "10.00" }] });
  await buy(one, "2031-01-01");
  await buy(two, "2031-01-02");
  await page.goto("/purchases");
  await row(page, new RegExp(one)).hover();
  const read = page.waitForResponse((answer) => /\/money\/entries(\?|$)/.test(answer.url()));
  await buy(three, "2031-02-01");
  await read;
  await page.waitForTimeout(500);
  await expect(row(page, new RegExp(three))).toHaveCount(0);
  await page.mouse.move(5, 5);
  await expect(row(page, new RegExp(three))).toBeVisible();
});
