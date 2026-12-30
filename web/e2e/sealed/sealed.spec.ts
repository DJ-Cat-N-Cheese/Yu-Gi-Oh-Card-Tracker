import type { Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later } from "../app/helpers";
import { copiesIn, emptySession, expect, items, scanned, test } from "../scan/session";
import { dialog, noSealed, opened, openingsNow, product, productsNow } from "./helpers";

const messages = (page: Page) => page.getByRole("region", { name: "Messages" });
const undo = (page: Page) => messages(page).getByRole("button", { name: "Undo", exact: true }).first();
const field = (page: Page, name: string) => dialog(page).getByRole("textbox", { name, exact: true });
const recorded = async (page: Page) => (await openingsNow(page)).map(({ cards }) => cards.recorded);
const into = (page: Page) => page.getByRole("region", { name: "Scanning into" });

/** Half faded in, its texts have too little contrast. */
const windowIsThere = async (page: Page) => {
  await expect(dialog(page)).toBeVisible();
  await page.evaluate(() => Promise.all(document.getAnimations().filter((one) => one.effect?.getComputedTiming().endTime !== Infinity).map((one) => one.finished.catch(() => undefined))));
};

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await noSealed(page);
});

test("from a new product to the result: added, opened, scanned, finished", async ({ page }) => {
  const file = await emptySession(page, "Sealed");
  await noSealed(page);
  await page.goto("/sealed");
  await page.getByRole("button", { name: "Add product" }).first().click();
  await dialog(page).getByRole("combobox", { name: "Set", exact: true }).fill("DS22");
  await page.getByRole("option", { name: /DS22/ }).click();
  await expect(field(page, "Name")).toHaveValue(/, display$/);
  const name = await field(page, "Name").inputValue();
  await field(page, "Paid").fill("10,00");
  await windowIsThere(page);
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await dialog(page).getByRole("button", { name: "Add", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0); // half faded out, its texts have too little contrast
  await expect(page.getByRole("button", { name, exact: true })).toBeVisible();
  await expectAccessible(page);

  // What nobody said is asked once, at the opening.
  await page.getByRole("button", { name: /^Open it/ }).first().click();
  await dialog(page).getByRole("button", { name: "Open and scan" }).click();
  await expect(field(page, "Packs")).toHaveAttribute("aria-invalid", "true");
  expect(await openingsNow(page)).toEqual([]);
  await field(page, "Packs").fill("2");
  await field(page, "Cards per pack").fill("2");
  await dialog(page).getByRole("button", { name: "Open and scan" }).click();
  await expect(page).toHaveURL(/\/scan$/);
  await expect(into(page)).toContainText("Pack 1");

  await scanned(page, { number: 12 }, { number: 28 }, { number: 44 });
  await expect.poll(() => recorded(page)).toEqual([3]);
  expect(await copiesIn(page, file)).toBe(3); // each once, in the collection already
  await page.goto("/scan");
  await expect(into(page)).toContainText("Pack 2, 0 packs left");
  await expect(into(page)).toContainText("1 of 2");
  await expect(page.getByRole("list", { name: "Cards of this session" }).getByRole("heading", { name: `Pack 2 ${name}` })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);

  const id = (await openingsNow(page))[0]!.id;
  await page.goto(`/sealed/openings/${id}`);
  await expect(page.getByRole("region", { name: "Best pulls" })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page).getByText(/1 card of the opened packs not recorded/)).toBeVisible();
  await dialog(page).getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(() => openingsNow(page)).toMatchObject([{ status: "finished", cost: { total: "10.00" } }]);
  await undo(page).click();
  await expect(page.getByRole("button", { name: "Finish", exact: true })).toBeVisible();
});

test("all packs recorded: the scan page leads to the result", async ({ page }) => {
  await emptySession(page, "Verdict");
  await noSealed(page);
  const id = await opened(page, "Full Box", { total: "1.00" });
  await scanned(page, { number: 12 }, { number: 28 }, { number: 44 }, { number: 60 });
  await expect.poll(() => recorded(page)).toEqual([4]);
  await page.goto("/scan");
  await expect(into(page)).toContainText("All packs are recorded");
  await into(page).getByRole("link", { name: "See the result" }).click();
  await expect(page).toHaveURL(new RegExp(`/sealed/openings/${id}$`));
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page).getByText(/All cards are recorded/)).toBeVisible();
  await dialog(page).getByRole("button", { name: "Finish", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
  await expect.poll(() => openingsNow(page)).toMatchObject([{ status: "finished", cards: { not_recorded: 0 } }]);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("a failed answer and a lost one: there is one opening all the same", async ({ page }) => {
  await emptySession(page, "Lost");
  await noSealed(page);
  // Two purchases: once the first copy is open, a repeated press must not open the other one.
  const id = await product(page, "Lost Box");
  await change(page, "POST", `/sealed/products/${id}/stock`, { quantity: 1, date: "2026-12-02", total: "12.00", language: "EN" });
  await page.goto("/sealed");
  let requests = 0;
  await page.route("**/api/v1/openings", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    requests++;
    if (requests === 1) return route.fulfill({ status: 503, json: { code: "busy", detail: "The server is starting" } });
    if (requests > 2) return route.continue();
    await route.fetch(); // it arrives and is saved, but nobody hears of it
    return route.abort("connectionreset");
  });
  await page.getByRole("button", { name: /^Open it/ }).first().click();
  const open = dialog(page).getByRole("button", { name: "Open, scan later" });
  await expect(async () => {
    if (await open.isVisible()) await open.click({ timeout: 1000 });
    await expect(page).toHaveURL(/\/sealed\/openings\//, { timeout: 2000 });
  }).toPass({ timeout: 25_000 });
  expect(requests).toBeGreaterThan(2);
  expect(await openingsNow(page)).toHaveLength(1);
  expect((await productsNow(page))[0]?.stock.sealed).toBe(1);
});

test("the answer to a new product got lost: its copies are added once", async ({ page }) => {
  await emptySession(page, "Lost product");
  await noSealed(page);
  await page.goto("/sealed");
  let lost = false;
  await page.route("**/stock", async (route) => {
    if (lost) return route.continue();
    lost = true;
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.getByRole("button", { name: "Add product" }).first().click();
  await field(page, "Name").fill("Lost Tin");
  const add = dialog(page).getByRole("button", { name: "Add", exact: true });
  await add.click();
  await expect(dialog(page).getByRole("alert").filter({ hasText: "Trying again is safe" })).toBeVisible();
  await expect.poll(async () => (await productsNow(page))[0]?.stock.sealed).toBe(1);
  await page.waitForTimeout(1000); // the list behind the window has the product by now
  await add.click();
  await expect(dialog(page)).toHaveCount(0);
  expect((await productsNow(page)).map(({ stock }) => stock.sealed)).toEqual([1]);
});

test("two devices: a card scanned on one shows on the other, and so does an ended pack", async ({ page, context }) => {
  await emptySession(page, "Two devices");
  await noSealed(page);
  const id = await opened(page, "Shared Box");
  const other = await context.newPage();
  await other.goto(`/sealed/openings/${id}`);
  await expect(other.getByText("No cards recorded yet")).toBeVisible();
  await scanned(page, { number: 12 });
  await expect(other.getByRole("region", { name: "Best pulls" })).toBeVisible();
  await page.goto("/scan");
  const end = page.getByRole("button", { name: /^Pack ends here/ });
  await expect(end).toBeEnabled();
  if (isPhone(page)) await end.click();
  else await page.keyboard.press("e");
  await windowIsThere(page);
  await expectAccessible(page, "[role=dialog]");
  await dialog(page).getByRole("button", { name: "It held only 1" }).click();
  await expect(into(page)).toContainText("Pack 2");
  await expect.poll(() => openingsNow(page)).toMatchObject([{ packs: { done: 1, current: 2 }, cards: { not_recorded: 0 } }]);
  await expect(dialog(page)).toHaveCount(0); // the message moves down when the window has gone
  await undo(page).click();
  await expect.poll(() => openingsNow(page)).toMatchObject([{ packs: { done: 0, current: 1 } }]);
  await other.close();
});

test("two open boxes that fit: asked in Review, one press answers, nothing is saved before", async ({ page }) => {
  const file = await emptySession(page, "Which one");
  await noSealed(page);
  await opened(page, "First Box");
  await opened(page, "Second Box");
  await change(page, "PUT", "/openings/scan-target", { opening_id: null });
  await scanned(page, { number: 12 });
  expect(await copiesIn(page, file)).toBe(0);
  await page.goto("/review");
  const choices = page.getByRole("list", { name: "Where from" });
  await expect(choices).toContainText("First Box, pack 1");
  await expect(choices).toContainText("Second Box, pack 1");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await choices.getByText("Second Box, pack 1").click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  const now = async () => Object.fromEntries((await openingsNow(page)).map(({ name, cards }) => [name, cards.recorded]));
  await expect.poll(now).toEqual({ "First Box": 0, "Second Box": 1 });
  expect(await copiesIn(page, file)).toBe(1);
  // "The same for the next cards" was ticked, so nobody is asked about the next one.
  await scanned(page, { number: 28 });
  await expect.poll(now).toEqual({ "First Box": 0, "Second Box": 2 });
});

test("a card that is not from the box: it stays in the collection; removed, it leaves it", async ({ page }) => {
  const file = await emptySession(page, "Not from it");
  await noSealed(page);
  await opened(page, "Wrong Box");
  await scanned(page, { number: 12 }, { number: 28 });
  await expect.poll(() => recorded(page)).toEqual([2]);
  await page.goto("/scan/session");
  await expect(page.getByText("2 cards of opened products are in your collection already.")).toBeVisible();
  const more = page.getByRole("main").getByRole("button", { name: /^More (for|about)/ });
  await more.last().click();
  await page.getByRole("menuitem", { name: "From which product" }).click();
  await windowIsThere(page);
  await expectAccessible(page, "[role=dialog]");
  await dialog(page).getByText("Not from a product").click();
  await expect.poll(() => recorded(page)).toEqual([1]);
  expect(await copiesIn(page, file)).toBe(2);
  await undo(page).click();
  await expect.poll(() => recorded(page)).toEqual([2]);
  await more.last().click();
  await page.getByRole("menuitem", { name: /^Remove/ }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(1);
  expect(await recorded(page)).toEqual([1]);
});

test("a product still marked as closed is asked about, and its cards go into it", async ({ page }) => {
  const file = await emptySession(page, "Did you open it");
  await noSealed(page);
  await product(page, "Closed Box", { copies: 2 });
  await scanned(page, { number: 12 }, { number: 28 });
  await page.goto("/scan");
  await expect(page.getByText("Did you open Closed Box?")).toBeVisible();
  await expectAccessible(page);
  await page.getByRole("button", { name: "Yes", exact: true }).click();
  await expect.poll(() => recorded(page)).toEqual([2]);
  await expect(into(page)).toContainText("Closed Box");
  expect(await copiesIn(page, file)).toBe(2);
  expect(await items(page)).toEqual([]); // none waits any more
});

test("pulled cards: another pack for several, undo, and an own value", async ({ page }) => {
  await emptySession(page, "Pulled");
  await noSealed(page);
  const id = await opened(page, "Pulled Box", { packs_per_box: 5, cards_per_pack: 3 });
  await scanned(page, { number: 12 }, { number: 28 });
  await expect.poll(() => recorded(page)).toEqual([2]);
  await page.goto(`/sealed/openings/${id}/cards`);
  const boxes = page.getByRole("main").getByRole("checkbox");
  await expect(boxes.first()).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  const units = async () => ((await (await page.request.get(`/api/v1/openings/${id}`)).json()) as { pulls: { pack: number }[] }).pulls.map(({ pack }) => pack);
  await expect.poll(units).toEqual([1, 1]);
  for (const box of await page.getByRole("checkbox", { name: /^Select/ }).all()) await box.check();
  await page.getByRole("button", { name: "Move", exact: true }).click();
  await dialog(page).getByRole("textbox", { name: "Pack" }).or(dialog(page).getByRole("spinbutton", { name: "Pack" })).fill("3");
  await dialog(page).getByRole("button", { name: "Move", exact: true }).click();
  await expect.poll(units).toEqual([3, 3]);
  await undo(page).click();
  await expect.poll(units).toEqual([1, 1]);
});

test("a second device changed the product meanwhile: nothing is overwritten", async ({ page }) => {
  await emptySession(page, "Changed");
  await noSealed(page);
  const id = await product(page, "Old Name");
  await page.goto("/sealed");
  await page.getByRole("button", { name: "More about Old Name" }).click();
  await page.getByRole("menuitem", { name: /^Change/ }).click();
  await field(page, "Name").fill("My Name");
  await page.route("**/api/v1/sealed/products", (route) => (route.request().method() === "GET" ? route.continue() : route.fallback()));
  await change(page, "PUT", `/sealed/products/${id}`, { name: "Their Name", type: "booster_box", set_codes: ["DS22"], packs_per_box: 24, cards_per_pack: 9, fixed_count: 0 });
  await dialog(page).getByRole("button", { name: "Save" }).click();
  await expect(dialog(page).getByText("Changed meanwhile (Name: Their Name, Packs: 24", { exact: false })).toBeVisible();
  expect((await productsNow(page))[0]?.product).toMatchObject({ name: "Their Name", packs_per_box: 24 });
});

test("the keyboard alone: look at a product, and open it", async ({ page }) => {
  test.skip(isPhone(page), "a phone has no keyboard");
  await emptySession(page, "Keys");
  await noSealed(page);
  await product(page, "Key Box", { copies: 3 });
  await page.goto("/sealed");
  await page.getByRole("button", { name: /Key Box$/ }).first().focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: "Key Box" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Purchases" })).toContainText("3 copies");
  await expectAccessible(page);
  const open = page.getByRole("button", { name: /^Open it/ }).first();
  await open.focus();
  await page.keyboard.press("Enter");
  await expect(dialog(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await expect(open).toBeFocused();
});

test("long names, large numbers, no price and no cost", async ({ page }) => {
  await emptySession(page, "Long");
  await noSealed(page);
  const name = `${"Unbreakable-Lantern-Spirit-Anniversary-Collection ".repeat(3)}Display`;
  await product(page, name, { copies: 1234, total: null });
  await product(page, `${name} 2`, { copies: 999, total: "1234567.89" });
  await page.goto("/sealed");
  await expect(page.getByText(/1,234,567\.89/).first()).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("a second press while the server is slow does not add twice", async ({ page }) => {
  await emptySession(page, "Slow");
  await noSealed(page);
  await product(page, "Slow Box");
  await page.goto("/sealed");
  const wait = later();
  let sent = 0;
  await page.route("**/stock", async (route) => {
    sent++;
    await wait.promise;
    await route.continue();
  });
  await page.getByRole("button", { name: "More about Slow Box" }).click();
  await page.getByRole("menuitem", { name: "Add copies" }).click();
  await dialog(page).getByRole("button", { name: "Add", exact: true }).dblclick();
  wait.resolve();
  await expect(messages(page).getByText("Added 1 × Slow Box")).toBeVisible();
  expect(sent).toBe(1);
  expect((await productsNow(page))[0]?.stock.sealed).toBe(2);
});

test("scanned cards stand pack by pack; the product of a row is changed by pressing it", async ({ page }) => {
  await emptySession(page, "Packs");
  await noSealed(page);
  await opened(page, "Pack List");
  await scanned(page, { number: 12 }, { number: 28 }, { number: 44 });
  // Beside the camera the cards stay in the order they were laid down, and the packs divide them.
  await page.goto("/scan");
  await expect(page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem")).toContainText(["Pack 2 Pack List", / 44/, "Pack 1 Pack List", / 28/, / 12/]);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.goto("/scan/session");
  await expect(page.getByRole("region", { name: "Pack 2, Pack List" }).getByRole("listitem")).toHaveCount(1);
  await expect(page.getByRole("region", { name: "Pack 1, Pack List" }).getByRole("listitem")).toHaveCount(2);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("region", { name: "Pack 2, Pack List" }).getByRole("button", { name: /change where .* is from$/ }).click();
  await expect(dialog(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog(page)).toHaveCount(0);
  await page.getByRole("button", { name: /^Sort:/ }).click();
  await page.getByRole("menuitemcheckbox", { name: "Pack by pack" }).or(page.getByRole("menuitemradio", { name: "Pack by pack" })).or(page.getByRole("menuitem", { name: "Pack by pack" })).click();
  await expect(page.getByRole("list", { name: "Scanned cards" }).getByRole("listitem")).toHaveCount(3);
});

test("Undo of an answer takes the card out of its pack and the collection again", async ({ page }) => {
  await emptySession(page, "Answer back");
  await noSealed(page);
  await opened(page, "Back Box");
  for (const way of ["message", "button"]) {
    const file = await emptySession(page, "Answer back");
    await scanned(page, { number: 12, shows: "editionUnclear" });
    await page.goto("/review");
    await page.locator(".review-words").getByRole("button", { name: /^Unlimited/ }).click();
    await expect.poll(() => recorded(page)).toEqual([1]);
    await (way === "message" ? undo(page) : page.locator(".review-top").getByRole("button", { name: /^Undo/ })).click();
    await expect.poll(() => recorded(page)).toEqual([0]);
    expect(await copiesIn(page, file)).toBe(0);
    await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
    expect(await items(page)).toMatchObject([{ state: "needs_review", question: "edition" }]);
  }
});

for (const look of ["tiles", "list"]) {
  test(`a thousand cards pack by pack, as ${look}: only what is near the screen is in the page`, async ({ page }) => {
    await emptySession(page, "Many", [], { "scan.look": look });
    await scanned(page, { number: 7 });
    await page.route(/\/api\/v1\/scan\/items(\?.*)?$/, async (route) => {
      const answer = await route.fetch();
      const body = (await answer.json()) as { items: Record<string, unknown>[] };
      const many = Array.from({ length: 1000 }, (_, at) => ({
        ...body.items[0], id: `x${at}`, order: at, name: `Card ${at}`, state: "saved", filed: true,
        product: { opening_id: "o1", name: "Probe Box", pack: 1 + Math.floor(at / 9), pull_id: `p${at}` },
      }));
      await route.fulfill({ json: { ...body, items: many } });
    });
    await page.goto("/scan/session");
    const packs = page.locator(".scan-pack");
    await expect(packs).toHaveCount(112);
    const inPage = () => page.locator(".scan-all").getByRole("listitem").count();
    await expect.poll(inPage).toBeGreaterThan(8);
    expect(await inPage()).toBeLessThan(200);
    await packs.nth(60).scrollIntoViewIfNeeded();
    await expect(packs.nth(60).getByRole("listitem")).toHaveCount(9);
    await expect(packs.nth(60)).toBeInViewport(); // the places above it had the right height, so nothing has moved it away
    await expect(packs.first().getByRole("listitem")).toHaveCount(0);
    expect(await inPage()).toBeLessThan(200);
    await expectAccessible(page);
    await page.getByRole("searchbox", { name: "Search" }).fill("Card 777");
    await expect(packs).toHaveCount(1);
    await expect(packs.getByRole("listitem")).toHaveCount(1);
  });
}

test("copies typed wrong are said beside the number, and nothing is saved with another number", async ({ page }) => {
  await emptySession(page, "Typed");
  await noSealed(page);
  await product(page, "Typed Box");
  await page.goto("/sealed");
  await page.getByRole("button", { name: "More about Typed Box" }).click();
  await page.getByRole("menuitem", { name: "Add copies" }).click();
  const box = field(page, "Copies");
  const add = dialog(page).getByRole("button", { name: "Add", exact: true });
  for (const typed of ["0", "1,5", "abc", "999999999"]) {
    await box.fill(typed);
    await add.click();
    await expect(dialog(page)).toContainText("Enter a whole number from 1 to 10,000");
    await expect(box).toHaveValue(typed);
    await expect(box).toBeFocused();
    await box.press("Enter");
    await expect(dialog(page)).toBeVisible();
  }
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  expect((await productsNow(page))[0]?.stock.sealed).toBe(1);
  // Right again: the message goes and one press saves.
  await box.fill("3");
  await add.click();
  await expect(dialog(page)).toHaveCount(0);
  expect((await productsNow(page))[0]?.stock.sealed).toBe(4);
});

test("a product that was bought is not deleted: the note names the way out", async ({ page }) => {
  await emptySession(page, "Kept");
  await noSealed(page);
  await product(page, "Kept Box");
  await page.goto("/sealed");
  await page.getByRole("button", { name: "More about Kept Box" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const note = page.getByRole("alert").filter({ hasText: "Not saved" });
  await expect(note).toContainText("remove those first");
  await expect(note.getByRole("button", { name: "Try again" })).toHaveCount(0);
  await note.getByRole("link", { name: "Show its purchases" }).click();
  await expect(page).toHaveURL(/\/money\/purchases\?q=Kept\+Box$/);
  await expect(page.getByRole("main").getByText(/Kept Box/).first()).toBeVisible();
});

test("purchases that cannot be read are said as under Money, with the way to the repair", async ({ page }) => {
  await emptySession(page, "Damaged");
  await noSealed(page);
  const body = { code: "ledger_damaged", detail: "Line 4 of the ledger is damaged (its checksum does not fit)" };
  await page.route(/\/api\/v1\/(sealed\/products|openings)(\?.*)?$/, (route) => route.fulfill({ status: 503, json: body }));
  await page.route("**/api/v1/ledger/status", (route) => route.fulfill({ json: { state: "damaged", missing: [], line: 4, message: body.detail } }));
  await page.goto("/sealed");
  await expect(page.getByText("A part of your purchases and sales cannot be read.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Look at it" })).toBeVisible();
  await expect(page.getByText(/checksum/)).toHaveCount(0);
});

test("the sale window loads the purchases again by itself once the server answers", async ({ page }) => {
  await emptySession(page, "Sale");
  await noSealed(page);
  const id = await product(page, "Demo Box");
  let down = true;
  await page.route("**/api/v1/money/sale-options*", (route) => (down ? route.abort() : route.continue()));
  await page.goto(`/money/purchases?sell=${id}`);
  const window = dialog(page);
  const note = window.getByText("The purchases could not be loaded.");
  await expect(note).toBeVisible({ timeout: 15_000 });
  await expect(window.getByRole("button", { name: "Try again" })).toBeVisible();
  down = false;
  await expect(note).toHaveCount(0, { timeout: 10_000 });
  await expect(window.getByRole("radio", { name: /bought 1 Dec 2026/ })).toBeVisible();
});

test("a refusal that will not change by itself is not asked again and again", async ({ page }) => {
  await emptySession(page, "Refused");
  await noSealed(page);
  const id = await product(page, "Demo Box");
  let asked = 0;
  await page.route("**/api/v1/money/sale-options*", (route) => {
    asked++;
    return route.fulfill({ status: 422, json: { code: "invalid", detail: "This product cannot be sold" } });
  });
  // Only what the window does by itself: news of the product just made may come late, and then it is rightly loaded again.
  await page.routeWebSocket(/\/api\/v1\/live/, () => undefined);
  await page.clock.install();
  await page.goto(`/money/purchases?sell=${id}`);
  const note = dialog(page).getByText("The purchases could not be loaded.");
  await expect.poll(async () => { await page.clock.runFor(2000); return note.count(); }).toBe(1);
  const before = asked;
  await page.clock.runFor(30_000);
  expect(asked).toBe(before);
});
