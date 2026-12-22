import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, isPhone, later, openSignedIn } from "../app/helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

const shot = async (page: Page, name: string) => {
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${test.info().project.name}.png`, fullPage: true });
};
const at = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();
const job = (key: string, title: string, more = {}) => ({ key, title, source: null, every_hours: 24, state: "waiting", progress: "", last_started: at(3), last_success: at(3), last_error: null, retry_at: null, result: {}, ...more });
const source = (key: string, title: string, note: string, more = {}) => ({ key, title, note, on: true, last_success: at(3), last_error: null, last_error_at: null, not_before: null, smaller: [], ...more });
const STATUS = {
  enabled: true, catalog: true, contact: "", active: true, other_process: false, problem: null, running: null,
  jobs: [
    job("set_lists", "Set lists, regional codes and release dates"), job("catalog", "New sets, cards, artworks and rarities"), job("prices_cardmarket", "Cardmarket prices"),
    job("prices_tcgplayer", "TCGplayer prices", { last_success: at(30), last_error: "The source did not answer", retry_at: at(-1), every_hours: 6 }), job("values", "Values", { state: "running", progress: "120 of 340" }),
    job("ban_lists", "Ban lists", { result: { TCG: "2026-11-01" } }),
  ],
  sources: [source("ygoprodeck", "YGOPRODeck", "Cards, prices"), source("yugipedia", "Yugipedia", "Set lists"), source("tcgcsv", "TCGCSV", "TCGplayer prices", { last_error: "The source did not answer", last_success: at(30) })],
};
const COUNTS = { cards: 3, printings: 12, fields: 1, prices: 0, review: 0, announced: 0 };
const RUN = { id: "u1", language: "en", at: at(3), summary: "", counts: COUNTS, run: "r1", undone: null, kept: null };
const REPAIR = { id: "p1", at: at(50), corrected: 312, copies: 40, kinds: { owned: 312 }, undone: false, kept: 0 };

/** The updates of the test server are off, so what they did is made up; the routes themselves are tested in Python. */
async function withUpdates(page: Page, status: object = STATUS): Promise<void> {
  await page.route("**/api/v1/updates", (route) => (route.request().method() === "GET" ? route.fulfill({ json: status }) : route.fallback()));
  await page.route("**/api/v1/updates/catalog/runs", (route) => route.fulfill({ json: [{ ...RUN, id: "u2", language: "de", counts: { ...COUNTS, printings: 1609 } }, RUN] }));
  await page.route("**/api/v1/updates/catalog", (route) => route.fulfill({ json: { on: true, questions: 0, announced: 0, last_update: RUN, languages: ["en", "de"], left_out: [{ card_id: 1005, name: "Harbor Owl", set_code: "DS15-EN005", set_name: "Demo", rarity: "2" }] } }));
  await page.route("**/api/v1/updates/catalog/runs/u2?*", (route) => route.fulfill({ json: { ...RUN, id: "u2", language: "de", total: 1, changes: [{ kind: "printing", card_id: 1004, name: "Eisengolem", set_code: "DS12-DE004", rarity: "Rare" }] } }));
  await page.route("**/api/v1/updates/catalog/repairs", (route) => route.fulfill({ json: [REPAIR] }));
  await page.route("**/api/v1/updates/catalog/runs/u1?*", (route) => route.fulfill({ json: { ...RUN, total: 2, changes: [
    { kind: "printing", card_id: 1002, name: "Lantern Oracle", set_code: "DS12-EN002", rarity: "Super Rare" }, { kind: "field", card_id: 1003, name: "Iron Golem", field: "atk", current: 1200, proposed: 1300 }] } }));
  await page.route("**/api/v1/updates/catalog/repairs/p1?*", (route) => route.fulfill({ json: { ...REPAIR, total: 1, changes: [{ kind: "owned", card_id: 1002, name: "Lantern Oracle", before: ["DS12-E002", "New"], after: ["DS12-EN002", "Super Rare"], copies: 2, reason: "the list of this set has another rarity", collection: "Demo.json", language: null }] } }));
}

test("says what runs, what failed and what changed, and passes the checks", async ({ page }) => {
  await withUpdates(page);
  await openSignedIn(page, "/updates");
  await expect(page.getByText("Current, except Prices, TCGplayer.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Kept current" })).toContainText("120 of 340");
  await expect(page.getByRole("list", { name: "What changed" })).toContainText("3 cards, 12 printings new, 1 value changed");
  const kept = page.getByRole("list", { name: "Kept current" }).getByRole("listitem");
  await expect(kept.filter({ hasText: "Cards and printings" })).toContainText("3 cards, 12 printings new"); // the same number in both places
  await expect(kept.filter({ hasText: "Ban lists" })).toContainText("TCG from 1 November 2026");
  await expect(kept.filter({ hasText: "Card pictures" })).toBeVisible();
  await expect(kept.filter({ hasText: "Old scans" })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "updates");
  await page.getByRole("button", { name: "1 printing left out, without a rarity" }).click();
  await expect(page.locator(".dialog")).toContainText("DS15-EN005 · “2”");
  await page.keyboard.press("Escape");
  for (const fold of ["Do it by hand", "Switches", "Price history"]) await page.getByText(fold, { exact: true }).click();
  await expect(page.getByRole("switch", { name: "Yugipedia" })).toBeChecked();
  await expect(page.getByRole("button", { name: "Download missing" })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "updates-open");
});

test("an update shows what it did, and Undo says what stayed", async ({ page }) => {
  await withUpdates(page);
  await page.route("**/runs/u1/undo", (route) => route.fulfill({ json: { id: "u1", reverted: 2, languages: ["en"], kept: [{ card_id: 1002, language: "en", reason: "a collection has copies of it" }] } }));
  await page.route("**/repairs/p1/undo", (route) => route.fulfill({ json: { id: "p1", kept: [] } }));
  await openSignedIn(page, "/updates");
  await page.getByRole("button", { name: /3 cards, 12 printings new/ }).click();
  const window = page.locator(".dialog");
  await expect(window).toContainText("1200 → 1300");
  await window.getByRole("button", { name: "Show more" }).click();
  await expect(window).toContainText("German · New · DS12-DE004 · Rare");
  await expect(window).toContainText("These changes will not come back.");
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "updates-detail");
  await window.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByText("Undone, except 1 entry: a collection has copies of it", { exact: true })).toBeVisible();
  await expect(window).toBeHidden();
  await page.getByRole("button", { name: "312 entries corrected" }).click();
  await expect(window).toContainText("DS12-E002 New → DS12-EN002 Super Rare");
  await page.unroute("**/repairs/p1/undo");
  const gate = later();
  await page.route("**/repairs/p1/undo", async (route) => {
    await gate.promise;
    return route.fulfill({ status: 409, json: { detail: "The catalog is being checked at the moment", code: "conflict" } });
  });
  await window.getByRole("button", { name: "Undo" }).click();
  await expect(window.getByText("Undoing. This can take a minute.")).toBeVisible();
  gate.resolve();
  await expect(window.getByText("Not undone. The catalog is being checked at the moment", { exact: false })).toBeVisible();
  await page.route("**/repairs/p1/undo", (route) => route.fulfill({ json: { id: "p1", kept: [] } }));
  await window.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByText("Undone", { exact: true })).toBeVisible();
});

test("a switch counts at once, and one that was not saved goes back", async ({ page }) => {
  test.skip(test.info().project.name !== "chromium-1440" && !isPhone(page), "the switches are the same for everybody");
  await withUpdates(page);
  await page.route("**/api/v1/updates", async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    const { sources } = route.request().postDataJSON() as { sources: Record<string, boolean> };
    if (sources.tcgcsv !== undefined) return route.abort();
    return route.fulfill({ json: { ...STATUS, sources: STATUS.sources.map((one) => ({ ...one, on: sources[one.key] ?? one.on })) } });
  });
  await openSignedIn(page, "/updates");
  await page.getByText("Switches", { exact: true }).click();
  const press = async (name: string) => {
    const control = page.getByRole("switch", { name });
    await control.evaluate((element) => element.scrollIntoView({ block: "center" })); // not behind the bar of a phone
    await control.click({ force: true });
  };
  await press("Yugipedia");
  await expect(page.getByRole("list", { name: "Sources" }).getByRole("listitem").filter({ hasText: "Yugipedia" })).toContainText("Off");
  await press("TCGCSV");
  await expect(page.getByRole("alert").getByRole("button", { name: "Try again" })).toBeVisible();
  await expect(page.getByRole("switch", { name: "TCGCSV" })).toBeChecked();
});

test("with updates switched off it says so, and Check now gives the reason", async ({ page }) => {
  await openSignedIn(page, "/updates");
  await expect(page.getByText("Automatic updates are off.")).toBeVisible();
  await page.getByRole("button", { name: "Check now" }).first().click();
  await expect(page.getByRole("alert").getByText(/switched off/)).toBeVisible();
});
