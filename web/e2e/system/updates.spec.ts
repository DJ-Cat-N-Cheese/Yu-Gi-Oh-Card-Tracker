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
const BANS = {
  changes: [
    { id: "bl-1", at: at(2), family: "TCG", date: "2026-11-01", is_seen: false, is_first: false, cards: 201, added: 1, removed: 0, changed: 1, undone: null },
    { id: "bl-2", at: at(4), family: "OCG", date: "2026-12-20", is_seen: true, is_first: true, cards: 182, added: 182, removed: 0, changed: 0, undone: null },
  ],
  waiting: [{ id: "wait-Genesys", family: "Genesys", seen: at(2), date: null, needs_date: false, newest: "2026-11-02", problem: "the new list has only 310 cards instead of 640", cards: 310, cards_before: 640, added: 0, removed: 330, changed: 0 }],
};
const REPAIR = { id: "p1", at: at(50), corrected: 312, copies: 40, kinds: { owned: 312 }, undone: false, kept: 0 };

const LEFT = { total: 2, counts: { no_rarity: 1, own_change: 1 }, items: [
  { why: "no_rarity", card_id: 1005, name: "Harbor Owl", set_code: "DS15-EN005", set_name: "Demo", rarity: "2" },
  { why: "own_change", card_id: 1003, name: "Iron Golem", language: "en", field: "atk", current: 1200, proposed: 1300 }] };

/** The updates of the test server are off, so what they did is made up; the routes themselves are tested in Python. */
async function withUpdates(page: Page, status: object = STATUS): Promise<void> {
  await page.route("**/api/v1/updates", (route) => (route.request().method() === "GET" ? route.fulfill({ json: status }) : route.fallback()));
  await page.route("**/api/v1/updates/catalog/runs", (route) => route.fulfill({ json: [{ ...RUN, id: "u2", language: "de", counts: { ...COUNTS, printings: 1609 } }, RUN] }));
  await page.route("**/api/v1/updates/catalog", (route) => route.fulfill({ json: { on: true, questions: 0, announced: 0, last_update: RUN, languages: ["en", "de"], left_out: 2 } }));
  await page.route("**/api/v1/updates/catalog/left-out?*", (route) => route.fulfill({ json: LEFT }));
  await page.route("**/api/v1/updates/catalog/runs/u2?*", (route) => route.fulfill({ json: { ...RUN, id: "u2", language: "de", total: 1, changes: [{ kind: "printing", card_id: 1004, name: "Eisengolem", set_code: "DS12-DE004", rarity: "Rare" }] } }));
  await page.route("**/api/v1/updates/ban-lists", (route) => route.fulfill({ json: { changes: [], waiting: [] } }));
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
  await page.getByRole("button", { name: "2 not taken over" }).click();
  const left = page.getByRole("list", { name: "Not taken over" });
  await expect(left).toContainText("DS15-EN005 · “2”YGOPRODeck has no real rarity yet");
  await shot(page, "updates-left-out");
  await page.getByLabel("Why").selectOption({ label: "Your change stays (1)" });
  await expect(left.getByRole("listitem")).toHaveCount(1);
  await expect(left).toContainText("ATK: 1200, the source has 1300");
  await expectAccessible(page, "[role=dialog]");
  await page.keyboard.press("Escape");
  for (const fold of ["Do it by hand", "Switches", "Price history"]) await page.getByText(fold, { exact: true }).click();
  await expect(page.getByRole("switch", { name: "Yugipedia" })).toBeChecked();
  await expect(page.getByRole("button", { name: "Download missing card pictures" })).toBeVisible();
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
  await expect(page.locator(".toast").getByText("Undone", { exact: true })).toBeVisible();
});

test("a new ban list goes back, and a refused one is taken over after a look", async ({ page }) => {
  await withUpdates(page);
  let bans: typeof BANS = BANS;
  await page.route("**/api/v1/updates/ban-lists", (route) => route.fulfill({ json: bans }));
  await page.route("**/api/v1/updates/ban-lists/bl-1?*", (route) => route.fulfill({ json: { total: 2, items: [{ card_id: 1002, name: "Lantern Oracle", before: "Limited", after: "Forbidden" }, { card_id: 1003, name: "Iron Golem", before: null, after: "Limited" }] } }));
  await page.route("**/api/v1/updates/ban-lists/wait-Genesys?*", (route) => route.fulfill({ json: { total: 330, items: [{ card_id: 1002, name: "Lantern Oracle", before: "10", after: null }] } }));
  await openSignedIn(page, "/updates");
  const changed = page.getByRole("list", { name: "What changed" }).getByRole("listitem");
  await expect(changed.filter({ hasText: "TCG ban list, 1 card added, 1 changed" })).toContainText("Valid from 1 Nov");
  await expect(changed.filter({ hasText: "OCG ban list, 182 cards" })).toContainText("Seen on 20 Dec");
  await shot(page, "updates-bans");
  await page.getByRole("button", { name: /TCG ban list/ }).click();
  const window = page.locator(".dialog");
  await expect(window).toContainText("Limited → Forbidden");
  await expect(window).toContainText("not listed → Limited");
  await page.route("**/ban-lists/bl-1/undo", (route) => {
    bans = { ...BANS, changes: BANS.changes.map((one) => ({ ...one, undone: one.id === "bl-1" ? at(0) : one.undone })) } as unknown as typeof BANS;
    return route.fulfill({ json: { id: "bl-1" } });
  });
  await window.getByRole("button", { name: "Undo" }).click();
  await expect(changed.filter({ hasText: "TCG ban list" })).toContainText("Undone");
  await expect(window).toBeHidden();
  // It does not return by itself, but by hand.
  await page.route("**/ban-lists/bl-1/take-over", (route) => {
    bans = BANS;
    return route.fulfill({ json: { undo_id: "bl-9" } });
  });
  await page.getByRole("button", { name: /TCG ban list/ }).click();
  await window.getByRole("button", { name: "Use again" }).click();
  await expect(page.locator(".toast-text").first()).toHaveText("The list is used again");
  await expect(window).toHaveCount(0);
  await expect(changed.filter({ hasText: "TCG ban list" })).not.toContainText("Undone");

  await expect(page.getByText("Genesys ban list not taken over:")).toBeVisible();
  await page.getByRole("button", { name: "Look" }).click();
  await expect(window).toContainText("330 cards removed");
  await expect(window).toContainText("10 → not listed");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "updates-refused");
  await page.route("**/ban-lists/wait-Genesys/take-over", (route) => {
    bans = { ...bans, waiting: [] };
    return route.fulfill({ json: { undo_id: "bl-3" } });
  });
  await window.getByRole("button", { name: "Use this list" }).click();
  await expect(page.locator(".toast-text").first()).toHaveText(/Genesys ban list taken over/);
  await expect(page.getByText("Genesys ban list not taken over:")).toBeHidden();
  const back = page.waitForRequest("**/ban-lists/bl-3/undo");
  await page.route("**/ban-lists/bl-3/undo", (route) => route.fulfill({ json: { id: "bl-3" } }));
  await page.getByRole("button", { name: "Undo" }).first().click();
  await back;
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

test("a damaged file with the own changes is named, here and in the card catalog", async ({ page }) => {
  await withUpdates(page);
  await page.route("**/api/v1/db/overlay/migration", (route) => route.fulfill({ json: { language: "en", status: "done", migrated_at: null, has_database: true, report_available: false, overlay_error: "Expecting value: line 1 column 1 (char 0)" } }));
  for (const address of ["/updates", "/catalog"]) {
    await openSignedIn(page, address);
    await expect(page.getByText("Cards are not updated until it is repaired.")).toBeVisible();
    await expectNoSidewaysScroll(page);
    await expectAccessible(page);
    await shot(page, `damaged${address.replace("/", "-")}`);
  }
  const detail = "The file with your own catalog changes is damaged. Go to Updates to repair it.";
  await page.route("**/api/v1/db/edits?*", (route) => route.fulfill({ status: 409, json: { detail, code: "own_changes_damaged" } }));
  await openSignedIn(page, "/catalog?view=changed");
  await expect(page.getByText(detail)).toBeVisible();
  await expect(page.getByText("Loading your changes")).toBeHidden();
  await page.getByRole("link", { name: "Backups" }).click();
  await expect(page).toHaveURL(/settings\?tab=backup/);
});

test("the last good copy takes the place of a damaged file, with Undo", async ({ page }) => {
  await withUpdates(page);
  let damaged = true;
  await page.route("**/api/v1/db/overlay/migration", (route) => route.fulfill({ json: { language: "en", status: "done", migrated_at: null, has_database: true, report_available: false, overlay_error: damaged ? "Expecting value: line 1 column 1 (char 0)" : null, ...(damaged && { good_copy: { at: "2026-12-20T10:00:00.000Z", missing: 2, cards: 14 } }) } }));
  const used = { kept: "overlay.damaged-20261222-100000-000000.json", used_at: "2026-12-22T10:00:00.000Z" };
  await page.route("**/api/v1/db/overlay/last-good", (route) => {
    damaged = false;
    return route.fulfill({ json: used });
  });
  let undone: unknown;
  await page.route("**/api/v1/db/overlay/last-good/undo", (route) => {
    undone = route.request().postDataJSON();
    damaged = true;
    return route.fulfill({ json: used });
  });
  await openSignedIn(page, "/updates");
  await expect(page.getByText(/The last good copy was made on .*2 later changes are not in it\./)).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "good-copy");
  await page.getByRole("button", { name: "Use the last good copy" }).click();
  await expect(page.locator(".toast-text").first()).toHaveText("Last good copy used");
  await expect(page.getByText("you cannot change cards until it is repaired.")).toBeHidden();
  await page.getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(page.getByText("you cannot change cards until it is repaired.")).toBeVisible();
  expect(undone).toEqual(used);
});

test("a file that lacks own changes is a question: use the copy, or keep the file, with Undo", async ({ page }) => {
  await withUpdates(page);
  let open = true;
  await page.route("**/api/v1/db/overlay/migration", (route) => route.fulfill({ json: { language: "en", status: "done", migrated_at: null, has_database: true, report_available: false, overlay_error: open ? "3 of your own changes are missing" : null, ...(open && { good_copy: { at: "2026-12-20T10:00:00.000Z", missing: 0, cards: 14, lost: 3 } }) } }));
  const used = { kept: "overlay.last-good-20261222-100000-000000.json", used_at: "2026-12-22T10:00:00.000Z" };
  let sent: unknown;
  await page.route("**/api/v1/db/overlay/last-good/keep-file", (route) => {
    sent = route.request().postDataJSON();
    open = false;
    return route.fulfill({ json: used });
  });
  let undone: unknown;
  await page.route("**/api/v1/db/overlay/last-good/undo", (route) => {
    undone = route.request().postDataJSON();
    open = true;
    return route.fulfill({ json: used });
  });
  await openSignedIn(page, "/updates");
  const question = page.getByText(/3 of your catalog changes are missing\./);
  await expect(question).toBeVisible();
  await expect(page.getByText("until it is repaired")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Use the last good copy" })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "changes-missing");
  await page.getByRole("button", { name: "Keep it as it is" }).click();
  await expect(page.locator(".toast-text").first()).toHaveText("File kept as it is");
  await expect(question).toBeHidden();
  expect(sent).toEqual({ lost: 3 });
  await page.getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(question).toBeVisible();
  expect(undone).toEqual(used);
});

test("everything for offline use: the size first, then progress, stop and go on", async ({ page }) => {
  await withUpdates(page);
  const run = { id: "off-1", kind: "offline_pictures", title: "Offline download", state: "running", step: null, total: 28_714, done: 3_120, counts: { loaded: 3_118, without: 2 }, can_cancel: true, error: null, started_at: at(1), ended_at: null as string | null };
  let jobs: object[] = [];
  let missing = { pictures: 28_714, not_available: 0, has_lists: true, bytes: 3_100_000_000, seconds: 18_664, free_bytes: 4_000_000_000, needed_bytes: 4_100_000_000 };
  let started = 0;
  await page.route("**/api/v1/jobs", (route) => route.fulfill({ json: { jobs } }));
  await page.route("**/api/v1/images/offline", (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: missing });
    started += 1;
    jobs = [run];
    return route.fulfill({ status: 202, json: run });
  });
  await page.route("**/api/v1/jobs/off-1/cancel", (route) => {
    const ended = { ...run, state: "cancelled", step: null, ended_at: at(0) };
    jobs = [ended];
    missing = { ...missing, pictures: 25_594, bytes: 2_900_000_000 };
    return route.fulfill({ json: ended });
  });
  await openSignedIn(page, "/updates");
  const part = page.getByRole("region", { name: "Offline use" });
  const button = part.getByRole("button", { name: "Download everything for offline use" });
  await expect(part).toContainText("Not enough space: 4.1 GB must be free, 4.0 GB are.");
  await expect(button).toBeDisabled();
  const seen = async (name: string) => {
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/offline-${name}-${test.info().project.name}.png` });
  };
  missing = { ...missing, free_bytes: 21_000_000_000 };
  await page.reload();
  await expect(part).toContainText("28,714 pictures missing, about 3.1 GB. Takes about 5 hours.");
  await expect(part).not.toContainText("space");
  await part.scrollIntoViewIfNeeded();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await seen("before");
  expect(started).toBe(0);
  await button.click();
  await expect(part).toContainText("3,120 of 28,714");
  await expect(button).toHaveCount(0);
  await expectAccessible(page);
  await seen("running");
  await part.getByRole("button", { name: "Stop" }).click();
  await expect(part).toContainText("was stopped");
  await expect(part).toContainText("3,118 loaded, 2 not available");
  await expect(part).toContainText("25,594 pictures missing");
  await seen("stopped");
  missing = { ...missing, pictures: 0, not_available: 8 };
  await page.reload();
  await expect(part).toContainText("Everything available is here. 8 pictures not available.");
  await expect(part).not.toContainText("All pictures are here");
  missing = { ...missing, not_available: 0, has_lists: false };
  await page.reload();
  await expect(part).toContainText("The list of cards or sets is not loaded yet.");
  await expect(button).toBeEnabled();
  missing = { ...missing, pictures: 25_594, not_available: 8, has_lists: true };
  await page.reload();
  await expect(part).toContainText("8 pictures not available.");
  await button.click();
  await expect(part).toContainText("3,120 of 28,714");
  expect(started).toBe(2);
});

test("a source that is left alone says for how long, and offers nothing that cannot work", async ({ page }) => {
  const words = "YGOPRODeck can be asked again in 5 minutes, not before: the last try failed.";
  await page.route("**/api/v1/db/refresh", (route) => route.fulfill({ status: 503, headers: { "Idempotency-Replayed": "false" }, json: { detail: words, code: "source_waiting" } }));
  await openSignedIn(page, "/updates");
  await page.locator("summary", { hasText: "Do it by hand" }).click();
  await page.getByRole("button", { name: "Download again" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Download", exact: true }).click();
  await expect(dialog.getByText(words)).toBeVisible();
  await expect(dialog.getByText("Not saved")).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: "Try again" })).toHaveCount(0);
});

test("the summary of many failed updates stays a sentence", async ({ page }) => {
  const failed = { last_error: "The source did not answer" };
  await withUpdates(page, { ...STATUS, jobs: [job("prices_cardmarket", "Cardmarket prices", failed), job("prices_tcgplayer", "TCGplayer prices", failed), job("ban_lists", "Ban lists", failed)] });
  await openSignedIn(page, "/updates");
  await expect(page.getByText("Current, except 3 updates.")).toBeVisible();
});
