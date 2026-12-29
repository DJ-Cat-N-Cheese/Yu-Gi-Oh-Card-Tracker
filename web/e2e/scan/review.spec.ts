import type { Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone } from "../app/helpers";
import { fakeCamera, pictureFile } from "./fakeCamera";
import { emptySession, expect, items, scanned, test } from "./session";

const waiting = (page: Page) => page.getByRole("list", { name: "Waiting cards" }).getByRole("listitem");
const choices = (page: Page) => page.getByRole("list", { name: "What it could be" }).getByRole("listitem");
const undo = (page: Page) => page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Undo", exact: true }).first();

test("an answer makes the card ready and shows the next question; undo brings it back", async ({ page }) => {
  await emptySession(page, "Review");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 8, shows: "editionUnclear" });
  await page.goto("/review");
  await expect(page.getByRole("heading", { name: "Which rarity is it?" })).toBeVisible();
  await expect(waiting(page)).toHaveCount(2);
  await expect(choices(page).first()).toContainText("DS14-EN004");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  if (isPhone(page)) await choices(page).first().locator("b").click({ force: true }); // the words count as well
  else await page.keyboard.press("1");
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeInViewport();
  await expect(waiting(page)).toHaveCount(1);
  await expect(undo(page)).toHaveCSS("opacity", "1");
  await page.waitForTimeout(400); // the message has faded in
  await expectAccessible(page);
  expect((await items(page)).map(({ state }) => state)).toEqual(["ready", "needs_review"]);
  await undo(page).click();
  await expect(waiting(page)).toHaveCount(2);
  expect((await items(page)).map(({ state }) => state)).toEqual(["needs_review", "needs_review"]);
});

const press = async (page: Page, name: string, key: string) => {
  const button = page.locator(".review-words").getByRole("button", { name: new RegExp(`^${name}`) });
  await expect(button).toBeVisible();
  if (isPhone(page)) await button.click();
  else await page.keyboard.press(key);
};

test("edition: asked once, then it is the first answer and one press confirms a card", async ({ page }) => {
  await emptySession(page, "Edition");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 31, shows: "editionUnclear" }, { number: 32, shows: "editionUnclear" }, { number: 9, shows: "editionUnclear" });
  await page.goto("/review");
  await expect(page.getByText("Counts for all cards of this session.")).toBeVisible();
  await press(page, "1st Edition", "1");
  // On two the word was seen, so they are done. On the other one nothing was seen: a pile may be mixed.
  await expect(page.getByText(/1st Edition for all$/).first()).toBeVisible();
  await expect(waiting(page)).toHaveCount(1);
  await expect(page.getByText("Counts for all cards of this session.")).toHaveCount(0);
  await expect(page.locator(".review-words .btn--main")).toHaveText(/^1st Edition/);
  await press(page, "1st Edition", "1");
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect((await items(page)).map(({ state, first_edition: first }) => [state, first])).toEqual(Array.from({ length: 4 }, () => ["ready", true]));
  await scanned(page, { number: 33, shows: "editionUnclear" });
  expect((await items(page)).at(-1)).toMatchObject({ state: "ready", first_edition: true });
  await page.goto("/review");
  await page.getByRole("link", { name: "Look at 5 cards and save" }).click();
  await expect(page.getByRole("button", { name: "Save 5 cards" })).toBeVisible();
});

test("one press confirms rarity and edition together, and says so", async ({ page }) => {
  await emptySession(page, "One press");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 7 }, { number: 7, shows: "sameCardEditionUnclear" });
  await page.goto("/review");
  await press(page, "1st Edition", "1");
  await expect(page.getByText("1st Edition, please check")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Is this one more copy" })).toBeInViewport();
  await expect(page.getByText("1st Edition, please check")).toBeInViewport();
  await expect(page.getByRole("button", { name: "Yes, one more copy" })).toBeInViewport();
  if (isPhone(page)) {
    const message = await page.getByRole("dialog").filter({ hasText: "Undo" }).first().boundingBox();
    const yes = await page.getByRole("button", { name: "Yes, one more copy" }).boundingBox();
    expect(message!.y + message!.height).toBeLessThanOrEqual(yes!.y); // a message never covers a decision
  }
  await expectAccessible(page);
  await page.getByRole("button", { name: "Yes, one more copy" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ first_edition: true }, { state: "ready" }, { state: "ready", first_edition: true }]);
});

test("Unlimited for all settles every card on which nothing says 1st Edition", async ({ page }) => {
  await emptySession(page, "Unlimited");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 9, shows: "editionUnclear" }, { number: 31, shows: "editionUnclear" });
  await page.goto("/review");
  await press(page, "Unlimited", "2");
  await expect(waiting(page)).toHaveCount(1); // on this one the word was seen
  expect((await items(page)).map(({ state, first_edition: first }) => [state, first])).toEqual([["ready", false], ["ready", false], ["needs_review", null]]);
});

test("a mixed pile: the edition is asked for each card", async ({ page }) => {
  await emptySession(page, "Mixed");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 9, shows: "editionUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "Only this card" }).click();
  await expect(page.getByText("Counts only for this card.")).toBeVisible();
  await page.getByRole("button", { name: "1st Edition" }).click();
  await expect(waiting(page)).toHaveCount(1);
  await expect(page.locator(".review-words .btn--main")).toHaveCount(0);
  await page.getByRole("button", { name: "Unlimited" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect((await items(page)).map(({ first_edition: first }) => first)).toEqual([true, false]);
});

test("a card nobody could name is found by hand; what is still open is asked", async ({ page }) => {
  await emptySession(page, "By hand");
  await scanned(page, { number: 9, shows: "nothingClear" });
  await page.goto("/review");
  await expect(page.getByRole("heading", { name: "Which card is this?" })).toBeVisible();
  const field = page.getByRole("combobox", { name: "Card", exact: true });
  await field.evaluate((element) => element.scrollIntoView({ block: "center" }));
  await field.fill("Gilded Dragon 7");
  await page.getByRole("option", { name: "Gilded Dragon 7", exact: true }).click();
  await page.getByRole("combobox", { name: "Printing" }).click();
  await page.getByRole("option").first().click();
  const use = page.getByRole("button", { name: /^It is / });
  await use.click();
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeFocused();
  expect(await items(page)).toMatchObject([{ state: "needs_review" }]);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Unlimited" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  // The language follows from the region of the chosen set code, and is marked so.
  expect(await items(page)).toMatchObject([{ state: "ready", name: "Gilded Dragon 7", language: "EN", derived: ["language"], first_edition: false }]);
});

test("the same card again: no counts nothing, and can be taken back", async ({ page }) => {
  await emptySession(page, "Same");
  await scanned(page, { number: 7 }, { number: 7, shows: "sameCard" });
  await page.goto("/review");
  await expect(page.getByText("Scanned before")).toBeVisible();
  await page.getByRole("button", { name: "No, the same card" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toHaveLength(1);
  await undo(page).click();
  await page.getByRole("button", { name: "Yes, one more copy" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect((await items(page)).map(({ state }) => state)).toEqual(["ready", "ready"]);
});

test("the same card again with an open edition: first whether it counts, then the edition", async ({ page }) => {
  await emptySession(page, "Same open");
  await scanned(page, { number: 7 }, { number: 7, shows: "sameCardEditionUnclear" });
  await page.goto("/review");
  await expect(page.getByRole("button", { name: "Unlimited" })).toHaveCount(0);
  await page.getByRole("button", { name: "Yes, one more copy" }).click();
  const unlimited = page.getByRole("button", { name: "Unlimited" });
  await unlimited.click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready" }, { state: "ready", first_edition: false }]);
});

test("a card said to be German keeps its language when its printing is chosen", async ({ page }) => {
  await emptySession(page, "Language");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/review");
  await expect(choices(page).first()).toContainText("-EN004");
  await page.getByRole("button", { name: "Change" }).click();
  await page.getByLabel("Language", { exact: true }).selectOption({ label: "German" });
  await expectNoSidewaysScroll(page);
  await expect(choices(page).first()).toContainText("-DE004"); // as it is printed on the card
  await expectAccessible(page);
  await choices(page).first().getByRole("button").last().click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", language: "DE", set_code: expect.stringContaining("-DE004") as unknown }]);
});

test("a set code typed by hand keeps the language of the card, and says so", async ({ page }) => {
  await emptySession(page, "By hand");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "None of these" }).click();
  await page.getByRole("switch", { name: "The catalog does not have this printing" }).click();
  const [read] = await items(page);
  await page.getByLabel("Set code").fill((read!.set_code as string).replace("-EN", "-")); // the catalog has it only with letters
  await page.getByLabel("Set code").blur();
  await expect(page.getByText(`Language stays English: ${read!.set_code}.`)).toBeVisible();
  await page.getByLabel("Set code").fill("ZZ99-DE004");
  await page.getByLabel("Set code").blur();
  await page.getByLabel("Rarity", { exact: true }).selectOption({ label: "Common" });
  await expect(page.getByText("Language stays English: ZZ99-EN004.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Change to German" })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await page.getByRole("button", { name: "Use this printing" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", language: "EN", set_code: "ZZ99-EN004" }]);
});

for (const says of [false, true]) {
  test(`a code typed without letters is ${says ? "stored so if the card has none" : "the printing the catalog has with them"}`, async ({ page }) => {
    await emptySession(page, "Without letters");
    await scanned(page, { number: 4, shows: "rarityUnclear" });
    const [read] = await items(page);
    const bare = (read!.set_code as string).replace("-EN", "-");
    await page.goto("/review");
    await page.getByRole("button", { name: "None of these" }).click();
    await page.getByRole("switch", { name: "The catalog does not have this printing" }).click();
    await page.getByLabel("Set code").fill(bare);
    await page.getByLabel("Set code").blur();
    await page.getByLabel("Rarity", { exact: true }).selectOption({ label: "Secret Rare" });
    if (says) await page.getByLabel(`The card says ${bare}, without letters`).check();
    await page.getByRole("button", { name: "Use this printing" }).click();
    await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
    expect(await items(page)).toMatchObject([{ state: "ready", language: "EN", set_code: says ? bare : read!.set_code, new_printing: says }]);
  });
}

test("an answer to a card that changed meanwhile does nothing", async ({ page }) => {
  await emptySession(page, "Meanwhile");
  await scanned(page, { number: 8, shows: "editionUnclear" });
  await page.route("**/resolve", async (route) => {
    const [item] = await items(page);
    await change(page, "PATCH", `/scan/items/${item!.id}`, { revision: item!.revision, condition: "Good" });
    await route.fallback();
  }, { times: 1 });
  await page.goto("/review");
  await page.getByRole("button", { name: "Unlimited" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Not saved." })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "needs_review", condition: "Good" }]);
  await page.getByRole("button", { name: "Unlimited" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", condition: "Good", first_edition: false }]);
});

test("an answer whose reply was lost is given once", async ({ page }) => {
  await emptySession(page, "Lost answer");
  await scanned(page, { number: 8, shows: "editionUnclear" });
  let sent = 0;
  await page.route("**/resolve", async (route) => {
    if (sent++ > 0) return route.fallback();
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.goto("/review");
  await page.getByRole("button", { name: "Unlimited" }).click();
  await expect.poll(async () => (await items(page))[0]?.["state"]).toBe("ready");
  expect(await items(page)).toHaveLength(1);
});

test("equal cards get one answer, others are selected and discarded together", async ({ page }) => {
  await emptySession(page, "Several");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 4, shows: "rarityUnclear" }, { number: 8, shows: "editionUnclear" }, { number: 9, shows: "editionUnclear" }, { number: 7, shows: "nothingClear" });
  await page.goto("/review");
  await page.getByText("The same answer for all 2 of this card").click();
  await choices(page).first().getByRole("button").last().click();
  await expect(waiting(page)).toHaveCount(3);
  await page.getByRole("button", { name: "Select several" }).click();
  await waiting(page).nth(0).getByRole("checkbox").check();
  await waiting(page).nth(1).getByRole("checkbox").check();
  await page.getByRole("button", { name: "Answer together" }).click();
  const dialog = page.getByRole("dialog", { name: "Answer 2 cards" });
  await dialog.getByRole("button", { name: "Answer 2 cards" }).click();
  await expect(dialog.getByText("Choose one")).toBeVisible();
  await dialog.getByLabel("Edition").selectOption({ label: "Unlimited" });
  await dialog.getByRole("button", { name: "Answer 2 cards" }).click();
  await expect(waiting(page)).toHaveCount(1);
  expect((await items(page)).map(({ state }) => state)).toEqual(["ready", "ready", "ready", "ready", "needs_review"]);
  await waiting(page).nth(0).getByRole("checkbox").check();
  await page.getByRole("group", { name: "Selection" }).getByRole("button", { name: "Discard" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  // Its own message, which can come a moment later; the one about the two cards still stands there.
  await page.locator(".toast").filter({ hasText: "discarded" }).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(waiting(page)).toHaveCount(1);
});

test("Next card leaves a question open, after the last one comes the first; an old link to the skipped ones shows all", async ({ page }) => {
  await emptySession(page, "Next");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 4, shows: "rarityUnclear" });
  await page.goto("/review?skipped=1");
  await expect(waiting(page)).toHaveCount(2);
  await expect(page.getByRole("button", { name: /Skip/ })).toHaveCount(0);
  const next = page.getByRole("button", { name: /^Next card/ });
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await next.click();
  await expect(page.getByRole("heading", { name: "Which rarity is it?" })).toBeVisible();
  await next.click();
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await expect(waiting(page)).toHaveCount(2);
  await page.getByRole("button", { name: /^Discard/ }).click();
  await expect(waiting(page)).toHaveCount(1);
  await expect(next).toBeDisabled();
});

test("Undo in Review takes back the answer, not the card another device scanned since; one press is one step", async ({ page }) => {
  await emptySession(page, "Own step");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 9, shows: "editionUnclear" });
  await page.goto("/review");
  await page.locator(".review-words").getByRole("button", { name: /^Unlimited/ }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  const frame = await pictureFile(page, 70);
  await page.request.post("/api/v1/scan/captures", { headers: { "X-OpenYuGi-Client": "web" }, multipart: { frame, meta: JSON.stringify({ capture_id: `phone-${Date.now()}`, device_id: "phone", placement: `p${Date.now()}.1`, trigger: "file" }) } });
  await expect.poll(async () => (await items(page)).length).toBe(3);
  await page.locator(".review-top").getByRole("button", { name: /^Undo/ }).click();
  await expect(waiting(page)).toHaveCount(2);
  expect((await items(page)).map(({ state }) => state)).toEqual(["needs_review", "needs_review", "ready"]);
  await expect(page.getByText("Counts for all cards of this session.")).toBeVisible();
});

test("a printing the catalog lacks: the set code is written as on the card", async ({ page }) => {
  await emptySession(page, "Lacks");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "None of these" }).click();
  await page.getByRole("switch", { name: "The catalog does not have this printing" }).check();
  const code = page.getByLabel("Set code");
  await code.fill("ds99 en007");
  await expect(page.getByText("= DS99-EN007")).toBeVisible();
  await page.getByLabel("Rarity").last().selectOption({ index: 1 });
  await page.getByRole("button", { name: "Use this printing" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", set_code: "DS99-EN007" }]);
});

test("keys: arrows move, Enter takes what is put first, Delete discards; copies are only offered for one card", async ({ page }) => {
  test.skip(isPhone(page), "keys");
  await emptySession(page, "More keys");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 4, shows: "rarityUnclear" }, { number: 31, shows: "editionUnclear" });
  // The choices of the last card come late: the keys do not wait for them.
  const last = (await items(page)).at(-1)!.id;
  await page.route(`**/review/items/${last}`, async (route) => {
    await new Promise((done) => { setTimeout(done, 3000); });
    await route.fallback();
  });
  await page.goto("/review");
  await page.getByRole("button", { name: "Change", exact: true }).click();
  await expect(page.getByRole("textbox", { name: "Copies" })).toBeVisible();
  await page.getByRole("checkbox", { name: "The same answer for all 2 of this card" }).check();
  await expect(page.getByRole("textbox", { name: "Copies" })).toHaveCount(0);
  await page.locator("h1").click();
  await page.keyboard.press("Enter"); // nothing is put first: nothing happens
  expect((await items(page)).filter(({ state }) => state === "ready")).toHaveLength(0);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await page.keyboard.press("Delete");
  await expect(waiting(page)).toHaveCount(2);
  await undo(page).click();
  await expect(waiting(page)).toHaveCount(3);
  await page.locator(".review-top").getByRole("button", { name: "Review", exact: true }).click();
  await page.getByRole("menuitem", { name: "Latest scan" }).click();
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
});

test("the set code could not be read: the likely printings come first, beside the enlarged line; nothing is chosen", async ({ page }) => {
  await emptySession(page, "Likely");
  await scanned(page, { number: 51, shows: "rarityUnclear" });
  await page.goto("/review");
  await expect(choices(page)).toHaveCount(2);
  await expect(page.getByRole("img", { name: "Where the set code is printed" })).toBeVisible();
  await expect(page.locator(".review-choices .btn--main")).toHaveCount(0);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("button", { name: /^All printings/ }).click();
  await expect(choices(page)).toHaveCount(3);
  await choices(page).first().getByRole("button").last().click();
  await expect(page.getByRole("img", { name: "Where the edition is printed" })).toBeVisible();
  await expect(page.locator(".review-words .btn--main")).toHaveCount(0);
  await page.locator(".review-words").getByRole("button", { name: /^Unlimited/ }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", variant_id: "v51-1", first_edition: false }]);
});

test("a whole answer of the scanner is confirmed with one press; another printing asks for the rest", async ({ page }) => {
  await emptySession(page, "Whole");
  await scanned(page, { number: 61, shows: "rarityUnclear" }, { number: 62, shows: "rarityUnclear" });
  await page.goto("/review");
  await expect(page.getByText("Unlimited, please check")).toBeVisible();
  await expectAccessible(page);
  if (isPhone(page)) await choices(page).first().getByRole("button").last().click();
  else await page.keyboard.press("Enter");
  await expect(waiting(page)).toHaveCount(1);
  expect((await items(page))[0]).toMatchObject({ state: "ready", variant_id: "v61-1", language: "EN", first_edition: false });
  await choices(page).nth(1).getByRole("button").last().click();
  await expect(page.locator(".review-words")).toBeVisible(); // the edition belonged to the other printing
  expect((await items(page))[1]).toMatchObject({ state: "needs_review" });
});

test("equal cards are answered together, or one of them alone", async ({ page }) => {
  await emptySession(page, "Groups");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 4, shows: "rarityUnclear" }, { number: 4, shows: "rarityUnclear" }, { number: 5, shows: "rarityUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "Equal cards 1" }).click();
  await expect(page).toHaveURL(/groups=1/);
  await expect(page.getByRole("button", { name: "Equal cards 1" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "All 4" })).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button", { name: "All 4" }).click();
  await expect(page).not.toHaveURL(/groups/);
  await expect(page.getByRole("button", { name: "All 4" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Equal cards 1" }).click();
  await expect(page.getByRole("list", { name: "3 cards" }).getByRole("link")).toHaveCount(3);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await choices(page).first().getByRole("button", { name: /^All 3/ }).click();
  await expect.poll(async () => (await items(page)).filter(({ state }) => state === "ready").length).toBe(3);
  await undo(page).click();
  await expect.poll(async () => (await items(page)).filter(({ state }) => state === "ready").length).toBe(0);
  await page.goto("/review?groups=1");
  await page.getByRole("button", { name: /^Discard all 3/ }).click();
  await expect.poll(async () => (await items(page)).length).toBe(1);
  await undo(page).click();
  await expect.poll(async () => (await items(page)).length).toBe(4);
});

test("one more copy counts at once; what is open about it stays a question, also after a reload", async ({ page }) => {
  await emptySession(page, "Copy first");
  await scanned(page, { number: 7 }, { number: 7, shows: "sameCardEditionUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "Yes, one more copy" }).click();
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready" }, { state: "needs_review", question: "edition" }]);
});

test("Undo takes one more copy back, also after the scanner has answered", async ({ page }) => {
  await emptySession(page, "Copy back");
  for (const shows of ["sameCardEditionUnclear", "sameCard"] as const) {
    await scanned(page, { number: 7 }, { number: 7, shows });
    await page.goto("/review");
    await page.getByRole("button", { name: "Yes, one more copy" }).click();
    const asked = async () => (await items(page)).map(({ state, question }) => (state === "needs_review" ? question : state));
    await expect.poll(async () => (await asked()).at(-1)).toBe(shows === "sameCard" ? "ready" : "edition");
    await page.waitForTimeout(500); // the scanner's own answer comes after that of the server
    await undo(page).click();
    await expect.poll(async () => (await asked()).at(-1)).toBe("possible_copy");
    await expect(page.getByRole("button", { name: "Yes, one more copy" })).toBeVisible();
    await emptySession(page, "Copy back");
  }
});

test("a card nobody could name is scanned again: the bad picture goes, Undo brings it back", async ({ page }) => {
  await emptySession(page, "Again");
  await scanned(page, { number: 9, shows: "nothingClear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "Scan it again" }).click();
  await expect(page).toHaveURL(/\/scan$/);
  expect(await items(page)).toHaveLength(0);
  await undo(page).click();
  await expect.poll(async () => (await items(page)).length).toBe(1);
});

test("Home names the cards that wait, and hears of each answer given elsewhere", async ({ page }) => {
  await emptySession(page, "Home waits");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 8, shows: "editionUnclear" });
  await page.goto("/");
  const waits = page.locator("main").getByRole("region", { name: "Waiting for you" });
  await expect(waits.getByRole("link", { name: "2 scans to check" })).toBeVisible();
  const remove = async () => {
    const [{ id, revision } = { id: "", revision: 0 }] = await items(page);
    await change(page, "POST", "/scan/items/batch", { action: "remove", items: [{ id, revision }] });
  };
  await remove();
  await expect(waits.getByRole("link", { name: "1 scan to check" })).toBeVisible();
  await remove();
  await expect(waits.getByRole("link", { name: /to check/ })).toHaveCount(0);
});

test("cards that come while a question is shown leave it where it is, and stand below the others", async ({ page, context }) => {
  await emptySession(page, "Newcomers");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 8, shows: "editionUnclear" });
  const [oldest] = await items(page);
  await change(page, "POST", `/review/items/${oldest!.id}/discard`, { revision: oldest!.revision });
  await page.goto("/review");
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await expect(page.locator(".review-words").getByRole("button").first()).toBeVisible();
  // Only what is in view can be seen to move. The field for another card stands below it, and on this Mac Chromium
  // gives its button a place a moment after the rest of the question.
  const places = () => page.locator(".review-one button, .review-top button").evaluateAll((all) => all
    .map((one) => ({ one, box: one.getBoundingClientRect() }))
    .filter(({ box }) => box.width > 0 && box.top < innerHeight)
    .map(({ one, box }) => [one.textContent, Math.round(box.x), Math.round(box.y)]));
  const before = await places();
  expect(before.length).toBeGreaterThan(3);
  await change(page, "POST", `/review/items/${oldest!.id}/reopen`, undefined);
  await expect(waiting(page)).toHaveCount(2);
  await expect(waiting(page).last()).toContainText("Which rarity", { ignoreCase: true });
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  const other = await context.newPage();
  await fakeCamera(other);
  await scanned(other, ...[12, 16, 20, 24, 28, 32].map((number) => ({ number, shows: "rarityUnclear" as const }))); // enough for a search
  await other.close();
  await expect(waiting(page)).toHaveCount(8);
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  expect(await places()).toEqual(before);
});

test("a waiting card whose photo is gone shows the sign for no picture, on the page and in the window", async ({ page }) => {
  await emptySession(page, "Gone photo");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  const [item] = await items(page) as unknown as { frame_url: string }[];
  await page.route((url) => url.pathname === new URL(item!.frame_url, page.url()).pathname, (route) => route.fulfill({ status: 404, json: { detail: "No picture" } }));
  await page.goto("/review");
  await expect(page.getByText("No picture of this card")).toBeVisible();
  await expect(page.locator(".review-own .review-none").first()).toBeVisible();
  await expect(page.getByRole("img", { name: "Your card, as it was scanned" })).toHaveCount(0);
  await expectAccessible(page);
  await page.goto("/scan");
  await page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem").first().click({ position: { x: 90, y: 20 } });
  await expect(page.locator(".review-look figure").first().locator(".review-none")).toBeVisible();
});

const wrongCopies = async (page: Page) => {
  await page.getByRole("button", { name: "Change", exact: true }).click();
  await page.getByRole("textbox", { name: "Copies" }).fill("1,5");
};
const refused = async (page: Page) => {
  await expect(page.getByText("Enter a whole number from 1 to 100")).toBeInViewport();
  expect((await items(page)).map(({ state }) => state)).toEqual(["needs_review"]);
};

test("a word over a wrong number of copies saves nothing and says why", async ({ page }) => {
  await emptySession(page, "Wrong word");
  await scanned(page, { number: 8, shows: "editionUnclear" });
  await page.goto("/review");
  await wrongCopies(page);
  await page.locator(".review-words").getByRole("button", { name: /^1st Edition/ }).click();
  await refused(page);
});

test("a printing over a wrong number of copies saves nothing, chosen from the list or by hand", async ({ page }) => {
  await emptySession(page, "Wrong printing");
  await scanned(page, { number: 4, shows: "rarityUnclear" });
  await page.goto("/review");
  await wrongCopies(page);
  await choices(page).first().getByRole("button").last().click();
  await refused(page);
  await page.getByRole("button", { name: "None of these" }).click();
  await page.getByRole("combobox", { name: "Card", exact: true }).fill("Gilded Dragon 7");
  await page.getByRole("option", { name: "Gilded Dragon 7", exact: true }).click();
  await page.getByRole("combobox", { name: "Printing" }).click();
  await page.getByRole("option").first().click();
  await page.getByRole("button", { name: /^It is / }).click();
  await refused(page);
});

// The keys rest while a field is typed in, so the focus leaves it first.
const keyRefused = async (page: Page, key: string) => {
  await page.getByRole("textbox", { name: "Copies" }).blur();
  await page.keyboard.press(key);
  await refused(page);
  await expect(page.getByRole("textbox", { name: "Copies" })).toBeFocused();
};

test("the keys of the answers save nothing over a wrong number of copies", async ({ page }) => {
  test.skip(isPhone(page), "a phone has no keys");
  await emptySession(page, "Wrong keys");
  await scanned(page, { number: 8, shows: "editionUnclear" });
  await page.goto("/review");
  await wrongCopies(page);
  await keyRefused(page, "1");
});

test("the keys of the printings save nothing over a wrong number of copies", async ({ page }) => {
  test.skip(isPhone(page), "a phone has no keys");
  await emptySession(page, "Wrong printing keys");
  await scanned(page, { number: 61, shows: "rarityUnclear" }); // the scanner has a whole answer, so Enter takes it
  await page.goto("/review");
  await wrongCopies(page);
  await keyRefused(page, "1");
  await keyRefused(page, "Enter");
});

test("no, the same card: its key works over a wrong number of copies", async ({ page }) => {
  test.skip(isPhone(page), "a phone has no keys");
  await emptySession(page, "Wrong same");
  await scanned(page, { number: 7 }, { number: 7, shows: "sameCard" });
  await page.goto("/review");
  await wrongCopies(page);
  await page.getByRole("textbox", { name: "Copies" }).blur();
  await page.keyboard.press("2");
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toHaveLength(1);
});
