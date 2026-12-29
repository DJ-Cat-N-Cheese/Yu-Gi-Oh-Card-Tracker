import { expect, type Locator, type Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later, openSignedIn, ownPreferences, signIn } from "../app/helpers";
import { test } from "../quiet";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

const WEB = { "X-OpenYuGi-Client": "web" };
const part = (page: Page) => page.locator(".settings-part:visible");
/** As a person does: on what is seen of the switch, once it stands still. The field itself is one pixel that nobody sees. */
const press = (one: Locator) => one.locator("xpath=..").click();
const done = (page: Page, text: string | RegExp) => expect(page.locator(".toast-text").first()).toHaveText(text);
const shot = async (page: Page, name: string) => {
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/settings-${name}-${test.info().project.name}.png` });
};
const TITLES = ["General", "Account", "Assistants and API", "Backup", "Data", "Performance", "About"];

test("every part opens by its name, stands in the address where there is room, and passes the checks", async ({ page }) => {
  await openSignedIn(page, "/settings");
  const isWide = (page.viewportSize()?.width ?? 0) >= 900;
  for (const title of TITLES) {
    if (isWide) {
      await page.getByRole("navigation", { name: "Settings", exact: true }).getByRole("link", { name: title }).click();
      await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
    } else await page.locator("summary", { hasText: title }).click();
    await expect(part(page).first()).toBeVisible();
    await expect(page.locator("[aria-busy=true]")).toHaveCount(0);
    await expectNoSidewaysScroll(page);
    if (isWide) await expectAccessible(page);
  }
  if (!isWide) await expectAccessible(page);
  await shot(page, "all");
});

test("the language of card texts holds, and a refused choice goes back", async ({ page }) => {
  test.skip(test.info().project.name !== "webkit-390", "one setting for the whole server, which these tests share");
  await signIn(page);
  await page.request.patch("/api/v1/settings/app", { headers: WEB, data: { language: "en" } });
  await openSignedIn(page, "/settings?tab=general");
  const language = part(page).getByLabel("Language of card texts");
  await page.route("**/api/v1/settings/app", (route) => route.fulfill({ status: 422, json: { detail: "The disk is full.", code: "disk_full" } }));
  await language.selectOption("fr");
  await expect(part(page).getByText(/The disk is full/)).toBeVisible();
  await expect(language).toHaveValue("en");
  await page.unroute("**/api/v1/settings/app");
  const saved = page.waitForResponse((answer) => answer.url().endsWith("/api/v1/settings/app") && answer.request().method() === "PATCH");
  await language.selectOption("it");
  await expect(part(page).getByText("Italian texts are not here yet.")).toBeVisible();
  expect((await saved).status()).toBe(200); // the choice is shown before it is saved
  await page.reload();
  await expect(language).toHaveValue("it");
  await language.selectOption("en");
  await expect(part(page).getByText(/are not here yet/)).toBeHidden();
  await expect(part(page).getByRole("link", { name: "Scan lab" })).toHaveAttribute("href", "/scan/lab");
});

test("Cardmadillo stays away when it is switched off", async ({ page }) => {
  await signIn(page);
  await page.request.patch("/api/v1/preferences", { headers: WEB, data: { guest: true } });
  await openSignedIn(page, "/settings?tab=general");
  await expect(part(page).getByText("Walks by now and then")).toBeVisible();
  const visits = part(page).getByRole("switch", { name: /^Cardmadillo/ });
  const saved = page.waitForResponse((answer) => answer.url().endsWith("/preferences") && answer.request().method() === "PATCH");
  await expect(visits).toBeEnabled();
  await expect(visits).toBeChecked();
  await press(visits);
  expect((await saved).request().postDataJSON()).toEqual({ guest: false });
  await expect(visits).not.toBeChecked();
  await press(visits);
  await expect.poll(async () => (await (await page.request.get("/api/v1/preferences")).json()).guest).toBe(true);
});

test("the switch for Cardmadillo works at once, without loading the page anew", async ({ page }) => {
  await signIn(page);
  await ownPreferences(page, { guest: true }); // the test above switches the real one at the same time
  await openSignedIn(page, "/settings?tab=general");
  let loads = 0;
  page.on("load", () => loads++);
  const visits = part(page).getByRole("switch", { name: /^Cardmadillo/ });
  const call = async () => {
    // On a phone the logo is only on Home.
    if (isPhone(page) && page.url().includes("/settings")) await page.locator(".tabbar").getByRole("link", { name: "Home" }).click();
    for (let time = 0; time < 5; time++) await page.locator(isPhone(page) ? ".top-logo" : ".brand").click(); // it also leads Home
  };
  const back = async () => {
    while (!page.url().includes("/settings")) await page.goBack();
    await expect(visits).toBeVisible();
  };
  await expect(visits).toBeEnabled();
  await press(visits);
  await expect(visits).not.toBeChecked();
  await call();
  await page.waitForTimeout(700);
  await expect(page.locator(".cm-run")).toHaveCount(0);
  await back();
  await press(visits);
  await expect(visits).toBeChecked();
  await expect(async () => {
    await call();
    await expect(page.locator(".cm-run")).toHaveCount(1, { timeout: 500 });
  }).toPass();
  expect(loads).toBe(0);
});

test("only the user name is changed: Save sends it, without a new password", async ({ page }) => {
  await openSignedIn(page, "/settings?tab=account");
  let sent: unknown;
  await page.route("**/api/v1/session/account", (route) => { // the other tests sign in with the old name
    sent = route.request().postDataJSON();
    return route.fulfill({ json: { signed_in: true, username: "somebody", default_password: false } });
  });
  await part(page).getByLabel("User name").fill("somebody");
  await part(page).getByLabel("Current password", { exact: true }).fill("fictional-password");
  await part(page).getByRole("button", { name: "Save" }).click();
  await done(page, /^User name changed/);
  expect(sent).toEqual({ username: "somebody", current_password: "fictional-password", new_password: null });
  await expect(part(page).getByLabel("User name")).toHaveValue("somebody");
});

test("name and password: every mistake stands at its field, and other devices are named", async ({ page, browser }) => {
  const other = await browser.newContext();
  await signIn(await other.newPage());
  await openSignedIn(page, "/settings?tab=account");
  const save = part(page).getByRole("button", { name: "Save", exact: true });
  const field = (label: string) => part(page).getByLabel(label, { exact: true });
  await expect(save).toBeDisabled();
  await field("New password").fill("short");
  await field("New password again").fill("other");
  await save.click();
  await expect(part(page).getByText("Use at least 8 characters.")).toBeVisible();
  await expect(part(page).getByText("The two passwords differ.")).toBeVisible();
  await expect(part(page).getByText("Enter your current password.")).toBeVisible();
  await expect(field("New password")).toBeFocused();
  await shot(page, "account");
  await field("New password").fill("another-password");
  await field("New password again").fill("another-password");
  await field("Current password").fill("wrong-password");
  await save.click();
  await expect(part(page).getByText("The current password is wrong.")).toBeVisible();
  // Not on the shared server: every other test would be signed out.
  let sent: unknown;
  await page.route("**/api/v1/session/account", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ json: { signed_in: true, username: "admin", default_password: false } });
  });
  await field("Current password").fill("fictional-password");
  await save.click();
  await done(page, /^Password changed/);
  expect(sent).toEqual({ username: "admin", current_password: "fictional-password", new_password: "another-password" });
  await expect(field("New password")).toHaveValue("");

  const devices = part(page).getByRole("list", { name: "Signed in" });
  await expect(devices.getByText("This device")).toHaveCount(1);
  const id = (await (await other.request.get("/api/v1/session/devices")).json()).find(({ current }: { current: boolean }) => current).id;
  await page.request.delete(`/api/v1/session/devices/${id}`, { headers: WEB });
  expect((await (await other.request.get("/api/v1/session")).json()).signed_in).toBe(false);
  await other.close();
});

test("a device is signed out from the list", async ({ page }) => {
  await signIn(page);
  await page.route("**/api/v1/session/devices", (route) => route.fulfill({ json: [
    { id: "a", device: "Safari on Mac", created_at: "2026-05-01T10:00:00Z", last_used_at: "2026-05-04T10:00:00Z", current: false },
    { id: "b", device: "Chrome on Windows", created_at: "2026-05-01T10:00:00Z", last_used_at: "2026-05-05T10:00:00Z", current: true },
  ] }));
  let ended = "";
  await page.route("**/api/v1/session/devices/*", (route) => {
    ended = route.request().url().split("/").at(-1)!;
    return route.fulfill({ json: { ended: 1 } });
  });
  await openSignedIn(page, "/settings?tab=account");
  await part(page).getByRole("button", { name: /^Sign out Safari on Mac/ }).click();
  await done(page, "Signed out");
  expect(ended).toBe("a");
});

test("a key is made, shown once, and revoked", async ({ page }) => {
  const name = `Script ${test.info().project.name}`;
  await openSignedIn(page, "/settings?tab=keys");
  await part(page).getByRole("button", { name: "New key" }).click();
  const window = page.locator(".dialog");
  await window.getByRole("button", { name: "Create key" }).click();
  await expect(window.getByText("Enter a name.")).toBeVisible();
  await window.getByLabel("Name").fill(name);
  await window.getByText("Admin", { exact: true }).click();
  await expect(window.getByText("An admin key can delete everything.")).toBeVisible();
  await shot(page, "key");
  await window.getByText("Read", { exact: true }).click();
  await window.getByRole("button", { name: "Create key" }).click();
  const secret = await window.getByLabel(name).inputValue();
  const allowed = async () => (await page.context().request.fetch("/api/v1/auth/me", { headers: { Authorization: `Bearer ${secret}` } })).status();
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(window.getByText(/Closing again loses it/)).toBeVisible();
  await window.getByRole("button", { name: "I have copied it" }).click();
  await expect(window).toBeHidden();
  expect(await page.content()).not.toContain(secret);
  await expect(part(page).getByRole("listitem").filter({ hasText: name }).getByText(/Read, created today, not used yet, ends /)).toBeVisible();
  expect(await allowed()).toBe(200);
  await part(page).getByRole("button", { name: `Revoke ${name}` }).click();
  await window.getByRole("button", { name: "Revoke" }).click();
  await done(page, `${name} revoked`);
  await expect(part(page).getByRole("list", { name: "Keys" }).getByText(name)).toBeHidden();
  await part(page).locator("summary", { hasText: "Ended" }).click();
  await expect(part(page).getByRole("list", { name: "Ended keys" }).getByText(name)).toBeVisible();
});

test("a key whose answer was lost is not made twice", async ({ page }) => {
  const name = `Lost ${test.info().project.name} ${test.info().repeatEachIndex}`;
  await openSignedIn(page, "/settings?tab=keys");
  await expect(page.locator("[aria-busy=true]")).toHaveCount(0); // the button moves when the keys are there
  await page.route("**/api/v1/keys", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    await route.fetch();
    return route.abort();
  });
  await part(page).getByRole("button", { name: "New key" }).click();
  const window = page.locator(".dialog");
  await window.getByLabel("Name").fill(name);
  await window.getByRole("button", { name: "Create key" }).click();
  await expect(window.getByText(/The answer was lost/)).toBeVisible();
  await expect(window.getByRole("button", { name: "Create key" })).toBeHidden();
  await window.getByRole("button", { name: "Close" }).last().click();
  await expect(part(page).getByRole("list", { name: "Keys" }).getByText(name)).toHaveCount(1);
});

/** A small backup of the test server. */
async function backup(page: Page) {
  const answer = await page.request.get("/api/v1/backup/export?images=false&allow_pending_migration=true");
  expect(answer.status()).toBe(200);
  return { name: "backup.zip", mimeType: "application/zip", buffer: await answer.body() };
}

test("a backup is downloaded, and what it leaves out is named", async ({ page }) => {
  await openSignedIn(page, "/settings?tab=backup");
  const get = part(page).getByRole("button", { name: "Download backup" });
  await page.route("**/api/v1/backup/check?*", (route) => route.fulfill({ json: { problems: ["de: not done"], left_out: [] } }));
  await get.click();
  await expect(part(page).getByText(/^No backup yet/)).toBeVisible();
  await page.route("**/api/v1/backup/check?*", (route) => route.fulfill({ json: { problems: [], left_out: [{ path: "decks/odd.ydk", reason: "its name" }] } }));
  await page.route("**/api/v1/backup/export?*", (route) => route.fulfill({ headers: { "Content-Type": "application/zip", "Content-Disposition": 'attachment; filename="openyugi-backup.zip"' }, body: "zip" }));
  await part(page).getByText("With card pictures (large)").click();
  await expect(part(page).getByRole("checkbox", { name: /scanned cards/ })).toHaveCount(0); // nothing waits
  const download = page.waitForEvent("download");
  await get.click();
  expect((await download).url()).toContain("images=false");
  await expect(part(page).getByText(/decks\/odd\.ydk/)).toBeVisible();
});

test("a backup is checked before anything changes, and restored once although the answer was lost", async ({ page }) => {
  await signIn(page);
  const file = await backup(page);
  await openSignedIn(page, "/settings?tab=backup");
  const choose = part(page).locator("input[type=file]");
  await choose.setInputFiles({ ...file, buffer: file.buffer.subarray(0, 900) });
  await expect(part(page).getByText(/^backup\.zip cannot be used\./)).toBeVisible();
  await choose.setInputFiles(file);
  await expect(part(page).getByRole("row", { name: /^Collections/ })).toBeVisible();
  await part(page).getByText("Only add what is missing").click(); // the shared server keeps its data
  await part(page).getByRole("button", { name: "Restore", exact: true }).scrollIntoViewIfNeeded();
  await shot(page, "restore");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  // The server of these tests is shared, so it does not really restore: tests/test_web_server_process.py does.
  const gate = later();
  const keys: (string | undefined)[] = [];
  let last: object | null = null;
  await page.route("**/api/v1/backup/restored", (route) => route.fulfill({ json: { last } }));
  await page.route("**/api/v1/backup/restore?*", async (route) => {
    keys.push(route.request().headers()["idempotency-key"]);
    if (keys.length > 1) return route.fulfill({ status: 202, json: { dry_run: false, id: "r1", mode: "merge", restarts: true, plan: {} } });
    await gate.promise;
    return route.abort();
  });
  await part(page).getByRole("button", { name: "Restore", exact: true }).click();
  const window = page.locator(".dialog");
  await expect(window).toContainText("OpenYuGi starts again by itself");
  await window.getByRole("button", { name: "Restore now" }).click();
  await expect(window.getByRole("button", { name: "Cancel" })).toBeDisabled();
  await page.keyboard.press("Escape"); // does nothing now
  expect(keys).toHaveLength(1);
  gate.resolve();
  await expect(window.getByText(/Trying again is safe/)).toBeVisible();
  await window.getByRole("button", { name: "Try again" }).click();
  await expect(part(page).getByText("Restoring. OpenYuGi starts again by itself")).toBeVisible();
  expect(keys[1]).toBe(keys[0]);

  // The server is back and could not restore: the page stays, and says why.
  last = { id: "r1", at: new Date().toISOString(), mode: "replace", ok: false, error: "There is no space left on the disk", mismatched: [] };
  let away = true;
  await page.route("**/api/v1/settings", (route) => (away ? route.fulfill({ status: 503, headers: { "X-OpenYuGi-Restarting": "true" }, json: { detail: "Restoring, please wait. 1,200 of 6,000 files", code: "restarting" } }) : route.fallback()));
  await page.route("**/api/v1/session", (route) => (away ? route.fulfill({ status: 503, headers: { "X-OpenYuGi-Restarting": "true" }, json: { detail: "Restoring, please wait. 1,200 of 6,000 files", code: "restarting" } }) : route.fallback()));
  await page.evaluate(() => dispatchEvent(new Event("offline")));
  await expect(page.getByText("Restoring, please wait. 1,200 of 6,000 files")).toBeVisible();
  away = false;
  await expect(part(page).getByText(/^Not restored .*There is no space left on the disk\.$/)).toBeVisible({ timeout: 15_000 });
  await expect(part(page).getByText("Nothing was changed.")).toBeVisible();
});

test("the way back after a restore, asked for once and sent once", async ({ page }) => {
  await signIn(page);
  const last = { id: "r1", at: new Date().toISOString(), mode: "replace", ok: true, error: null, files: 12, mismatched: [], kept_in: "data.pre-restore-1", can_go_back: true };
  let now: object = last;
  await page.route("**/api/v1/backup/restored", (route) => route.fulfill({ json: { last: now } }));
  await page.route("**/api/v1/backup/check?*", (route) => route.fulfill({ json: { problems: [], left_out: [], photos: 3, photo_bytes: 1_240_000 } }));
  const sent: unknown[] = [];
  await page.route("**/api/v1/backup/go-back", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, json: { id: "r2", restarts: true } });
  });
  await openSignedIn(page, "/settings?tab=backup");
  await expect(part(page).getByRole("checkbox", { name: /^With the photos of 3 scanned cards to check \(1 MB\) ?They can show what is around the card\.$/ })).toBeChecked();
  await part(page).getByRole("button", { name: "Go back to the data from before" }).click();
  const window = page.getByRole("dialog", { name: "Go back to the data from before?" });
  await expect(window).toContainText("The data of now is kept too");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "go-back");
  await window.getByRole("button", { name: "Go back now" }).click();
  await expect(part(page).getByText("Restoring. OpenYuGi starts again by itself")).toBeVisible();
  expect(sent).toEqual([{ folder: "data.pre-restore-1" }]);
  now = { ...last, id: "r2", mode: "back" };
  let away = true;
  await page.route("**/api/v1/session", (route) => (away ? route.fulfill({ status: 503, headers: { "X-OpenYuGi-Restarting": "true" }, json: { detail: "Restoring, please wait.", code: "restarting" } }) : route.fallback()));
  await page.evaluate(() => dispatchEvent(new Event("offline")));
  await expect(page.getByText("Restoring, please wait.", { exact: true })).toBeVisible();
  away = false;
  await expect(part(page).getByText(/^Went back/)).toBeVisible({ timeout: 15_000 });
  await expect(part(page).getByRole("button", { name: "Go back to the data from before" })).toBeVisible(); // and forward again
});

test("photos of scanned cards can stay out of a backup", async ({ page }) => {
  await signIn(page);
  await page.route("**/api/v1/backup/check?*", (route) => route.fulfill({ json: { problems: [], left_out: [], photos: 1, photo_bytes: 240_000 } }));
  await page.route("**/api/v1/backup/export?*", (route) => route.fulfill({ headers: { "Content-Type": "application/zip", "Content-Disposition": 'attachment; filename="openyugi-backup.zip"' }, body: "zip" }));
  await openSignedIn(page, "/settings?tab=backup");
  const get = part(page).getByRole("button", { name: "Download backup" });
  let download = page.waitForEvent("download");
  await get.click();
  expect((await download).url()).toContain("photos=true");
  await part(page).getByText(/^With the photo of 1 scanned card/).click();
  await shot(page, "backup-photos");
  download = page.waitForEvent("download");
  await get.click();
  expect((await download).url()).toContain("photos=false");
});

test("the data from before each restore is listed with its size, used again, and deleted only after a question", async ({ page }) => {
  await signIn(page);
  let folders = [["20261222-100000-000001", 2], ["20261220-100000-000001", 1], ["20261201-100000-000001", 9]].map(([stamp, hours]) => ({ folder: `data.pre-restore-${stamp}`, at: new Date(Date.now() - Number(hours) * 3_600_000).toISOString(), bytes: 600_000_000 }));
  await page.route("**/api/v1/backup/restored", (route) => route.fulfill({ json: { last: { id: "r1", at: new Date().toISOString(), mode: "back", ok: false, error: "Permission denied", files: null, mismatched: [], kept_in: null, can_go_back: false } } }));
  const deleted: string[] = [];
  await page.route("**/api/v1/backup/kept*", (route) => {
    if (route.request().method() === "DELETE") {
      const folder = new URL(route.request().url()).searchParams.get("folder")!;
      deleted.push(folder);
      folders = folders.filter((one) => one.folder !== folder);
    }
    return route.fulfill({ json: { folders } });
  });
  const sent: unknown[] = [];
  await page.route("**/api/v1/backup/go-back", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, json: { id: "r2", restarts: true } });
  });
  await openSignedIn(page, "/settings?tab=backup");
  await expect(part(page).getByText("Did not go back", { exact: false })).toBeVisible();
  await expect(part(page).getByText("3 folders, 1.8 GB.", { exact: false })).toBeVisible();
  const rows = part(page).getByRole("list", { name: "Data from before" }).getByRole("listitem");
  await expect(rows).toHaveCount(3);
  await rows.last().scrollIntoViewIfNeeded();
  await shot(page, "kept-data");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);

  const gone = folders[1]!.folder;
  await rows.nth(1).getByRole("button", { name: /^Delete/ }).click();
  const question = page.getByRole("dialog", { name: "Delete this data for good?" });
  await expect(question).toContainText("600 MB");
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "kept-delete");
  await question.getByRole("button", { name: "Cancel" }).click();
  expect(deleted).toEqual([]);
  await rows.nth(1).getByRole("button", { name: /^Delete/ }).click();
  await question.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(rows).toHaveCount(2);
  await expect(part(page).getByText("2 folders, 1.2 GB.", { exact: false })).toBeVisible();
  expect(deleted).toEqual([gone]);

  await rows.last().getByRole("button", { name: /^Go back/ }).click();
  await page.getByRole("dialog", { name: "Go back to the data from before?" }).getByRole("button", { name: "Go back now" }).click();
  await expect(part(page).getByText("Restoring. OpenYuGi starts again by itself")).toBeVisible();
  expect(sent).toEqual([{ folder: folders[1]!.folder }]);
});

test("a page from before a restore is loaded again, whatever it does next", async ({ page }) => {
  await openSignedIn(page, "/settings?tab=general");
  await expect(part(page).getByRole("switch", { name: /^Cardmadillo/ })).toBeEnabled();
  let sent = "";
  await page.route("**/api/v1/settings/app", (route) => {
    sent = route.request().headers()["x-openyugi-data"] ?? "";
    return route.fulfill({ status: 409, headers: { "X-OpenYuGi-Data": "other" }, json: { detail: "A backup was restored", code: "data_replaced" } });
  });
  const loaded = page.waitForEvent("load");
  await part(page).getByLabel("Language of card texts").selectOption("fr");
  await loaded;
  expect(sent).toBe("first");
  await expect(page.locator(".toast-text").first()).toHaveText("A backup was restored, so this page was loaded again");
  await expect(part(page).getByLabel("Language of card texts")).toBeVisible();
});

test("a sample collection is made, shown, deleted, and comes back with Undo", async ({ page }) => {
  await ownPreferences(page, {});
  await openSignedIn(page, "/settings?tab=data");
  const samples = async () => ((await (await page.request.get("/api/v1/collections")).json()) as { collections: string[] }).collections.filter((one) => one.startsWith("Sample Collection"));
  const before = await samples();
  await part(page).getByRole("button", { name: "Try it with sample cards" }).click();
  await expect(page).toHaveURL(/\/cards/);
  await expect(page.getByText(/Sample Collection.* created/).first()).toBeVisible();
  const made = (await samples()).find((one) => !before.includes(one))!;
  const name = made.replace(".json", "");
  await page.goto("/settings?tab=data");
  await part(page).getByRole("button", { name: `Delete ${name}`, exact: true }).click();
  await page.getByRole("dialog", { name: `Delete ${name}?` }).getByRole("button", { name: /^Delete/ }).click();
  await expect.poll(samples).toEqual(before);
  await expect(part(page).getByRole("button", { name: `Delete ${name}`, exact: true })).toHaveCount(0);
  await page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect.poll(samples).toContain(made);
  await change(page, "DELETE", `/collections/${encodeURIComponent(made)}`, undefined);
});

test("without a collection, the page of the cards offers sample cards", async ({ page }) => {
  await ownPreferences(page, {});
  await page.route("**/api/v1/collections", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { collections: [] } }) : route.fallback()));
  await page.route("**/api/v1/collections/sample", (route) => route.fulfill({ status: 409, json: { detail: "The card database is not loaded yet.", code: "no_card_database" } }));
  await openSignedIn(page, "/cards");
  await expect(page.getByText("No collection yet", { exact: true }).last()).toBeVisible();
  await page.getByRole("button", { name: "Try it with sample cards" }).click();
  await expect(page.getByText("The card database is not loaded yet.")).toBeVisible();
});

test("old change logs are added once", async ({ page }) => {
  await openSignedIn(page, "/settings?tab=data");
  await part(page).getByRole("button", { name: "Add to the history" }).click();
  await expect(part(page).getByText(/^(There are no old change logs\.|[\d,]+ lines? added)/)).toBeVisible();
});

test("the text of a card begins with the language from Settings", async ({ page }) => {
  await page.route("**/api/v1/app/manifest*", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, catalog: { ...body.catalog, languages: ["en", "de"] } } });
  });
  await page.route("**/api/v1/settings", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, app: { ...body.app, language: "de" } } });
  });
  const asked: string[] = [];
  page.on("request", (request) => {
    const language = /\/app\/catalog\/.*texts.*?(en|de)\b/.exec(request.url())?.[1];
    if (language) asked.push(language);
  });
  await openSignedIn(page, "/cards/1002");
  await page.getByRole("tab", { name: "Card text" }).click();
  await expect(page.getByRole("radio", { name: "German" })).toBeChecked();
  expect(asked).not.toContain("en");
});

test("About names the licenses, where the pictures come from, and where a problem is reported", async ({ page }) => {
  await openSignedIn(page, "/settings?tab=about");
  await expect(part(page).getByText("YGOPRODeck, YGOResources, Yugipedia")).toBeVisible();
  await expect(part(page).getByText(/not made or approved by Konami/)).toBeVisible();
  await expect(part(page).getByRole("link", { name: "MIT" })).toHaveAttribute("href", /\/LICENSE$/);
  await expect(part(page).getByRole("listitem").filter({ hasText: "Report a problem" }).getByRole("link")).toHaveAttribute("href", /\/issues\/new$/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "about");
});

test("Low Memory mode shows what was found, holds a choice, and a refused choice goes back", async ({ page }) => {
  test.skip(test.info().project.name !== "chromium-1440", "one setting for the whole server, which these tests share");
  await signIn(page);
  await page.request.patch("/api/v1/settings/memory", { headers: WEB, data: { mode: "auto" } });
  await openSignedIn(page, "/settings?tab=performance");
  const mode = part(page).getByLabel("Low Memory mode");
  await expect(mode).toHaveValue("auto");
  await expect(mode).toHaveAccessibleDescription(/^Found: .*(MB memory|no memory limit found), .*CPU/);
  const facts = part(page).getByRole("definition");
  await expect(facts.nth(2)).toHaveText(/^([\d,]+ MB|not known on this system)$/); // the server process

  await mode.selectOption("on");
  await expect(facts.nth(0)).toHaveText("on");
  await page.reload();
  await expect(part(page).getByLabel("Low Memory mode")).toHaveValue("on");

  await page.route("**/api/v1/settings/memory", (route) => route.request().method() === "PATCH"
    ? route.fulfill({ status: 422, json: { detail: "The disk is full.", code: "disk_full" } }) : route.fallback());
  await part(page).getByLabel("Low Memory mode").selectOption("off");
  await expect(part(page).getByText(/The disk is full/)).toBeVisible();
  await expect(part(page).getByLabel("Low Memory mode")).toHaveValue("on");
  await page.unroute("**/api/v1/settings/memory");
  await page.request.patch("/api/v1/settings/memory", { headers: WEB, data: { mode: "auto" } });
});

test("the language of the card texts is sent also when the page is left at once", async ({ page }) => {
  await page.addInitScript(() => {
    const send = window.fetch.bind(window);
    window.fetch = (input, init) => {
      if (input instanceof Request && input.method === "PATCH" && input.url.endsWith("/settings/app")) document.documentElement.dataset.keptAlive = String(input.keepalive);
      return send(input, init);
    };
  });
  await page.route("**/api/v1/settings/app", (route) => (route.request().method() === "PATCH" ? undefined : route.fallback()));
  await openSignedIn(page, "/settings?tab=general");
  const general = page.locator("summary", { hasText: "General" });
  await expect(async () => { // below 900 px the part may be closed for a moment, or until it is opened
    if (!(await page.getByLabel("Language of card texts").isVisible())) await general.click({ timeout: 1000 });
    await expect(page.getByLabel("Language of card texts")).toBeVisible({ timeout: 2000 });
  }).toPass();
  await page.getByLabel("Language of card texts").selectOption("de");
  await expect(page.locator("html")).toHaveAttribute("data-kept-alive", "true");
});

test("the old change logs are counted in whole sentences", async ({ page }) => {
  await page.route("**/api/v1/history/legacy-import", (route) => route.fulfill({ json: { files: [], totals: { lines: 3, converted: 2, already_present: 1, superseded: 0, invalid: 0 } } }));
  await openSignedIn(page, "/settings?tab=data");
  await part(page).getByRole("button", { name: "Add to the history" }).click();
  await expect(part(page).getByText("2 lines added, 1 line was there already")).toBeVisible();
});
