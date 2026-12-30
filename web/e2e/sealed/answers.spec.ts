import type { Page, Route } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll } from "../app/helpers";
import { fakeCamera } from "../scan/fakeCamera";
import { copiesIn, emptySession, expect, scanned, test } from "../scan/session";
import { dialog, noSealed, opened, openingsNow, product, productsNow } from "./helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

const undo = (page: Page) => page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Undo", exact: true }).first();
const field = (page: Page, name: string) => dialog(page).getByRole("textbox", { name, exact: true });
const lostNote = (page: Page) => page.getByRole("alert").filter({ hasText: "Trying again is safe" });
const get = async <Answer>(page: Page, path: string) => (await (await page.request.get(`/api/v1${path}`)).json()) as Answer;
const sealedNow = async (page: Page) => (await productsNow(page)).map(({ stock }) => stock.sealed);
const recorded = async (page: Page) => (await openingsNow(page)).map(({ cards }) => cards.recorded);
/** What the page loads again after a lost answer has arrived. */
const settled = (page: Page) => page.waitForTimeout(1500);

/** The first request arrives and is saved, but nobody hears of it. */
async function loseFirst(page: Page, address: string, method = "POST"): Promise<void> {
  let lost = false;
  await page.route(address, async (route: Route) => {
    if (lost || route.request().method() !== method) return route.fallback();
    lost = true;
    await route.fetch();
    return route.abort("connectionreset");
  });
}

let file = "";
test.beforeEach(async ({ page }) => {
  file = await emptySession(page, "Answers", ["Deck Box"]);
  await noSealed(page);
});
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await noSealed(page);
});

/** Two purchases: once the first copy is open, a repeated press must not open the other one. */
async function twice(page: Page, name: string): Promise<void> {
  const id = await product(page, name);
  await change(page, "POST", `/sealed/products/${id}/stock`, { quantity: 1, date: "2026-12-02", total: "12.00", language: "EN" });
}

test("did you open it: with a lost answer, Yes again opens the same copy, and its cards go in", async ({ page }) => {
  await twice(page, "Asked Box");
  await scanned(page, { number: 12 }, { number: 28 });
  await loseFirst(page, "**/api/v1/openings");
  await page.goto("/scan");
  const yes = page.getByRole("button", { name: "Yes", exact: true });
  await yes.click();
  await expect.poll(async () => (await openingsNow(page)).length).toBe(1);
  await settled(page);
  await yes.click();
  await expect.poll(() => recorded(page)).toEqual([2]);
  expect(await sealedNow(page)).toEqual([1]);
  expect(await copiesIn(page, file)).toBe(2);
});

test("did you open it: it is open, and the answer about its cards got lost", async ({ page }) => {
  await twice(page, "Cards Box");
  await scanned(page, { number: 12 }, { number: 28 });
  await loseFirst(page, "**/api/v1/scan/items/product");
  await page.goto("/scan");
  await page.getByRole("button", { name: "Yes", exact: true }).click();
  await expect(lostNote(page)).toBeVisible();
  await settled(page);
  await expect(page.getByRole("button", { name: "No", exact: true })).toBeDisabled(); // it is known when the answer is
  await lostNote(page).getByRole("button", { name: "Try again" }).click();
  await expect(lostNote(page)).toHaveCount(0);
  await expect.poll(() => recorded(page)).toEqual([2]);
  expect(await sealedNow(page)).toEqual([1]);
});

test("open: after a lost answer another name does not open a second copy, nor does a new window", async ({ page }) => {
  await twice(page, "Name Box");
  await loseFirst(page, "**/api/v1/openings");
  await page.goto("/sealed");
  const start = page.getByRole("button", { name: /^Open it/ }).first();
  const press = () => dialog(page).getByRole("button", { name: "Open, scan later" }).click();
  await start.click();
  await field(page, "Name").fill("First Name");
  await press();
  await expect(lostNote(page)).toBeVisible();
  await settled(page);
  if (await field(page, "Name").isEnabled()) await field(page, "Name").fill("Second Name");
  await expectAccessible(page, "[role=dialog]");
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await start.click();
  if (await field(page, "Name").isEnabled()) await field(page, "Name").fill("Third Name");
  else await expect(field(page, "Name")).toHaveValue("First Name");
  await press();
  await expect(page).toHaveURL(/\/sealed\/openings\//);
  expect((await openingsNow(page)).map(({ name }) => name)).toEqual(["First Name"]);
  expect(await sealedNow(page)).toEqual([1]);
});

test("more copies: after a lost answer another number does not add them twice", async ({ page }) => {
  await product(page, "Stock Box");
  await loseFirst(page, "**/stock");
  await page.goto("/sealed");
  await page.getByRole("button", { name: "More about Stock Box" }).click();
  await page.getByRole("menuitem", { name: "Add copies" }).click();
  const add = dialog(page).getByRole("button", { name: "Add", exact: true });
  await add.click();
  await expect(lostNote(page)).toBeVisible();
  const more = dialog(page).getByRole("button", { name: "One more" });
  if (await more.isEnabled()) await more.click();
  await add.click();
  await expect(dialog(page)).toHaveCount(0);
  expect(await sealedNow(page)).toEqual([2]);
});

test("copies bought in another currency take the rate of their day, until one is typed", async ({ page }) => {
  await change(page, "PUT", "/exchange-rates/GBP/2026-11-20", { per_eur: "0.8" });
  await product(page, "Pound Box", { copies: 0 });
  const bought = async () => (await get<{ transactions: { currency: string; fx_source: string | null; fx_rate: string | null }[] }>(page, "/ledger/transactions?type=buy&limit=500"))
    .transactions.filter(({ currency }) => currency === "GBP").map((one) => [one.fx_source, Number(one.fx_rate)]);
  const add = async (typed?: string) => {
    await page.getByRole("button", { name: "More about Pound Box" }).click();
    await page.getByRole("menuitem", { name: "Add copies" }).click();
    await field(page, "Bought on").fill("20.11.2026");
    await field(page, "Paid").fill("40");
    await dialog(page).getByLabel("Currency").selectOption("GBP");
    const rate = dialog(page).getByLabel("GBP for 1 €");
    await expect(rate).toHaveValue("0.8");
    if (typed) await rate.fill(typed);
    await dialog(page).getByRole("button", { name: "Add", exact: true }).click();
    await expect(dialog(page)).toHaveCount(0);
  };
  await page.goto("/sealed");
  await add();
  expect(await bought()).toEqual([["hand", 1.25]]);
  await add("0.5");
  expect((await bought()).toSorted()).toEqual([["hand", 1.25], ["typed", 2]]);
});

test("a new product whose copies were refused is finished in the same window, with one Undo", async ({ page }) => {
  let refused = false;
  await page.route("**/stock", (route) => {
    if (refused) return route.fallback();
    refused = true;
    return route.fulfill({ status: 422, json: { code: "invalid", detail: "The price is too high" } });
  });
  await page.goto("/sealed");
  await page.getByRole("button", { name: "Add product" }).first().click();
  await field(page, "Name").fill("Half Tin");
  const add = dialog(page).getByRole("button", { name: "Add", exact: true });
  await add.click();
  await expect(dialog(page).getByText("The price is too high")).toBeVisible();
  await field(page, "Name").fill("Whole Tin");
  await field(page, "Paid").fill("12,00");
  await add.click();
  await expect(dialog(page)).toHaveCount(0);
  expect((await productsNow(page)).map(({ product: one, stock }) => [(one as { name?: string }).name, stock.sealed])).toEqual([["Whole Tin", 1]]);
  await undo(page).click();
  await expect.poll(async () => (await productsNow(page)).length).toBe(0);
});

test("a new product whose copies were refused: the same input again adds them", async ({ page }) => {
  let refused = false;
  await page.route("**/stock", (route) => {
    if (refused) return route.fallback();
    refused = true;
    return route.fulfill({ status: 422, json: { code: "invalid", detail: "Not now" } });
  });
  await page.goto("/sealed");
  await page.getByRole("button", { name: "Add product" }).first().click();
  await field(page, "Name").fill("Same Tin");
  const add = dialog(page).getByRole("button", { name: "Add", exact: true });
  await add.click();
  await expect(dialog(page).getByText("Not now")).toBeVisible();
  await add.click();
  await expect(dialog(page)).toHaveCount(0);
  expect(await sealedNow(page)).toEqual([1]);
});

test("the window closed after refused copies: the next new product is one of its own", async ({ page }) => {
  await page.route("**/stock", (route) => route.fulfill({ status: 422, json: { code: "invalid", detail: "Not now" } }));
  await page.goto("/sealed");
  const add = async (name: string) => {
    await page.getByRole("button", { name: "Add product" }).first().click();
    await field(page, "Name").fill(name);
    await dialog(page).getByRole("button", { name: "Add", exact: true }).click();
  };
  await add("First Tin");
  await expect(dialog(page).getByText("Not now")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await page.unroute("**/stock");
  await add("Second Tin");
  await expect(dialog(page)).toHaveCount(0);
  expect((await productsNow(page)).map(({ product: one, stock }) => [(one as { name?: string }).name, stock.sealed]).toSorted()).toEqual([["First Tin", 0], ["Second Tin", 1]]);
});

interface Fixed { item: { info: { card_id: number } }; quantity: number }
/** A deck with cards 12, 28 and 44 in every copy, open. */
async function deck(page: Page, name: string): Promise<string> {
  const id = await product(page, name, { type: "structure_deck", packs_per_box: null, cards_per_pack: null, fixed_count: 3, copies: 1 });
  const { cards } = await get<{ cards: Fixed[] }>(page, `/sealed/products/${id}/contents-proposal`);
  const mine = [1012, 1028, 1044].map((number) => cards.find(({ item }) => item.info.card_id === number)!);
  await change(page, "PUT", `/sealed/products/${id}`, { name, type: "structure_deck", set_codes: ["DS22"], fixed_count: 3, fixed_cards: mine });
  await change(page, "POST", "/openings", { product_id: id });
  const [opening] = await openingsNow(page);
  await change(page, "PUT", "/openings/scan-target", { opening_id: opening!.id });
  return opening!.id;
}

test("ticked cards go into the collection, never twice with a scan", async ({ page }) => {
  const id = await deck(page, "Ticked Deck");
  await scanned(page, { number: 12 });
  await expect.poll(() => recorded(page)).toEqual([1]);
  await page.goto(`/sealed/openings/${id}`);
  const every = page.getByRole("region", { name: "In every copy" });
  await expect(every).toContainText("2 cards left");
  await every.getByRole("button", { name: "All are there" }).click();
  if ((await dialog(page).count()) > 0 || (await dialog(page).waitFor({ timeout: 3000 }).then(() => true, () => false))) {
    await expect(dialog(page).getByLabel("Collection")).toHaveValue(file);
    await expect(dialog(page).getByLabel("Language")).toHaveValue("EN");
    await dialog(page).getByLabel("Storage").selectOption("Deck Box");
    await dialog(page).getByLabel("Condition").selectOption("Good");
    await expectAccessible(page, "[role=dialog]");
    await expectNoSidewaysScroll(page);
    await dialog(page).getByRole("button", { name: "Add to the collection" }).click();
  }
  await expect.poll(() => recorded(page)).toEqual([3]);
  expect(await copiesIn(page, file)).toBe(3);
  const copies = JSON.stringify(await get(page, `/collections/${encodeURIComponent(file)}`));
  expect(copies.split('"Good"')).toHaveLength(3); // the two that were ticked
  expect(copies.split('"Deck Box"').length).toBeGreaterThan(2);
  // A scan of a ticked card is asked about, not saved as one more.
  await scanned(page, { number: 28 });
  expect(await copiesIn(page, file)).toBe(3);
  await page.goto("/review");
  await expect(page.getByText(/ticked off in Ticked Deck/).first()).toBeVisible();
});

test("Add to the collection pressed while the storages are still on their way is not lost", async ({ page }) => {
  const id = await deck(page, "Early Deck");
  let arrive!: () => void;
  const later = new Promise<void>((done) => { arrive = done; });
  await page.route("**/api/v1/collections/*/compact", async (route) => {
    await later;
    await route.fallback();
  });
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("region", { name: "In every copy" }).getByRole("button", { name: /^Is there/ }).first().click();
  await expect(dialog(page).getByLabel("Collection")).toHaveValue(file);
  const pressed = dialog(page).getByRole("button", { name: "Add to the collection" }).click();
  await page.waitForTimeout(500);
  arrive();
  await pressed;
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(() => copiesIn(page, file)).toBe(1);
});

test("ticked one by one: where is asked once, a lost answer adds nothing twice, Undo takes back", async ({ page }) => {
  const id = await deck(page, "One Deck");
  await page.goto(`/sealed/openings/${id}`);
  const every = page.getByRole("region", { name: "In every copy" });
  await every.getByRole("button", { name: /^Is there/ }).first().click();
  await dialog(page).getByRole("button", { name: "Add to the collection" }).click();
  await expect(every).toContainText("2 cards left");
  await expect(every).toContainText("Into ");
  await loseFirst(page, "**/contents");
  await every.getByRole("button", { name: /^Is there/ }).first().click();
  await expect(lostNote(page)).toBeVisible();
  await settled(page);
  await lostNote(page).getByRole("button", { name: "Try again" }).click();
  await expect(lostNote(page)).toHaveCount(0);
  await expect.poll(() => copiesIn(page, file)).toBe(2);
  expect(await recorded(page)).toEqual([2]);
  await undo(page).click();
  await expect.poll(() => copiesIn(page, file)).toBe(1);
  expect(await recorded(page)).toEqual([1]);
});

interface Pulls { pulls: { id: string; item: { key: string; facets: Record<string, string>; info: Record<"set_code" | "rarity", string> } }[] }
test("another printing of a pulled card leaves the condition of the copy alone", async ({ page }) => {
  const id = await opened(page, "Condition Box");
  await scanned(page, { number: 12 });
  await expect.poll(() => recorded(page)).toEqual([1]);
  const key = async () => (await get<Pulls>(page, `/openings/${id}`)).pulls[0]!.item.key;
  const before = await key();
  const [card, variant] = before.split("/");
  await change(page, "PATCH", `/collections/${encodeURIComponent(file)}/entries`, { entry: { card_id: Number(card), variant_id: variant, condition: "Near Mint", language: "EN" }, changes: { condition: "Played" } });
  await page.goto(`/sealed/openings/${id}/cards`);
  await page.getByRole("button", { name: /^Change / }).first().click();
  await page.getByRole("menuitem", { name: "Wrong printing or value" }).click();
  const printing = dialog(page).getByLabel("Printing", { exact: true });
  await expect.poll(() => printing.locator("option").count()).toBeGreaterThan(1);
  const other = await printing.locator("option").evaluateAll((all, now) => all.map((one) => (one as HTMLOptionElement).value).find((value) => value && value !== now), before);
  await printing.selectOption(other!);
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(key).toBe(other);
  const copies = await get<Record<string, unknown>>(page, `/collections/${encodeURIComponent(file)}`);
  expect(JSON.stringify(copies)).toContain('"Played"');
  expect(JSON.stringify(copies)).not.toContain('"condition":"Near Mint"');
});

interface Shelf { cards: { variants: { set_code: string; entries: Record<string, unknown>[] }[] }[] }
test("a German copy stays German when its printing is corrected", async ({ page }) => {
  const id = await opened(page, "German Box");
  await scanned(page, { number: 12 });
  await expect.poll(() => recorded(page)).toEqual([1]);
  const pull = async () => (await get<Pulls>(page, `/openings/${id}`)).pulls[0]!;
  const [card, variant] = (await pull()).item.key.split("/");
  const code = async () => (await pull()).item.info.set_code;
  const german = (await code()).replace("-EN", "-DE");
  await change(page, "PATCH", `/openings/cards/${(await pull()).id}`, { card: { card_id: Number(card), variant_id: variant, set_code: await code(), rarity: (await pull()).item.info.rarity, language: "DE" } });
  expect(await code()).toBe(german);
  await page.goto(`/sealed/openings/${id}/cards`);
  await page.getByRole("button", { name: /^Change / }).first().click();
  await page.getByRole("menuitem", { name: "Wrong printing or value" }).click();
  const printing = dialog(page).getByLabel("Printing", { exact: true });
  await expect.poll(() => printing.locator("option").count()).toBeGreaterThan(1);
  const english = async () => (await printing.locator("option").allTextContents()).filter((one) => one.includes("-EN"));
  await expect.poll(english).toEqual([]); // as on a card in the language of the copy
  const options = await printing.locator("option").allTextContents();
  expect(new Set(options).size).toBe(options.length); // the printing it has now is there once
  await printing.selectOption({ index: 1 });
  await expect(dialog(page).getByLabel("Language", { exact: true })).toHaveCount(0);
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(async () => `${await code()}, ${(await pull()).item.info.rarity}`).toBe(options[1]);
  expect((await pull()).item.facets).toMatchObject({ language: "DE" });
  const shelf = await get<Shelf>(page, `/collections/${encodeURIComponent(file)}`);
  expect(shelf.cards.flatMap(({ variants }) => variants.map(({ set_code: now, entries }) => [now, entries.map(({ language }) => language)]))).toEqual([[await code(), ["DE"]]]);
});

test("a printing that is only English asks for the language of a German copy", async ({ page }) => {
  const id = await opened(page, "English Box");
  await scanned(page, { number: 12 });
  await expect.poll(() => recorded(page)).toEqual([1]);
  const pull = async () => (await get<Pulls>(page, `/openings/${id}`)).pulls[0]!;
  const { id: ref, item } = await pull();
  const [card, variant] = item.key.split("/");
  const body = { card_id: Number(card), variant_id: variant, set_code: item.info.set_code, rarity: item.info.rarity };
  await change(page, "PATCH", `/openings/cards/${ref}`, { card: { ...body, language: "DE" } });
  await page.route("**/api/v1/scan/printings?*", async (route) => {
    const answer = await route.fetch();
    const data = (await answer.json()) as { printings: Record<string, unknown>[] };
    await route.fulfill({ response: answer, json: { ...data, printings: [...data.printings, { ...data.printings[0], variant_id: "old-one", set_code: "OLD-001" }] } });
  });
  await page.goto(`/sealed/openings/${id}/cards`);
  await page.getByRole("button", { name: /^Change / }).first().click();
  await page.getByRole("menuitem", { name: "Wrong printing or value" }).click();
  await dialog(page).getByLabel("Printing", { exact: true }).selectOption(`${card}/old-one`);
  const language = dialog(page).getByLabel("Language", { exact: true });
  await expect(language).toBeVisible();
  await expectAccessible(page);
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(language).toBeFocused();
  expect((await pull()).item.facets).toMatchObject({ language: "DE" });
  await language.selectOption("EN");
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(async () => [(await pull()).item.info.set_code, (await pull()).item.facets["language"]]).toEqual(["OLD-001", "EN"]);
});

test("the name of an old storage can be read beside its buttons, also on a phone", async ({ page }) => {
  const name = `Azure Display Box from the attic ${page.viewportSize()!.width}`;
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/storage`, { name, type: "Sealed Product", set_code: "DS22" });
  await page.goto("/sealed");
  const line = page.getByRole("list", { name: "Storages of the old kind" }).getByRole("listitem").filter({ hasText: name });
  const title = line.locator(".txt b");
  await expect(title).toHaveText(name);
  expect(await title.evaluate((element) => element.scrollHeight <= element.clientHeight + 1)).toBe(true); // nothing is cut off
  expect(await title.evaluate((element) => element.clientWidth)).toBeGreaterThan(200);
  await expectNoSidewaysScroll(page);
  if (process.env["SHOTS"]) await line.screenshot({ path: `${process.env["SHOTS"]}/old-${page.viewportSize()!.width}.png` });
  await line.getByRole("button", { name: /^Keep as storage/ }).click();
  await expect(line).toHaveCount(0);
});

test("each old storage has its own answer: kept as a storage, or moved to Sealed", async ({ page }) => {
  for (const name of ["Old One", "Old Two"]) await change(page, "POST", `/collections/${encodeURIComponent(file)}/storage`, { name, type: "Sealed Product", set_code: "DS22" });
  await page.goto("/sealed");
  const list = page.getByRole("list", { name: "Storages of the old kind" });
  await expect(list.getByRole("listitem")).toHaveCount(2);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await list.getByRole("button", { name: /^Move to Sealed.*Old Two/ }).click();
  await expect(dialog(page).getByRole("heading", { name: "Old Two" })).toBeVisible();
  await dialog(page).getByRole("button", { name: "Not now" }).click();
  await list.getByRole("button", { name: /^Keep as storage.*Old One/ }).click();
  await expect(list.getByRole("listitem")).toHaveCount(1);
  expect(await sealedNow(page)).toEqual([]);
  await undo(page).click();
  await expect(list.getByRole("listitem")).toHaveCount(2);
  await list.getByRole("button", { name: /^Move to Sealed.*Old Two/ }).click();
  await dialog(page).getByRole("button", { name: "Move to Sealed" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(1);
  await expect.poll(() => sealedNow(page)).toEqual([1]);
  await list.getByRole("button", { name: /^Keep as storage.*Old One/ }).click();
  await expect(list).toHaveCount(0); // and nothing is left for the other tests
});

test("packs taken out are no opened ones; packs nobody scanned are not closed, and leave no verdict", async ({ page }) => {
  const id = await opened(page, "Counted Box", { packs_per_box: 5, cards_per_pack: 1 });
  await scanned(page, { number: 12 }, { number: 28 });
  await expect.poll(() => recorded(page)).toEqual([2]);
  await change(page, "POST", `/openings/${id}/packs/take-out`, { packs: 1 });
  await page.goto(`/sealed/openings/${id}`);
  await expect(page.getByRole("heading", { name: "2 packs still closed" })).toBeVisible();
  await expect(page.locator(".sealed-squares span")).toHaveCount(5);
  await expect(page.locator(".sealed-square--out")).toHaveCount(1);
  await change(page, "POST", `/openings/${id}/finish`, { packs: { not_scanned: 2 }, accept_missing_cards: true });
  await expect(page.getByRole("heading", { name: "2 packs opened, not scanned" })).toBeVisible();
  await expect(page.getByText(/^No verdict: 2 packs opened, not scanned/)).toBeVisible();
  await expect(page.getByRole("heading", { name: /worth opening/ })).toHaveCount(0);
  await change(page, "POST", `/openings/${id}/reopen`, undefined);
  await change(page, "POST", `/openings/${id}/packs/take-out`, { packs: 2 });
  await expect(page.getByRole("heading", { name: "2 packs opened", exact: true })).toBeVisible();
});

test("a pack ends with a card in Review: it counts as one of its cards", async ({ page }) => {
  const id = await opened(page, "Review Box", { cards_per_pack: 5 });
  await scanned(page, { number: 12 }, { number: 28 }, { number: 44, shows: "editionUnclear" });
  await expect.poll(async () => (await get<{ cards: { undecided: number } }>(page, `/openings/${id}`)).cards.undecided).toBe(1);
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("button", { name: "Pack ends here" }).click();
  await expect(dialog(page).getByRole("button", { name: "2 are missing" })).toBeVisible();
  await expect(dialog(page).getByText("1 card of it waits in Review.")).toBeVisible();
  await dialog(page).getByRole("button", { name: "It held only 3" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(async () => (await openingsNow(page))[0]?.packs.done).toBe(1);
});

test("a pack is full while a card waits in Review: the message says so and leads there", async ({ page, context }) => {
  await opened(page, "Waiting Box");
  await page.goto("/scan");
  await expect(page.getByRole("region", { name: "Scanning into" })).toBeVisible();
  const other = await context.newPage();
  await fakeCamera(other);
  await scanned(other, { number: 12 }, { number: 28, shows: "editionUnclear" });
  const message = page.getByRole("region", { name: "Messages" }).getByText(/^Pack 1 done.*1 card waits in Review/);
  await expect(message).toBeVisible();
  await page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Review", exact: true }).click();
  await expect(page).toHaveURL(/\/review$/);
  await other.close();
});

test("what is in it can stay unknown", async ({ page }) => {
  await product(page, "Riddle Box", { packs_per_box: null, cards_per_pack: null, fixed_count: null });
  await page.goto("/sealed");
  await page.getByRole("button", { name: /^Open it/ }).first().click();
  const open = dialog(page).getByRole("button", { name: "Open, scan later" });
  await open.click();
  await expect(field(page, "Packs")).toHaveAttribute("aria-invalid", "true");
  await dialog(page).getByRole("checkbox", { name: "I do not know all of this" }).check({ force: true });
  await expectAccessible(page, "[role=dialog]");
  await open.click();
  await expect(page).toHaveURL(/\/sealed\/openings\//);
  expect((await openingsNow(page))[0]?.packs.unopened).toBeNull();
});

test("a pack was taken out elsewhere while Finish is open: it asks about the ones that are left", async ({ page }) => {
  const id = await opened(page, "Finish Box", { packs_per_box: 4 });
  await scanned(page, { number: 12 }, { number: 28 });
  await expect.poll(() => recorded(page)).toEqual([2]);
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page).getByRole("group", { name: "The 3 closed packs" })).toBeVisible();
  await change(page, "POST", `/openings/${id}/packs/take-out`, { packs: 1 });
  await settled(page);
  await expect(dialog(page).getByRole("group", { name: "The 3 closed packs" })).toBeVisible(); // nothing jumps under the hand
  const finish = dialog(page).getByRole("button", { name: "Finish", exact: true });
  await finish.click();
  await expect(dialog(page).getByText(/^Not saved\. 2 packs not opened yet/)).toBeVisible();
  await expect(dialog(page).getByRole("button", { name: "Try again" })).toHaveCount(0);
  await expect(dialog(page).getByRole("group", { name: "The 2 closed packs" })).toBeVisible();
  await finish.click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(async () => (await openingsNow(page))[0]?.status).toBe("finished");
});

test("finished on another device: a whole sentence, and no Try again that cannot work", async ({ page }) => {
  const id = await opened(page, "Over Box");
  await scanned(page, { number: 12 }, { number: 28 }, { number: 44 }, { number: 60 });
  await expect.poll(() => recorded(page)).toEqual([4]);
  await page.goto(`/sealed/openings/${id}`);
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await change(page, "POST", `/openings/${id}/finish`, {});
  await dialog(page).getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page).getByText("Not saved. This opening is already finished", { exact: false })).toBeVisible();
  await expect(dialog(page).getByRole("button", { name: "Try again" })).toHaveCount(0);
});

test("where a product is stored is said in its menu", async ({ page }) => {
  await product(page, "Shelf Box");
  await page.goto("/sealed");
  await page.getByRole("button", { name: "More about Shelf Box" }).click();
  await page.getByRole("menuitem", { name: "Where it is stored" }).click();
  await field(page, "Place").fill("Top shelf, left");
  await expectAccessible(page, "[role=dialog]");
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await page.getByRole("button", { name: /Shelf Box$/ }).first().click();
  const details = page.getByRole("region", { name: "Shelf Box" });
  await expect(details).toContainText("Stored: Top shelf, left");
  await undo(page).click();
  await expect(details).not.toContainText("Stored:");
});
