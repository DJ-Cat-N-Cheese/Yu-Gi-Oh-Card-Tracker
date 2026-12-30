import { expect, type Page } from "@playwright/test";

import { makeCollection, openSignedIn, ownPreferences, silent } from "../app/helpers";
import { whatMoves } from "../app/standsStill";
import { test } from "../quiet";
import { noSealed, product } from "../sealed/helpers";

const answer = (page: Page, path: string, json: unknown) => page.route(`**/api/v1${path}`, (route) => (route.request().method() === "GET" ? route.fulfill({ json }) : route.fallback()));
const DAMAGED = { language: "en", status: "done", migrated_at: null, has_database: true, report_available: false, overlay_error: "Expecting value: line 1 column 1 (char 0)" };
const LINE = { seq: 3, operation_id: "op-3", summary: "Bought 2 cards", status: "missing", at: null, note: "", candidates: [] };

/** The notes above a page usually say nothing. When they do, they come later than the page and must push nothing. */
test("notes that come late move no button", async ({ page }) => {
  test.setTimeout(180_000);
  const file = await makeCollection(page, "Notes", [{ card_id: 1002, set_code: "DS12-EN002", rarity: "Common", quantity: 3 }]);
  await ownPreferences(page, { collection: file });
  await noSealed(page);
  await product(page, "Quiet Box");
  await answer(page, "/history/status", { healthy: false, pending: 3, failures: 3, storage: {} });
  await answer(page, "/recovery", { files: [{ name: "gone.unsaved.json", collection: file, state: "not_saved", kept_at: null, stacks: [], conflicts: [] }] });
  await answer(page, "/db/overlay/migration", DAMAGED);
  await answer(page, "/sealed/old-storages", { storages: [{ collection: file, storage: "Old Box", cards: 0 }] });
  await answer(page, "/ledger/status", { state: "missing_entries", entries: 6, line: null, reason: "", missing: [LINE], missing_token: "t" });
  await answer(page, "/ledger/repair?*", { can_save: true, needs_acceptance: false, token: "t", line: null, reason: "", entries_kept: 6, changed: [], missing: [LINE], problems: ["One more thing to know."] });
  const late: Record<string, string[]> = {
    "/": ["/history/status", "/recovery"],
    "/cards/1002": ["/history/status"],
    "/sealed": ["/history/status", "/sealed/old-storages", "/ledger/results", "/openings"],
    "/money/check": ["/operations/pending", "/ledger/repair"],
    "/updates": ["/db/overlay/migration", "/recovery", "/updates/catalog/questions", "/updates/ban-lists"],
    "/catalog?view=cards&card=1002": ["/db/overlay/migration", "/history/status"],
  };
  for (const [address, kinds] of Object.entries(late)) {
    const { found, seen } = await whatMoves(page, address, undefined, kinds);
    expect(seen, address).toBeGreaterThan(1);
    expect.soft(found, address).toEqual([]);
  }
  await noSealed(page);
});

test("a note of the frame stays in view, and the end of the page can be reached", async ({ page }) => {
  await answer(page, "/history/status", { healthy: false, pending: 3, failures: 3, storage: {} });
  await openSignedIn(page, "/settings");
  const note = page.locator(".shell-note", { hasText: "3 history entries" });
  await expect(note).toBeInViewport({ ratio: 1 });
  await page.goto("/cards");
  await expect(note).toBeInViewport({ ratio: 1, timeout: 20_000 }); // the frame only asks once the page is there, on a busy machine late
  // The list grows while it is scrolled, so once more until its end is there.
  await expect.poll(async () => {
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    const [end, start] = await Promise.all([page.locator("#content").boundingBox(), page.locator(".shell-notes").boundingBox()]);
    return end!.y + end!.height - start!.y;
  }).toBeLessThanOrEqual(1);
  await expect(note).toBeInViewport({ ratio: 1 });
});

test("what is brought into sight does not end under a note at the lower edge", async ({ page }) => {
  await answer(page, "/history/status", { healthy: false, pending: 3, failures: 3, storage: {} });
  await openSignedIn(page, "/settings?tab=general");
  const note = page.locator(".shell-note", { hasText: "3 history entries" });
  await expect(note).toBeVisible();
  // The place for the note is kept from the frame after it came; nobody is faster than that.
  await expect.poll(() => page.evaluate(() => document.documentElement.style.scrollPaddingBottom)).not.toBe("");
  // A button far down is brought into sight, as the keyboard and a screen reader do.
  await page.evaluate(() => {
    const button = document.createElement("button");
    button.textContent = "Far down";
    document.getElementById("content")!.append(Object.assign(document.createElement("div"), { style: "height: 2000px" }), button, Object.assign(document.createElement("div"), { style: "height: 2000px" }));
    button.scrollIntoView({ block: "end" });
  });
  const far = page.getByRole("button", { name: "Far down" });
  await expect.poll(async () => (await far.boundingBox())!.y + (await far.boundingBox())!.height - (await page.locator(".shell-notes").boundingBox())!.y).toBeLessThanOrEqual(1);
});

test("late parts of Money and Settings move no button", async ({ page }) => {
  test.setTimeout(180_000);
  await silent(page); // what other tests change at the same time loads nothing anew
  await openSignedIn(page, "/");
  const bought = await page.request.post("/api/v1/ledger/transactions", { data: { type: "expense", date: "2026-11-01", platform: "Cardmarket", lines: [{ label: "Sleeves", quantity: 1, amount: "3.00" }] }, headers: { "X-OpenYuGi-Client": "web" } });
  expect(bought.status(), await bought.text()).toBeLessThan(300);
  await answer(page, "/operations/pending", { operations: [{ id: "op-1", at: "2026-11-01T10:00:00Z", summary: "Bought 2 cards", collection: null, problem: "changed" }] });
  await answer(page, "/backup/automatic", { file: "made.zip", created_at: "2026-11-01T10:00:00Z", data_version: 1, bytes: 1, problem: null });
  await answer(page, "/backup/restored", { last: { id: "r1", ok: true, mode: "replace", at: "2026-11-01T10:00:00Z", files: 3, kept_in: "kept", can_go_back: true, error: null } });
  const late: Record<string, string[]> = {
    "/money": ["/ledger/results", "/collections", "/operations/pending", "/ledger/status", "/openings"],
    "/money/purchases": ["/money/entries", "/operations/pending", "/ledger/status"],
    "/settings?tab=backup": ["/backup/check", "/backup/automatic", "/backup/restored"],
    "/settings?tab=keys": ["/keys"],
  };
  for (const [address, kinds] of Object.entries(late)) {
    const { found, seen } = await whatMoves(page, address, undefined, kinds);
    expect(seen, address).toBeGreaterThan(0);
    expect.soft(found, address).toEqual([]);
  }
});

test("the value chart of Money takes the place that was kept for it", async ({ page }) => {
  await silent(page);
  await openSignedIn(page, "/");
  await makeCollection(page, "Chart", [{ card_id: 1051, set_code: "DS11-EN051", rarity: "Common", quantity: 1 }]);
  for (const date of ["2026-09-01", "2026-11-01"]) { // two months, or there is no line yet
    const bought = await page.request.post("/api/v1/ledger/transactions", { data: { type: "expense", date, platform: "Cardmarket", lines: [{ label: "Sleeves", quantity: 1, amount: "3.00" }] }, headers: { "X-OpenYuGi-Client": "web" } });
    expect(bought.status(), await bought.text()).toBeLessThan(300);
  }
  let arrive!: () => void;
  const later = new Promise<void>((done) => { arrive = done; });
  await page.route("**/value-history*", async (route) => {
    await later;
    await route.fallback();
  });
  await page.goto("/money");
  const below = page.getByRole("button", { name: "Group: By kind" });
  await expect(page.locator(".money-chart-place")).toBeVisible({ timeout: 15_000 }); // the page waits a few seconds for all of it
  const before = (await below.boundingBox())!.y;
  arrive();
  await expect(page.locator(".money-chart .chart-svg")).toBeVisible();
  expect(Math.abs((await below.boundingBox())!.y - before)).toBeLessThanOrEqual(2);
});
