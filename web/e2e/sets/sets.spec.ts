import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, isPhone, makeCollection, openSignedIn, ownCollection, ownPreferences } from "../app/helpers";
import { CARD, printingsOf, type TestPrinting } from "../card/helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

const tiles = (page: Page) => page.getByRole("list", { name: "Sets" }).getByRole("listitem");
const tile = (page: Page, set: string) => tiles(page).filter({ has: page.getByText(set, { exact: true }) });
const chip = (page: Page, name: string | RegExp) => page.getByRole("group", { name: "Filters" }).getByRole("button", { name });
const wall = (page: Page) => page.getByRole("list", { name: /^(Cards|Printings)$/ }).getByRole("listitem");
const menu = async (page: Page, button: string | RegExp, entry: string) => {
  await page.getByRole("main").getByRole("button", { name: button }).click();
  await page.getByRole("menuitemcheckbox", { name: entry }).click();
};

/** The first printing of a card in two copies. Its set is `DSxx`. */
async function start(page: Page): Promise<{ first: TestPrinting; second: TestPrinting; code: string; other: string; file: string }> {
  await openSignedIn(page, "/");
  const [first, second] = (await printingsOf(page, CARD)) as [TestPrinting, TestPrinting];
  const file = await ownCollection(page, "Sets", [{ card_id: CARD, ...first, quantity: 2 }]);
  return { first, second, code: first.set_code.split("-")[0]!, other: second.set_code.split("-")[0]!, file };
}
const nameOf = (code: string) => `Demo Set ${code.slice(2)}`;

test("the newest set is first, and each says how much of it is owned", async ({ page }) => {
  const { code } = await start(page);
  await page.goto("/sets");
  await expect(tiles(page)).toHaveCount(16);
  await expect(tiles(page).first()).toContainText("Demo Set 25");
  await expect(tile(page, nameOf(code)).getByRole("progressbar")).toHaveAccessibleName(/^1 of \d+ printings owned$/);
  await expect(chip(page, "Started 1")).toBeVisible();
  await expect(chip(page, "Complete 0")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("search, order and limits stand in the address", async ({ page }) => {
  const { code } = await start(page);
  await page.goto("/sets");
  await page.getByRole("searchbox", { name: "Search sets or codes" }).fill(code.toLowerCase());
  await expect(tiles(page)).toHaveCount(1);
  await expect(page).toHaveURL(new RegExp(`q=${code}`, "i"));
  await page.getByRole("searchbox", { name: "Search sets or codes" }).fill("");
  await expect(tiles(page)).toHaveCount(16);
  await menu(page, "Sort: Release date", "Name");
  await expect(tiles(page).first()).toContainText("Demo Set 10");
  await chip(page, "Release date").click();
  const form = page.getByRole("dialog", { name: "Filters" });
  await form.getByLabel("Released from").fill("1.1.2020");
  await form.getByLabel("Released until").fill("1.1.2019");
  await form.getByRole("button", { name: "Show sets" }).click();
  await expect(form).toContainText("This is before the first day");
  await form.getByLabel("Released until").fill("31.12.2021");
  await expect(page.locator(".toast")).toHaveCount(0, { timeout: 2000 }); // the day is right now
  await expectAccessible(page, "[role=dialog]");
  await form.getByRole("button", { name: "Show sets" }).click();
  await expect(tiles(page)).toHaveCount(2);
  await page.reload();
  await expect(tiles(page)).toHaveCount(2);
  await expect(tiles(page).first()).toContainText("Demo Set 20");
  await chip(page, "Clear release date").click();
  await expect(tiles(page)).toHaveCount(16);
  await chip(page, "Started 1").click();
  await expect(tiles(page)).toHaveCount(1);
  await expect(tiles(page).first()).toContainText(nameOf(code));
  await chip(page, "Complete 0").click();
  await page.getByRole("button", { name: "Show all sets" }).click();
  await expect(tiles(page)).toHaveCount(16);
});

test("what comes out next stands above the list, once", async ({ page }) => {
  await start(page);
  await page.route("**/api/v1/app/catalog/*/printings", async (route) => {
    const answer = await route.fetch();
    const body = (await answer.json()) as { sets: { name: string; released: string | null }[] };
    body.sets.find((one) => one.name === "Demo Set 12")!.released = "2997-02-01";
    body.sets.find((one) => one.name === "Demo Set 13")!.released = "2998-02-01";
    await route.fulfill({ response: answer, json: body });
  });
  await page.goto("/sets");
  const soon = page.getByRole("region", { name: "Coming soon" });
  await expect(soon).toContainText("Demo Set 12");
  await expect(soon).toContainText("1 February 2997");
  await expect(tiles(page)).toHaveCount(14);
  await expectAccessible(page);
  await soon.getByRole("button", { name: "1 more coming" }).click();
  await expect(tiles(page)).toHaveCount(2);
  await expect(soon).toHaveCount(0);
});

test("without a collection nothing counts as owned", async ({ page }) => {
  const { code } = await start(page);
  await ownPreferences(page, { owned_from: "none" });
  await page.goto("/sets");
  await expect(tiles(page)).toHaveCount(16);
  await expect(page.getByRole("progressbar")).toHaveCount(0);
  await expect(page.getByText("%")).toHaveCount(0);
  await expect(chip(page, /^Complete/)).toHaveCount(0);
  await page.goto(`/sets/${code}`);
  await expect(wall(page).first()).toBeVisible();
  await expect(page.getByRole("progressbar")).toHaveCount(0);
  await expect(chip(page, /^Owned/)).toHaveCount(0);
  await expect(page.getByText("Not owned")).toHaveCount(0);
});

test("a set shows what is there and what is missing", async ({ page }) => {
  const { code } = await start(page);
  await page.goto("/sets");
  await tile(page, nameOf(code)).getByRole("link").click();
  await expect(page).toHaveURL(new RegExp(`/sets/${code}$`));
  await expect(page.getByRole("heading", { level: 1, name: nameOf(code) })).toBeAttached();
  await expect(page.locator(".sets-hero").getByRole("progressbar")).toHaveAccessibleName(/^1 of \d+ printings owned$/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  if (isPhone(page)) {
    // At most three rows of controls stand above the first card.
    const tops = await page.locator(".sets-bar > *").evaluateAll((parts) => parts.map((part) => Math.round((part.getBoundingClientRect().top + part.getBoundingClientRect().bottom) / 2)));
    expect(new Set(tops).size).toBeLessThanOrEqual(3);
  }
});

test("a set by what is owned and missing, searched and sorted", async ({ page }) => {
  const { first, code } = await start(page);
  await page.goto(`/sets/${code}`);
  await chip(page, "Owned 1").click();
  await expect(wall(page)).toHaveCount(1);
  await expect(wall(page).first()).toContainText(first.set_code);
  await expect(wall(page).first()).toContainText("2 copies");
  await chip(page, /^Missing/).click();
  await expect(wall(page).filter({ hasText: first.set_code })).toHaveCount(0);
  await expect(wall(page).first()).toContainText("Not owned");
  await page.getByRole("searchbox", { name: "Search this set" }).fill("no such card");
  await page.getByRole("button", { name: "Show the whole set" }).click();
  await expect(page.getByRole("searchbox", { name: "Search this set" })).toHaveValue("");
  await expect(chip(page, /^All/)).toHaveAttribute("aria-pressed", "true");
  await menu(page, "Sort: Set code", "Copies");
  await expect(wall(page).first()).toContainText(first.set_code);
});

test("by card, only copies from this set count, and the others are named", async ({ page }) => {
  const { other } = await start(page);
  await page.goto(`/sets/${other}`);
  await page.getByRole("radio", { name: "By card" }).click({ force: true });
  await expect(page).toHaveURL(/by=card/);
  await expect(page.locator(".sets-hero")).toContainText("1 more owned from other sets");
  await expect(chip(page, "Owned 0")).toBeVisible();
});

test("the plus on a missing card leads to adding exactly this printing", async ({ page }) => {
  const { second, other } = await start(page);
  await page.goto(`/sets/${other}`);
  await wall(page).filter({ hasText: second.set_code }).getByRole("link", { name: /^Add / }).click();
  const form = page.getByRole("dialog", { name: "Add copy" });
  await expect(form.getByLabel("Printing").locator("option:checked")).toContainText(`${second.set_code}, ${second.rarity}`);
  await expect(form.getByLabel("Collection")).toBeVisible();
  await form.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByText(/^1 copy added/).first()).toBeVisible();
  await page.goBack();
  await expect(chip(page, "Owned 1")).toBeVisible();
});

test("all collections count together, and all cards of a set can be added by hand", async ({ page }) => {
  const { second, other, file } = await start(page);
  await makeCollection(page, "More", [{ card_id: CARD, ...second }]);
  await ownPreferences(page, { collection: file, owned_from: "all" });
  await page.goto(`/sets/${other}`);
  await expect(wall(page).filter({ hasText: second.set_code })).toContainText(/cop(y|ies)/);
  await page.getByRole("link", { name: "Add cards" }).click();
  await expect(page).toHaveURL(new RegExp(`/add\\?sets=${other}`));
});

test("an unknown set says so", async ({ page }) => {
  await openSignedIn(page, "/sets/NONE");
  await expect(page.getByRole("heading", { name: "This set is not in the catalog" })).toBeVisible();
});

test("a failed load can be tried again", async ({ page }) => {
  await start(page);
  await page.route("**/api/v1/app/catalog/*/printings", (route) => route.fulfill({ status: 500, json: { detail: "x", code: "internal_error" } }));
  await page.goto("/sets");
  await expect(page.getByRole("heading", { name: "The sets could not be loaded" })).toBeVisible({ timeout: 20_000 });
  await page.unroute("**/api/v1/app/catalog/*/printings");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(tiles(page)).toHaveCount(16);
});

test("the mouse resting on a card of a set shows it large", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  const { code } = await start(page);
  await page.goto(`/sets/${code}`);
  await wall(page).first().hover();
  await expect(page.locator(".large-picture")).toHaveAttribute("src", /\/media\/cards\/\d+\?size=large/);
  await page.mouse.move(2, 2);
  await expect(page.locator(".large-picture")).toHaveCount(0);
});

test("a set without a picture shows its rarest cards, and the import by link is one press away", async ({ page }) => {
  await start(page);
  await page.route("**/media/sets/**", (route) => route.fulfill({ status: 404 }));
  await page.goto("/sets");
  const fan = tiles(page).first().locator(".sets-fan img");
  await expect.poll(() => fan.count()).toBeGreaterThan(1);
  await expect(tiles(page).first().locator(".sets-plain")).toContainText("DS");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/sets-fan-${test.info().project.name}.png` });
  await page.getByRole("link", { name: "Import from a link" }).click();
  const byLink = page.getByRole("dialog", { name: "Add by link" });
  await expect(byLink.getByRole("radio", { name: "Set", exact: true })).toBeChecked();
  await byLink.getByRole("button", { name: "Cancel" }).click();
  await expect(byLink).toBeHidden();
});
