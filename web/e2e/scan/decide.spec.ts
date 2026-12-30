import type { Locator, Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone } from "../app/helpers";
import { fakeCamera } from "./fakeCamera";
import { emptySession, expect, items, scanned, test } from "./session";

/** The questions of Review, answered in the window over the scanned cards. */
const recent = (page: Page) => page.getByRole("list", { name: "Cards of this session", includeHidden: true }).getByRole("listitem", { includeHidden: true }); // also behind the window
const dialog = (page: Page) => page.locator(".dialog");
const choices = (page: Page) => dialog(page).getByRole("list", { name: "What it could be" }).getByRole("listitem");
const asks = (page: Page, question: string) => dialog(page).getByRole("heading", { name: question });

/** The card that was scanned as number `at`, counted from 0; the list begins with the newest. */
async function look(page: Page, at: number): Promise<void> {
  const count = (await items(page)).length;
  await expect(recent(page)).toHaveCount(count);
  await recent(page).nth(count - 1 - at).click({ position: { x: 90, y: 20 } });
  await expect(dialog(page)).toBeVisible();
}
async function press(page: Page, name: string, key: string): Promise<void> {
  const button = dialog(page).locator(".review-words").getByRole("button", { name: new RegExp(`^${name}`) });
  await expect(button).toBeVisible();
  if (isPhone(page)) await button.click();
  else await page.keyboard.press(key);
}
/** After an answer Enter is enough: the button that goes on has the focus. */
async function goOn(page: Page, button: Locator): Promise<void> {
  await expect(button).toBeFocused();
  if (isPhone(page)) await button.click();
  else await page.keyboard.press("Enter");
}

test("all open cards are answered one after the other without leaving the window", async ({ page }) => {
  await emptySession(page, "Decide");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 60 }, { number: 8, shows: "editionUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await expect(asks(page, "Which rarity is it?")).toBeVisible();
  // The pictures stand first, then the question; its first answers are in sight.
  const pictures = (await dialog(page).getByRole("img", { name: "The card in the catalog" }).boundingBox())!;
  const question = (await asks(page, "Which rarity is it?").boundingBox())!;
  expect(pictures.y + pictures.height).toBeLessThanOrEqual(question.y);
  await expect(choices(page).first().getByRole("button")).toBeInViewport({ ratio: 1 });
  await expect(dialog(page).getByRole("button", { name: /^Next card/ })).toBeInViewport({ ratio: 1 });
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, ".dialog");
  if (isPhone(page)) await choices(page).first().click({ position: { x: 30, y: 30 } }); // the picture counts as well
  else await page.keyboard.press("1");

  await expect(dialog(page).getByText(/^Answered: DS14-EN004/)).toBeVisible();
  await expect(dialog(page).getByRole("combobox", { name: "Printing" })).toBeVisible();
  await expect(page.locator(".toast")).toHaveCount(0); // it is said once, in the window
  const next = dialog(page).getByRole("button", { name: "Next open card (1)" });
  await expect(next).toBeFocused();
  await expect(next).toBeInViewport({ ratio: 1 });
  await expectAccessible(page, ".dialog");
  await goOn(page, next);
  await expect(asks(page, "Is it a 1st Edition?")).toBeInViewport();
  await expect(asks(page, "Is it a 1st Edition?")).toBeFocused(); // read out
  await press(page, "Unlimited", "2");
  await expect(dialog(page).getByText(/^Answered for all cards of this session: .*Unlimited$/)).toBeVisible();
  await expect(dialog(page).getByRole("button", { name: /^Next open card/ })).toHaveCount(0);
  await goOn(page, dialog(page).getByRole("button", { name: "Done" }));
  await expect(dialog(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/scan$/);
  expect((await items(page)).map(({ state }) => state)).toEqual(["ready", "ready", "ready"]);
});

test("Undo in the window brings the question back", async ({ page }) => {
  await emptySession(page, "Decide undo");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await choices(page).first().getByRole("button").click();
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
  if (isPhone(page)) await dialog(page).getByRole("button", { name: "Undo" }).click();
  else await page.keyboard.press("z");
  await expect(asks(page, "Which rarity is it?")).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "needs_review" }]);
  await choices(page).first().getByRole("button").click(); // and it can be answered again
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
});

test("Undo in the window takes back this answer, not a card read since", async ({ page }) => {
  await emptySession(page, "Decide undo later");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await choices(page).first().getByRole("button").click();
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
  const second = await page.context().newPage();
  await fakeCamera(second);
  await scanned(second, { number: 61 });
  await second.close();
  await expect(recent(page)).toHaveCount(2);
  if (isPhone(page)) await dialog(page).getByRole("button", { name: "Undo" }).click();
  else await page.keyboard.press("z");
  await expect(asks(page, "Which rarity is it?")).toBeVisible();
  expect((await items(page)).map(({ state }) => state)).toEqual(["needs_review", "ready"]);
});

test("Undo in the window leaves what another device did since", async ({ page }) => {
  await emptySession(page, "Decide undo elsewhere");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await choices(page).first().getByRole("button").click();
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
  const [card] = await items(page);
  await change(page, "POST", "/scan/items/batch", { action: "change", items: [{ id: card!.id, revision: card!.revision }], condition: "Played" });
  await expect.poll(async () => (await items(page))[0]!["condition"]).toBe("Played");
  if (isPhone(page)) await dialog(page).getByRole("button", { name: "Undo" }).click();
  else await page.keyboard.press("z");
  await expect(page.getByRole("region", { name: "Messages" }).getByText(/^Cannot be undone/)).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", condition: "Played" }]);
});

test("a second press while the answer is on its way does nothing", async ({ page }) => {
  test.skip(isPhone(page), "keys");
  await emptySession(page, "Decide twice");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await expect(choices(page).first()).toBeVisible();
  let sent = 0;
  let isHeld = true;
  await page.route(/\/resolve$|\/review\/batch$/, async (route) => { sent += 1; await route.continue(); });
  await page.route(/\/api\/v1\/scan\/items\?/, async (route) => { await expect.poll(() => isHeld).toBe(false); await route.continue(); });
  const answered = page.waitForResponse(/\/resolve$/);
  await page.keyboard.press("1");
  await answered;
  await expect(dialog(page).locator("[data-decision]")).toHaveAttribute("inert");
  await page.keyboard.press("1");
  await page.keyboard.press("Delete");
  isHeld = false;
  await expect(dialog(page).getByText(/^Answered: /)).toBeVisible();
  expect(sent).toBe(1);
  await expect(page.locator(".toast")).toHaveCount(0);
});

for (const path of ["/review", "/scan"]) {
  test(`the next question only appears when it can be answered in ${path}`, async ({ page }) => {
    await emptySession(page, "Two answers");
    await scanned(page, { number: 7 }, { number: 7, shows: "sameCardEditionUnclear" });
    await page.goto(path);
    if (path === "/scan") await look(page, 1);
    const yes = page.getByRole("button", { name: /^Yes, one more copy/ });
    const unlimited = page.locator(".review-words").getByRole("button", { name: /^Unlimited/ });
    await expect(yes).toBeVisible();
    let release!: () => void;
    const held = new Promise<void>((done) => { release = done; });
    let requests = 0;
    await page.route(/\/resolve$|\/review\/batch$/, async (route) => {
      requests++;
      const response = await route.fetch();
      if (requests === 1) await held;
      await route.fulfill({ response });
    });
    const edition = page.waitForResponse(async (response) =>
      /\/review\/items\/[^/?]+$/.test(response.url()) && (await response.json()).question === "edition");
    await yes.click();
    try {
      await edition; // live update, before the answer to our own request
      await page.keyboard.press("2");
      await expect(yes).toHaveAttribute("aria-busy", "true");
      await expect(unlimited).toHaveCount(0);
      expect(requests).toBe(1);
    } finally {
      release();
    }
    await unlimited.click();
    await expect.poll(async () => items(page)).toMatchObject([{ state: "ready" }, { state: "ready", first_edition: false }]);
    expect(requests).toBe(2);
  });
}

test("a further question about the same card follows in the same window", async ({ page }) => {
  await emptySession(page, "Decide two");
  await scanned(page, { number: 7 }, { number: 7, shows: "sameCardEditionUnclear" });
  await page.goto("/scan");
  await look(page, 1);
  await expect(dialog(page).getByText("Scanned before")).toBeVisible();
  await press(page, "Yes, one more copy", "1");
  await expect(dialog(page).locator(".review-words").getByRole("button", { name: /^Unlimited/ })).toBeVisible();
  await press(page, "Unlimited", "2");
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready" }, { state: "ready", first_edition: false }]);
});

test("a card nobody could name is searched for by hand, and the catalog picture follows", async ({ page }) => {
  await emptySession(page, "Decide by hand");
  await scanned(page, { number: 9, shows: "nothingClear" });
  await page.goto("/scan");
  await look(page, 0);
  await expect(asks(page, "Which card is this?")).toBeVisible();
  await expect(dialog(page).getByRole("img", { name: "The card in the catalog" })).toHaveCount(0);
  await dialog(page).getByRole("combobox", { name: "Card", exact: true }).fill("Gilded Dragon 7");
  const found = page.getByRole("option", { name: "Gilded Dragon 7", exact: true });
  await expect(found.locator("img.thumb")).toBeVisible(); // a card is known by its picture
  await found.click();
  await expect(dialog(page).getByRole("img", { name: "The card in the catalog" })).toBeVisible();
  await dialog(page).getByRole("combobox", { name: "Printing" }).click();
  await page.getByRole("option").first().click();
  await dialog(page).getByRole("button", { name: /^It is / }).click();
  await expect(asks(page, "Is it a 1st Edition?")).toBeFocused();
  await dialog(page).getByRole("button", { name: /^Unlimited/ }).click();
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
  await expect(page.getByRole("dialog", { name: "Gilded Dragon 7", exact: true })).toBeVisible();
});

test("a card named by hand that is the same as the one beside it is asked about once more", async ({ page }) => {
  await emptySession(page, "Decide twice");
  await scanned(page, { number: 9, shows: "nothingClear" }, { number: 7, laid: false });
  const [, beside] = await items(page);
  await page.goto("/scan");
  await look(page, 0);
  await dialog(page).getByRole("combobox", { name: "Card", exact: true }).fill("Gilded Dragon 7");
  await page.getByRole("option", { name: "Gilded Dragon 7", exact: true }).click();
  await dialog(page).getByRole("combobox", { name: "Printing" }).click();
  await page.getByRole("option", { name: new RegExp(`${String(beside!.set_code)}.*${String(beside!.rarity)}`) }).first().click();
  await dialog(page).getByRole("button", { name: /^It is / }).click();
  await dialog(page).getByRole("button", { name: /^Unlimited/ }).click();
  await expect(asks(page, "The card after it is the same. One more copy?")).toBeVisible();
  await expect(dialog(page).getByText("Scanned after")).toBeVisible();
  await expect(dialog(page).locator(".review-words").getByRole("button")).toHaveCount(2);
  await expectAccessible(page, ".dialog");
  expect(await items(page)).toMatchObject([{ state: "needs_review", question: "possible_copy" }, { state: "ready" }]);
  await press(page, "Yes, one more copy", "1");
  await expect(dialog(page).getByText(/^Answered(?! meanwhile).*: /)).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready" }, { state: "ready" }]);
});

test("a card scanned meanwhile does not change the window; an answer on another device does", async ({ page }) => {
  await emptySession(page, "Decide elsewhere");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await expect(asks(page, "Which rarity is it?")).toBeVisible();
  const second = await page.context().newPage();
  await fakeCamera(second);
  await scanned(second, { number: 61 });
  await second.close();
  await expect(recent(page)).toHaveCount(2);
  await expect(asks(page, "Which rarity is it?")).toBeVisible();
  const [open] = await items(page);
  const { choices: possible } = (await (await page.request.get(`/api/v1/review/items/${open!.id}`)).json()) as { choices: { id: string }[] };
  await change(page, "POST", `/review/items/${open!.id}/resolve`, { choice_id: possible[0]!.id, revision: open!.revision });
  await expect(dialog(page).getByText(/^Answered meanwhile: /)).toBeVisible();
  await expect(dialog(page).getByRole("button", { name: "Undo" })).toHaveCount(0);
});

test("Next card leaves this one open, Discard of the last one closes the window", async ({ page }) => {
  await emptySession(page, "Decide next");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 9, shows: "editionUnclear" });
  await page.goto("/scan");
  await look(page, 0);
  await expect(asks(page, "Which rarity is it?")).toBeVisible();
  await dialog(page).getByRole("button", { name: /^Next card/ }).click();
  await expect(asks(page, "Is it a 1st Edition?")).toBeVisible();
  await dialog(page).getByRole("button", { name: /^Discard/ }).click();
  await expect(asks(page, "Which rarity is it?")).toBeVisible(); // it still waits
  await expect(dialog(page).getByRole("button", { name: /^Next card/ })).toBeDisabled();
  await dialog(page).getByRole("button", { name: /^Discard/ }).click();
  await expect(dialog(page)).toHaveCount(0);
  expect(await items(page)).toHaveLength(0);
});

test("Open in Review leads to this card, and back to the scan page", async ({ page }) => {
  await emptySession(page, "Decide more");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 9, shows: "editionUnclear" });
  await page.goto("/scan");
  await look(page, 1);
  await dialog(page).getByRole("link", { name: "Open in Review" }).click();
  await expect(page).toHaveURL(/\/review\?card=/);
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/scan$/);
  await expect(recent(page)).toHaveCount(2);
});

test("the place in a binder has two named numbers, and nothing is asked without a binder", async ({ page }) => {
  await emptySession(page, "Decide place", ["Moss Binder"]);
  await scanned(page, { number: 60 });
  await page.goto("/scan");
  await look(page, 0);
  const place = dialog(page).getByRole("group", { name: "Place in the binder, optional" });
  await expect(dialog(page).getByRole("combobox", { name: "Storage" })).toBeVisible();
  await expect(place).toHaveCount(0);
  await dialog(page).getByRole("combobox", { name: "Storage" }).selectOption("Moss Binder");
  await place.getByRole("textbox", { name: "Page" }).fill("3");
  await dialog(page).getByRole("button", { name: "Change", exact: true }).click();
  await expect(place.getByText("Enter the slot too")).toBeVisible();
  await place.getByRole("textbox", { name: "Slot" }).fill("5");
  await dialog(page).getByRole("button", { name: "Change", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
  expect(await items(page)).toMatchObject([{ storage: "Moss Binder", position: "P3-S5" }]);
  await look(page, 0);
  await expect(place.getByRole("textbox", { name: "Page" })).toHaveValue("3");
  await dialog(page).getByRole("combobox", { name: "Storage" }).selectOption("");
  await expect(place).toHaveCount(0);
  await dialog(page).getByRole("button", { name: "Change", exact: true }).click();
  await expect(dialog(page)).toHaveCount(0);
  expect(await items(page)).toMatchObject([{ storage: null, position: null }]);
});

/** The window with a question, and then a second picture on which everything is clear. The window still shows the question. */
async function readTwice(page: Page, name: string): Promise<void> {
  await emptySession(page, name);
  const placement = `later.${Date.now()}`;
  await scanned(page, { number: 8, shows: "editionUnclear", placement });
  await page.goto("/scan");
  await look(page, 0);
  await expect(asks(page, "Is it a 1st Edition?")).toBeVisible();
  await dialog(page).evaluate((window) => Promise.all(window.getAnimations().map(({ finished }) => finished))); // it has come to rest
  const answer = dialog(page).locator(".review-words").getByRole("button", { name: /^Unlimited/ });
  const place = await answer.boundingBox();
  const other = await page.context().newPage(); // only draws and sends the picture
  await fakeCamera(other);
  await scanned(other, { number: 8, placement });
  await other.close();
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["ready"]);
  await expect(dialog(page).getByText("There is a better reading")).toBeVisible();
  expect(await answer.boundingBox()).toEqual(place);
}

test("a later reading of the scanner waits until it is asked for", async ({ page }) => {
  await readTwice(page, "Decide later reading");
  await expectAccessible(page, ".dialog");
  await dialog(page).getByRole("button", { name: "Show it" }).click();
  await expect(dialog(page).getByText(/^Read once more: /)).toBeVisible();
  await expect(asks(page, "Is it a 1st Edition?")).toHaveCount(0);
});

test("an answer counts more than a reading that came meanwhile", async ({ page }) => {
  await readTwice(page, "Decide against a reading");
  await dialog(page).locator(".review-words").getByRole("button", { name: /^1st Edition/ }).click();
  await expect(dialog(page).getByText(/^Answered.*1st Edition$/)).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", first_edition: true }]);
  await dialog(page).getByRole("button", { name: /^Undo/ }).click(); // a step of a person, so it is shown at once
  await expect(dialog(page).getByText("There is a better reading")).toHaveCount(0);
  await expect(dialog(page).getByText(/^Answered/)).toHaveCount(0);
  await expect.poll(async () => (await items(page)).map(({ first_edition: first }) => first)).toEqual([false]); // as it was read last
});
