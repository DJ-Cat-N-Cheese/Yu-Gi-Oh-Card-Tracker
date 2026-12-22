import type { Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone } from "../app/helpers";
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
  if (isPhone(page)) await choices(page).first().getByRole("button").click();
  else await page.keyboard.press("1");
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await expect(waiting(page)).toHaveCount(1);
  expect((await items(page)).map(({ state }) => state)).toEqual(["ready", "needs_review"]);
  await undo(page).click();
  await expect(waiting(page)).toHaveCount(2);
  expect((await items(page)).map(({ state }) => state)).toEqual(["needs_review", "needs_review"]);
});

test("edition: two words, none preselected, and at the end the way to save", async ({ page }) => {
  await emptySession(page, "Edition");
  await scanned(page, { number: 8, shows: "editionUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: "1st Edition" }).click();
  await expect(page.getByRole("heading", { name: "Nothing to review" })).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "ready", first_edition: true }]);
  await page.getByRole("link", { name: "Look at 1 card and save" }).click();
  await expect(page.getByRole("button", { name: "Save 1 card" })).toBeVisible();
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
  await expect(page.getByText("Say whether it is a 1st Edition.")).toBeVisible();
  expect(await items(page)).toMatchObject([{ state: "needs_review" }]);
  await expectAccessible(page);
  await page.getByLabel("Edition").selectOption({ label: "Unlimited" });
  await use.click();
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
  await choices(page).first().getByRole("button").click();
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
  await undo(page).click();
  await expect(waiting(page)).toHaveCount(1);
});

test("a skipped card waits on its own list", async ({ page }) => {
  await emptySession(page, "Skip");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 4, shows: "rarityUnclear" });
  await page.goto("/review");
  await page.getByRole("button", { name: /^Skip( S)?$/ }).click();
  await expect(waiting(page)).toHaveCount(1);
  await page.getByRole("button", { name: "Skipped 1" }).click();
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await page.getByRole("button", { name: "Unlimited" }).click();
  await expect(page.getByRole("heading", { name: "No card is skipped" })).toBeVisible();
  await page.getByRole("button", { name: "Back to the questions" }).click();
  await expect(waiting(page)).toHaveCount(1);
});
