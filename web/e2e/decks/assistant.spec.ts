import { expect, type Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, openSignedIn } from "../app/helpers";
import { MAIN, openDeck, ownDecks, savedDeck, shot } from "./decks";
import { test } from "../quiet";

const suggest = (page: Page, folder: string, reason: string, changes: object[]) =>
  change(page, "POST", `/decks/Lantern.ydk/suggestions?folder=${encodeURIComponent(folder)}`, { asked: "Make it better going second", suggestions: [{ reason, changes }] });
const waiting = (page: Page) => page.getByRole("list", { name: "Open suggestions" });

test("a suggestion is applied with one step, undone, dismissed and brought back", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", MAIN);
  await suggest(page, folder, "It answers <b>a full board</b>. See https://example.org", [{ card_id: 1030, copies: 1, to_section: "main" }, { card_id: 1001, copies: 1, from_section: "main", to_section: "side" }]);
  await page.goto(`${page.url()}?tab=suggestions`);
  await expect(page.getByRole("tab", { name: "Suggestions 1" })).toBeVisible();
  await expect(waiting(page)).toContainText("<b>a full board</b>");
  await expect(waiting(page).getByRole("link")).toHaveCount(0);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await shot(page, "suggestions", true);
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(page.getByText("Suggestion applied", { exact: true })).toBeVisible();
  const { main, side } = await savedDeck(page, folder, "Lantern");
  expect([main.includes(1030), main.length, side]).toEqual([true, 40, [1005, 1001]]);
  await page.locator(".page-head").getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByRole("button", { name: "Apply", exact: true })).toBeVisible();
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual(MAIN);
  await expect(page.getByText(/elsewhere|on another device/)).toHaveCount(0);

  await expect(page.getByText(/^Undone: /).last()).toBeVisible();
  await page.locator(".page-head").getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.getByRole("button", { name: "Apply", exact: true })).toHaveCount(0);
  await page.getByText("Earlier, 1").click();
  await page.locator(".decks-suggested").getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByRole("button", { name: "Apply", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(waiting(page).getByRole("listitem")).toHaveCount(0);
  const back = page.getByRole("button", { name: "Bring back" });
  if (!(await back.isVisible())) await page.getByText("Earlier, 1").click();
  await back.click();
  await expect(page.getByRole("button", { name: "Apply", exact: true })).toBeVisible();
});

test("a suggestion that was applied on another device is not offered to be tried again", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", MAIN);
  await suggest(page, folder, "More room", [{ card_id: 1002, copies: 1, from_section: "main" }]);
  await page.goto(`${page.url()}?tab=suggestions`);
  await page.route("**/apply?**", async (route) => {
    const sent = route.request();
    await page.request.post(sent.url(), { headers: { "X-OpenYuGi-Client": "web" }, data: sent.postDataJSON() as object }); // the other one is faster
    await route.fallback();
  });
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  await expect(page.getByText("This suggestion was applied already").last()).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
  await expect(page.getByText("Earlier, 1")).toBeVisible();
  expect((await savedDeck(page, folder, "Lantern")).main).toHaveLength(39);
});

test("a suggestion for an older deck says so before it is applied", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", MAIN);
  await suggest(page, folder, "More room", [{ card_id: 1002, copies: 1, from_section: "main" }]);
  await change(page, "PUT", `/decks/Lantern.ydk?folder=${encodeURIComponent(folder)}`, { main: [...MAIN, 1025], extra: [], side: [] });
  await page.goto(`${page.url()}?tab=suggestions`);
  await expect(page.getByText("The deck changed since this was suggested.")).toBeVisible();
  await page.getByRole("button", { name: "Apply anyway" }).click();
  await expect(page.getByText("Suggestion applied", { exact: true })).toBeVisible();
  expect((await savedDeck(page, folder, "Lantern")).main).toHaveLength(40);
});

test("an undo whose answer was lost is known to be done when tried again", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", MAIN);
  await suggest(page, folder, "More room", [{ card_id: 1002, copies: 1, from_section: "main" }]);
  await page.goto(`${page.url()}?tab=suggestions`);
  await page.getByRole("button", { name: "Dismiss" }).click();
  await page.route("**/suggestions/*/undo?**", async (route) => {
    await route.fetch();
    await route.abort();
  }, { times: 1 });
  await page.locator(".toast").filter({ hasText: "Suggestion dismissed" }).getByRole("button", { name: "Undo", exact: true }).click();
  await page.locator(".toast").getByRole("button", { name: "Try again" }).click();
  await expect(page.locator(".toast").filter({ hasText: "Undone: Suggestion dismissed" })).toBeVisible();
});

test("a proposed deck is looked at, created, and undone", async ({ page }) => {
  const folder = await ownDecks(page, ["Harbour"]);
  const name = `Tide ${folder}`;
  await change(page, "POST", "/deck-proposals", { name, asked: "A deck from my cards", reason: "Plays from the hand.", main: MAIN, extra: [], side: [] });
  await openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}`);
  await page.getByRole("button", { name, exact: true }).click();
  const window = page.getByRole("dialog", { name });
  await expect(window.getByRole("listitem")).toHaveCount(20);
  await shot(page, "proposal");
  await window.getByRole("button", { name: "Create the deck" }).click();
  await expect(page.getByText(`${name} created`).last()).toBeVisible();
  expect((await savedDeck(page, folder, name)).main).toEqual(MAIN);
  await page.getByRole("listitem").filter({ hasText: `${name} created` }).or(page.locator("[role=status], .message, .toast").filter({ hasText: `${name} created` })).getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(page.getByRole("button", { name, exact: true })).toBeVisible();
  await page.getByRole("button", { name, exact: true }).click();
  await page.getByRole("dialog", { name }).getByRole("button", { name: "Dismiss" }).click();
  await expect(page.getByRole("button", { name, exact: true })).toHaveCount(0);
  const toast = (text: string) => page.locator(".toast").filter({ hasText: text });
  await toast(`${name} dismissed`).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByRole("button", { name, exact: true })).toBeVisible();
  await toast(`Undone: ${name} dismissed`).getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.getByRole("button", { name, exact: true })).toHaveCount(0);
  const closing = page.locator(".toast").getByRole("button", { name: "Close" }); // on a phone they lie over the page
  await expect(async () => {
    if ((await closing.count()) > 0) await closing.first().click({ timeout: 500 });
    await expect(closing).toHaveCount(0, { timeout: 500 });
  }).toPass();
  await page.getByRole("button", { name: "How to connect" }).click();
  await expect(page.getByRole("dialog", { name: "Connect your assistant" })).toContainText("Read and suggest only");
  await expect(page.getByRole("dialog", { name: "Connect your assistant" })).toContainText("With a “write” key it can change your decks itself.");
  await shot(page, "connect");
});
