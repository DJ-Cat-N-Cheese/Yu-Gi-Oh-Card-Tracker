import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, makeCollection, openSignedIn } from "./helpers";

// One after the other: while one test holds its collection as in use, the list of kept edits waits for it, in the other tests too.
test.describe.configure({ mode: "default" });

const WIZARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", quantity: 2 };

/** Edits that could not be saved when the app stopped; see e2e/server.py. */
async function keep(page: Page, file: string, edits: Record<string, string>): Promise<void> {
  const answer = await page.request.post(`/e2e/keep-edits?${new URLSearchParams({ file, ...edits })}`);
  expect(answer.ok(), await answer.text()).toBe(true);
}
const noteOf = (page: Page, file: string) => page.locator(".shell-note", { hasText: file.replace(".json", "") });
const copiesOf = async (page: Page, file: string) =>
  ((await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { quantity: number[] } }).entries.quantity;

test("edits from the last run are shown on Home and System, with what they change, and saved on demand", async ({ page }) => {
  const file = await makeCollection(page, "Kept", [WIZARD]);
  await keep(page, file, { quantity: "5" });
  await openSignedIn(page, "/settings");
  await expect(noteOf(page, file)).toBeVisible();
  await page.goto("/");
  await noteOf(page, file).getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await expect(window.getByRole("listitem")).toContainText("2 to 5 copies. In the collection now: 2, after saving: 5");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  const [download] = await Promise.all([page.waitForEvent("download"), window.getByRole("link", { name: "Download" }).click()]);
  expect(download.suggestedFilename()).toContain(".unsaved.json");
  expect(await copiesOf(page, file)).toEqual([2]);
  await window.getByRole("button", { name: "Save them" }).click();
  await expect(page.locator(".toast", { hasText: "The edits are saved" })).toBeVisible();
  await expect(noteOf(page, file)).toHaveCount(0);
  expect(await copiesOf(page, file)).toEqual([5]);
  await page.locator(".toast", { hasText: "The edits are saved" }).getByRole("button", { name: "Undo" }).click();
  await expect(page.locator(".toast", { hasText: "Undone" })).toBeVisible();
  expect(await copiesOf(page, file)).toEqual([2]);
  await page.goto("/cards");
  await expect(page.locator(".shell-note")).toHaveCount(0);
});

test("what may be saved already is only saved after a question, and Cancel is the main button", async ({ page }) => {
  const file = await makeCollection(page, "Interrupted", [WIZARD]);
  await keep(page, file, { quantity: "5", interrupted: "true" });
  await openSignedIn(page, "/");
  await expect(noteOf(page, file)).toContainText("may already be saved");
  await noteOf(page, file).getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await window.getByRole("button", { name: "Save them" }).click();
  await expect(window.getByRole("alert")).toContainText("would count added copies twice");
  await expect(window.getByRole("button", { name: "Cancel" })).toHaveClass(/btn--main/);
  await window.getByRole("button", { name: "Cancel" }).click();
  expect(await copiesOf(page, file)).toEqual([2]);
  await window.getByRole("button", { name: "Save them" }).click();
  await window.getByRole("button", { name: "Save again" }).click();
  await expect(noteOf(page, file)).toHaveCount(0);
  expect(await copiesOf(page, file)).toEqual([5]);
});

test("edits of a collection in use wait: nothing offers to discard them, and later they are saved", async ({ page }) => {
  const file = await makeCollection(page, "In use", [WIZARD]);
  await keep(page, file, { quantity: "5", interrupted: "true" });
  const hold = async (seconds: number) => expect((await page.request.post(`/e2e/hold?${new URLSearchParams({ file, seconds: String(seconds) })}`)).ok()).toBe(true);
  await hold(60);
  await openSignedIn(page, "/");
  const note = noteOf(page, file);
  await expect(note).toContainText("is in use, so its unsaved edits cannot be shown yet", { timeout: 15_000 });
  await expect(note.getByRole("button")).toHaveText(["Try again"]);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await note.getByRole("button", { name: "Try again" }).click();
  await expect(note).toContainText("is in use");
  await hold(0);
  await expect(note).toContainText("may already be saved", { timeout: 15_000 }); // by itself
  await note.getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await window.getByRole("button", { name: "Save them" }).click();
  await window.getByRole("button", { name: "Save again" }).click();
  await expect(note).toHaveCount(0);
  expect(await copiesOf(page, file)).toEqual([5]);
});

test("a window that is open when the collection gets busy offers no Discard until it is free", async ({ page }) => {
  const file = await makeCollection(page, "Busy meanwhile", [WIZARD]);
  await keep(page, file, { quantity: "5", interrupted: "true" });
  await openSignedIn(page, "/");
  await noteOf(page, file).getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await window.getByRole("button", { name: "Discard" }).click();
  const hold = async (seconds: number) => expect((await page.request.post(`/e2e/hold?${new URLSearchParams({ file, seconds: String(seconds) })}`)).ok()).toBe(true);
  await hold(60);
  await window.getByRole("button", { name: "Discard for good" }).click();
  await expect(window).toContainText("is in use, so its unsaved edits cannot be shown yet", { timeout: 20_000 });
  await expect(window.getByRole("button", { name: "Try again" })).toHaveCount(1);
  await expect(window.getByRole("button", { name: "Discard" })).toHaveCount(0);
  await expect(window.getByRole("link", { name: "Download" })).toBeVisible();
  await expectAccessible(page);
  await hold(0);
  await expect(window.getByRole("button", { name: "Discard" })).toBeVisible({ timeout: 15_000 });
  await expect(window.getByRole("button", { name: "Try again" })).toHaveCount(0);
  await expect(noteOf(page, file)).toHaveCount(1);
  // Or the note stays on every page of the tests after this one, and lies over their buttons.
  await window.getByRole("button", { name: "Discard" }).click();
  await window.getByRole("button", { name: "Discard for good" }).click();
  await expect(noteOf(page, file)).toHaveCount(0);
  expect(await copiesOf(page, file)).toEqual([2]);
});

const BUSY = { status: 503, headers: { "X-OpenYuGi-Nothing-Saved": "true" }, json: { detail: "In use, so nothing was saved. Try again in a moment.", code: "unavailable" } };
const CONFLICT = { status: 409, json: { detail: "Changed", code: "save_conflict", current: { answer: "a", conflicts: ["Azure Wizard"] } } };

for (const [when, refusal] of [["the save finds it in use", BUSY], ["it is in use after the answer", CONFLICT]] as const) {
  test(`"Save again" does not count any more when ${when}: the app asks a second time`, async ({ page }) => {
    const file = await makeCollection(page, "Asked twice", [WIZARD]);
    await keep(page, file, { quantity: "5", interrupted: "true" });
    await openSignedIn(page, "/");
    await noteOf(page, file).getByRole("button", { name: "View" }).click();
    const window = page.getByRole("dialog");
    let sent = 0;
    await page.route("**/restore", (route) => (sent++ === 0 ? route.fulfill(refusal) : route.continue()));
    await window.getByRole("button", { name: "Save them" }).click();
    await window.getByRole("button", { name: "Save again" }).click();
    if (refusal === CONFLICT) {
      await window.getByRole("button", { name: "Cancel" }).click();
      const list = "**/api/v1/recovery";
      await page.route(list, async (route) => {
        const answer = await route.fetch();
        const { files } = (await answer.json()) as { files: { collection: string }[] };
        return route.fulfill({ json: { files: files.map((one) => (one.collection === file ? { ...one, state: "busy", stacks: [], stack_count: 0 } : one)) } });
      });
      await change(page, "POST", "/collections", { name: `Wakes the list ${Date.now()}` });
      await expect(window).toContainText("is in use", { timeout: 15_000 });
      await page.unroute(list);
      await expect(window.getByRole("button", { name: "Save them" })).toBeVisible({ timeout: 15_000 });
      await window.getByRole("button", { name: "Save them" }).click();
    }
    await expect(window.getByRole("alert").filter({ hasText: "would count added copies twice" })).toBeVisible();
    expect(sent).toBe(1);
    await window.getByRole("button", { name: "Cancel" }).click();
    await expect(window.getByRole("button", { name: "Try again" })).toHaveCount(0);
    expect(await copiesOf(page, file)).toEqual([2]);
    await window.getByRole("button", { name: "Save them" }).click();
    await window.getByRole("button", { name: "Save again" }).click();
    await expect(noteOf(page, file)).toHaveCount(0);
    expect(await copiesOf(page, file)).toEqual([5]);
  });
}

test("a note about a file that the disk refuses says why and where, and can be put away", async ({ page }) => {
  const file = await makeCollection(page, "Refused by the disk", [WIZARD]);
  await keep(page, file, { quantity: "5" });
  const list = "**/api/v1/recovery";
  await page.route(list, async (route) => {
    const answer = await route.fetch();
    const { files } = (await answer.json()) as { files: { collection: string }[] };
    const refused = { state: "not_opened", why: "Permission denied", file: "/somewhere/refused.unsaved", stacks: [], stack_count: 0 };
    return route.fulfill({ json: { files: files.map((one) => (one.collection === file ? { ...one, ...refused } : one)) } });
  });
  await openSignedIn(page, "/");
  const note = page.locator(".shell-note", { hasText: "/somewhere/refused.unsaved" });
  await expect(note).toContainText("Permission denied");
  await expectAccessible(page);
  await note.getByRole("button", { name: "Put away" }).click();
  await expect(note).toHaveCount(0);
  // For this visit only: at the next start the file is named again, as long as the disk refuses it.
  await page.reload();
  await expect(note).toHaveCount(1);
  // It can be opened again: then it is discarded here, so that no test after this one sees it.
  await page.unroute(list);
  await page.reload();
  await noteOf(page, file).getByRole("button", { name: "View" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Discard" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Discard for good" }).click();
  await expect(noteOf(page, file)).toHaveCount(0);
});

test("a damaged file is only discarded after a question, and can be downloaded", async ({ page }) => {
  const file = await makeCollection(page, "Damaged file", [WIZARD]);
  await keep(page, file, { quantity: "5", damaged: "true" });
  await openSignedIn(page, "/");
  const note = page.locator(".shell-note", { hasText: file });
  await expect(note).toContainText("it cannot be read");
  await note.getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await expect(window.getByRole("link", { name: "Download" })).toBeVisible();
  await window.getByRole("button", { name: "Discard" }).click();
  await expect(window.getByRole("alert")).toContainText("cannot be undone");
  await window.getByRole("button", { name: "Discard for good" }).click();
  await expect(note).toHaveCount(0);
});

test("a conflict with later changes is asked, not decided", async ({ page }) => {
  const file = await makeCollection(page, "Conflict", [WIZARD]);
  await keep(page, file, { quantity: "2", condition: "Played" });
  await change(page, "PATCH", `/collections/${encodeURIComponent(file)}/entries`, { entry: WIZARD_ENTRY, changes: { condition: "Poor" } });
  await openSignedIn(page, "/");
  await noteOf(page, file).getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await window.getByRole("button", { name: "Save them" }).click();
  await expect(window.getByRole("alert")).toContainText("changed in the same places");
  await window.getByRole("button", { name: "Save mine" }).click();
  await expect(page.locator(".toast", { hasText: "The edits are saved" })).toBeVisible();
  await expect(noteOf(page, file)).toHaveCount(0);
});
const WIZARD_ENTRY = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common" };

test("edits are only discarded after a question", async ({ page }) => {
  const file = await makeCollection(page, "Discarded", [WIZARD]);
  await keep(page, file, { quantity: "5" });
  await openSignedIn(page, "/");
  await noteOf(page, file).getByRole("button", { name: "View" }).click();
  const window = page.getByRole("dialog");
  await window.getByRole("button", { name: "Discard" }).click();
  await expect(window.getByRole("alert")).toContainText("cannot be undone");
  await expect(noteOf(page, file)).toHaveCount(1);
  await window.getByRole("button", { name: "Discard for good" }).click();
  await expect(noteOf(page, file)).toHaveCount(0);
  expect(await copiesOf(page, file)).toEqual([2]);
});

test("a backup that failed is told and can be made at once", async ({ page }) => {
  const jobs = async () =>
    ((await (await page.request.get("/api/v1/jobs")).json()) as { jobs: { kind: string; state: string }[] }).jobs.find(({ kind }) => kind === "backup");
  let asked = false;
  await page.route("**/api/v1/backup/automatic", async (route) => {
    if (route.request().method() === "POST") {
      asked = true;
      return route.continue(); // the server really makes one
    }
    const problem = asked && (await jobs())?.state === "done" ? null : "There is not enough free space";
    return route.fulfill({ json: { file: null, created_at: null, bytes: null, problem } });
  });
  await openSignedIn(page, "/");
  const note = page.locator(".shell-note", { hasText: "backup" });
  await expect(note).toContainText("There is not enough free space");
  await note.getByRole("button", { name: "Make it now" }).click();
  // The end of the job is the news. It takes seconds, because the collections of all the other tests are in it.
  await expect(note).toHaveCount(0, { timeout: 20_000 });
  expect(asked).toBe(true);
});
