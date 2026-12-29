import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { animationsDone, change, expectAccessible, expectNoSidewaysScroll, isPhone, later, makeCollection, openSignedIn, ownCollection, ownPreferences, signIn, tapAsRowComes } from "../app/helpers";
import { places } from "../storage/helpers";
import { addScan, CARD, printingsOf, type TestPrinting } from "./helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

const [BLUE, GREEN, RED] = ["#33a", "#3a3", "#a33"];
const strip = (page: Page, of: "card" | "printing") => page.getByRole("group", { name: `Pictures of this ${of}` }).getByRole("button");
const copies = (page: Page) => page.getByRole("list", { name: "My copies" });
const done = (page: Page, text: string | RegExp) => expect(page.getByText(text).first()).toBeVisible();
const at = ({ set_code: code, rarity }: TestPrinting) => `/cards/${CARD}?${new URLSearchParams({ code, rarity })}`;
const big = (page: Page) => page.locator(".card-gallery-big img");
const more = async (page: Page, entry: string) => {
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: entry }).click();
};

interface DeckLine {
  display_name: string;
  filename: string;
}

/** Two English copies in a binder, a German one of the same line, and one of another printing, each with a scan. */
async function start(page: Page): Promise<{ first: TestPrinting; german: TestPrinting; second: TestPrinting; file: string }> {
  await openSignedIn(page, "/");
  const [first, second] = (await printingsOf(page, CARD)) as [TestPrinting, TestPrinting];
  const german = { ...first, set_code: first.set_code.replace("-EN", "-DE") };
  const file = await ownCollection(page, "Card", [
    { card_id: CARD, ...first, language: "EN", storage_location: "Blue Binder", quantity: 2 },
    { card_id: CARD, ...german, language: "DE", condition: "Played" },
    { card_id: CARD, ...second, language: "EN" },
  ], ["Blue Binder", "Red Binder"]);
  return { first, german, second, file };
}

test("the catalog picture opens, never an own scan, and all scans of the card are there", async ({ page }) => {
  const { first, german } = await start(page);
  const scans = [await addScan(page, { card_id: CARD, ...first, colour: RED! }), await addScan(page, { card_id: CARD, ...german, language: "DE", colour: GREEN!, quality: "poor", quality_reason: "blurry" })];
  await page.goto(`/cards/${CARD}`);
  await expect(strip(page, "card").first()).toHaveAccessibleName("Catalog picture");
  await expect(strip(page, "card").first()).toHaveAttribute("aria-pressed", "true");
  await expect(big(page)).toHaveAttribute("src", /\/media\/cards\//);
  for (const scan of scans) await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
  await page.locator(`.card-gallery-strip button:has(img[src*="${scans[1]}"])`).click();
  await expect(big(page)).toHaveAttribute("src", new RegExp(scans[1]!));
  await expect(page.getByRole("figure").first()).toContainText("Blurry");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("the view of a printing shows scans of exactly this printing", async ({ page }) => {
  const { first, german, second } = await start(page);
  const own = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  const others = [await addScan(page, { card_id: CARD, ...german, language: "DE", colour: GREEN! }), await addScan(page, { card_id: CARD, ...second, colour: BLUE! })];
  await page.goto(at(first));
  await expect(page.locator(`.card-gallery-strip img[src*="${own}"]`)).toHaveCount(1);
  await expect(big(page)).toHaveAttribute("src", /\/media\/cards\//);
  for (const other of others) await expect(page.locator(`img[src*="${other}"]`)).toHaveCount(0);
  // The German copy is another printing, although the catalog lists both as one.
  await copies(page).getByRole("button", { name: german.set_code }).first().click();
  await expect(page.locator(`.card-gallery-strip img[src*="${others[0]}"]`)).toHaveCount(1);
  await expect(page.locator(`img[src*="${own}"]`)).toHaveCount(0);
  await page.getByRole("button", { name: "Show all printings" }).click();
  for (const scan of [own, ...others]) await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
});

test("a scan can be compared, moved to another copy, deleted and brought back", async ({ page }) => {
  const { first, second } = await start(page);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await page.goto(at(first));
  await page.locator(`.card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  const viewer = page.getByRole("dialog").filter({ has: page.locator(".card-viewer") });
  await expect(viewer.locator(".card-viewer-two img")).toHaveCount(2);
  await expectAccessible(page, "[role=dialog]");
  await viewer.getByRole("button", { name: "Other copy" }).click();
  await viewer.getByText(second.set_code).click();
  await viewer.getByRole("button", { name: "Move the scan" }).click();
  await done(page, /^Scan moved to/);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await done(page, "Undone");
  await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`).first()).toBeAttached();
  await page.keyboard.press("Escape");
  await expect(page.locator(".card-viewer")).toHaveCount(0);
  await page.locator(`main .card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  await viewer.getByRole("button", { name: "Delete" }).click();
  await done(page, /^Scan deleted/);
  await expect(page.locator(`img[src*="${scan}"]`)).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(viewer).toHaveCount(0);
  await more(page, "Deleted scans");
  await page.getByRole("dialog").getByRole("button", { name: /Bring .*back|back/i }).first().click();
  await done(page, "Scan is back");
});

test("Undo last takes back the deleted scan, not the change before it", async ({ page }) => {
  const { first } = await start(page);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await page.goto(`/cards/${CARD}`);
  await copies(page).getByRole("listitem").filter({ hasText: first.set_code }).first().getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Storage").selectOption("Red Binder");
  await form.getByRole("button", { name: "Save copy" }).click();
  await done(page, "Moved 2 copies to Red Binder");
  await page.locator(`main .card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  await page.getByRole("dialog").filter({ has: page.locator(".card-viewer") }).getByRole("button", { name: "Delete" }).click();
  await done(page, /^Scan deleted/);
  await page.keyboard.press("Escape");
  await more(page, "Undo last");
  await expect(page.locator(`main .card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
  await expect(copies(page)).toContainText("Red Binder");
});

test("copies are edited in place, with one Undo", async ({ page }) => {
  const { first } = await start(page);
  await page.goto(`/cards/${CARD}`);
  const row = copies(page).getByRole("listitem").filter({ hasText: first.set_code }).first();
  await expect(row).toContainText("Blue Binder");
  await row.getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Storage").selectOption("Red Binder");
  await form.getByLabel("Condition").selectOption("Good");
  await expectAccessible(page, "[role=dialog]");
  await form.getByRole("button", { name: "Save copy" }).click();
  await done(page, "Moved 2 copies to Red Binder");
  await expect(copies(page)).toContainText("Red Binder");
  await expect(copies(page)).toContainText("GD");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(copies(page)).toContainText("Blue Binder");
  await expect(copies(page)).not.toContainText("Red Binder");
});

test("another printing for a copy takes its scan along, and Undo brings both back", async ({ page }) => {
  const { first, second } = await start(page);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  type Scan = { scan_id: string; printing: { set_code: string }; link: { file: string; key: string } | null };
  const seen = async () => ((await (await page.request.get(`/api/v1/card-scans?card_id=${CARD}`)).json()) as { items: Scan[] }).items.find((one) => one.scan_id === scan)!;
  const { collection: file } = (await page.evaluate(async () => (await fetch("/api/v1/preferences")).json())) as { collection: string };
  const stacks = ((await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { variant_id: string[]; set_code: string[] } }).entries;
  const key = `${CARD}|${stacks.variant_id[stacks.set_code.indexOf(first.set_code)]}|Near Mint|EN|unl|Blue Binder|`;
  await change(page, "PUT", `/card-scans/${scan}/link`, { file, key });
  const paid = async () => {
    const { entries } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { set_code: string[]; bought: (string | null)[]; paid_cents: (number | null)[]; added: (string | null)[] } };
    const row = entries.bought.indexOf("2025-03-04");
    return [entries.set_code[row], entries.paid_cents[row], entries.added[row]];
  };
  await change(page, "PATCH", `/collections/${encodeURIComponent(file)}/entries`, {
    entry: { card_id: CARD, ...first, language: "EN", condition: "Near Mint", first_edition: false, storage_location: "Blue Binder" }, changes: { purchase_price: 2.5, purchase_date: "2025-03-04" },
  });
  const added = (await paid())[2];
  await page.goto(`/cards/${CARD}`);
  await copies(page).getByRole("listitem").filter({ hasText: "Blue Binder" }).getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  const other = form.getByLabel("Printing").locator("option").filter({ hasText: second.set_code });
  await form.getByLabel("Printing").selectOption({ label: (await other.first().textContent())! });
  await form.getByRole("button", { name: "Save copy" }).click();
  await done(page, "2 copies changed");
  await expect.poll(async () => (await seen()).printing.set_code).toBe(second.set_code);
  expect((await seen()).link!.key).not.toBe(key);
  expect((await seen()).link!.key).toContain("Blue Binder");
  expect(await paid()).toEqual([second.set_code, 250, added]);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect.poll(async () => (await seen()).printing.set_code).toBe(first.set_code);
  expect((await seen()).link!.key).toBe(key);
  expect(await paid()).toEqual([first.set_code, 250, added]);
});

test("a copy that becomes equal to another one is counted together only if that was chosen", async ({ page }) => {
  await openSignedIn(page, "/");
  const [first] = (await printingsOf(page, CARD)) as [TestPrinting];
  const copy = { card_id: CARD, ...first, language: "EN", condition: "Near Mint" };
  await ownCollection(page, "Equal", [{ ...copy, storage_location: "Blue", quantity: 2 }, { ...copy, storage_location: "Red" }], ["Blue", "Red"]);
  await page.goto(`/cards/${CARD}`);
  const rows = copies(page).getByRole("listitem");
  await rows.filter({ hasText: "Blue" }).getByRole("button", { name: /^Edit / }).click();
  await page.getByRole("dialog").getByLabel("Storage").selectOption("Red");
  await page.getByRole("dialog").getByRole("button", { name: "Save copy" }).click();
  const question = page.getByRole("dialog", { name: "You already have this copy" });
  await expect(question).toContainText("3 copies in one line");
  await expectAccessible(page, "[role=dialog]");
  await expect(page.locator(".card-copies li")).toHaveCount(2); // nothing is saved yet
  await question.getByRole("button", { name: "Count together" }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows.getByRole("textbox").or(rows.getByRole("spinbutton"))).toHaveValue("3");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(rows).toHaveCount(2);
});

test("a single picture stands alone: no row of small ones, and no way to the scanner in it", async ({ page }) => {
  const { first } = await start(page);
  await addScan(page, { card_id: CARD, ...first, colour: RED! });
  const shot = async (name: string) => {
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${test.info().project.name}.png` });
  };
  const none = { card_id: CARD, catalog: [{ picture_id: CARD, photo: false }], real: [], confirmed: [], scans: [], open_scans: 0, deleted_scans: [] };
  await page.route(`**/api/v1/card-pictures/${CARD}`, (route) => route.fulfill({ json: none })); // other tests scan this card too
  const known = page.waitForResponse(`**/api/v1/card-pictures/${CARD}`);
  await page.goto(at(first));
  await known;
  await expect(page.getByRole("button", { name: "Add to deck" })).toBeVisible();
  await expect(big(page)).toBeVisible();
  await expect(page.locator(".card-gallery-strip")).toHaveCount(0);
  await expectNoSidewaysScroll(page);
  await shot("one-picture");
  await page.unroute(`**/api/v1/card-pictures/${CARD}`);
  await page.reload();
  await expect(strip(page, "printing").nth(1)).toBeVisible();
  await expect(page.locator(".card-gallery a[href='/scan']")).toHaveCount(0);
  await shot("two-pictures");
});

test("the link to Cardmarket stands beside price and number where there is room", async ({ page }) => {
  test.skip(isPhone(page), "the price stands beside the picture there");
  await openSignedIn(page, "/");
  await page.setViewportSize({ width: 1000, height: 900 });
  await page.goto("/cards/1001");
  const link = page.locator(".card-price .card-shop a");
  await expect(link).toBeVisible();
  const price = (await page.locator(".card-price .price").boundingBox())!;
  expect((await link.boundingBox())!.y).toBeLessThan(price.y + price.height);
});

test("the buttons stay where they are when the scans arrive", async ({ page }) => {
  const { first } = await start(page);
  await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await page.route("**/api/v1/card-pictures/**", async (route) => {
    await new Promise((next) => setTimeout(next, 1000));
    await route.continue();
  });
  await page.goto(`/cards/${CARD}`);
  const button = page.getByRole("button", { name: "Add to deck" });
  await expect(button).toBeVisible();
  const before = (await button.boundingBox())!.y;
  // On a phone they stand below the pictures and come with them.
  if (!isPhone(page)) await expect(strip(page, "card")).toHaveCount(0);
  await expect(strip(page, "card").nth(1)).toBeVisible();
  expect(Math.abs((await button.boundingBox())!.y - before)).toBeLessThan(2);
});

test("the buttons still stand where they were some seconds after everything has arrived", async ({ page }) => {
  const { first } = await start(page);
  const button = page.getByRole("button", { name: "Add copy" });
  for (const scans of [0, 1]) {
    if (scans) await addScan(page, { card_id: CARD, ...first, colour: RED! });
    await page.goto(`/cards/${CARD}`);
    await expect(button).toBeVisible();
    if (scans) await expect(strip(page, "card").nth(1)).toBeVisible();
    await page.waitForLoadState("networkidle");
    const before = (await button.boundingBox())!.y;
    await page.waitForTimeout(5000); // longer than any page waits for an answer
    expect(Math.abs((await button.boundingBox())!.y - before), `${scans} scans`).toBeLessThan(2);
  }
});

test("no answer for the pictures: the buttons come all the same, and stay where they are when it arrives late", async ({ page }) => {
  const { first, second } = await start(page);
  await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await addScan(page, { card_id: CARD, ...second, colour: BLUE! });
  const button = page.getByRole("button", { name: "Add copy" });
  const place = async () => (await button.boundingBox())!.y + (await page.evaluate(() => window.scrollY));
  for (const [address, of] of [[`/cards/${CARD}`, "card"], [at(first), "printing"]] as const) {
    const answer = later();
    await page.route("**/api/v1/card-pictures/**", async (route) => {
      await answer.promise;
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...((await response.json()) as object), open_scans: 1 } });
    });
    await page.goto(address);
    await expect(button).toBeVisible();
    await expect(page.getByText("Your scans are still loading.")).toBeVisible();
    await page.waitForTimeout(500);
    if (of === "printing") { // another printing makes the gallery anew, but nothing waits a second time
      const before = await place();
      await copies(page).getByRole("button", { name: second.set_code }).first().click();
      await expect(page).toHaveURL(new RegExp(second.set_code));
      await expect(page.getByText("Your scans are still loading.")).toBeVisible({ timeout: 500 });
      expect(Math.abs((await place()) - before)).toBeLessThan(2);
    }
    const before = await place();
    answer.resolve();
    await expect(strip(page, of).nth(1)).toBeVisible();
    await expect(page.getByText("1 scan waits in Review")).toBeVisible();
    expect(Math.abs((await place()) - before)).toBeLessThan(2);
    await page.unrouteAll({ behavior: "ignoreErrors" });
  }
});

test("copies go into the chosen part of a deck, three at most", async ({ page }) => {
  await start(page);
  const name = `Deck ${test.info().project.name} ${Date.now()}`;
  await change(page, "POST", "/decks", { name, main: [CARD] });
  await page.goto(`/cards/${CARD}`);
  await page.getByRole("button", { name: "Add to deck" }).click();
  const form = page.getByRole("dialog", { name: "Add to deck" });
  await form.getByLabel("Deck").selectOption({ label: name });
  await expect(form).toContainText("1 already in the deck");
  await form.getByRole("radio", { name: /Side/ }).check({ force: true });
  await form.getByRole("button", { name: "One more" }).click();
  await expect(form.getByRole("button", { name: "One more" })).toBeDisabled();
  await form.getByRole("button", { name: "Add 2" }).click();
  await done(page, `added to ${name}`);
  const decks = (await (await page.request.get("/api/v1/decks")).json()) as DeckLine[];
  const { filename } = decks.find((deck) => deck.display_name === name)!;
  const deck = (await (await page.request.get(`/api/v1/decks/${encodeURIComponent(filename)}`)).json()) as { main: number[]; side: number[] };
  expect([deck.main.length, deck.side.length]).toEqual([1, 2]);
});

test("with a finger the link to the place of a copy is high enough to hit", async ({ page, hasTouch }) => {
  test.skip(!hasTouch, "a finger");
  await start(page);
  await page.goto(`/cards/${CARD}`);
  const link = copies(page).getByRole("link", { name: "Blue Binder" });
  await link.evaluate((element) => element.scrollIntoView({ block: "center" }));
  const box = (await link.boundingBox())!;
  expect(box.height).toBeGreaterThanOrEqual(36);
  expect(box.width).toBeGreaterThanOrEqual(44);
  await page.touchscreen.tap(box.x + 4, box.y + 4);
  await expect(page).toHaveURL(/\/storage\/Blue/);
});

test("the copies stand still when the gallery thumbnails arrive late", async ({ page }) => {
  const { first } = await start(page);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: BLUE! });
  const held = later();
  await page.route(/\/(api\/v1\/card-scans|media\/cards)\//, async (route) => {
    await held.promise;
    await route.continue();
  });
  await page.goto(`/cards/${CARD}`, { waitUntil: "domcontentloaded" });
  const thumbnail = page.locator(`.card-gallery-small img[src*="${scan}"]`);
  await expect(thumbnail).toBeVisible();
  await expect(thumbnail).toHaveJSProperty("complete", false);
  const button = copies(page).getByRole("button", { name: "One less" }).first();
  await expect(button).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  const before = await button.boundingBox();
  held.resolve();
  await thumbnail.evaluate((image: HTMLImageElement) => image.decode());
  expect(await button.boundingBox()).toEqual(before);
});

for (const count of [0, 1, 2, 8]) {
  test(`the copies stand still when ${count} other collections with the card arrive late`, async ({ page }) => {
    const { first, file } = await start(page);
    const others: string[] = [];
    while (others.length < count) others.push(await makeCollection(page, `Other ${others.length}`, [{ card_id: CARD, ...first, quantity: others.length + 1 }]));
    await page.route("**/api/v1/collections", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { collections: [file, ...others] } }) : route.fallback()));
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    await page.route((url) => url.pathname.endsWith("/compact") && !url.pathname.includes(encodeURIComponent(file)), async (route) => {
      await held;
      await route.continue().catch(() => undefined);
    });
    await page.goto(`/cards/${CARD}`);
    const list = copies(page);
    await expect(list.getByRole("button", { name: "One less" }).first()).toBeVisible();
    const pressed = [list.getByRole("link", { name: "Blue Binder" }), ...await list.getByRole("button").all()];
    expect(pressed.length).toBeGreaterThan(6);
    await page.evaluate(() => document.fonts.ready);
    const before = await Promise.all(pressed.map((one) => one.boundingBox()));
    release();
    await expect(page.locator(".card-where").getByRole("button")).toHaveCount(count);
    expect(await Promise.all(pressed.map((one) => one.boundingBox()))).toEqual(before);
  });
}

// The open collection is loaded before the page offers to add. Another one is not.
for (const how of ["is still on its way", "cannot be loaded"] as const) {
  test(`Add pressed while the other collection chosen ${how} is not lost`, async ({ page }) => {
    const { first } = await start(page);
    const other = await makeCollection(page, "Held");
    let arrive!: () => void;
    const answered = new Promise<void>((resolve) => { arrive = resolve; });
    await page.route(`**/api/v1/collections/${encodeURIComponent(other)}/compact`, async (route) => {
      await answered;
      if (how === "cannot be loaded") await route.fulfill({ status: 500, json: { detail: "The file is damaged" } });
      else await route.fallback();
    });
    await page.goto(at(first));
    await page.getByRole("button", { name: "Add copy" }).click();
    const form = page.getByRole("dialog", { name: "Add copy" });
    await form.getByLabel("Collection").selectOption(other);
    await form.getByLabel("Printing").selectOption({ index: 1 });
    const add = form.getByRole("button", { name: "Add", exact: true });
    await expect(add).toBeDisabled();
    const pressed = add.click();
    await page.waitForTimeout(500);
    arrive();
    await pressed;
    if (how === "cannot be loaded") await expect(form.getByText(/The storages could not be loaded/)).toBeVisible();
    else await expect(form).toHaveCount(0);
    await done(page, "1 copy added");
  });
}

test("a window that takes long to load says so, and opens then", async ({ page }) => {
  await start(page);
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/assets/windows-*.js", async (route) => {
    await held;
    await route.continue();
  });
  await page.goto(`/cards/${CARD}`);
  await page.getByRole("button", { name: "Add to deck" }).click();
  await expect(page.locator(".toast").filter({ hasText: "Opening" })).toBeVisible();
  release();
  await expect(page.getByRole("dialog", { name: "Add to deck" })).toBeVisible();
  await expect(page.locator(".toast")).toHaveCount(0);
});

test("a wrong printing is corrected without losing the scan or what the copy cost", async ({ page }) => {
  await openSignedIn(page, "/");
  const [first, second] = (await printingsOf(page, CARD)) as [TestPrinting, TestPrinting];
  const file = await ownCollection(page, "Wrong", [{ card_id: CARD, ...first, language: "EN" }]);
  const path = `/collections/${encodeURIComponent(file)}`;
  interface Stored { cards: { variants: { variant_id: string; set_code: string; entries: { purchase_price: number; purchase_date: string }[] }[] }[] }
  const stored = async () => ((await (await page.request.get(`/api/v1${path}`)).json()) as Stored).cards[0]!.variants[0]!;
  const { variant_id: variant } = await stored();
  await change(page, "PATCH", `${path}/entries`, { entry: { card_id: CARD, variant_id: variant, language: "EN" }, changes: { purchase_price: 7.5, purchase_date: "2026-03-04" } });
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await change(page, "PUT", `/card-scans/${scan}/link`, { file, key: `${CARD}|${variant}|Near Mint|EN|unl||` });
  await page.goto(`/cards/${CARD}`);
  await copies(page).getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Printing").selectOption({ label: await form.getByLabel("Printing").getByRole("option", { name: second.set_code }).first().innerText() });
  await form.getByRole("button", { name: "Save copy" }).click();
  await expect(copies(page)).toContainText(second.set_code);
  expect(await stored()).toMatchObject({ set_code: second.set_code, entries: [{ purchase_price: 7.5, purchase_date: "2026-03-04" }] });
  await copies(page).getByRole("button", { name: second.set_code }).first().click();
  await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
});

test("on a phone name, printing and price are there without scrolling, and compared pictures use the width", async ({ page }) => {
  test.skip(!isPhone(page), "a phone");
  const { first } = await start(page);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  await page.goto(at(first));
  await expect(page.locator(`.card-gallery-strip img[src*="${scan}"]`)).toHaveCount(1);
  const above = (await page.getByRole("navigation", { name: "Main" }).last().boundingBox())!.y;
  for (const part of [page.getByRole("heading", { level: 1 }), page.locator(".card-gallery-price")]) {
    const box = (await part.boundingBox())!;
    expect(box.y + box.height).toBeLessThan(above);
  }
  await expect(page.locator(".card-gallery-price")).toContainText(first.set_code);
  await page.locator(`.card-gallery-strip button:has(img[src*="${scan}"])`).click();
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  const pictures = page.locator(".card-viewer-two .card-gallery-big");
  await expect(pictures).toHaveCount(2);
  for (const picture of await pictures.all()) expect((await picture.boundingBox())!.width).toBeGreaterThan(page.viewportSize()!.width * 0.42);
  await pictures.last().click();
  const near = page.locator(".dialog--picture");
  await expect(near.getByRole("radio", { name: "Catalog" })).toBeChecked();
  await expect(near.getByRole("radio", { name: "Your card" })).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
});

test("the printings can be searched, and a copy added to one", async ({ page }) => {
  const { first, second } = await start(page);
  await page.goto(`/cards/${CARD}`);
  await page.getByRole("tab", { name: /^Printings/ }).click();
  await expect(page).toHaveURL(/tab=printings/);
  await page.getByRole("button", { name: `Add a copy of ${second.set_code}` }).first().click();
  const form = page.getByRole("dialog", { name: "Add copy" });
  await expect(form.getByLabel("Printing")).toContainText(second.set_code);
  await expect(form.getByLabel("1st edition")).not.toBeChecked();
  // Another one opened while the window is still closing: it is about that printing, not the one before.
  await form.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: `Add a copy of ${first.set_code}` }).first().dispatchEvent("click");
  await expect(form.getByLabel("Printing")).toContainText(first.set_code);
  expect(await form.getByLabel("Printing").evaluate((field: HTMLSelectElement) => field.selectedOptions[0]!.text)).toContain(first.set_code);
  await form.getByRole("button", { name: "Cancel" }).click();
  await expect(form).toHaveCount(0);
  await page.getByRole("tab", { name: "Card text" }).click();
  await expect(page.getByRole("tabpanel", { name: "Card text" })).toContainText("Card number");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("an own price, a deck and a correction are sent as entered", async ({ page }) => {
  const { first } = await start(page);
  await page.goto(at(first));
  // The answers are held back here, as all tests share one catalog.
  let sent: Record<string, unknown> = {};
  for (const path of ["**/api/v1/prices/points", `**/api/v1/db/cards/${CARD}`]) {
    await page.route(path, async (route) => {
      if (route.request().method() === "GET") return route.fallback();
      sent = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({ json: {} });
    });
  }
  await more(page, "Enter a price");
  const price = page.getByRole("dialog", { name: "Enter a price" });
  await price.getByRole("button", { name: "Save price" }).click();
  await expect(price.getByText("Enter an amount, for example 12.50")).toBeVisible();
  for (const unclear of ["12€50", "12 50"]) { // never read as 1,250 euro
    await price.getByLabel("Price for one copy").fill(unclear);
    await price.getByRole("button", { name: "Save price" }).click();
    await expect(price.getByLabel("Price for one copy")).toHaveAttribute("aria-invalid", "true");
  }
  expect(sent).toEqual({});
  await price.getByLabel("Price for one copy").fill("12,50");
  await price.getByRole("button", { name: "Save price" }).click();
  await done(page, "Price saved");
  expect(sent).toMatchObject({ price: 12.5, currency: "EUR", source: "manual", subject: { kind: "variant", card_id: `${CARD}` } });

  await more(page, "Correct card");
  const correct = page.getByRole("dialog", { name: "Correct card" });
  await correct.getByLabel("Card text").fill("A corrected text.");
  await correct.getByRole("button", { name: "Save", exact: true }).click();
  await done(page, "Card corrected");
  expect(sent).toEqual({ desc: "A corrected text.", expected: { desc: `Fictional text of card ${CARD - 1000}.` } });

  await page.getByRole("button", { name: "Add to deck" }).click();
  await expect(page.getByRole("dialog", { name: "Add to deck" })).toContainText(/Deck|There is no deck yet/);
  await expectAccessible(page, "[role=dialog]");
});

test("an artwork that no source has a picture of shows the usual sign, not a broken picture", async ({ page }) => {
  await start(page);
  await page.route(`**/api/v1/card-pictures/${CARD}*`, async (route) => {
    const answer = await route.fetch();
    const pictures = (await answer.json()) as { catalog: { picture_id: number }[] };
    await route.fulfill({ response: answer, json: { ...pictures, catalog: [...pictures.catalog, { ...pictures.catalog[0], picture_id: 1001 }] } });
  });
  await page.route("**/media/cards/1001*", (route) => route.fulfill({ status: 404 }));
  await page.goto(`/cards/${CARD}`);
  const artworks = page.getByRole("region", { name: "Artworks" });
  const missing = artworks.getByRole("button", { name: /^Artwork 2/ }).locator("img");
  await expect(missing).toHaveClass(/no-picture/);
  await expect.poll(() => missing.evaluate((image: HTMLImageElement) => image.complete && image.naturalWidth > 0)).toBe(true);
  await expect(artworks.getByRole("button", { name: /^Artwork 1/ }).locator("img")).not.toHaveClass(/no-picture/);
  if (process.env["SHOTS"]) await artworks.screenshot({ path: `${process.env["SHOTS"]}/artworks-${page.viewportSize()!.width}.png` });
});

test("an artwork that the card has already can be given to another printing", async ({ page }) => {
  await start(page);
  // The card of the test catalog has one artwork; here it has two.
  await page.route("**/api/v1/app/catalog/*/cards", async (route) => {
    const answer = await route.fetch();
    const catalog = await answer.json();
    catalog.images[catalog.id.indexOf(CARD)] = [CARD, 1001];
    await route.fulfill({ response: answer, json: catalog });
  });
  let sent: Record<string, unknown> = {};
  await page.route(`**/api/v1/db/cards/${CARD}/variants`, async (route) => {
    sent = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({ status: 201, json: {} });
  });
  await page.goto(`/cards/${CARD}`);
  await more(page, "Add artwork");
  const form = page.getByRole("dialog", { name: "Add artwork" });
  await form.getByRole("radio", { name: "This card" }).check();
  await form.getByRole("button", { name: "Add artwork" }).click();
  await expect(form.getByText("Choose a picture first.")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await form.getByRole("radio", { name: "Artwork 2" }).check();
  await form.getByRole("button", { name: "Add artwork" }).click();
  await done(page, "Artwork added");
  expect(sent).toMatchObject({ image_id: 1001 });
  expect(sent.set_code).toMatch(/^DS/);
});

test("a picture file becomes an artwork, and another kind of file is refused", async ({ page }) => {
  await start(page);
  let sent = "";
  await page.route(`**/api/v1/db/cards/${CARD}/artworks`, async (route) => {
    sent = route.request().postDataBuffer()?.toString("latin1") ?? "";
    await route.fulfill({ status: 201, json: {} });
  });
  await page.goto(`/cards/${CARD}`);
  await more(page, "Add artwork");
  const form = page.getByRole("dialog", { name: "Add artwork" });
  const field = form.getByLabel("Choose a picture or drop it here").first();
  const picture = await (await page.request.get("/media/cards/1001")).body();
  await field.setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: picture });
  await expect(form.getByText("notes.txt is not a")).toBeVisible();
  await field.setInputFiles({ name: "Artwork.PNG", mimeType: "image/png", buffer: picture });
  await expect(form.getByText("notes.txt is not a")).toHaveCount(0);
  await form.getByRole("button", { name: "Add artwork" }).click();
  await done(page, "Artwork added");
  expect(sent).toContain('name="variant_id"');
  expect(sent).toContain('filename="Artwork.PNG"');
});

test("the card text starts in the language of the settings", async ({ page }) => {
  await start(page);
  await page.route("**/api/v1/settings", async (route) => {
    const answer = await route.fetch();
    const settings = (await answer.json()) as { app: object };
    await route.fulfill({ response: answer, json: { ...settings, app: { ...settings.app, language: "de" } } });
  });
  await page.route("**/api/v1/app/manifest", async (route) => {
    const answer = await route.fetch();
    const manifest = (await answer.json()) as { catalog: object };
    await route.fulfill({ response: answer, json: { ...manifest, catalog: { ...manifest.catalog, languages: ["en", "de"] } } });
  });
  // By the language asked for: the address also holds the catalog's version, a hash that can contain "de" itself.
  await page.route(/\/app\/catalog\/[^/]+\/texts/, (route) => route.fulfill({ json: { text: Array.from({ length: 100 }, () => new URL(route.request().url()).searchParams.get("language") === "de" ? "Ein Text" : "A text"), name: [] } }));
  await page.goto(`/cards/${CARD}?tab=text`);
  await expect(page.getByRole("tabpanel", { name: "Card text" })).toContainText("Ein Text");
  await page.getByRole("radio", { name: "English" }).check();
  await expect(page.getByRole("tabpanel", { name: "Card text" })).toContainText("A text");
});

test("back closes a window and keeps the page", async ({ page }) => {
  test.skip(!isPhone(page), "the phone's back button");
  await start(page);
  await page.goto(`/cards/${CARD}`);
  await more(page, "Add artwork");
  await expect(page.getByRole("dialog", { name: "Add artwork" })).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
});

test("a copy that the catalog does not list can be added with its code and rarity", async ({ page }) => {
  const { first } = await start(page);
  await page.goto(at(first));
  await page.getByRole("button", { name: "Add copy" }).click();
  const form = page.getByRole("dialog", { name: "Add copy" });
  await form.getByLabel("Printing").selectOption("Not in this list");
  await form.getByRole("button", { name: "Add", exact: true }).click();
  await expect(form.getByLabel("Set code")).toBeFocused();
  await expect(form).toContainText("Choose the rarity");
  await form.getByLabel("Set code").fill("xyz de099");
  await form.getByLabel("Rarity").selectOption("Common");
  await form.getByRole("button", { name: "Add", exact: true }).click();
  await expect(copies(page)).toContainText("XYZ-DE099");
  await expect(copies(page)).toContainText("Not in the catalog");
});

test("a typed code without letters means the printing the catalog has with them, and the page says so", async ({ page }) => {
  const { first } = await start(page);
  const [bare, german] = [first.set_code.replace("-EN", "-"), first.set_code.replace("-EN", "-DE")];
  await page.goto(at(first));
  await page.getByRole("button", { name: "Add copy" }).click();
  const add = page.getByRole("dialog", { name: "Add copy" });
  await add.getByLabel("Printing").selectOption("Not in this list");
  await add.getByLabel("Set code").fill(bare);
  await add.getByLabel("Rarity").selectOption(first.rarity);
  await add.getByLabel("Language").selectOption({ label: "German" });
  await expect(add.getByText(`Language stays German: ${german}.`)).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await add.getByRole("button", { name: "Add", exact: true }).click();
  await expect(copies(page)).toContainText(german);
  await expect(copies(page)).not.toContainText(bare);
  await copies(page).getByRole("listitem").filter({ hasText: german }).first().getByRole("button", { name: /^Edit / }).click();
  const edit = page.getByRole("dialog", { name: "Edit copy" });
  await edit.getByLabel("Printing").selectOption({ label: "Not in this list" });
  await edit.getByLabel("Set code").fill(bare);
  await expect(edit.getByText(`Language stays German: ${german}.`)).toBeVisible();
  await edit.getByLabel(`The card says ${bare}, without letters`).check();
  await expect(edit.getByText("Language stays")).toHaveCount(0);
  await edit.getByRole("button", { name: "Save copy" }).click();
  await expect(copies(page)).toContainText(bare); // somebody said so
});

test("with only German copies the page and the tile show the German code", async ({ page }) => {
  await openSignedIn(page, "/");
  const [first] = (await printingsOf(page, CARD)) as [TestPrinting];
  const german = first.set_code.replace("-EN", "-DE");
  await ownCollection(page, "German", [{ card_id: CARD, ...first, set_code: german, language: "DE" }]);
  await page.goto(at(first));
  await expect(page.locator(isPhone(page) ? ".card-gallery-price" : ".card-price")).toContainText(german);
  await page.goto("/cards");
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toContainText(german);
});

test("correcting a card can be undone", async ({ page }) => {
  await openSignedIn(page, "/cards/1015"); // no other test looks at its text
  const attribute = page.getByRole("list", { name: "Facts" });
  const before = await attribute.innerText();
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Correct card" }).click();
  const form = page.getByRole("dialog", { name: "Correct card" });
  await form.getByLabel("Archetype").fill("Mistaken");
  await form.getByRole("button", { name: "Save", exact: true }).click();
  await expect(attribute).toContainText("Mistaken");
  await page.locator(".toast", { hasText: "Card corrected" }).getByRole("button", { name: "Undo" }).click();
  await expect(page.locator(".toast", { hasText: "Undone" })).toBeVisible();
  await expect.poll(() => attribute.innerText()).toBe(before);
});

test("One more and the last One less, saved but the answer was lost: Try again finds that out", async ({ page }) => {
  await openSignedIn(page, "/");
  const [first] = (await printingsOf(page, CARD)) as [TestPrinting];
  const file = await ownCollection(page, "More lost", [{ card_id: CARD, ...first, language: "EN" }]);
  const count = async () => {
    const { entries } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { quantity: number[] } };
    return entries.quantity.reduce((sum, one) => sum + one, 0);
  };
  let isLost = true;
  await page.route("**/entries?*", async (route) => {
    if (!isLost) return route.fallback();
    isLost = false;
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.goto(`/cards/${CARD}`);
  for (const [press, left] of [["One more", 2], ["One less", 1], ["One less", 0]] as const) {
    isLost = true;
    await copies(page).getByRole("button", { name: press }).click();
    await expect(copies(page).getByText("Trying again is safe: nothing is done twice.")).toBeVisible();
    await expect.poll(count).toBe(left);
    await page.waitForTimeout(700); // the page loads what the server has
    await copies(page).getByRole("button", { name: "Try again" }).click();
    await expect(page.getByRole("button", { name: "Try again", exact: true })).toHaveCount(0);
    expect(await count()).toBe(left);
  }
  await expect(page.getByText("Look before you do it again")).toHaveCount(0);
});

test("another printing and a price, saved but the answer was lost: trying again finds that out", async ({ page }) => {
  await openSignedIn(page, "/");
  const [first, second] = (await printingsOf(page, CARD)) as [TestPrinting, TestPrinting];
  const file = await ownCollection(page, "Lost", [{ card_id: CARD, ...first, language: "EN", quantity: 3 }]);
  await change(page, "PATCH", `/collections/${encodeURIComponent(file)}/entries`, { entry: { card_id: CARD, ...first }, changes: { purchase_price: 5 } });
  await page.goto(`/cards/${CARD}`);
  await copies(page).getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Printing").selectOption({ label: await form.getByLabel("Printing").getByRole("option", { name: second.set_code }).first().innerText() });
  const sent: string[] = [];
  await page.route("**/batch?*", async (route) => {
    sent.push(route.request().postData()!);
    if (sent.length > 1) return route.continue();
    await route.fetch();
    return route.abort();
  });
  await form.getByRole("button", { name: /^Save/ }).click();
  await form.getByRole("button", { name: "Try again" }).click();
  await expect(form).toHaveCount(0);
  await expect(copies(page)).toContainText(second.set_code);
  expect(sent[1]).toBe(sent[0]);
  const answer = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}`)).json()) as { cards: { variants: { set_code: string; entries: object[] }[] }[] };
  expect(answer.cards[0]!.variants).toMatchObject([{ set_code: second.set_code, entries: [{ quantity: 3, purchase_price: 5 }] }]);
});

test("a scan of a sold copy says so with the day, never opens, and the undo of the sale takes it back", async ({ page }) => {
  await openSignedIn(page, "/");
  const [first] = (await printingsOf(page, CARD)) as [TestPrinting];
  const file = await ownCollection(page, "Sold", [{ card_id: CARD, ...first, language: "EN" }]);
  const scan = await addScan(page, { card_id: CARD, ...first, colour: RED! });
  const { entries } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { variant_id: string[] } };
  await change(page, "PUT", `/card-scans/${scan}/link`, { file, key: `${CARD}|${entries.variant_id[0]}|Near Mint|EN|unl||` });
  const sold = await page.request.post("/api/v1/ledger/transactions", {
    headers: { "X-OpenYuGi-Client": "web" },
    data: {
      type: "sell", date: "2026-12-05", lines: [{ item: { kind: "card", key: `${CARD}/${entries.variant_id[0]}`, label: "Card" }, quantity: 1, amount: "9.00" }],
      apply_to: { collection: file },
    },
  });
  expect(sold.ok(), await sold.text()).toBe(true);
  const small = page.locator(`.card-gallery-strip button:has(img[src*="${scan}"])`);
  for (const address of [`/cards/${CARD}`, at(first)]) {
    await page.goto(address);
    await expect(small).toContainText("Sold");
    await expect(big(page)).toHaveAttribute("src", /\/media\/cards\//);
  }
  await small.click();
  await expect(page.getByRole("figure").first()).toContainText("Sold on 5 Dec 2026");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Enlarge" }).last().click();
  await expect(page.getByRole("dialog")).toContainText("Sold on 5 Dec 2026");
  const { operation_id: operation } = (await sold.json()) as { operation_id: string };
  await change(page, "POST", "/undo", { operation_id: operation });
  await page.goto(at(first));
  await expect(small).toBeVisible();
  await expect(small).not.toContainText("Sold");
  // Only taken out of the collection: nobody says that it was sold.
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "remove", quantity: 1, entry: { card_id: CARD, variant_id: entries.variant_id[0], language: "EN", condition: "Near Mint", first_edition: false } }] });
  await page.goto(at(first));
  await expect(small).toContainText("Removed");
});

test("an added artwork can be taken back", async ({ page }) => {
  await start(page);
  const before = await printingsOf(page, CARD);
  await page.goto(`/cards/${CARD}`);
  await more(page, "Add artwork");
  const form = page.getByRole("dialog", { name: "Add artwork" });
  await form.getByLabel("Choose a picture or drop it here").first().setInputFiles({ name: "Own.png", mimeType: "image/png", buffer: await (await page.request.get("/media/cards/1001")).body() });
  await form.getByRole("button", { name: "Add artwork" }).click();
  await done(page, "Artwork added");
  expect(await printingsOf(page, CARD)).toHaveLength(before.length + 1);
  await page.locator(".toast", { hasText: "Artwork added" }).getByRole("button", { name: "Undo" }).click();
  await done(page, "Undone: Artwork added");
  expect(await printingsOf(page, CARD)).toEqual(before);
});

test("prices of today name their source and age, and what was paid leads to its order", async ({ page }) => {
  const { first, second } = await start(page);
  const bought = { kind: "card", card_id: CARD, card_name: "Card", language: "EN", currency: "USD", order_date: "2026-11-03", seller: "Fictional Shop" };
  await page.route(`**/api/v1/purchases/cards/${CARD}?collection=*`, (route) => route.fulfill({ json: {
    purchases: [
      { ...bought, set_code: second.set_code, rarity: second.rarity, quantity: 1, here: 1, unit_price: 90, order_id: "o2", condition: "Played", first_edition: true },
      { ...bought, set_code: first.set_code, rarity: first.rarity, quantity: 3, here: 2, unit_price: 3.5, order_id: "o1", condition: null, first_edition: null },
      { ...bought, set_code: first.set_code, rarity: first.rarity, quantity: 1, here: 1, unit_price: 6.5, order_id: "o3", condition: "Near Mint", first_edition: false },
      { ...bought, set_code: first.set_code, rarity: first.rarity, quantity: 2, here: 0, unit_price: 1000, order_id: "o4", condition: "Near Mint", first_edition: false },
    ],
    cost_basis: { USD: { quantity: 7, cost: 2107, average: 301 } },
    assumed: 2,
  } }));
  await page.route("**/api/v1/prices/latest*", (route) => route.fulfill({ json: [
    { key: "a", subject: { kind: "card", card_id: CARD }, source: "cardmarket", currency: "EUR", price_type: "trend", point: { t: "2020-01-02", p: 4.25 } },
  ] }));
  await page.goto(at(first));
  const paid = page.getByRole("region", { name: "What you paid" });
  // Each printing for itself, the open one first, and only the copies of this collection.
  await expect(paid.getByRole("heading", { level: 3 })).toHaveText([new RegExp(`${first.set_code}.*3 copies, \\$4\\.50 each`), new RegExp(`${second.set_code}.*1 copy, \\$90\\.00 each`)]);
  await expect(paid.getByRole("listitem").nth(1)).toContainText("Fictional Shop, Near Mint, Unlimited");
  await expect(paid.getByRole("listitem").nth(3)).toContainText("Fictional Shop, Played, 1st edition");
  await expect(paid.getByRole("listitem").filter({ hasText: "3 November 2026" }).filter({ hasText: "Condition not known, Edition not known" }).getByRole("link")).toHaveAttribute("href", /\/money\/purchases\/o1$/);
  await expect(paid.getByRole("listitem").first()).toContainText("2 of 3 still here");
  await expect(paid.getByRole("list", { name: /, not in .* now$/ }).getByRole("link")).toHaveAttribute("href", /\/money\/purchases\/o4$/);
  await expect(paid).toContainText("Which purchase 2 copies came from is assumed.");
  await expect(paid).toContainText("$10.50");
  await expect(paid).toContainText("$3.50 each");
  const prices = page.getByRole("region", { name: "Prices today" });
  await expect(prices).toContainText("Combined");
  await prices.getByText("For the card, any printing").click();
  await expect(prices).toContainText("Cardmarket trend, 2 January 2020");
  await expect(prices).toContainText("€4.25");
  await expectNoSidewaysScroll(page);
});

test("nothing beside the picture is wider than its column, on a narrow phone and with large text", async ({ page }) => {
  test.skip(!isPhone(page), "a phone");
  await openSignedIn(page, "/");
  const [only] = await printingsOf(page, CARD);
  const shop = "https://www.cardmarket.com/en/YuGiOh/Products";
  const versions = [1, 2, 3].map((number) => ({ cardmarket_product: number, amount: "2.00", currency: "EUR", url: `${shop}?idProduct=${number}` }));
  const answers = {
    "Search on Cardmarket": { candidates: [], cardmarket_url: null },
    Cardmarket: { candidates: versions.slice(0, 1), cardmarket_url: versions[0]!.url },
    "Cardmarket, 3 versions": { candidates: versions, cardmarket_url: null },
  };
  let answer: object = {};
  await page.route("**/api/v1/prices/links*", (route) => route.fulfill({ json: { item: "card:1/x", method: null, confirmed: false, tcgplayer_product: null, recorded: null, likeliest: false, cardmarket_search: `${shop}/Search?searchString=x`, ...answer } }));
  // One word that does not break, as the picture source of most cards has it.
  await page.route(`**/api/v1/card-pictures/${CARD}`, async (route) => {
    const response = await route.fetch();
    const pictures = (await response.json()) as { catalog: object[] };
    await route.fulfill({ response, json: { ...pictures, catalog: pictures.catalog.map((one) => ({ ...one, source: "somewhere", credit: "Card image from (pictures.cardexample.com). Card artwork © Somebody.", page: "https://example.com" })) } });
  });
  const beside = page.locator(".card-gallery-beside");
  const tooWide = () => beside.evaluate((column) => {
    const edge = column.getBoundingClientRect().right;
    return [...column.querySelectorAll("*:not(.sr, .sr *, .card-shop-more)")].filter((one) => one.getBoundingClientRect().right > edge + 1).map((one) => one.outerHTML.slice(0, 120));
  });
  for (const [name, one] of Object.entries(answers)) {
    answer = one;
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(at(only!));
    await expect(beside.locator(".card-shop").getByRole(name.includes("versions") ? "button" : "link", { name, exact: true })).toBeVisible();
    await expect(beside).toContainText("cardexample");
    // To see, not only to hear: a search is not the page of this printing.
    await expect(beside.locator(".card-shop .icon--search")).toHaveCount(name.startsWith("Search") ? 1 : 0);
    const stamp = beside.locator(".card-gallery-price .stamp > [aria-hidden]");
    await stamp.evaluate((element) => (element.textContent = "Duel Terminal Normal Rare"));
    for (const width of [390, 360]) {
      await page.setViewportSize({ width, height: 844 });
      for (const larger of [1, 1.5]) {
        await page.evaluate((times) => {
          const { style } = document.documentElement;
          for (const [size, px] of [["--t-ui", 14], ["--t-small", 13], ["--t-figure", 24]] as const) style.setProperty(size, `${px * times}px`);
        }, larger);
        expect(await tooWide(), `${name}, ${width}, ${larger}`).toEqual([]);
        await expectNoSidewaysScroll(page);
      }
    }
  }
});

test("a long rarity stays in its column and is seen whole, however wide the letters of a computer are", async ({ page }) => {
  test.skip(!isPhone(page), "a phone");
  const { first } = await start(page);
  await page.setViewportSize({ width: 360, height: 844 });
  for (const tab of ["copies", "printings"]) {
    await page.goto(`${at(first)}&tab=${tab}`);
    for (const place of [".card-gallery-price", ".row .txt"]) {
      const column = page.locator(place).filter({ has: page.locator(".stamp") }).first();
      await expect(column).toBeVisible();
      for (const rarity of ["Platinum Secret", "Duel Terminal Normal Rare"]) {
        for (const spacing of [0, 1, 2, 3]) {
          const out = await column.evaluate((box, [words, wider]) => {
            const stamp = box.querySelector<HTMLElement>(".stamp")!;
            stamp.querySelector("[aria-hidden]")!.textContent = words;
            const title = stamp.closest("b") ?? box;
            for (const one of [title as HTMLElement, stamp]) one.style.letterSpacing = `${wider}px`; // the code breaks at its hyphen, too
            const [inner, outer, around] = [stamp, box, title].map((one) => one.getBoundingClientRect()) as [DOMRect, DOMRect, DOMRect];
            return { right: Math.max(0, Math.round(inner.right - outer.right)), below: Math.max(0, Math.round(inner.bottom - around.bottom)) };
          }, [rarity, spacing] as const);
          expect(out, `${tab}, ${place}, ${rarity}, ${spacing}`).toEqual({ right: 0, below: 0 });
        }
      }
    }
  }
});

const url = (number: number) => `https://www.cardmarket.com/en/YuGiOh/Products?idProduct=${number}`;

test("a product that came with a correction says whether it counts", async ({ page }) => {
  const { second } = await start(page);
  let counts = false;
  await page.route("**/api/v1/prices/links*", (route) => {
    const product = counts ? 2003 : 3003;
    return route.fulfill({ json: { item: "card:1/x", method: counts ? "recorded" : "price order", confirmed: true, tcgplayer_product: null, likeliest: false, disputed: false, cardmarket_url: url(product), cardmarket_search: null, recorded: { cardmarket: 2003, moved: true, recorded_at: "2026-12-24T08:00:00Z" }, candidates: [{ cardmarket_product: product, amount: "50.00", currency: "EUR", url: url(product), settles: 0 }] } });
  });
  const window = page.getByRole("dialog", { name: "Versions on Cardmarket" });
  await page.goto(at(second));
  await more(page, "Chosen Cardmarket version");
  await expect(window).toContainText("is certainly product 3003. Product 2003, chosen before the card was corrected, is not used.");
  await expect(window.getByRole("link", { name: "Look at it" })).toHaveAttribute("href", url(3003));
  await expectAccessible(page, "[role=dialog]");
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/yields-${page.viewportSize()!.width}.png` });
  counts = true;
  await page.reload();
  await more(page, "Chosen Cardmarket version");
  await expect(window).toContainText("Product 2003 was chosen before this card was corrected to");
  await expect(window.getByRole("link", { name: "Look at it" })).toHaveAttribute("href", url(2003));
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/counts-${page.viewportSize()!.width}.png` });
  await expectNoSidewaysScroll(page);
});

test("the page leads to the printing at Cardmarket, and says so if it is not certain which one that is", async ({ page }) => {
  const { first, german, second } = await start(page);
  const link = (name: string) => page.locator("main").getByRole("link", { name, exact: true });
  const shop = "https://www.cardmarket.com/en/YuGiOh/Products";
  // Nothing is known here yet: a search. For a German copy it is that of the printing in the catalog.
  for (const { set_code: code, rarity } of [first, german]) {
    await page.goto(at({ set_code: code, rarity }));
    await expect(link("Search on Cardmarket")).toHaveAttribute("href", /Products\/Search\?searchString=[^&]+$/);
    await expect(link("Search on Cardmarket")).not.toHaveAttribute("href", new RegExp(first.set_code)); // the name alone
  }
  await expect(link("Search on Cardmarket")).toHaveAttribute("rel", "noopener noreferrer");
  await expect(link("Search on Cardmarket")).toHaveAttribute("target", "_blank");

  const sent: unknown[] = [];
  const versions = [[2003, "2.00", 7], [3003, "50.00", 0], [4003, null, 0]].map(([number, amount, settles]) => ({ cardmarket_product: number, amount, currency: "EUR", url: `${shop}?idProduct=${number}`, settles }));
  let stated: { cardmarket: number; recorded_at: string; moved?: boolean } | null = null;
  let likeliest = false;
  await page.route("**/api/v1/prices/links**", async (route) => {
    const request = route.request();
    if (request.method() === "POST") {
      sent.push(["undo", (request.postDataJSON() as { recorded_at: string | null }).recorded_at]);
      stated = null;
    } else if (request.method() !== "GET") sent.push(request.method() === "PUT" ? (request.postDataJSON() as { cardmarket_product: number }).cardmarket_product : request.method());
    if (request.method() === "PUT") stated = { cardmarket: sent.at(-1) as number, recorded_at: "2026-12-24T08:00:00Z" };
    if (request.method() === "DELETE") stated = null;
    const candidates = stated ? versions.filter((one) => one.cardmarket_product === stated!.cardmarket) : versions;
    await route.fulfill({ json: { item: "card:1/x", method: stated ? "recorded" : "unconfirmed", confirmed: stated !== null, tcgplayer_product: null, recorded: stated, candidates, likeliest, disputed: stated !== null, cardmarket_url: stated ? candidates[0]!.url : null, cardmarket_search: `${shop}/Search?searchString=x` } });
  });
  await page.goto(at(second));
  const several = page.getByRole("button", { name: "Cardmarket, 3 versions" });
  await several.click();
  const window = page.getByRole("dialog", { name: "Versions on Cardmarket" });
  await expect(window).toContainText(second.set_code);
  await expect(window.getByRole("listitem")).toContainText(["€2.00", "€50.00", "No price"]);
  await expect(window).toContainText("It is not known which of these is");
  await expect(window).not.toContainText("Likeliest"); // only if the server has evidence for one
  await expect(window.getByRole("link", { name: "Look at product 2003" })).toHaveAttribute("href", `${shop}?idProduct=2003`);
  await expectAccessible(page, "[role=dialog]");
  await window.getByRole("button", { name: "Keep product 3003" }).click();
  await expect(link("Cardmarket")).toHaveAttribute("href", `${shop}?idProduct=3003`);
  await page.locator(".toast", { hasText: "Version kept, for this card only" }).getByRole("button", { name: "Undo" }).click();
  await expect(several).toBeVisible();
  likeliest = true;
  await page.reload();
  await several.click();
  await expect(window.getByRole("listitem").filter({ hasText: "Likeliest" })).toContainText(["Product 2003"]);
  await page.keyboard.press("Escape");
  // This one agrees with another card, and so counts for the whole set.
  await several.click();
  await window.getByRole("button", { name: "Keep product 2003" }).click();
  await page.locator(".toast", { hasText: "Version kept, also for 7 other cards of this set" }).getByRole("button", { name: "Undo" }).click();
  await expect(several).toBeVisible();
  // Later it can still be forgotten.
  await several.click();
  await window.getByRole("button", { name: "Keep product 3003" }).click();
  await expect(link("Cardmarket")).toBeVisible();
  await more(page, "Chosen Cardmarket version");
  await expect(window).toContainText("does not fit what is known of this set");
  await window.getByRole("button", { name: "Forget the choice" }).click();
  await expect(several).toBeVisible();
  // The server knows what the choice was; the page says only which one.
  await page.locator(".toast", { hasText: "Cardmarket version forgotten" }).getByRole("button", { name: "Undo" }).click();
  await expect.poll(() => sent).toEqual([3003, ["undo", null], 2003, ["undo", null], 3003, "DELETE", ["undo", "2026-12-24T08:00:00Z"]]);
  await expectNoSidewaysScroll(page);
});

test("a copy can get a set code and a rarity that the catalog does not have", async ({ page }) => {
  const { first } = await start(page);
  await page.goto(`/cards/${CARD}`);
  await copies(page).getByRole("listitem").filter({ hasText: first.set_code }).first().getByRole("button", { name: /^Edit / }).click();
  const form = page.getByRole("dialog", { name: "Edit copy" });
  await form.getByLabel("Printing").selectOption({ label: "Not in this list" });
  await expect(form.getByLabel("Set code")).toHaveValue(first.set_code); // so that one wrong letter is quickly put right
  await form.getByLabel("Set code").fill("LOB EN 001 ?");
  await form.getByRole("button", { name: "Save copy" }).click();
  await expect(form.getByText("Enter the code on the card, for example LOB-EN001")).toBeVisible();
  await form.getByLabel("Set code").fill("zzzz-en999");
  await form.getByLabel("Rarity").selectOption({ label: "Ultra Rare" });
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await form.getByRole("button", { name: "Save copy" }).click();
  await done(page, "2 copies changed");
  await expect(copies(page)).toContainText("ZZZZ-EN999");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(copies(page)).not.toContainText("ZZZZ-EN999");
  await expect(copies(page)).toContainText(first.set_code);
});

const banList = (name: string, rest: object) => ({ name, family: name.split("_")[0], kind: "limits", date: "2026-10-19", date_seen: false, own: false, newest: true, cards: 1, max_points: null, unclear: null, ...rest });
test("the card text says what the newest ban list and the points list say, and nothing moves when they come", async ({ page }) => {
  await start(page);
  const lists = [banList("TCG_2026-07-01", { newest: false }), banList("TCG_2026-10-19", {}), banList("Genesys_2026-12-01", { kind: "points", max_points: 100 }), banList("TCG_mine", { own: true })];
  const gate = later();
  await page.route("**/api/v1/banlists**", async (route) => {
    const name = new URL(route.request().url()).pathname.split("/banlists/")[1];
    if (!name) return route.fulfill({ json: lists });
    await gate.promise;
    return route.fulfill({ json: name === "TCG_2026-10-19" ? { type: "classical", cards: { [CARD]: "Limited" } } : name.startsWith("Genesys") ? { type: "genesys", cards: { [CARD]: "15" } } : { type: "classical", cards: { [CARD]: "Forbidden" } } });
  });
  await page.goto(`/cards/${CARD}?tab=text`);
  const facts = page.locator(".card-details").filter({ hasText: "TCG ban list" });
  await expect(facts).toContainText("TCG ban list…Genesys…");
  const { height } = (await facts.boundingBox())!;
  gate.resolve();
  await expect(facts).toContainText("TCG ban listLimited to 1Genesys15 points");
  expect(Math.abs((await facts.boundingBox())!.height - height)).toBeLessThan(2);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("an answer that never comes does not hide the copies for good", async ({ page }) => {
  await start(page);
  await page.route(/\/api\/v1\/collections$/, () => undefined); // taken, and never answered
  await page.goto(`/cards/${CARD}`);
  await expect(page.getByText("Loading your copies")).toBeAttached();
  await expect(copies(page)).toBeVisible({ timeout: 8000 });
});

for (const edit of [false, true]) {
  const title = edit ? "Edit copy" : "Add copy";
  test(`the reply to a closed ${title} leaves the reopened form alone`, async ({ page }) => {
    const { first } = await start(page);
    await page.goto(at(first));
    const open = edit ? copies(page).getByRole("listitem").filter({ hasText: "Blue Binder" }).getByRole("button", { name: /^Edit / }) : page.getByRole("button", { name: title });
    const form = page.getByRole("dialog", { name: title });
    const field = form.getByLabel(edit ? "Condition" : "Set code");
    const save = form.getByRole("button", { name: edit ? "Save copy" : "Add", exact: true });
    const fill = async (second: boolean) => {
      await open.click();
      if (edit) await field.selectOption(second ? "Played" : "Good");
      else {
        await form.getByLabel("Printing").selectOption("Not in this list");
        await field.fill(second ? "SECOND-EN099" : "FIRST-EN099");
        await form.getByLabel("Rarity").selectOption("Common");
      }
    };
    await fill(false);
    const [asked, release] = [later(), later()];
    await page.route(edit ? "**/batch?*" : "**/cards?*", async (route) => {
      const saved = await route.fetch();
      asked.resolve();
      await release.promise;
      await route.fulfill({ response: saved });
    }, { times: 1 });
    await save.click();
    await asked.promise;
    await page.keyboard.press("Escape");
    await expect(form).toHaveCount(0);
    await fill(true);
    await expect(save).not.toHaveAttribute("aria-busy", "true");
    const typed = await field.inputValue();
    release.resolve();
    await done(page, edit ? "2 copies changed" : "1 copy added");
    await animationsDone(page);
    await expect(field).toHaveValue(typed);
  });
}

test("where else the card is stays said while a new collection is loading", async ({ page }) => {
  const { first, file } = await start(page);
  const other = await makeCollection(page, "Also", [{ card_id: CARD, ...first }]);
  const known = [file, other];
  await page.route("**/api/v1/collections", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { collections: known } }) : route.fallback()));
  await page.goto(`/cards/${CARD}`);
  const where = page.locator(".card-where").getByRole("button");
  await expect(where).toHaveCount(1);
  const [asked, held] = [later(), later()];
  const third = await makeCollection(page, "Third", [{ card_id: CARD, ...first }]);
  await page.route((address) => decodeURIComponent(address.pathname).includes(third) && address.pathname.endsWith("/compact"), async (route) => {
    asked.resolve();
    await held.promise;
    await route.continue().catch(() => undefined);
  });
  known.push(third);
  await change(page, "POST", "/collections", { name: `Fourth ${Date.now()}` }); // the page asks for the list again
  await asked.promise;
  await expect(where).toHaveCount(1);
  held.resolve();
  await expect(where).toHaveCount(2);
});

test("an owned card opens on My copies, also when the copies come late", async ({ page }) => {
  await start(page);
  const held = later();
  await page.route((address) => address.pathname.endsWith("/compact"), async (route) => {
    await held.promise;
    await route.continue().catch(() => undefined);
  });
  await page.goto(`/cards/${CARD}`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(1500); // all else is there
  held.resolve();
  await expect(page.getByRole("tab", { name: /^My copies/ })).toHaveAttribute("aria-selected", "true");
});

test("a card that is opened right away is under Last opened", async ({ page }) => {
  await openSignedIn(page, "/");
  await page.evaluate(() => localStorage.removeItem("openyugi-recent"));
  await page.route("**/assets/AfterStart-*.js", () => undefined); // comes later than anybody waits
  await page.goto(`/cards/${CARD}`);
  await expect(page.getByRole("tab", { name: /^My copies|^Printings/ }).first()).toBeVisible();
  await expect.poll(() => page.evaluate(() => localStorage.getItem("openyugi-recent") ?? "")).toContain(String(CARD));
});

test("a price entered by hand for a copy the card database lacks is shown on its page, as Money shows it", async ({ page }) => {
  const id = 1100 + test.info().config.projects.findIndex((one) => one.name === test.info().project.name);
  const code = `XXX-EN${700 + id % 100}`;
  const file = await makeCollection(page, "Unlisted", [{ card_id: id, set_code: code, variant_id: `own-${id}`, rarity: "Common" }]);
  await change(page, "POST", "/prices/points", { subject: { kind: "variant", card_id: `${id}`, variant_id: `own-${id}` }, source: "manual", currency: "EUR", price: 77.77, observed_at: new Date().toISOString().slice(0, 10) });
  await ownPreferences(page, { collection: file });
  await openSignedIn(page, `/cards/${id}?code=${code}&rarity=Common`);
  await expect(page.locator("main")).toContainText("€77.77");
});

test("a wrong number on the card page does not stop the save of the window for another copy", async ({ page }) => {
  await signIn(page);
  const [first] = (await printingsOf(page, CARD)) as [TestPrinting];
  await ownCollection(page, "Wrong number", [{ card_id: CARD, ...first, language: "EN", condition: "Near Mint", quantity: 2 }], ["Blue"]);
  await page.goto(at(first));
  const rows = copies(page).getByRole("listitem");
  const number = rows.getByRole("textbox").or(rows.getByRole("spinbutton"));
  await number.fill("1,5");
  await page.getByRole("button", { name: "Add copy" }).click();
  const add = page.getByRole("dialog", { name: "Add copy" });
  await add.getByRole("button", { name: "Add", exact: true }).click();
  await expect(add).toBeHidden();
  await number.first().fill("1,5");
  await rows.first().getByRole("button", { name: /^Edit / }).click();
  const edit = page.getByRole("dialog", { name: "Edit copy" });
  await edit.getByLabel("Storage").selectOption("Blue");
  await edit.getByRole("button", { name: "Save copy" }).click();
  await expect(edit).toBeHidden();
});

const liveCopy = (printing: TestPrinting, condition: string) => ({ card_id: CARD, ...printing, language: "EN", condition, quantity: 2 });

/** Two lines of the card; a third one that sorts between them comes from another device. */
async function liveLines(page: Page) {
  await openSignedIn(page, "/");
  const [first] = (await printingsOf(page, CARD)) as [TestPrinting];
  const other = (await printingsOf(page, CARD)).find(({ set_code }) => set_code !== first.set_code)!;
  const file = await ownCollection(page, "Live", [liveCopy(first, "Played"), liveCopy(other, "Played")]);
  await page.goto(`/cards/${CARD}`);
  await expect(copies(page).getByRole("listitem")).toHaveCount(2);
  const minus = copies(page).getByRole("listitem").last().getByRole("button", { name: "One less" });
  await minus.scrollIntoViewIfNeeded();
  const box = (await minus.boundingBox())!;
  const add = () => change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", ...liveCopy(first, "Mint"), quantity: 1, not_in_catalog: true }] });
  return { file, add, x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

test("a line from another device does not come under a resting mouse; it is there once the mouse has left", async ({ page, hasTouch }) => {
  test.skip(hasTouch, "a mouse");
  const { file, add, x, y } = await liveLines(page);
  await page.mouse.move(x, y);
  await add();
  await expect(page.getByRole("tab", { name: "My copies 5" })).toBeVisible();
  await page.waitForTimeout(500); // long enough for the eye, and for the guard of the glide to be over
  await expect(copies(page).getByRole("listitem")).toHaveCount(2);
  await page.mouse.down();
  await page.mouse.up();
  await expect.poll(async () => (await places(page, file)).map((line) => line.slice(-2)).toSorted()).toEqual(["x1", "x1", "x2"]);
  await page.waitForTimeout(700); // the press is long over, and the mouse is still there
  await expect(copies(page).getByRole("listitem")).toHaveCount(2);
  await page.mouse.move(5, 5);
  await expect(copies(page).getByRole("listitem")).toHaveCount(3);
});

test("a tap just after a line from another device came in means the line that was there", async ({ page, hasTouch }) => {
  test.skip(!hasTouch, "a finger");
  const { file, add, x, y } = await liveLines(page);
  const tapped = tapAsRowComes(page, '[aria-label="My copies"] > li', { x, y });
  await add();
  await tapped;
  await expect.poll(async () => (await places(page, file)).map((line) => line.slice(-2)).toSorted()).toEqual(["x1", "x1", "x2"]);
});

test("a tap on a line from another device that came in just after one's own tap means the line that was there", async ({ page, hasTouch }) => {
  test.skip(!hasTouch, "a finger");
  const { file, add, x, y } = await liveLines(page);
  const tapped = tapAsRowComes(page, '[aria-label="My copies"] > li', { x, y });
  await page.touchscreen.tap(x, y);
  await page.waitForTimeout(30); // the line comes well within half a second of the tap
  await add();
  await tapped;
  // Both taps meant the last line, which had two copies. The line of the other device keeps its one.
  await expect.poll(async () => (await places(page, file)).map((line) => line.slice(-2)).toSorted()).toEqual(["x1", "x2"]);
  await expect(copies(page).getByRole("listitem").filter({ hasText: "Mint" })).toHaveCount(1);
});
