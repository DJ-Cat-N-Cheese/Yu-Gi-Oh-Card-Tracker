import { expect, type Page, type Route } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, makeCollection, openSignedIn, ownCollection, type TestCopy } from "../app/helpers";

const WIZARD: TestCopy = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", language: "EN", condition: "Near Mint", first_edition: false };
const RARE: TestCopy = { ...WIZARD, set_code: "DS23-EN024", rarity: "Rare" };
const KNIGHT: TestCopy = { card_id: 1012, set_code: "DS22-DE012", rarity: "Common", language: "DE", condition: "Good", first_edition: true };
const tiles = (page: Page) => page.locator(".wall:not(.wall--measure) .tile");
const tick = (page: Page, code: string) => tiles(page).filter({ hasText: code }).getByRole("checkbox");
const bar = (page: Page) => page.getByRole("group", { name: "Selection" });
const act = (page: Page, name: string) => bar(page).getByRole("button", { name, exact: true }).click();
const dialog = (page: Page, name: string | RegExp) => page.getByRole("dialog", { name });
const search = (page: Page) => page.getByRole("searchbox", { name: "Search", exact: true });
const still = (page: Page) => page.evaluate(() => Promise.all(document.getAnimations().filter((one) => one.effect?.getComputedTiming().iterations !== Infinity).map((one) => one.finished.catch(() => undefined))).then(() => undefined));
interface Stored { cards: { variants: { set_code: string; entries: { language: string; condition: string; first_edition: boolean; storage_location: string | null; quantity: number }[] }[] }[] }
const copiesIn = async (page: Page, file: string) => {
  const { cards } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}`)).json()) as Stored;
  return cards.flatMap(({ variants }) => variants.flatMap(({ set_code, entries }) =>
    entries.map((one) => `${one.quantity} ${set_code} ${one.language} ${one.condition}${one.first_edition ? " 1st" : ""} ${one.storage_location ?? "-"}`))).toSorted();
};
const start = async (page: Page, name: string, more: TestCopy[] = []) => {
  const file = await ownCollection(page, name, [{ ...WIZARD, quantity: 3, storage_location: "Blue" }, RARE, KNIGHT, ...more], ["Blue"]);
  await openSignedIn(page, "/cards");
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menu").getByText("Select several").click();
  return file;
};

test("copies gathered over two searches, one stack only in part, get another language and edition, with one Undo", async ({ page }) => {
  const file = await start(page, "Pick");
  const before = await copiesIn(page, file);
  await search(page).fill("DS18");
  await expect(tiles(page)).toHaveCount(1);
  await tick(page, "DS18-EN024").check();
  await search(page).fill("DS22");
  await expect(tick(page, "DS22-DE012")).toBeVisible();
  await expect(tiles(page)).toHaveCount(1);
  await expect(bar(page)).toContainText("3 copies");
  await expect(bar(page)).toContainText("3 not in this search");
  await tick(page, "DS22-DE012").check();
  await expect(bar(page)).toContainText("4 copies");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);

  await bar(page).getByRole("button", { name: /^4 copies/ }).click();
  const list = dialog(page, "4 copies selected");
  await expect(list.getByRole("region", { name: "Not in this search" }).getByRole("listitem")).toHaveCount(1);
  await list.getByRole("button", { name: "One less" }).click();
  await still(page);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await dialog(page, "3 copies selected").getByRole("button", { name: "Done" }).click();

  await act(page, "Change");
  const form = dialog(page, "Change selected");
  await expect(form).toContainText("2 of them are not in this search");
  for (const field of ["Language", "Condition", "Edition"]) await expect(form.getByLabel(field).locator("option:checked")).toHaveText("Leave as is");
  await expect(form.getByRole("button", { name: "Change 3 copies" })).toBeDisabled();
  await form.getByLabel("Edition").selectOption("1st edition");
  await form.getByLabel("Language").selectOption("German");
  await expect(form).toContainText("1 copy is like this already");
  await expect(form).toContainText("The set code changes with the language: DS18-EN024 becomes DS18-DE024.");
  await still(page);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await form.getByRole("button", { name: "Change 2 copies" }).press("Enter");
  const said = page.locator(".toast", { hasText: "Changed 2 copies to German, 1st edition" });
  await expect(said).toBeVisible();
  await expect(bar(page)).toContainText("Tap cards to select them");
  expect(await copiesIn(page, file)).toEqual(["1 DS18-EN024 EN Near Mint Blue", "1 DS22-DE012 DE Good 1st -", "1 DS23-EN024 EN Near Mint -", "2 DS18-DE024 DE Near Mint 1st Blue"]);
  await said.getByRole("button", { name: "Undo" }).click();
  await expect.poll(() => copiesIn(page, file)).toEqual(before);
});

test("removing asks if some are not in sight, and what changed elsewhere stops the change", async ({ page }) => {
  const file = await start(page, "Hidden");
  await tick(page, "DS18-EN024").check();
  await tick(page, "DS23-EN024").check();
  await search(page).fill("DS23");
  await expect(tiles(page)).toHaveCount(1);
  await act(page, "Move");
  await expect(dialog(page, "Move 4 copies to")).toContainText("3 of them are not in this search");
  await dialog(page, "Move 4 copies to").getByRole("button", { name: "Cancel" }).click();
  await act(page, "Remove");
  await expect(dialog(page, "Remove 4 copies?")).toContainText("3 of them are not in this search");
  await dialog(page, "Remove 4 copies?").getByRole("button", { name: "Only the 1 shown" }).click();
  await expect.poll(() => copiesIn(page, file)).toEqual(["1 DS22-DE012 DE Good 1st -", "3 DS18-EN024 EN Near Mint Blue"]);
  await expect(bar(page)).toContainText("3 copies");
  // Another device takes one away between the press and the answer.
  await page.route("**/batch?*", async (route) => {
    await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "remove", entry: { ...WIZARD, storage_location: "Blue" }, quantity: 1 }] });
    await route.continue();
  }, { times: 1 });
  await act(page, "Change");
  await dialog(page, "Change selected").getByLabel("Condition").selectOption("Played");
  await dialog(page, "Change selected").getByRole("button", { name: "Change 3 copies" }).click();
  await expect(page.locator("main").getByRole("alert").filter({ hasText: "There are 2 copies now, not 3" })).toBeVisible();
  expect(await copiesIn(page, file)).toContain("2 DS18-EN024 EN Near Mint Blue");
  await expect(bar(page)).toContainText("2 copies");
  await expect(bar(page)).toContainText("1 gone");
});

test("a move that is refused leaves the cards selected, and one that is saved does not", async ({ page }) => {
  const file = await start(page, "Refused");
  const before = await copiesIn(page, file);
  await tick(page, "DS18-EN024").check();
  await tick(page, "DS23-EN024").check();
  await bar(page).getByRole("button", { name: /^4 copies/ }).click();
  await dialog(page, "4 copies selected").getByRole("button", { name: "One less" }).click();
  await dialog(page, "3 copies selected").getByRole("button", { name: "Done" }).click();
  const move = async () => {
    await act(page, "Move");
    await dialog(page, "Move 3 copies to").getByRole("button", { name: /^No storage/ }).click();
  };
  await page.route("**/batch?*", (route) => route.fulfill({ status: 409, json: { detail: "Somebody else has this card", code: "conflict" } }), { times: 1 });
  await move();
  await expect(page.locator("main").getByRole("alert").filter({ hasText: "Somebody else has this card" })).toBeVisible();
  await expect(bar(page)).toContainText("3 copies");
  await expect(bar(page)).not.toContainText("gone");
  await expect(tick(page, "DS18-EN024")).toHaveJSProperty("indeterminate", true);
  expect(await copiesIn(page, file)).toEqual(before);
  await move();
  await expect(bar(page)).toContainText("Tap cards to select them");
  await expect.poll(() => copiesIn(page, file)).toContain("2 DS18-EN024 EN Near Mint -");
  await expect(bar(page)).toContainText("Tap cards to select them");
});

test("a late answer leaves the selection of another collection alone, and equal copies are one stack", async ({ page }) => {
  // Neither stack names a picture, but the page sends the standard one.
  const german = { ...WIZARD, set_code: "DS18-DE024", language: "DE", storage_location: "Blue", quantity: 2 };
  const other = await makeCollection(page, "Other", [{ ...WIZARD, quantity: 3, storage_location: "Blue" }], ["Blue"]);
  const file = await start(page, "Late", [german]);
  await tick(page, "DS18-EN024").check();
  const held: Route[] = [];
  await page.route("**/batch?*", (route) => void held.push(route), { times: 1 });
  await act(page, "Change");
  await dialog(page, "Change selected").getByLabel("Language").selectOption("German");
  await dialog(page, "Change selected").getByRole("button", { name: "Change 3 copies" }).click();
  await page.getByRole("button", { name: /^Collection: / }).click();
  await page.getByRole("menuitemcheckbox", { name: other.replace(".json", "") }).click();
  await expect(tiles(page)).toHaveCount(1);
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menu").getByText("Select several").click();
  await tick(page, "DS18-EN024").check();
  await held[0]!.continue();
  await expect(page.locator(".toast", { hasText: "Changed 3 copies to German" })).toBeVisible();
  await expect(bar(page)).toContainText("3 copies");
  await expect(tick(page, "DS18-EN024")).toBeChecked();
  const now = await copiesIn(page, file);
  expect(now).toContain("5 DS18-DE024 DE Near Mint Blue");
  expect(now).toHaveLength(3);
});

for (const refused of [false, true]) {
  test(`a move whose reply was lost${refused ? " on retry" : ""} never selects the copies left behind`, async ({ page }) => {
    const file = await start(page, "Lost move");
    const before = await copiesIn(page, file);
    await tick(page, "DS18-EN024").check();
    await bar(page).getByRole("button", { name: /^3 copies/ }).click();
    await dialog(page, "3 copies selected").getByRole("button", { name: "One less" }).click();
    await dialog(page, "2 copies selected").getByRole("button", { name: "Done" }).click();
    const committed: Route[] = [];
    await page.route("**/batch?*", async (route) => {
      expect((await route.fetch()).ok()).toBe(true);
      committed.push(route);
    }, { times: 1 });
    if (refused) await page.route("**/batch?*", (route) => route.fulfill({ status: 422, json: { detail: "Not now" } }), { times: 1 });
    await act(page, "Move");
    await dialog(page, "Move 2 copies to").getByRole("button", { name: /^No storage/ }).click();
    const again = page.locator("main").getByRole("button", { name: "Try again" });
    if (refused) {
      await expect(bar(page)).toContainText("2 copies");
      await again.click();
    }
    await expect.poll(() => committed.length).toBe(1);
    await expect(bar(page)).toContainText("Tap cards to select them");
    await committed[0]!.abort();
    await expect(again).toBeVisible();
    await expect(bar(page)).toContainText("Tap cards to select them");
    await expect(bar(page).getByRole("button", { name: "Remove" })).toBeHidden();
    const after = await copiesIn(page, file);
    expect(after).toContain("1 DS18-EN024 EN Near Mint Blue");
    expect(after).toContain("2 DS18-EN024 EN Near Mint -");
    await again.click();
    await expect(again).toBeHidden();
    await expect(bar(page)).toContainText("Tap cards to select them");
    expect(await copiesIn(page, file)).toEqual(after);
    await page.locator(".toast").getByRole("button", { name: "Undo" }).click();
    await expect.poll(() => copiesIn(page, file)).toEqual(before);
  });
}
