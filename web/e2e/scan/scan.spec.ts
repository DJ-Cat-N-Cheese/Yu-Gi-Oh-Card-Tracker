import type { Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, isPhone, makeCollection as emptyCollection, signIn, expectShown, hearPresses } from "../app/helpers";
import { fakeCamera, lamp, lay, pictureFile } from "./fakeCamera";
import { copiesIn, emptySession, expect, items, scanned, test } from "./session";

const messages = (page: Page) => page.getByRole("region", { name: "Messages" });
async function startScanningAgain(page: Page): Promise<void> {
  await page.goto("/scan");
  await page.getByRole("button", { name: "Start scanning" }).click();
}
const recent = (page: Page) => page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem");
const line = (page: Page) => page.getByRole("region", { name: "Camera" }).getByRole("status");

async function startScanning(page: Page): Promise<void> {
  await page.goto("/scan");
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("Ready, place a card");
}

test("cards laid down one after the other are listed and saved, and the save can be undone", async ({ page }) => {
  const file = await emptySession(page, "Scan", ["Staples Box"]);
  await startScanning(page);
  // The words stand there for a moment only, so both are watched at once.
  await Promise.all([lay(page, 12), expect(line(page)).toContainText("Got it"), expect(recent(page)).toHaveCount(1)]);
  await lay(page, 13);
  await expect(recent(page)).toHaveCount(2);
  await lay(page, 14, "rarityUnclear");
  await expect(recent(page)).toHaveCount(3);
  await expect(page.getByRole("link", { name: "Review 1 card" })).toBeVisible();
  // The same card lies there on and on: still one.
  await page.waitForTimeout(1500);
  expect(await items(page)).toHaveLength(3);
  expect(await copiesIn(page, file)).toBe(0); // nothing is in the collection before somebody saves
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);

  await page.getByRole("button", { name: "Save 2 of 3 cards" }).click();
  await expect(page.getByText(/2 cards saved to Scan.*, 1 still in Review/).first()).toBeVisible();
  await expect(recent(page)).toHaveCount(1);
  expect(await copiesIn(page, file)).toBe(2);
  await page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(recent(page)).toHaveCount(3);
  expect(await copiesIn(page, file)).toBe(0);
});

test("one more copy, undo and pause, also with the keys", async ({ page }) => {
  await emptySession(page, "Keys");
  await startScanning(page);
  await lay(page, 21);
  await expect(recent(page)).toHaveCount(1);
  await expect(recent(page).first()).toContainText("EN021");
  if (isPhone(page)) {
    await page.getByRole("button", { name: "One more" }).click();
    await expect(recent(page)).toHaveCount(2);
    await page.locator(".scan-buttons").getByRole("button", { name: "Undo" }).click();
    await expect(recent(page)).toHaveCount(1);
    return;
  }
  await page.locator("h1").click();
  await page.keyboard.press("f");
  await expect(recent(page)).toHaveCount(2);
  await page.keyboard.press("z");
  await expect(recent(page)).toHaveCount(1);
  await page.keyboard.press("Space");
  await expect(line(page)).toHaveText("Paused");
  await lay(page, 22);
  await page.waitForTimeout(1200);
  expect(await items(page)).toHaveLength(1);
  await page.locator("h1").click();
  await page.keyboard.press("Space");
  await expect(recent(page)).toHaveCount(2); // the card that was laid down meanwhile
});

test("One more whose answer was lost can be tried again and adds one copy", async ({ page }) => {
  await emptySession(page, "More lost");
  await scanned(page, { number: 21 });
  let tries = 0;
  await page.route("**/scan/items/*/copy", async (route) => {
    if (tries++ > 0) return route.fallback();
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.goto("/scan");
  await page.getByRole("button", { name: /^One more/ }).click();
  await expect(recent(page)).toHaveCount(2); // the page has heard of it
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(messages(page).getByText(/^One more/)).toBeVisible();
  expect(tries).toBe(2);
  expect(await items(page)).toHaveLength(2);
});

test("the same card scanned again is no line and no question; one press counts it", async ({ page }) => {
  const file = await emptySession(page, "Again");
  await scanned(page, { number: 31 });
  await startScanning(page);
  await lay(page, 31, "sameCard");
  const again = page.getByRole("button", { name: /^Seen again: one more/ });
  await expect(again).toBeVisible();
  await expect(line(page)).toContainText("Seen again: "); // also when its line is far up in the list
  await expect(recent(page)).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Save 1 card" })).toBeEnabled();
  expect(await items(page)).toMatchObject([{ state: "ready", seen_again: expect.any(String) }]);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await again.click();
  await expect(again).toHaveCount(0);
  await page.getByRole("button", { name: "Save 2 cards" }).click();
  await expect(page.getByText(/2 cards saved to/).first()).toBeVisible();
  expect(await copiesIn(page, file)).toBe(2);
});

test("pressing on a slow line counts the card that was seen again once", async ({ page }) => {
  await emptySession(page, "Slow line");
  await scanned(page, { number: 32 }, { number: 32, shows: "sameCard", laid: false });
  for (const path of ["**/api/v1/scan/items/*/copy**", "**/api/v1/scan/items?**", "**/api/v1/scan/items"]) {
    await page.route(path, async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 300));
      await route.continue();
    });
  }
  await page.goto("/scan");
  const again = page.getByRole("button", { name: /^Seen again: one more/ });
  await expect(again).toBeVisible();
  for (let press = 0; press < 12; press++) {
    await again.click({ timeout: 500 }).catch(() => undefined);
    await page.waitForTimeout(80);
  }
  await expect(again).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Save 2 cards" })).toBeVisible();
  expect(await items(page)).toHaveLength(2);
});

test("only one device scans; the other one can take over", async ({ page }) => {
  await emptySession(page, "Two devices");
  await change(page, "POST", "/scan/session/camera", { device_id: "other", name: "Another phone or tablet", take_over: true });
  await page.goto("/scan");
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("Another phone or tablet is scanning");
  await lay(page, 41);
  await page.waitForTimeout(1200);
  expect(await items(page)).toHaveLength(0);
  await page.getByRole("button", { name: "Scan here" }).click();
  await expect(recent(page)).toHaveCount(1);
});

test("a picture whose answer was lost is one card", async ({ page }) => {
  await emptySession(page, "Lost picture");
  await startScanning(page);
  let lost = 0;
  await page.route("**/api/v1/scan/captures", async (route) => {
    if (lost++ > 0) return route.fallback();
    await route.fetch(); // the server has it
    return route.abort("connectionreset");
  });
  await lay(page, 51);
  await expect.poll(() => lost).toBeGreaterThan(1);
  await expect(recent(page)).toHaveCount(1);
  await page.waitForTimeout(1000);
  expect(await items(page)).toHaveLength(1);
});

test("a save whose answer was lost is made once", async ({ page }) => {
  const file = await emptySession(page, "Lost save");
  await scanned(page, { number: 61 }, { number: 62 });
  let lost = false;
  await page.route("**/api/v1/scan/session/commit", async (route) => {
    if (lost) return route.fallback();
    lost = true;
    await route.fetch();
    return route.abort("connectionreset");
  });
  await page.goto("/scan/session");
  await page.getByRole("button", { name: "Save 2 cards" }).click();
  const note = page.getByRole("alert").filter({ hasText: "nothing is done twice" });
  await expect(note).toBeVisible();
  await note.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText(/2 cards saved to/).first()).toBeVisible();
  expect(await copiesIn(page, file)).toBe(2);
});

test("a card that changed meanwhile is not saved as something else", async ({ page }) => {
  const file = await emptySession(page, "Changed");
  await scanned(page, { number: 63 });
  await page.route("**/api/v1/scan/session/commit", async (route) => {
    const [item] = await items(page);
    await change(page, "PATCH", `/scan/items/${item!.id}`, { revision: item!.revision, condition: "Good" });
    await route.fallback();
  }, { times: 1 });
  await page.goto("/scan/session");
  await page.getByRole("button", { name: "Save 1 card" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Not saved." })).toBeVisible();
  expect(await copiesIn(page, file)).toBe(0);
  await page.getByRole("button", { name: "Save 1 card" }).click();
  await expect(page.getByText(/1 card saved to/).first()).toBeVisible();
  expect(await copiesIn(page, file)).toBe(1);
});

for (const rotation of [0, 90, 180, 270] as const) {
  test(`a camera turned by ${rotation}: its whole picture is seen in a wide and a tall window, with the frame on the card`, async ({ page }) => {
    await emptySession(page, `Turned ${rotation}`);
    await change(page, "PATCH", "/scan/session", { rotation });
    await fakeCamera(page, { rotation });
    await startScanning(page);
    await lay(page, 27);
    await expect(recent(page)).toHaveCount(1);
    await expect(recent(page).first()).toContainText("EN027");
    const own = page.viewportSize()!;
    const places = () => page.locator(".scan-view").evaluate((view) => [view, view.querySelector("video")!, view.querySelector("polygon")!].map((element) => element.getBoundingClientRect().toJSON() as DOMRect));
    for (const size of [own, { width: own.height, height: own.width }]) {
      await page.setViewportSize(size);
      await expect(async () => {
        const [view, picture, frame] = (await places()) as [DOMRect, DOMRect, DOMRect];
        expect(picture.left).toBeGreaterThan(view.left - 1);
        expect(picture.top).toBeGreaterThan(view.top - 1);
        expect(picture.right).toBeLessThan(view.right + 1);
        expect(picture.bottom).toBeLessThan(view.bottom + 1);
        expect(Math.max(picture.width / view.width, picture.height / view.height)).toBeCloseTo(1, 1);
        // Where `fakeCamera.ts` draws the card.
        const crop = Math.min(picture.width, (picture.height * 9) / 16);
        const cropHeight = (crop * 16) / 9;
        const near = 0.05 * crop;
        expect(Math.abs(frame.left - (picture.left + (picture.width - crop) / 2 + (16 / 135) * crop))).toBeLessThan(near);
        expect(Math.abs(frame.width - (103 / 135) * crop)).toBeLessThan(near);
        expect(Math.abs(frame.top - (picture.top + (picture.height - cropHeight) / 2 + (18 / 240) * cropHeight))).toBeLessThan(near);
        expect(Math.abs(frame.height - (150 / 240) * cropHeight)).toBeLessThan(near);
      }).toPass({ timeout: 5000 });
      await expectNoSidewaysScroll(page);
    }
  });
}

test("a blocked camera says how to allow it", async ({ page }) => {
  await emptySession(page, "Blocked");
  await fakeCamera(page, { refuse: "NotAllowedError" });
  await page.goto("/scan");
  await expect(page.getByRole("button", { name: "Start scanning" })).toBeVisible();
  expect(await page.evaluate(() => window.fakeCamera.asked)).toBe(0);
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("The browser blocks the camera");
  await expect(page.getByText("Allow the camera for this address")).toBeVisible();
  await expect(page.getByText("Try HTTPS or localhost")).toHaveCount(0);
  expect(await page.evaluate(() => window.fakeCamera.asked)).toBe(1);
  await expectNoSidewaysScroll(page);
});

test("a camera whose picture the browser does not play goes off again", async ({ page }) => {
  await emptySession(page, "Not played");
  await fakeCamera(page);
  await page.addInitScript(() => {
    HTMLMediaElement.prototype.play = () => Promise.reject(new DOMException("Refused by the test", "NotAllowedError"));
  });
  await page.goto("/scan");
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("The browser blocks the camera");
  expect(await page.evaluate(() => [window.fakeCamera.asked, window.fakeCamera.stopped])).toEqual([1, 1]);
});

test("the scan button is available when the browser has no camera API, and a failed attempt keeps pictures available", async ({ page }) => {
  await emptySession(page, "Camera unavailable");
  await fakeCamera(page, { none: true });
  const attempts: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/scan/session/camera") attempts.push(request.url());
  });
  await page.goto("/scan");
  await expect(page.getByRole("button", { name: "Start scanning" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Scan from a picture" })).toBeVisible();
  await expect(page.getByText("Try HTTPS or localhost")).toHaveCount(0);
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("Live camera unavailable at this address");
  await expect(page.getByText("Try HTTPS or localhost")).toBeVisible();
  await expect(page.getByText("Allow the camera for this address")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Scan from a picture" })).toBeVisible();
  expect(attempts).toEqual([]);
});

test("without a live camera, pictures work as files", async ({ page }) => {
  await emptySession(page, "Files");
  await fakeCamera(page, { none: true });
  await page.goto("/scan");
  await expect(page.getByRole("button", { name: "Start scanning" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Scan from a picture" })).toBeVisible();
  await change(page, "POST", "/scan/session/camera", { device_id: "other", name: "Another phone", take_over: true });
  const files = [await pictureFile(page, 71), await pictureFile(page, 72), await pictureFile(page, 73, "unreadable")];
  await page.getByLabel("Pictures of cards").first().setInputFiles(files);
  await page.getByRole("button", { name: "Scan here" }).click(); // the refused pictures are sent after all
  await expect(recent(page)).toHaveCount(2);
  // The third one is not lost: somebody decides.
  await expect(page.getByText("1 picture could not be read.")).toBeVisible();
  await page.getByRole("button", { name: "Look" }).click();
  const dialog = page.getByRole("dialog", { name: "Pictures that could not be read" });
  await expect(dialog.getByRole("listitem")).toHaveCount(1);
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "To Review" }).click();
  await expect(page.getByRole("link", { name: "Review 1 card" })).toBeVisible();
});

test("a chosen picture in which nothing is seen is kept and says so, also while the exact reader is being prepared", async ({ page }) => {
  await emptySession(page, "Nothing seen");
  await fakeCamera(page, { none: true });
  await page.goto("/scan");
  await page.getByLabel("Pictures of cards").first().setInputFiles([await pictureFile(page, 74, "blurry")]);
  await expect(page.getByText("1 picture could not be read.")).toBeVisible();
  await page.getByRole("button", { name: "Look" }).click();
  await expect(page.getByRole("dialog", { name: "Pictures that could not be read" }).getByRole("listitem")).toContainText("blurry");
  // The server keeps it for the exact reader; see tests/test_scan_session.py.
  await page.route("**/api/v1/scan/session?*", async (route) => {
    const session = (await (await route.fetch()).json()) as { pictures: object[] };
    await route.fulfill({ json: { ...session, pictures: session.pictures.map((one) => ({ ...one, state: "waiting", problem: "reader_preparing" })) } });
  });
  await page.goto("/scan");
  await expect(page.getByText("1 picture will be read again")).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("another browser shows a scanned card without a reload", async ({ page, browser }) => {
  await emptySession(page, "Two browsers");
  const other = await (await browser.newContext()).newPage();
  await signIn(other);
  await other.goto("/scan/session");
  await expect(other.getByText("No scanned cards")).toBeVisible();
  await startScanning(page);
  await lay(page, 81);
  await expect(other.getByRole("list", { name: "Scanned cards" }).getByRole("listitem")).toHaveCount(1);
  await other.context().close();
});

test("what is said about all new cards stands on the page and can be taken back", async ({ page }) => {
  await emptySession(page, "New in", ["Staples Box"]);
  await page.goto("/scan");
  await page.getByRole("button", { name: "Change" }).click();
  const dialog = page.getByRole("dialog", { name: "New cards" });
  await dialog.getByLabel("Storage").selectOption("Staples Box");
  await dialog.getByLabel("Edition").selectOption({ label: "Mostly 1st Edition" });
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.locator("#content").getByText("Staples Box")).toBeVisible();
  await scanned(page, { number: 34, shows: "editionUnclear" });
  // The page does not wait for the settings. A card that was faster than the edition gets it as soon as that is saved.
  await expect.poll(async () => (await items(page))[0]).toMatchObject({ state: "ready", first_edition: true, storage: "Staples Box" });
  await page.goto("/scan");
  await expect(page.getByText("Mostly 1st Edition")).toBeVisible();
  await page.getByRole("button", { name: "Clear edition" }).click();
  await expect(page.getByText("Mostly 1st Edition")).toBeHidden();
});

test("the list: find, filter, change, remove and bring back", async ({ page }) => {
  page.on("console", (m) => { if (m.text().startsWith("GLIDE")) console.log(m.text()); });
  const heard = await hearPresses(page);
  await emptySession(page, "List", ["Staples Box"]);
  await scanned(page, { number: 3 }, { number: 3 }, { number: 1 }, { number: 5 }, { number: 6, shows: "rarityUnclear" });
  await page.goto("/scan/session");
  const rows = page.getByRole("list", { name: "Scanned cards" }).getByRole("listitem");
  await expect(rows).toHaveCount(4);
  await expect(rows.filter({ hasText: "EN003" })).toContainText("×2");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);

  await page.getByRole("searchbox", { name: "Search" }).last().fill("ds13 en003");
  await expect(rows).toHaveCount(1);
  await page.reload(); // the address knows it
  await expect(rows).toHaveCount(1);
  await page.getByRole("button", { name: "Clear search" }).click();
  await page.getByRole("button", { name: "Uncertain 1" }).click();
  await expect(rows).toHaveCount(1);
  await page.getByRole("button", { name: "Uncertain 1" }).click();
  await page.getByRole("button", { name: "All filters" }).click();
  await page.getByRole("dialog", { name: "Filters" }).getByLabel("Rarity").selectOption({ index: 1 });
  await page.getByRole("button", { name: /^Show \d+ card/ }).click();
  await expect(rows).not.toHaveCount(4);
  // As on a slow device: the lines that come back are drawn long after the press, and the next press is still the person's own.
  await page.evaluate(() => window.addEventListener("click", () => { const end = performance.now() + 700; while (performance.now() < end); }, { capture: true, once: true }));
  await page.getByRole("button", { name: "Clear rarity" }).click();
  await expect(rows).toHaveCount(4);

  // One of two equal cards becomes another one; both stay cards of their own.
  await page.getByRole("button", { name: "More for Crimson Dragon 3" }).click();
  await expectShown(page.getByRole("menuitem", { name: "Look at one of them" }), heard);
  await page.getByRole("menuitem", { name: "Look at one of them" }).click();
  const dialog = page.getByRole("dialog", { name: "Crimson Dragon 3" });
  await dialog.getByLabel("Condition").selectOption("Good");
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  await expect(rows).toHaveCount(5);
  await page.waitForTimeout(500); // a press just after a line came in from the server means what was there before

  await rows.filter({ hasText: "EN003" }).first().getByRole("checkbox").check();
  await rows.filter({ hasText: "EN003" }).last().getByRole("checkbox").check();
  await page.getByRole("group", { name: "Selection" }).getByRole("button", { name: "Remove" }).click();
  await expect(rows).toHaveCount(3);
  await page.getByRole("dialog", { name: "2 cards removed from the session" }).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(rows).toHaveCount(5);
  expect(await items(page)).toHaveLength(5);
});

test("a session that cannot be loaded says so and loads again", async ({ page }) => {
  await emptySession(page, "Failed");
  await page.route("**/api/v1/scan/items?*", (route) => route.fulfill({ status: 500, json: { detail: "Broken by the test", code: "x" } }));
  await page.goto("/scan");
  await expect(page.getByRole("heading", { name: "The scan session could not be loaded" })).toBeVisible({ timeout: 20_000 });
  await page.unroute("**/api/v1/scan/items?*");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("button", { name: "Start scanning" })).toBeVisible();
});

test("the edition is asked once on the scan page, and the answer can be undone", async ({ page }) => {
  await emptySession(page, "One question");
  await scanned(page, { number: 31, shows: "editionUnclear" }, { number: 32, shows: "editionUnclear" });
  await page.goto("/scan");
  await expect(page.getByText("Which edition are these cards?")).toBeVisible();
  await page.getByRole("button", { name: "1st Edition", exact: true }).click();
  await expect(page.getByText("Which edition are these cards?")).toHaveCount(0);
  await expect(page.getByText("Mostly 1st Edition")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save 2 cards" })).toBeVisible();
  await page.getByRole("region", { name: "Messages" }).getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(page.getByText("Which edition are these cards?")).toBeVisible();
  expect((await items(page)).map(({ state }) => state)).toEqual(["needs_review", "needs_review"]);
});

test("a lamp that mirrors on the card is said until it is moved, and then the card is read again", async ({ page }) => {
  await emptySession(page, "Lamp");
  await startScanning(page);
  const hint = page.getByText("Move the lamp to the side: the edition cannot be read");
  await lamp(page, true);
  await lay(page, 12);
  await expect(hint).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  expect(await items(page)).toMatchObject([{ state: "needs_review", open: ["edition"] }]);
  await lamp(page, false); // the card stays where it is
  await expect(hint).toHaveCount(0);
  await expect.poll(async () => (await items(page)).map(({ state, open }) => ({ state, open }))).toEqual([{ state: "ready", open: [] }]);
});

test("nothing is said about the lamp once the edition was answered for all cards", async ({ page }) => {
  await emptySession(page, "Lamp, answered");
  await startScanning(page);
  await lamp(page, true);
  await lay(page, 12);
  await expect(page.getByText("Move the lamp to the side")).toBeVisible();
  await page.getByRole("button", { name: "Unlimited", exact: true }).click(); // one press
  await expect(page.getByText("Move the lamp to the side")).toHaveCount(0);
  await lay(page, 13); // and it holds for the next card
  await expect(recent(page)).toHaveCount(2);
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["ready", "ready"]);
  await expect(page.getByText("Move the lamp to the side")).toHaveCount(0);
});

test("a card is told even if the list was faster than the news of it", async ({ page }) => {
  await emptySession(page, "Slow news");
  // The news come late, as on a busy computer; whatever else happens loads the list before.
  await page.routeWebSocket(/\/live/, (socket) => {
    const server = socket.connectToServer();
    socket.onMessage((message) => server.send(message));
    server.onMessage((message) => {
      if (String(message).includes("item.changed")) setTimeout(() => socket.send(message), 1500);
      else socket.send(message);
    });
  });
  await startScanning(page);
  await Promise.all([lay(page, 12), expect(line(page)).toContainText("Got it")]);
});

test("a card laid down right after Done goes to the new storage, or to the old one if that was refused", async ({ page }) => {
  await emptySession(page, "Right after", ["Old Box", "New Box"]);
  await startScanning(page);
  const choose = async (storage: string) => {
    await page.getByRole("button", { name: "Change" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New cards" });
    await dialog.getByLabel("Storage").selectOption(storage);
    await dialog.getByRole("button", { name: "Done" }).click();
  };
  await choose("Old Box");
  let refuse = false;
  await page.route("**/api/v1/scan/session?*", async (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    await new Promise((resolve) => setTimeout(resolve, 3000)); // a busy server
    return refuse ? route.fulfill({ status: 422, json: { detail: "Refused by the test", code: "x" } }) : route.fallback();
  });
  await choose("New Box");
  await lay(page, 12);
  await expect(recent(page)).toHaveCount(1);
  await expect.poll(() => items(page)).toMatchObject([{ storage: "New Box" }]); // its line was there before the server had it
  refuse = true;
  await choose("Old Box");
  await lay(page, 13);
  await expect(recent(page)).toHaveCount(2);
  await expect.poll(() => items(page)).toMatchObject([{ storage: "New Box" }, { storage: "New Box" }]);
  await expect(page.locator("#content").getByText("New Box").first()).toBeVisible(); // and the page says so
});

test("on a phone the question on the edition stands right under the picture", async ({ page }) => {
  await emptySession(page, "In view");
  await scanned(page, { number: 8, shows: "editionUnclear" });
  await page.goto("/scan");
  const question = page.getByText("Which edition are these cards?");
  await expect(question).toBeVisible();
  const buttons = await page.locator(".scan-buttons").boundingBox();
  expect((await question.boundingBox())!.y).toBeLessThan(buttons!.y);
  await expect(page.getByRole("button", { name: "Unlimited", exact: true })).toBeInViewport({ ratio: 1 });
});

test("cards laid down while the line is cut all arrive when it is back", async ({ page }) => {
  await emptySession(page, "Cut");
  await startScanning(page);
  await lay(page, 60);
  await expect.poll(async () => (await items(page)).length).toBe(1); // sent: its line alone stands there earlier
  let cut = true;
  await page.route("**/api/v1/scan/captures", (route) => (cut ? route.abort("connectionreset") : route.fallback()));
  for (const number of [61, 62, 63, 64]) {
    await lay(page, number);
    await page.waitForTimeout(2000);
  }
  await expect(line(page)).toHaveText("Connection lost, 4 pictures wait");
  cut = false;
  await expect.poll(async () => (await items(page)).map(({ name }) => String(name).split(" ").at(-1)), { timeout: 40_000 }).toEqual(["60", "61", "62", "63", "64"]);
});

test("a card whose picture was not sent yet is still there after the page is loaded again", async ({ page }) => {
  const file = await emptySession(page, "Loaded again");
  await page.addInitScript(() => {
    // How many connections to the browser's storage are not closed again.
    const counts = (window as unknown as { storage: { opened: number; closed: number } }).storage = { opened: 0, closed: 0 };
    const open = indexedDB.open.bind(indexedDB);
    indexedDB.open = (...args) => (counts.opened++, open(...args));
    const close = IDBDatabase.prototype.close;
    IDBDatabase.prototype.close = function () {
      counts.closed++;
      close.call(this);
    };
  });
  await startScanning(page);
  let cut = true;
  await page.route("**/api/v1/scan/captures", (route) => (cut ? route.abort("connectionreset") : route.fallback()));
  await lay(page, 60);
  await expect(recent(page).first()).toContainText("Sending picture");
  const laid = Date.now();
  await expect.poll(() => page.evaluate(() => {
    const { opened, closed } = (window as unknown as { storage: { opened: number; closed: number } }).storage;
    return opened - closed;
  })).toBe(0);
  page.on("dialog", (dialog) => void dialog.accept()); // the browser asks before the page is left
  await page.waitForTimeout(3000);
  await page.reload();
  await expect(recent(page).first()).toContainText("Sending picture");
  const reloaded = Date.now();
  cut = false;
  await expect(recent(page).first()).toContainText("EN060", { timeout: 40_000 });
  await expect(recent(page)).toHaveCount(1);
  // The line counts from when the card was laid down, so a product opened since does not take it.
  const [first] = await items(page);
  expect(Date.parse(String(first!.created_at))).toBeLessThan(Math.min(reloaded - 2000, laid + 1000));
  await page.reload(); // sent: nothing is left that would be sent again
  await expect(recent(page)).toHaveCount(1);
  await page.getByRole("button", { name: "Save 1 card" }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(1);
});

/** Until the browser has written the picture down: only then can the next visit send it. */
const expectKept = (page: Page) => expect.poll(() => page.evaluate(() => new Promise<number>((resolve, reject) => {
  const opening = indexedDB.open("openyugi-scan", 1);
  opening.addEventListener("error", () => reject(opening.error));
  opening.addEventListener("success", () => {
    const counting = opening.result.transaction("waiting-pictures").objectStore("waiting-pictures").count();
    counting.addEventListener("success", () => {
      opening.result.close();
      resolve(counting.result);
    });
  });
}))).toBe(1);

/**
 * A line that is cut for as long as the page that is open now is there. It sends again by itself, and must not get through
 * just before it is left: then nothing is kept for the next one.
 */
async function cutUntilLeft(page: Page): Promise<() => boolean> {
  let cut = true;
  page.once("framenavigated", () => (cut = false));
  return () => cut;
}

for (const [what, refused] of [["sent", false], ["told if the server will not have it", true]] as const) {
  test(`a picture that was not sent is ${what} also when the app is next opened on another page`, async ({ page }) => {
    await emptySession(page, "Elsewhere");
    await startScanning(page);
    const cut = await cutUntilLeft(page);
    await page.route("**/api/v1/scan/captures", (route) => {
      if (cut()) return route.abort("connectionreset");
      return refused ? route.fulfill({ status: 413, json: { detail: "Too large", code: "too_large" } }) : route.fallback();
    });
    await lay(page, 60);
    await expect(recent(page).first()).toContainText("Sending picture");
    await expectKept(page);
    page.on("dialog", (dialog) => void dialog.accept()); // the browser asks before the page is left
    await page.goto("/");
    if (refused) await expect(page.getByRole("region", { name: "Messages" })).toContainText("Scan that card again");
    else await expect.poll(async () => (await items(page)).map(({ set_code: code }) => code), { timeout: 40_000 }).toEqual([expect.stringMatching(/EN060$/)]);
  });
}

test("a browser whose storage is slow to answer when the app opens still sends what it kept", async ({ page }) => {
  await page.addInitScript(() => {
    if (location.pathname !== "/") return;
    const open = indexedDB.open.bind(indexedDB);
    indexedDB.open = (...args) => {
      const request = open(...args);
      const listen = request.addEventListener.bind(request);
      request.addEventListener = (type: string, heard: EventListenerOrEventListenerObject) =>
        listen(type, type === "success" ? (event) => setTimeout(() => (heard as EventListener)(event), 3000) : heard);
      return request;
    };
  });
  await emptySession(page, "Slow storage");
  await startScanning(page);
  const cut = await cutUntilLeft(page);
  await page.route("**/api/v1/scan/captures", (route) => (cut() ? route.abort("connectionreset") : route.fallback()));
  await lay(page, 60);
  await expect(recent(page).first()).toContainText("Sending picture");
  await expectKept(page);
  page.on("dialog", (dialog) => void dialog.accept());
  await page.goto("/");
  await expect.poll(async () => (await items(page)).map(({ set_code: code }) => code), { timeout: 40_000 }).toEqual([expect.stringMatching(/EN060$/)]);
});

test("a card every 1.2 seconds on a slow line: none is lost, none is twice, also when the page is left", async ({ page }) => {
  await emptySession(page, "Slow line");
  await startScanning(page);
  await page.route("**/api/v1/scan/captures", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 2500));
    await route.fallback();
  });
  for (const number of [60, 61, 62, 63, 64, 65]) {
    await lay(page, number);
    await page.waitForTimeout(1200);
  }
  // By a link of the app: what waits is sent all the same.
  await page.getByRole("link", { name: "Review" }).first().click();
  await expect(page.getByRole("heading", { name: "Review", level: 1 })).toBeVisible();
  await expect.poll(async () => (await items(page)).map(({ name }) => String(name).split(" ").at(-1)), { timeout: 40_000 }).toEqual(["60", "61", "62", "63", "64", "65"]);
});

test("a card that could not be read has a line all the same, also when the next one lies there already", async ({ page }) => {
  await emptySession(page, "Said");
  await startScanning(page);
  await lay(page, 60, "blurry");
  await expect(line(page)).toHaveText("Hold still");
  await lay(page, 61);
  await expect(recent(page)).toHaveCount(2);
  await expect(recent(page).nth(0)).toContainText("EN061");
  await expect(recent(page).nth(1)).toContainText("Not recognized");
  await expect(recent(page).nth(1)).toContainText("Choose the card");
  await expect.poll(() => recent(page).nth(1).locator("img").evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0); // what the camera saw
  await expect(page.getByRole("heading", { name: "This session 2 cards" })).toBeVisible();
  await expectAccessible(page);
  await recent(page).nth(1).getByRole("button", { name: /^More for/ }).click();
  await page.getByRole("menuitem", { name: /^Take it again/ }).click();
  await expect(recent(page)).toHaveCount(1);
  await lay(page, 62);
  await expect(recent(page)).toHaveCount(2);
});

test("a card that lies there unread is taken again at once", async ({ page }) => {
  await emptySession(page, "Take again");
  await startScanning(page);
  await lay(page, 63, "nothingClear");
  await expect(recent(page).first()).toContainText("Choose the card");
  await recent(page).first().getByRole("button", { name: /^More for/ }).click();
  await page.evaluate(() => window.fakeCamera.lay(63));
  await page.getByRole("menuitem", { name: /^Take it again/ }).click();
  await expect(recent(page).first()).toContainText("EN063");
  await expect(recent(page)).toHaveCount(1);
});

test("a line stands from the moment the picture is taken, also on a line that is cut, and stays the same line", async ({ page }) => {
  await emptySession(page, "At once");
  await startScanning(page);
  let cut = true;
  await page.route("**/api/v1/scan/captures", (route) => (cut ? route.abort("connectionreset") : route.fallback()));
  await lay(page, 60);
  await expect(recent(page)).toHaveCount(1);
  await expect(recent(page).first()).toContainText("Sending picture");
  await expect(recent(page).first()).toContainText("Keep this tab open");
  await recent(page).first().evaluate((row) => row.setAttribute("data-mark", "first"));
  await lay(page, 61);
  await expect(recent(page)).toHaveCount(2);
  cut = false;
  await expect(recent(page).nth(1)).toContainText("EN060", { timeout: 40_000 });
  await expect(recent(page).nth(0)).toContainText("EN061", { timeout: 40_000 });
  await expect(recent(page)).toHaveCount(2);
  await expect(recent(page).nth(1)).toHaveAttribute("data-mark", "first"); // the very same line, never away
});

test("the only fitting printing is a proposal: one press says yes", async ({ page }) => {
  await emptySession(page, "Fits");
  await scanned(page, { number: 62, shows: "rarityUnclear" });
  await page.goto("/scan");
  await expect(recent(page).first()).toContainText(/DS\d+-EN062, .+\?/);
  await recent(page).first().getByRole("button", { name: /^Yes, / }).click();
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["ready"]);
});

test("five hundred cards: the camera stays in view, and a new card pushes nothing away from whoever has scrolled down", async ({ page }) => {
  test.slow();
  await emptySession(page, "Five hundred");
  await scanned(page, { number: 60 });
  const [first] = await items(page);
  for (let made = 1; made < 500; ) {
    const some = Math.min(99, 500 - made);
    const [now] = (await items(page)).filter(({ id }) => id === first!.id);
    const answer = await page.request.patch(`/api/v1/scan/items/${now!.id}`, { data: { revision: now!.revision, more_copies: some }, headers: { "X-OpenYuGi-Client": "web" } });
    expect(answer.ok(), await answer.text()).toBe(true);
    made += some;
  }
  await startScanning(page);
  await expect(page.getByRole("heading", { name: "This session 500 cards" })).toBeVisible();
  const list = page.getByRole("list", { name: "Cards of this session" });
  const row = recent(page).nth(45);
  await row.evaluate((element) => {
    element.setAttribute("data-mark", "seen");
    element.scrollIntoView({ block: "center", behavior: "instant" });
  });
  if (!isPhone(page)) await expect(page.getByRole("region", { name: "Camera" })).toBeInViewport({ ratio: 0.95 });
  const seen = page.locator("[data-mark=seen]");
  await page.waitForTimeout(400);
  const before = await seen.boundingBox();
  await lay(page, 61);
  await expect(page.getByRole("heading", { name: "This session 501 cards" })).toBeAttached();
  await expect(recent(page).first()).toContainText("EN061");
  await page.waitForTimeout(400);
  expect(Math.abs((await seen.boundingBox())!.y - before!.y)).toBeLessThan(2);
  // All of them can be reached.
  await expect(async () => {
    await list.evaluate((element) => (element.scrollHeight > element.clientHeight + 4 ? element.scrollTo({ top: element.scrollHeight }) : window.scrollTo({ top: document.documentElement.scrollHeight })));
    expect(await recent(page).count()).toBe(501);
  }).toPass();
});

const undoButton = (page: Page) => page.getByRole("button", { name: /^Undo( Z)?$/ }).and(page.locator("#content *"));

test("Undo takes back the save if that was the last thing, and never what another device did", async ({ page }) => {
  const file = await emptySession(page, "Last thing");
  await startScanning(page);
  await lay(page, 60);
  await expect(recent(page)).toHaveCount(1);
  await lay(page, 61, "rarityUnclear");
  await expect(recent(page)).toHaveCount(2);
  await page.getByRole("button", { name: "Save 1 of 2 cards" }).click();
  await expect(recent(page)).toHaveCount(1);
  await change(page, "PATCH", "/scan/session", { paused: true });
  await change(page, "PATCH", "/scan/session", { paused: false });
  await undoButton(page).click();
  await expect(recent(page)).toHaveCount(2);
  expect(await copiesIn(page, file)).toBe(0);
  expect((await items(page)).map(({ state }) => state)).toEqual(["ready", "needs_review"]);
  // Another device changes a card: that is not offered here.
  const [first] = await items(page);
  await change(page, "POST", "/scan/items/batch", { action: "remove", items: [{ id: first!.id, revision: first!.revision }] });
  await expect(recent(page)).toHaveCount(1);
  await undoButton(page).click(); // the card laid down last on this page
  await expect(recent(page)).toHaveCount(0);
});

test("Undo after Yes takes back the answer, then the card laid down before it", async ({ page }) => {
  await emptySession(page, "Undo yes");
  await startScanning(page);
  await lay(page, 65, "rarityUnclear");
  await expect(recent(page)).toHaveCount(1);
  await lay(page, 66);
  await expect(recent(page)).toHaveCount(2);
  await page.waitForTimeout(500); // a press just after a line came in means what was there before
  await page.getByRole("button", { name: /^Yes,/ }).click();
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["ready", "ready"]);
  await undoButton(page).click();
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["needs_review", "ready"]);
  await expect(recent(page)).toHaveCount(2);
  await undoButton(page).click();
  await expect(recent(page)).toHaveCount(1);
});

test("an earlier answer about the edition: the cards it completed are not left behind in silence", async ({ page }) => {
  await emptySession(page, "Earlier answer");
  await scanned(page, { number: 31, shows: "editionUnclear" }, { number: 32, shows: "editionUnclear" });
  await page.goto("/scan");
  await page.getByRole("button", { name: "1st Edition", exact: true }).click();
  await expect(page.getByRole("button", { name: "Save 2 cards" })).toBeVisible();
  await page.getByRole("button", { name: "Change", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New cards" });
  await dialog.getByLabel("Edition").selectOption({ label: "Mostly Unlimited" });
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText("2 cards stay 1st Edition")).toBeVisible();
  await page.getByRole("button", { name: "Change them too" }).click();
  await expect(page.getByText("2 cards stay 1st Edition")).toHaveCount(0);
  expect((await items(page)).map(({ first_edition: first }) => first)).toEqual([false, false]);
});

test("a mixed pile is said on the scan page, and Review knows it", async ({ page }) => {
  await emptySession(page, "Mixed there");
  await scanned(page, { number: 8, shows: "editionUnclear" }, { number: 9, shows: "editionUnclear" });
  await page.goto("/scan");
  await page.getByRole("button", { name: "Mixed", exact: true }).click();
  await expect(page.getByText("Which edition are these cards?")).toHaveCount(0);
  await page.goto("/review");
  await expect(page.getByRole("heading", { name: "Is it a 1st Edition?" })).toBeVisible();
  await expect(page.getByText("Counts for all cards of this session.")).toHaveCount(0);
});

test("page and slot of the next card stand on the page, and those of each card in its row; the language is remembered", async ({ page }) => {
  await emptySession(page, "Slots", ["Blue"]);
  await page.goto("/scan");
  await page.getByRole("button", { name: "Change", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New cards" });
  await dialog.getByLabel("Storage").selectOption("Blue");
  await dialog.getByLabel("Language", { exact: true }).selectOption("DE");
  await dialog.getByRole("switch", { name: /Fill the next free slot/ }).click();
  await expect(dialog.getByRole("switch", { name: /Fill the next free slot/ })).toBeChecked();
  await dialog.getByLabel("Slot", { exact: true }).fill("9");
  await dialog.getByLabel("Slot", { exact: true }).press("Tab");
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.locator(".scan-new")).toContainText("Blue page 1, slot 9");
  await expect.poll(async () => ((await (await page.request.get("/api/v1/scan/session")).json()) as { settings: object }).settings).toMatchObject({ defaults: { language: "DE" }, auto_slot: { slot: 9 } });
  await startScanning(page);
  await lay(page, 60);
  await expect(recent(page).first()).toContainText("page 1, slot 9");
  await expect(page.locator(".scan-new")).toContainText("page 2, slot 1");
});

test("a slot typed while earlier settings are still being saved stays, and the next card goes there", async ({ page }) => {
  await emptySession(page, "Slow slots", ["Blue"]);
  let answered = 0;
  await page.route("**/api/v1/scan/session?*", async (route) => {
    if (route.request().method() !== "PATCH") return route.continue();
    const response = await route.fetch();
    await new Promise((resolve) => setTimeout(resolve, 600));
    await route.fulfill({ response });
    answered++;
  });
  await page.goto("/scan");
  await page.getByRole("button", { name: "Change", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New cards" });
  const slot = dialog.getByLabel("Slot", { exact: true });
  await dialog.getByLabel("Storage").selectOption("Blue");
  await dialog.getByLabel("Condition").selectOption("Played");
  await dialog.getByLabel("Language", { exact: true }).selectOption("DE");
  await dialog.getByRole("switch", { name: /Fill the next free slot/ }).click();
  await slot.fill("9");
  await expect.poll(() => answered).toBe(4);
  await expect(slot).toBeFocused();
  await expect(slot).toHaveValue("9");
  await slot.press("Tab");
  await dialog.getByLabel("Page", { exact: true }).fill("3");
  await expect.poll(() => answered).toBe(5);
  await expect(dialog.getByLabel("Page", { exact: true })).toHaveValue("3");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.locator(".scan-new")).toContainText("Blue page 3, slot 9");
  await startScanningAgain(page);
  await expect(line(page)).toHaveText("Ready, place a card");
  await lay(page, 60);
  await expect(recent(page).first()).toContainText("page 3, slot 9");
  expect(await items(page)).toMatchObject([{ storage: "Blue", condition: "Played" }]);
});

test("a typed slot that a card has moves on to the next free one, and the next card goes where the page says", async ({ page }) => {
  await emptySession(page, "Taken slots", ["Blue"]);
  await change(page, "PATCH", "/scan/session", { defaults: { storage: "Blue" }, auto_slot: { enabled: true, page: 1, slot: 2 } });
  await startScanning(page);
  await lay(page, 60);
  await expect(recent(page).first()).toContainText("page 1, slot 2");
  await page.getByRole("button", { name: "Change", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New cards" });
  const slot = dialog.getByLabel("Slot", { exact: true });
  await expect(slot).toHaveValue("3");
  await slot.fill("2");
  await slot.press("Tab");
  await expect(messages(page)).toContainText("Page 1, slot 2 is taken. Next free: page 1, slot 3");
  await expect(slot).toHaveValue("3");
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.locator(".scan-new")).toContainText("Blue page 1, slot 3");
  await lay(page, 61);
  await expect(recent(page)).toHaveCount(2);
  await expect(recent(page).first()).toContainText("page 1, slot 3");
});

for (const [how, close] of [
  ["its button", (page: Page) => page.getByRole("dialog", { name: "New cards" }).getByRole("button", { name: "Done" }).click()],
  ["Escape", (page: Page) => page.keyboard.press("Escape")],
  ["the back button", (page: Page) => page.goBack()],
] as const) test(`a page typed first goes together with its slot, also when the slot still shown is taken on that page and the window is closed with ${how}`, async ({ page }) => {
  await emptySession(page, "Page first", ["Blue"]);
  await change(page, "PATCH", "/scan/session", { defaults: { storage: "Blue" }, auto_slot: { enabled: true, page: 2, slot: 2, slots_per_page: 2 } });
  // Not by its address: from the first page of a visit, the back button leaves the app.
  await page.goto("/");
  await page.getByRole("link", { name: isPhone(page) ? "Scan" : "Add", exact: true }).first().click(); // the menu names the area or its first page
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("Ready, place a card");
  await lay(page, 60);
  await expect(recent(page).first()).toContainText("page 2, slot 2");
  await change(page, "PATCH", "/scan/session", { auto_slot: { page: 1, slot: 2 } });
  await page.getByRole("button", { name: "Change", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New cards" });
  await expect(dialog.getByLabel("Page", { exact: true })).toHaveValue("1");
  await dialog.getByLabel("Page", { exact: true }).fill("2");
  await dialog.getByLabel("Slot", { exact: true }).focus();
  await page.waitForTimeout(500); // whatever the page would send now has been answered
  await dialog.getByLabel("Slot", { exact: true }).fill("1");
  await close(page);
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(".scan-new")).toContainText("Blue page 2, slot 1");
});

test("a reload keeps the page's own camera", async ({ page }) => {
  await emptySession(page, "Reload");
  await startScanning(page);
  await page.reload();
  await page.getByRole("button", { name: "Start scanning" }).click();
  await expect(line(page)).toHaveText("Ready, place a card");
  await lay(page, 60);
  await expect(recent(page)).toHaveCount(1);
});

test("Space pauses also right after a button was pressed with the mouse", async ({ page }) => {
  test.skip(isPhone(page), "keys");
  await emptySession(page, "Space");
  await startScanning(page);
  await lay(page, 60);
  await expect(recent(page)).toHaveCount(1);
  await page.getByRole("button", { name: /One more/ }).click();
  await expect(recent(page)).toHaveCount(2);
  await page.keyboard.press("Space");
  await expect(line(page)).toHaveText("Paused");
  expect(await items(page)).toHaveLength(2);
});

test("a ready card can be compared with its scan", async ({ page }) => {
  await emptySession(page, "Compare");
  await scanned(page, { number: 60 });
  await page.goto("/scan");
  await recent(page).first().click();
  const dialog = page.getByRole("dialog", { name: /60$/ });
  await expect(dialog.getByRole("img", { name: "Your card, as it was scanned" })).toBeVisible();
  await expect(dialog.getByRole("img", { name: "The card in the catalog" })).toBeVisible();
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "Your card, large" }).click();
  await expect(page.locator(".dialog--picture")).toBeVisible();
});

test("two pages save the same cards: once, and the slower one is told", async ({ page }) => {
  const file = await emptySession(page, "Both save");
  await scanned(page, { number: 60 });
  await page.goto("/scan/session");
  await page.route("**/api/v1/scan/session/commit", async (route) => {
    await page.request.post("/api/v1/scan/session/commit", { headers: { "X-OpenYuGi-Client": "web" }, data: route.request().postDataJSON() as object });
    await route.fallback();
  }, { times: 1 });
  await page.getByRole("button", { name: "Save 1 card" }).click();
  await expect(page.getByRole("region", { name: "Messages" }).getByText("Already saved.", { exact: true })).toBeVisible();
  expect(await copiesIn(page, file)).toBe(1);
});

test("cards laid down before Pause are not forgotten, and Save names them", async ({ page }) => {
  await emptySession(page, "Pause late");
  await startScanning(page);
  await page.route("**/api/v1/scan/captures", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 2500));
    await route.fallback();
  });
  for (const number of [60, 61, 62, 63]) {
    await lay(page, number);
    await page.waitForTimeout(1200);
  }
  await page.getByRole("button", { name: /^Pause/ }).click();
  await expect(line(page)).toHaveText(/^Paused, \d pictures? to send$/);
  await expect(page.getByText(/pictures? still to send\. Save/)).toBeVisible();
  await expect.poll(async () => (await items(page)).length, { timeout: 20_000 }).toBe(4);
  await expect(line(page)).toHaveText("Paused");
  await expect(page.getByText(/still to send/)).toBeHidden();
});

test("cards laid down before another device takes over still arrive, and leave it the camera", async ({ page }) => {
  await emptySession(page, "Take over late");
  await startScanning(page);
  let cut = true;
  await page.route("**/api/v1/scan/captures", (route) => (cut ? route.abort("connectionreset") : route.fallback()));
  for (const number of [64, 65, 66]) {
    await lay(page, number);
    await page.waitForTimeout(1500);
  }
  await change(page, "POST", "/scan/session/camera", { device_id: "tablet", name: "The tablet", take_over: true });
  await expect(line(page)).toHaveText("The tablet is scanning, 3 pictures to send");
  cut = false;
  await expect.poll(async () => (await items(page)).length, { timeout: 20_000 }).toBe(3);
  await expect(line(page)).toHaveText("The tablet is scanning");
  // Nobody holds the camera, and the page is left with a picture on its way: that does not take the camera again.
  await change(page, "DELETE", "/scan/session/camera?device_id=tablet", undefined);
  await expect(line(page)).not.toContainText("is scanning");
  cut = true;
  await lay(page, 67);
  await page.waitForTimeout(1500);
  await page.getByRole("link", { name: /^Review/ }).filter({ visible: true }).first().click();
  await expect(page.getByRole("heading", { name: "Review", level: 1 })).toBeAttached();
  cut = false;
  await expect.poll(async () => (await items(page)).length, { timeout: 20_000 }).toBe(4);
  expect(((await (await page.request.get("/api/v1/scan/session")).json()) as { camera: unknown }).camera).toBeNull();
});

test("thirty equal cards are a number, in the list and in Review; one step takes them back", async ({ page }) => {
  await emptySession(page, "Thirty");
  await scanned(page, { number: 60 }, { number: 6, shows: "rarityUnclear" });
  await page.goto("/scan");
  await recent(page).filter({ hasText: "DS" }).filter({ hasNotText: "Rarity" }).last().getByRole("button").first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox", { name: "More copies of it" }).fill("29");
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  await expect.poll(async () => (await items(page)).filter(({ state }) => state === "ready").length).toBe(30);
  await undoButton(page).click();
  await expect.poll(async () => (await items(page)).filter(({ state }) => state === "ready").length).toBe(1);
  await page.goto("/review");
  await page.getByRole("button", { name: "Change", exact: true }).click();
  await page.getByRole("textbox", { name: "Copies" }).fill("30");
  await page.getByRole("button", { name: /^This one/ }).first().click();
  await expect.poll(async () => (await items(page)).filter(({ state }) => state === "ready").length).toBe(31);
});

test("a storage the other collection lacks is asked about before the cards are saved", async ({ page }) => {
  const file = await emptySession(page, "Storages", ["Red Box"]);
  await change(page, "PATCH", "/scan/session", { defaults: { storage: "Red Box" } });
  await scanned(page, { number: 60 }, { number: 61 });
  const other = await emptyCollection(page, "No storages");
  await change(page, "PATCH", "/scan/session", { collection: other, defaults: { storage: null } });
  await page.goto("/scan");
  const question = page.getByLabel("has no storage 'Red Box'. Put its cards in");
  await question.selectOption({ label: "No storage" });
  await expect(question).toBeHidden();
  await page.getByRole("button", { name: "Save 2 cards" }).click();
  await expect.poll(() => copiesIn(page, other)).toBe(2);
  expect(await copiesIn(page, file)).toBe(0);
});

test("cards that wait follow a storage to its new name, and ask when it was deleted", async ({ page }) => {
  const file = await emptySession(page, "Moving house", ["Red Box", "Blue Box"]);
  const storage = (name: string) => `/collections/${encodeURIComponent(file)}/storage/${encodeURIComponent(name)}`;
  await change(page, "PATCH", "/scan/session", { defaults: { storage: "Red Box" } });
  await scanned(page, { number: 60 }, { number: 61, shows: "editionUnclear" });
  await page.goto("/scan/session");
  await expect(page.getByRole("button", { name: /^Save 1 of 2/ })).toBeVisible();
  await change(page, "PATCH", storage("Red Box"), { name: "Green Box" });
  await expect.poll(async () => (await items(page)).map((item) => item.storage)).toEqual(["Green Box", "Green Box"]);
  const question = page.getByLabel(/has no storage/);
  await expect(question).toBeHidden();
  await change(page, "DELETE", storage("Green Box"), undefined);
  await expect(question).toBeVisible();
  await question.selectOption("Blue Box");
  await expect.poll(async () => (await items(page)).map((item) => item.storage)).toEqual(["Blue Box", "Blue Box"]); // also the one with a question
  await expect(question).toBeHidden();
  await page.getByRole("button", { name: /^Save 1 of 2/ }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(1);
  const session = (await (await page.request.get("/api/v1/scan/session")).json()) as { settings: { defaults: { storage: string } } };
  expect(session.settings.defaults.storage).toBe("Blue Box");
});

test("One more works again when the unreadable card is taken away", async ({ page }) => {
  await emptySession(page, "Unreadable away");
  await startScanning(page);
  await lay(page, 60);
  await expect(recent(page)).toHaveCount(1);
  const more = page.getByRole("button", { name: /^One more/ });
  await expect(more).toBeEnabled();
  await lay(page, 61, "unreadable");
  await expect(more).toBeDisabled();
  await expect(line(page)).toContainText("Not readable");
  await lay(page, null);
  await expect(more).toBeEnabled();
});

test("a message at the bottom does not cover Save at the end of the page", async ({ page }) => {
  await emptySession(page, "Bottom");
  await scanned(page, ...[60, 61, 62, 63, 64, 65].map((number) => ({ number })));
  await startScanningAgain(page);
  await lay(page, 66, "blurry");
  await page.waitForTimeout(1500);
  await lay(page, null); // a hand takes it away first; the sudden swap has a test of its own
  await page.waitForTimeout(300);
  await lay(page, 67);
  const said = messages(page).getByText("One card was not read. Lay it down again.");
  await expect(said).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const [save, box] = [await page.getByRole("button", { name: /^Save \d/ }).boundingBox(), await said.boundingBox()];
  expect(save!.y + save!.height <= box!.y || box!.y + box!.height <= save!.y || save!.x + save!.width <= box!.x || box!.x + box!.width <= save!.x).toBe(true);
});

test("a card swapped from one picture to the next is not counted twice, and the one before keeps its line", async ({ page }) => {
  const file = await emptySession(page, "Swapped");
  await startScanning(page);
  for (const [first, next] of [[66, 67], [68, 69], [70, 71]] as const) {
    await lay(page, first, "unreadable");
    await page.waitForTimeout(700 + first); // in the middle of its further pictures
    await lay(page, next);
    await expect.poll(async () => (await items(page)).some(({ state, name }) => state === "ready" && String(name).endsWith(` ${next}`))).toBe(true);
    await lay(page, null);
    await page.waitForTimeout(300);
  }
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["needs_review", "ready", "needs_review", "ready", "needs_review", "ready"]);
  await page.getByRole("button", { name: "Save 3 of 6 cards" }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(3);
});

test("the card that still lies there after the page was loaded again is the same card", async ({ page }) => {
  const file = await emptySession(page, "Same again");
  await startScanning(page);
  await lay(page, 60);
  await expect(recent(page)).toHaveCount(1);
  // The line is there before its picture is at the server, and a page that is loaded again forgets what it has not sent.
  await expect.poll(async () => (await items(page)).map(({ state }) => state)).toEqual(["ready"]);
  await startScanningAgain(page); // loaded again, and the card still lies there
  await lay(page, 60);
  await expect(page.getByRole("button", { name: /^Seen again: one more/ })).toBeVisible();
  await expect(recent(page)).toHaveCount(1);
  await page.getByRole("button", { name: "Save 1 card" }).click();
  await expect.poll(() => copiesIn(page, file)).toBe(1);
});

async function diagnostics(page: Page) {
  await page.getByRole("button", { name: "Scan settings" }).click();
  const window = page.getByRole("dialog", { name: "Scan settings" });
  await window.getByText("Diagnostics").click();
  return window;
}

test("reading can wait: the pictures are seen, one is taken away, the others are read later", async ({ page }) => {
  await emptySession(page, "Reading waits");
  await startScanning(page);
  let window = await diagnostics(page);
  await window.getByRole("switch", { name: /^Pause reading/ }).click();
  await expect(window.getByRole("switch", { name: /^Pause reading/ })).toBeChecked();
  await window.getByRole("button", { name: "Done" }).click();
  await expect(line(page)).toHaveText("Reading is paused");
  await lay(page, 71);
  await expect(line(page)).toHaveText("Reading is paused, 1 picture waits");
  await lay(page, 72);
  await expect(line(page)).toHaveText("Reading is paused, 2 pictures wait");
  window = await diagnostics(page);
  const pictures = window.getByRole("list", { name: "Pictures" }).getByRole("listitem");
  await expect(pictures).toHaveCount(2);
  await expect.poll(() => pictures.first().locator("img").evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
  await expect(pictures.first().getByRole("button", { name: "Read again" })).toHaveCount(0);
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await pictures.first().getByRole("button", { name: "Discard" }).click();
  await expect(pictures).toHaveCount(1);
  await window.getByRole("button", { name: "Done" }).click();
  expect(await items(page)).toMatchObject([{ state: "reading" }]); // its line stands there, the discarded one is gone
  await page.getByRole("button", { name: "Read them" }).click();
  await expect(recent(page)).toHaveCount(1);
  await expect(recent(page).first()).toContainText("EN072");
});

test("the second look is downloaded only after a question, and the download can be cancelled and deleted", async ({ page }) => {
  await emptySession(page, "Second look");
  await startScanning(page);
  await page.getByRole("button", { name: "Scan settings" }).click();
  const window = page.getByRole("dialog", { name: "Scan settings" });
  const look = window.getByRole("switch", { name: /^Second look at hard cards/ });
  await look.click();
  const asks = page.getByRole("dialog", { name: "Download the second look?" });
  await expect(asks).toContainText("no picture leaves it");
  await asks.getByRole("button", { name: "Cancel" }).click();
  await expect(asks).toBeHidden();
  await expect(look).not.toBeChecked();
  await look.click();
  await asks.getByRole("button", { name: "Download 1.6 GB" }).click();
  await expect(window.getByRole("progressbar", { name: "Downloading" })).toBeVisible();
  await expect(window.getByText("431 MB of 1.6 GB")).toBeVisible();
  await expect(look).toBeChecked();
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await window.getByRole("button", { name: "Cancel download" }).click();
  await expect(look).not.toBeChecked();
  await window.getByRole("button", { name: "Delete the download" }).click();
  await expect(window.getByRole("button", { name: "Delete the download" })).toHaveCount(0);
});

test("the result stands as long as was chosen, and the text reader can be chosen", async ({ page }) => {
  await emptySession(page, "Result time");
  await scanned(page, { number: 73 }); // from now on the scanner says what it has
  await startScanning(page);
  const window = await diagnostics(page);
  await window.getByRole("combobox", { name: "Show the result for" }).selectOption({ label: "10 seconds" });
  await window.getByRole("combobox", { name: "Read text with" }).selectOption({ label: "Fast" });
  await expect(window.getByText("Old scans that are not certain wait until you choose Automatic again.")).toBeVisible();
  await expect(window.getByRole("link", { name: "Open scan lab" })).toHaveAttribute("href", /\/scan\/lab$/);
  await expect.poll(async () => ((await (await page.request.get("/api/v1/scan/session")).json()) as { settings: object }).settings).toMatchObject({ result_ms: 10_000, reader: "fast" });
  await window.getByRole("button", { name: "Done" }).click();
  await lay(page, 74);
  await expect(line(page)).toContainText("Got it");
  await page.waitForTimeout(4000);
  await expect(line(page)).toContainText("Got it");
});

test("the camera is recorded and shared while scanning, with what became of the pictures", async ({ page }) => {
  test.setTimeout(120_000); // it waits until no other test records
  await emptySession(page, "Recorded");
  await startScanning(page);
  const window = await diagnostics(page);
  const canRecord = await page.evaluate(() => typeof MediaRecorder !== "undefined" && ["video/webm;codecs=vp8", "video/webm", "video/mp4"].some((type) => MediaRecorder.isTypeSupported(type)));
  if (!canRecord) await expect(window.getByText("This browser cannot record video.")).toBeVisible();
  test.skip(!canRecord, "this browser cannot record video");
  await expect(async () => {
    await window.getByRole("button", { name: "Record", exact: true }).click({ timeout: 1000 });
    await expect(window.getByRole("button", { name: "Stop recording" })).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 90_000 }); // another test may record
  await expect(async () => {
    await window.getByRole("button", { name: "Share picture" }).click({ timeout: 1000 });
    await expect(window.getByRole("button", { name: "Stop sharing" })).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 90_000 });
  await window.getByRole("button", { name: "Done" }).click();
  await expect(page.getByRole("region", { name: "Camera" }).getByText(/^Recording 0:\d\d/)).toBeVisible();
  await expectNoSidewaysScroll(page);
  const taken = page.waitForRequest((request) => request.url().endsWith("/scan/captures") && request.method() === "POST");
  await lay(page, 75);
  expect((await taken).postDataBuffer()?.toString()).toMatch(/"recording":"[0-9a-f]{32}"/);
  await expect(recent(page)).toHaveCount(1);
  const ended = page.waitForResponse(/recordings\/[0-9a-f]+\/end$/);
  await (await diagnostics(page)).getByRole("button", { name: "Stop recording" }).click();
  expect(await (await ended).json()).toMatchObject({ complete: true, reason: "stop", attempts: 1 });
  await page.getByRole("button", { name: "Stop sharing" }).click();
});

test("after an hour without input the page closes, and Home says why", async ({ page }) => {
  await emptySession(page, "Idle");
  await page.clock.install();
  await page.goto("/scan");
  await expect(page.getByRole("heading", { name: "Scan", exact: true })).toBeVisible();
  await page.clock.runFor(30 * 60_000);
  await page.keyboard.press("Shift");
  await page.clock.runFor(45 * 60_000);
  await expect(page).toHaveURL(/\/scan$/); // the key was input
  await page.clock.runFor(20 * 60_000);
  await expect(page.getByText("The scan page was closed.")).toBeVisible();
});

test("the scanned cards as pictures: open, take one out with the right button, select", async ({ page }) => {
  await emptySession(page, "Pictures", [], { "scan.look": "tiles" });
  await scanned(page, { number: 3 }, { number: 3 }, { number: 5 }, { number: 6, shows: "rarityUnclear" });
  await page.goto("/scan/session");
  const tiles = page.getByRole("list", { name: "Scanned cards" }).getByRole("listitem");
  await expect(tiles).toHaveCount(3);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await tiles.getByRole("button", { name: /^Look at Crimson Dragon 3/ }).click();
  await expect(page.getByRole("dialog", { name: "Crimson Dragon 3" })).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("dialog", { name: "Crimson Dragon 3" })).toHaveCount(0);
  if (isPhone(page)) { // Save and Review stand above the pictures and cover none
    const review = (await page.locator("main").getByRole("link", { name: /^Review/ }).boundingBox())!;
    expect(review.y + review.height).toBeLessThanOrEqual((await tiles.first().boundingBox())!.y);
    await expect(page.locator("main").getByRole("button", { name: /^Save 3 of 4 cards/ })).toBeInViewport({ ratio: 1 });
  } else {
    await tiles.filter({ has: page.getByRole("button", { name: /^Look at Crimson Dragon 3/ }) }).click({ button: "right" });
    await expect.poll(async () => (await items(page)).length).toBe(3); // one copy, not both
    await messages(page).getByRole("button", { name: "Undo", exact: true }).first().click();
    await expect.poll(async () => (await items(page)).length).toBe(4);
  }
  await page.getByRole("button", { name: "Select", exact: true }).click();
  await tiles.first().getByRole("checkbox").check();
  await expect(page.getByRole("group", { name: "Selection" })).toBeVisible();
  await page.getByRole("radio", { name: "List" }).or(page.getByRole("button", { name: "List", exact: true })).first().click();
  await expect(tiles.first()).toContainText("EN");
});

test("the list by ranges, which the address knows", async ({ page }) => {
  await emptySession(page, "Ranges");
  await scanned(page, { number: 4 }, { number: 4 }, { number: 5 }, { number: 8 });
  await page.goto("/scan/session?level=5..5");
  const rows = page.getByRole("list", { name: "Scanned cards" }).getByRole("listitem");
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("×2");
  await page.getByRole("button", { name: "Clear level" }).click();
  await expect(rows).toHaveCount(3);
  await page.goto("/scan/session?copies=2..");
  await expect(rows).toHaveCount(1);
  await page.getByRole("button", { name: "All filters" }).click();
  await expect(page.getByRole("dialog", { name: "Filters" }).getByText("Attack").first()).toBeVisible();
  await expectAccessible(page, ".dialog");
});

test("a scanned card can become a printing the catalog does not have, once somebody says that it exists", async ({ page }) => {
  await emptySession(page, "Any code");
  await scanned(page, { number: 3 });
  await page.goto("/scan/session");
  await page.getByRole("list", { name: "Scanned cards" }).getByRole("button", { name: /Crimson Dragon 3/ }).first().click();
  const dialog = page.getByRole("dialog", { name: "Crimson Dragon 3" });
  await dialog.getByLabel("Printing").selectOption({ label: "Another set code or rarity" });
  await dialog.getByLabel("Set code").fill("ds98-en003");
  await dialog.getByLabel("Rarity").selectOption({ label: "Common" });
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  const exists = dialog.getByRole("checkbox", { name: "It exists, add it to the catalog" });
  await expect(exists).toBeVisible();
  expect(await items(page)).toMatchObject([{ set_code: "DS13-EN003" }]);
  await exists.check();
  await expectAccessible(page, ".dialog");
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  await expect(dialog).toBeHidden();
  expect(await items(page)).toMatchObject([{ state: "ready", set_code: "DS98-EN003", rarity: "Common" }]);
});

test("a German card stays German when only its printing is corrected", async ({ page }) => {
  await emptySession(page, "German");
  await scanned(page, { number: 51 });
  await page.goto("/scan/session");
  const row = page.getByRole("list", { name: "Scanned cards" }).getByRole("button", { name: / 51/ }).first();
  const dialog = page.getByRole("dialog").filter({ has: page.getByLabel("Printing") });
  const printing = dialog.getByLabel("Printing");
  await row.click();
  await dialog.getByLabel("Language").selectOption({ label: "German" });
  await expect(printing.locator("option:checked")).toContainText("-DE051"); // the same printing, as it is on the card
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  await expect(dialog).toBeHidden();
  const [before] = await items(page);
  expect(before).toMatchObject({ language: "DE", set_code: expect.stringContaining("-DE051") as unknown });
  await row.click();
  const other = printing.locator("option:not(:checked)").first();
  await expect(other).toContainText("-DE");
  await printing.selectOption((await other.getAttribute("value"))!);
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  await expect(dialog).toBeHidden();
  const [after] = await items(page);
  expect(after).toMatchObject({ language: "DE", condition: before!.condition, first_edition: before!.first_edition, set_code: expect.stringContaining("-DE") as unknown });
  expect([after!.set_code, after!.rarity]).not.toEqual([before!.set_code, before!.rarity]);
});

test("a typed set code never changes the language by itself; the page says so, and one press does", async ({ page }) => {
  await emptySession(page, "Typed code");
  await scanned(page, { number: 12 });
  const [one] = await items(page);
  const [english, german] = [one!.set_code as string, (one!.set_code as string).replace("-EN", "-DE")];
  await page.goto("/scan/session");
  const row = page.getByRole("list", { name: "Scanned cards" }).getByRole("button", { name: / 12/ }).first();
  const dialog = page.getByRole("dialog").filter({ has: page.getByLabel("Printing") });
  const save = async () => {
    await dialog.getByRole("button", { name: "Change", exact: true }).click();
    await expect(dialog).toBeHidden();
  };
  const type = async (code: string) => {
    await row.click();
    await dialog.getByLabel("Printing").selectOption({ label: "Another set code or rarity" });
    await dialog.getByLabel("Set code").fill(code);
    await dialog.getByLabel("Set code").blur();
  };
  await row.click();
  await dialog.getByLabel("Language").selectOption({ label: "German" });
  await save();
  await type(english.toLowerCase().replace("-", " "));
  await expect(dialog.getByText(`Language stays German: ${german}.`)).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, ".dialog");
  await save();
  expect(await items(page)).toMatchObject([{ set_code: german, language: "DE" }]);
  await type(english.replace("-EN", "-")); // the catalog has it only with letters
  await expect(dialog.getByText(`Language stays German: ${german}.`)).toBeVisible();
  await save();
  expect(await items(page)).toMatchObject([{ set_code: german, language: "DE", new_printing: false }]);
  const bare = english.replace("-EN", "-");
  await type(bare);
  await dialog.getByLabel(`The card says ${bare}, without letters`).check(); // an old card
  await expect(dialog.getByText("Language stays")).toHaveCount(0);
  await save();
  expect(await items(page)).toMatchObject([{ set_code: bare, language: "DE", new_printing: true }]);
  await type(english.replace("-EN", "-FR")); // another one that the catalog lacks: not added to it unasked
  await expect(dialog.getByText(`Language stays German: ${german}.`)).toBeVisible();
  await save();
  expect(await items(page)).toMatchObject([{ set_code: german, language: "DE", new_printing: false }]);
  await type(english);
  await dialog.getByRole("button", { name: "Change to English" }).click();
  await expect(dialog.getByText("Language stays")).toHaveCount(0);
  await expect(dialog.getByLabel("Language")).toHaveValue("EN");
  await save();
  expect(await items(page)).toMatchObject([{ set_code: english, language: "EN" }]);
});

test("several cards take what is set for new cards, and the choice is remembered", async ({ page }) => {
  await emptySession(page, "Update", ["Staples Box"]);
  await scanned(page, { number: 3 }, { number: 5 });
  await change(page, "PATCH", "/scan/session", { defaults: { storage: "Staples Box", condition: "Good" } });
  await page.goto("/scan/session");
  await page.getByRole("button", { name: "Select all" }).click();
  const selection = page.getByRole("group", { name: "Selection" });
  await selection.getByRole("button", { name: "Change" }).click();
  const dialog = page.getByRole("dialog", { name: "Change 2 cards" });
  await dialog.getByRole("button", { name: "Storage", exact: true }).click();
  await expect(dialog.getByLabel("Storage", { exact: true }).last()).toHaveValue("Staples Box");
  await dialog.getByRole("button", { name: "Change", exact: true }).click();
  await expect(dialog).toBeHidden();
  expect(await items(page)).toMatchObject([{ storage: "Staples Box", condition: "Near Mint" }, { storage: "Staples Box", condition: "Near Mint" }]);
});

test("if the collection for the cards is deleted, the page asks and takes no other one", async ({ page }) => {
  const file = await emptySession(page, "Gone");
  const next = await emptyCollection(page, "Next");
  await scanned(page, { number: 3 });
  await change(page, "DELETE", `/collections/${encodeURIComponent(file)}`, undefined);
  await page.goto("/scan");
  const where = page.getByLabel(/was deleted\. Save these cards to$/);
  await expect(where).toHaveValue("");
  await expect(page.getByText("choose a collection")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Save \d/ })).toBeHidden();
  await where.selectOption(next);
  await page.getByRole("button", { name: /^Save \d/ }).click();
  await expect.poll(() => copiesIn(page, next)).toBe(1);
});

test("a later picture of a card makes its line better where it stands, and the order stays that of laying down", async ({ page }) => {
  await emptySession(page, "Order");
  const placement = `first.${Date.now()}`; // the server still knows the placements of the tests before
  await scanned(page, { number: 41, shows: "nothingClear", placement }, { number: 42 }, { number: 43 });
  await page.goto("/scan");
  const lines = page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem");
  await expect(lines).toHaveCount(3);
  await expect(lines.nth(2)).toContainText("Not recognized");
  const others = await lines.filter({ hasNotText: "Not recognized" }).getByRole("button").first().textContent();
  const other = await page.context().newPage();
  await fakeCamera(other);
  await scanned(other, { number: 41, placement });
  await expect(lines.nth(2)).not.toContainText("Not recognized");
  await expect(lines).toHaveCount(3);
  await expect(lines.locator(".scan-number")).toHaveText(["3", "2", "1"]);
  await page.reload();
  await expect(lines.locator(".scan-number")).toHaveText(["3", "2", "1"]);
  await expect(lines.nth(0)).toContainText(others!);
});

test("select all on the scan page, and what is selected is removed, open questions too", async ({ page }) => {
  await emptySession(page, "Scan select");
  await scanned(page, { number: 41 }, { number: 42 }, { number: 4, shows: "rarityUnclear" });
  await page.goto("/scan");
  await expect(recent(page)).toHaveCount(3);
  await page.getByRole("button", { name: "Select all 3" }).click();
  await expect(recent(page).getByRole("checkbox", { checked: true })).toHaveCount(3);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await recent(page).last().click(); // the whole line ticks
  const bar = page.getByRole("group", { name: "Selection" });
  await expect(bar).toContainText("2 cards");
  await recent(page).last().scrollIntoViewIfNeeded();
  await expect(bar).toBeInViewport(); // also at the end of the list
  await bar.getByRole("button", { name: "Remove" }).click();
  await expect(recent(page)).toHaveCount(1);
  await expect(recent(page).getByRole("checkbox")).toHaveCount(0);
  await messages(page).getByRole("button", { name: "Undo" }).click();
  await expect(recent(page)).toHaveCount(3);
  await page.getByRole("button", { name: "Select", exact: true }).click();
  await expect(recent(page).getByRole("checkbox", { checked: false })).toHaveCount(3);
  await page.getByRole("button", { name: "Done", exact: true }).click();
  await expect(recent(page).getByRole("checkbox")).toHaveCount(0);
});

for (const address of ["/scan", "/scan/session"]) {
  test(`delete all on ${address} asks once, takes open questions too, and one undo brings everything back`, async ({ page }) => {
    const file = await emptySession(page, "Scan delete");
    await scanned(page, { number: 41 }, { number: 4, shows: "rarityUnclear" }, { number: 9, shows: "nothingClear" });
    const before = (await items(page)).map(({ id }) => id);
    await page.goto(address);
    await page.getByRole("button", { name: "Delete all" }).click();
    const dialog = page.getByRole("dialog", { name: "Delete all scanned cards?" });
    await expect(dialog).toContainText("3 cards leave the list, 2 of them open questions. Saved cards stay in your collection.");
    await expectNoSidewaysScroll(page);
    await expectAccessible(page);
    await dialog.getByRole("button", { name: "Cancel" }).click();
    expect(await items(page)).toHaveLength(3);
    await page.getByRole("button", { name: "Delete all" }).click();
    await dialog.getByRole("button", { name: "Delete 3 cards" }).click();
    await expect(page.getByText(address === "/scan" ? "Scanned cards wait here until you save them." : "No scanned cards")).toBeVisible();
    expect(await items(page)).toHaveLength(0);
    expect(await copiesIn(page, file)).toBe(0);
    await messages(page).getByRole("button", { name: "Undo" }).click();
    await expect.poll(async () => (await items(page)).map(({ id }) => id)).toEqual(before);
    await expect(page.getByRole("button", { name: "Delete all" })).toBeVisible();
  });
}

test("delete all by keyboard keeps the place on the page, and Undo pressed twice undoes once", async ({ page }) => {
  await emptySession(page, "Scan keys");
  await scanned(page, { number: 41 }, { number: 42 });
  for (const address of ["/scan", "/scan/session"]) {
    await page.goto(address);
    await page.getByRole("button", { name: "Delete all" }).focus();
    await page.keyboard.press("Enter");
    const yes = page.getByRole("dialog").getByRole("button", { name: "Delete 2 cards" });
    await expect(yes).toBeVisible();
    await yes.press("Enter");
    await expect(page.getByText(address === "/scan" ? "Scanned cards wait here until you save them." : "No scanned cards")).toBeVisible();
    await expect.poll(() => page.evaluate(() => document.activeElement?.closest("#content") !== null && document.activeElement !== document.body)).toBe(true);
    await messages(page).getByRole("button", { name: "Undo" }).evaluate((button: HTMLElement) => { button.click(); button.click(); });
    await expect.poll(async () => (await items(page)).length).toBe(2);
    await expect(messages(page).getByText("Undone")).toBeVisible();
    await page.waitForTimeout(500);
    await expect(page.getByText("Cannot be undone")).toHaveCount(0);
  }
});

test("a press on Save that does not arrive is told where it was pressed, and the cards stay", async ({ page }) => {
  const file = await emptySession(page, "Unheard");
  await scanned(page, { number: 3 });
  await page.route("**/api/v1/scan/session/commit", (route) => route.abort("connectionreset"));
  await page.goto("/scan");
  const save = page.getByRole("button", { name: /^Save \d/ });
  await save.click();
  await expect(page.getByRole("alert").filter({ hasText: /connection/i })).toBeInViewport({ ratio: 1 });
  await expect(save).toBeInViewport();
  expect(await copiesIn(page, file)).toBe(0);
});
