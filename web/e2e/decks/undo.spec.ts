import { expect, type Page } from "@playwright/test";

import { change, isPhone, openSignedIn } from "../app/helpers";
import { choose, openDeck, ownDecks, savedDeck } from "./decks";
import { test } from "../quiet";

declare const Buffer: { from: (text: string) => never }; // no Node types are installed

const card = (page: Page, number: number) => page.getByRole("list", { name: "Main Deck", exact: true }).getByRole("button", { name: new RegExp(` ${number}, \\d+ cop`) });
const saved = (page: Page) => expect(page.getByText("Saved", { exact: true })).toBeVisible();
const press = async (page: Page, number: number, key: "+" | "-") => {
  await card(page, number).focus();
  await page.keyboard.press(key);
};
const undoOf = (page: Page, text: string | RegExp) => page.locator(".message, .toast, [role=status], li").filter({ hasText: text }).getByRole("button", { name: "Undo", exact: true }).last();
const menu = async (page: Page, item: string) => {
  await page.locator(".page-head").getByRole("button", { name: "More" }).click();
  await page.getByRole("menuitem", { name: item, exact: true }).click();
};

test("two devices change one deck at the same moment: both cards stay", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1003, 1004]);
  const second = await page.context().newPage();
  await second.goto(page.url());
  await expect(card(second, 4)).toBeVisible();
  for (const one of [page, second]) await one.routeWebSocket("**/api/v1/live", () => undefined);
  await Promise.all([press(page, 2, "+"), press(second, 3, "+")]);
  await expect.poll(async () => (await Promise.all([page, second].map((one) => one.getByText("Also changed on another device").count()))).some((count) => count > 0)).toBe(true);
  await Promise.all([saved(page), saved(second)]);
  expect((await savedDeck(page, folder, "Lantern")).main.toSorted()).toEqual([1002, 1002, 1003, 1003, 1004]);
});

test("a change that does not fit any more asks, and nothing is lost", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1003, 1004]);
  let first = false;
  // The other device takes the card out in the moment before this one does.
  await page.route("**/api/v1/decks/Lantern.ydk?**", async (route) => {
    if (route.request().method() !== "PUT") return route.fallback();
    if (first) return route.fallback();
    first = true;
    await change(page, "PUT", `/decks/Lantern.ydk?folder=${encodeURIComponent(folder)}`, { main: [1003, 1004], extra: [], side: [] });
    return route.fallback();
  });
  await press(page, 2, "-");
  await page.getByRole("button", { name: "Take theirs" }).click();
  await saved(page);
  expect(await savedDeck(page, folder, "Lantern")).toEqual({ main: [1003, 1004], extra: [], side: [] });
});

test("a change of an earlier visit is undone after the page was loaded again", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1003]);
  await press(page, 3, "+");
  await saved(page);
  await expect.poll(async () => (await savedDeck(page, folder, "Lantern")).main).toEqual([1002, 1003, 1003]);
  await page.reload();
  await page.locator(".page-head").getByRole("button", { name: "Undo", exact: true }).click();
  await expect(card(page, 3)).toHaveAccessibleName(/1 copy/);
  await expect.poll(async () => (await savedDeck(page, folder, "Lantern")).main).toEqual([1002, 1003]);
});

test("a rename and a move are undone, and the open page goes along", async ({ page }) => {
  await openDeck(page, "Lantern", [1002]);
  await menu(page, "Rename");
  await page.getByRole("dialog").getByLabel("Name").fill("Harbour");
  await page.getByRole("dialog").getByRole("button", { name: "Rename" }).click();
  await expect(page).toHaveURL(/\/Harbour$/);
  await undoOf(page, "Renamed to Harbour").click();
  await expect(page).toHaveURL(/\/Lantern$/);
  await expect(page.getByRole("heading", { level: 1, name: "Lantern" })).toBeVisible();
  await expect(card(page, 2)).toBeVisible();
});

test("an import that replaces a deck gives the old one back", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"], [1002, 1003]);
  await openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}`);
  if (isPhone(page)) {
    await page.locator(".decks-top").getByRole("button", { name: "More" }).click();
    await page.getByRole("menuitem", { name: "Import a file" }).click();
  } else await page.getByRole("button", { name: "Import", exact: true }).click();
  await page.getByRole("dialog").locator("input[type=file]").setInputFiles({ name: "Lantern.ydk", mimeType: "text/plain", buffer: Buffer.from("#main\n1009\n#extra\n!side\n") });
  await choose(page.getByRole("dialog").getByRole("radio", { name: "Replace" }));
  await page.getByRole("dialog").getByRole("button", { name: "Import", exact: true }).click();
  await expect(page.getByText("Lantern replaced").last()).toBeVisible();
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1009]);
  await undoOf(page, "Lantern replaced").click();
  await expect(card(page, 3)).toBeVisible();
  expect(await savedDeck(page, folder, "Lantern")).toEqual({ main: [1002, 1003], extra: [], side: [1005] });
});

test("a folder that was deleted without its decks comes back with them", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"], [1002]);
  await openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}`);
  await page.getByRole("button", { name: `Folder ${folder}` }).click();
  await page.getByRole("menuitem", { name: "Delete folder" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete folder" }).click();
  await undoOf(page, `${folder} deleted`).click();
  await expect(page.locator(".toast-text", { hasText: /^Undone: / })).toBeVisible();
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1002]);
  await expect(page.getByRole("button", { name: new RegExp(`^${folder} 1`) })).toBeVisible();
});

test("the new name of an open folder is undone, and the page shows it under the old one", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"], [1002]);
  await openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}`);
  await page.getByRole("button", { name: `Folder ${folder}` }).click();
  await page.getByRole("menuitem", { name: "Change folder" }).click();
  await page.getByRole("dialog").getByLabel("Name").fill(`${folder} new`);
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("button", { name: `Folder ${folder} new` })).toBeVisible();
  await undoOf(page, `is now ${folder} new`).click();
  await expect(page.getByRole("button", { name: `Folder ${folder}`, exact: true })).toBeVisible();
  await expect(page.getByRole("list", { name: "Decks", exact: true }).getByRole("link", { name: "Lantern" }).first()).toBeVisible();
});

test("Ctrl+Z brings back a deck that was deleted from its editor", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002]);
  await menu(page, "Delete");
  await expect(page).toHaveURL(/\/decks$/);
  await page.keyboard.press("ControlOrMeta+z");
  await expect(page.getByText("Undone", { exact: true })).toBeVisible();
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1002]);
});

test("without a connection nothing is said to be added, and Try again saves it once", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1024, 1002]);
  const sent: string[] = [];
  page.on("request", (request) => request.method() === "PUT" && sent.push(request.url()));
  await expect(card(page, 24)).toBeVisible();
  await page.context().setOffline(true);
  await press(page, 24, "+");
  await expect(page.getByRole("button", { name: "Try again" }).first()).toBeVisible();
  await expect(card(page, 24)).toHaveAccessibleName(/1 copy/);
  await expect(page.locator(".toast").filter({ hasText: "added" })).toHaveCount(0);
  await page.context().setOffline(false);
  const before = sent.length;
  await expect(async () => {
    const again = page.locator(".decks-notes").getByRole("button", { name: "Try again" });
    if (await again.isVisible()) await again.click();
    await expect(card(page, 24)).toHaveAccessibleName(/2 cop/, { timeout: 1000 });
    await saved(page);
  }).toPass();
  await page.waitForTimeout(1500); // a second save would come by now
  expect((await savedDeck(page, folder, "Lantern")).main.toSorted()).toEqual([1002, 1024, 1024]);
  expect(sent.length - before).toBe(1);
  await expect(page.getByText("on another device")).toHaveCount(0);
});
