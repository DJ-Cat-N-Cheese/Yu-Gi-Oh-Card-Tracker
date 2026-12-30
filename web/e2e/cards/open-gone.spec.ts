import { type Browser, expect, type Page } from "@playwright/test";

import { aloneWithChoice, test, WAITS } from "../lock";
import { change, makeCollection, openSignedIn, ownCollection, signIn, silent } from "../app/helpers";
import { copiesIn as saved, emptySession, scanned, test as withSession } from "../scan/session";
import { noSealed, opened, openingsNow } from "../sealed/helpers";

declare const Buffer: { from: (text: string) => never }; // no Node types are installed

const CARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common" };
const nameOf = (file: string) => file.replace(".json", "");
const open = (page: Page) => page.locator(".chooser-name");
const toast = (page: Page, text: string) => page.locator(".toast", { hasText: text });
const pathOf = (file: string) => `/collections/${encodeURIComponent(file)}`;
/** The real choices of the server: `ownCollection` answers for them itself, and what the server does would not be seen. */
const choose = (page: Page, collection: string) => change(page, "PATCH", "/preferences", { collection, owned_from: "open" });
async function copiesIn(page: Page, file: string): Promise<number> {
  const { entries } = (await (await page.request.get(`/api/v1${pathOf(file)}/compact`)).json()) as { entries: { quantity: number[] } };
  return entries.quantity.reduce((sum, one) => sum + one, 0);
}

async function merged(page: Page) {
  const first = await makeCollection(page, "First", [CARD]);
  const second = await makeCollection(page, "Second", [{ ...CARD, quantity: 3 }]);
  await choose(page, first);
  const together = nameOf(first).replace("First", "Together");
  await openSignedIn(page, "/collections/merge");
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await page.getByRole("textbox", { name: "Name of the new collection" }).fill(together);
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(toast(page, "made")).toBeVisible();
  await expect(open(page)).toHaveText(together);
  return { first: nameOf(first), together };
}
const undo = (page: Page) => toast(page, "made").getByRole("button", { name: "Undo" }).click();
/** Every name that stood in the bar at the top from now on. */
const watch = (page: Page) => page.evaluate(() => {
  const names = ((window as unknown as { names: string[] }).names = []) as string[];
  const look = () => {
    const name = document.querySelector(".chooser-name")?.textContent;
    if (name && names.at(-1) !== name) names.push(name);
    requestAnimationFrame(look);
  };
  look();
});
const seen = (page: Page) => page.evaluate(() => (window as unknown as { names: string[] }).names);

test.describe.configure({ mode: "default" }); // one after the other, so that no more than one of them waits

test("Undo of a merge goes back to the collection before it, however late the answer is", async ({ page }) => {
  const { first, together } = await merged(page);
  await page.route("**/merges/*/undo", async (route) => {
    const response = await route.fetch();
    await new Promise((done) => setTimeout(done, 1500));
    await route.fulfill({ response });
  });
  await watch(page);
  await undo(page);
  await expect(toast(page, "Undone")).toContainText(`You are now in '${first}'.`);
  await expect.poll(() => seen(page)).toEqual([together, first]);
  await expect(toast(page, "was deleted")).toBeHidden(); // said once
});

test("a second device goes on with the same one and says so", async ({ page }) => {
  const { first, together } = await merged(page);
  const other = await page.context().newPage();
  await other.goto("/cards");
  await expect(open(other)).toHaveText(together);
  await watch(other);
  await undo(page);
  await expect(toast(other, `'${together}' was deleted. You are now in '${first}'.`)).toBeVisible();
  await expect.poll(() => seen(other)).toEqual([together, first]);
});

test("after a deletion the one before is open here and on the other device, which was closed meanwhile", async ({ page, context }) => {
  const [before, gone] = [await makeCollection(page, "Zeta", [CARD]), await makeCollection(page, "Gone", [CARD])];
  await choose(page, before);
  await choose(page, gone);
  await openSignedIn(page, "/cards");
  await expect(open(page)).toHaveText(nameOf(gone));
  await page.close();
  const again = await context.newPage();
  await change(again, "DELETE", pathOf(gone), undefined);
  await again.goto("/cards");
  await expect(toast(again, `'${nameOf(gone)}' was deleted. You are now in '${nameOf(before)}'.`)).toBeVisible();
  await expect(open(again)).toHaveText(nameOf(before));
  await again.reload();
  await expect(open(again)).toHaveText(nameOf(before));
  await expect(toast(again, "was deleted")).toBeHidden();
});

test("a press on a page that does not know it yet changes no other collection", async ({ page }) => {
  const [before, gone] = [await makeCollection(page, "Before", [{ ...CARD, quantity: 5 }]), await makeCollection(page, "Gone", [{ ...CARD, quantity: 5 }])];
  await choose(page, before);
  await choose(page, gone);
  // No news and no new list reach this device. The connection for news is cut before the page opens it.
  await silent(page);
  await openSignedIn(page, "/cards/1024");
  const fewer = page.getByRole("button", { name: "One less" }).first();
  await expect(fewer).toBeVisible();
  await page.route("**/api/v1/collections", (route) => route.abort());
  await change(page, "DELETE", pathOf(gone), undefined);
  const answer = page.waitForResponse((response) => response.request().method() === "PATCH" && response.url().includes("/entries"));
  await fewer.click();
  expect((await answer).status()).toBe(404);
  expect((await answer).url()).toContain(encodeURIComponent(gone));
  expect(await copiesIn(page, before)).toBe(5);
});

test("what was selected in a deleted collection is not selected in the next one", async ({ page }) => {
  const [before, gone] = [await makeCollection(page, "Before", [CARD]), await makeCollection(page, "Gone", [CARD])];
  await choose(page, before);
  await choose(page, gone);
  await openSignedIn(page, "/storage");
  await page.getByRole("button", { name: "New storage" }).first().click();
  await expect(page.getByRole("dialog", { name: "New storage" })).toBeVisible();
  await change(page, "DELETE", pathOf(gone), undefined);
  await expect(toast(page, `You are now in '${nameOf(before)}'.`)).toBeVisible();
  await expect(page.getByRole("dialog", { name: "New storage" })).toBeHidden();
});

test("an import asks where to save when the open collection is gone", async ({ page }) => {
  const [before, gone] = [await makeCollection(page, "Before"), await makeCollection(page, "Gone")];
  await choose(page, before);
  await choose(page, gone);
  await openSignedIn(page, "/import");
  // The page has to have shown the open collection before it is deleted elsewhere: one that the page never showed is
  // not reported as gone (a slow runner loaded the page and heard of the deletion at once).
  await page.waitForLoadState("networkidle");
  await change(page, "DELETE", pathOf(gone), undefined);
  await expect(toast(page, `You are now in '${nameOf(before)}'.`)).toBeVisible();
  const made = page.waitForResponse((response) => response.url().endsWith("/api/v1/imports") && response.request().method() === "POST");
  await page.locator("input[type=file]").setInputFiles({ name: "cards.csv", mimeType: "text/csv", buffer: Buffer.from("name,set_code,quantity\nCrimson Dragon 3,DS13-EN003,1\n") });
  expect(((await (await made).json()) as { options: { collection: string | null } }).options.collection).toBeNull();
  await expect(page.getByLabel("Save to")).toHaveValue("");
  await page.getByLabel("Save to").selectOption(before);
  await expect(page.getByRole("button", { name: /^(Import|Save) / }).first()).toBeEnabled();
});

test("a choice that could not be saved still holds after the connection is back, and is saved then", async ({ page }) => {
  const [before, wanted] = [await makeCollection(page, "Before", [CARD]), await makeCollection(page, "Wanted", [CARD])];
  await choose(page, before);
  await openSignedIn(page, "/cards");
  await expect(open(page)).toHaveText(nameOf(before));
  let isBroken = true;
  await page.route("**/api/v1/preferences", (route) => (isBroken && route.request().method() === "PATCH" ? route.abort("connectionreset") : route.fallback()));
  const lost = page.waitForEvent("requestfailed", (request) => request.method() === "PATCH");
  const asked = page.waitForResponse((response) => response.url().endsWith("/api/v1/preferences") && response.request().method() === "GET");
  await page.locator(".chooser button").click();
  await page.getByRole("menu").getByText(nameOf(wanted), { exact: true }).click();
  await lost;
  isBroken = false;
  await asked; // the page loads everything again
  await expect.poll(async () => ((await (await page.request.get("/api/v1/preferences")).json()) as { collection: string }).collection).toBe(wanted);
  await expect(open(page)).toHaveText(nameOf(wanted));
});

test("the merge page waits for the open collection", async ({ page }) => {
  await makeCollection(page, "A second", [CARD]);
  const first = await ownCollection(page, "First", [CARD]);
  await page.route("**/api/v1/preferences", async (route) => {
    await new Promise((done) => setTimeout(done, 1000));
    await route.fallback();
  });
  await openSignedIn(page, "/collections/merge");
  await expect(page.getByLabel("First collection")).toHaveValue(first);
});

test("a second device never shows another collection while one is renamed", async ({ page }) => {
  const old = await ownCollection(page, "Old", [CARD]);
  await openSignedIn(page, "/cards");
  await expect(open(page)).toHaveText(nameOf(old));
  await page.waitForTimeout(800); // the live channel
  await watch(page);
  const now = nameOf(old).replace("Old", "New");
  await change(page, "POST", `${pathOf(old)}/rename`, { new_name: now });
  await expect(open(page)).toHaveText(now);
  await page.waitForTimeout(500);
  await expect.poll(() => seen(page)).toEqual([nameOf(old), now]);
  await expect(toast(page, "You are now in")).toBeHidden();
});

test("a list that was asked before a rename and comes after its news does not bring the old name back", async ({ page }) => {
  const old = await ownCollection(page, "Old", [CARD]);
  await openSignedIn(page, "/cards");
  await expect(open(page)).toHaveText(nameOf(old));
  await page.waitForLoadState("networkidle");
  // The list is loaded because of something else, is answered at once, and takes its time on the way.
  let [asked, arrive] = [false, () => undefined as void];
  const later = new Promise<void>((done) => (arrive = done));
  await page.route("**/api/v1/collections", async (route) => {
    const response = await route.fetch();
    asked = true;
    await later;
    await route.fulfill({ response });
  }, { times: 1 });
  await makeCollection(page, "Something else");
  await expect.poll(() => asked).toBe(true);
  const now = nameOf(old).replace("Old", "New");
  await change(page, "POST", `${pathOf(old)}/rename`, { new_name: now });
  await expect(open(page)).toHaveText(now);
  await change(page, "POST", "/collections", { name: nameOf(old) }); // another one gets the name
  await watch(page);
  arrive();
  await page.waitForTimeout(1500);
  await expect(open(page)).toHaveText(now);
  expect(await seen(page)).toEqual([now]);
});

test("a rename heard while the list is loaded for the first time does not bring the old name back", async ({ page }) => {
  const old = await makeCollection(page, "Old", [CARD]);
  await choose(page, old);
  await openSignedIn(page, "/cards");
  await expect(open(page)).toHaveText(nameOf(old));
  // Loaded anew: the list is answered at once and takes its time on the way. There is none on the page yet.
  let [asked, arrive] = [false, () => undefined as void];
  const later = new Promise<void>((done) => (arrive = done));
  await page.route("**/api/v1/collections", async (route) => {
    const response = await route.fetch();
    asked = true;
    await later;
    await route.fulfill({ response }).catch(() => undefined); // the page may have given it up
  }, { times: 1 });
  let heard = false;
  page.on("websocket", (socket) => socket.on("framereceived", ({ payload }) => (heard ||= String(payload).includes('"renamed"'))));
  await page.reload();
  await expect.poll(() => asked).toBe(true);
  await page.waitForTimeout(800); // the live channel
  const now = nameOf(old).replace("Old", "New");
  await change(page, "POST", `${pathOf(old)}/rename`, { new_name: now });
  await expect.poll(() => heard).toBe(true);
  arrive();
  await expect(open(page)).toHaveText(now);
  await page.waitForTimeout(1000);
  await expect(open(page)).toHaveText(now);
});

/** The open collection is renamed elsewhere, and the page has the new list before the news of it and before the last choice
 * is right, which is old for so many answers. `news` sends it, and the choice is right. */
async function renamedElsewhere(page: Page, times: number, address = "/cards") {
  const other = await makeCollection(page, "Aaa");
  const old = await makeCollection(page, "Old", [CARD]);
  await choose(page, other);
  await choose(page, old);
  const held: (() => void)[] = [];
  let holds = true;
  await page.routeWebSocket(/api\/v1\/live/, (socket) => {
    const server = socket.connectToServer();
    socket.onMessage((message) => server.send(message));
    server.onMessage((message) => (holds && String(message).includes('"renamed"') ? held.push(() => socket.send(message)) : socket.send(message)));
  });
  // From the start: the page asks for the choice again whenever it likes, and a question on its way when the file gets its
  // new name would have the right answer.
  const before = (await (await page.request.get("/api/v1/preferences")).json()) as { collection: string };
  expect(before.collection).toBe(old);
  let [isRenamed, asked] = [false, 0];
  await page.route("**/api/v1/preferences", (route) => (route.request().method() === "GET" && (!isRenamed || asked++ < times) ? route.fulfill({ json: before }) : route.continue()));
  await openSignedIn(page, address);
  await expect(open(page)).toHaveText(nameOf(old));
  await page.waitForLoadState("networkidle"); // the next question for the choice is the one because of the list
  await watch(page);
  // The list is loaded because of something else, and answered when the file has its new name.
  let [lists, rename] = [0, () => undefined as void];
  const renamed = new Promise<void>((done) => (rename = done));
  await page.route("**/api/v1/collections", async (route) => {
    lists++;
    await renamed;
    await route.continue();
  });
  await makeCollection(page, "Something else");
  await expect.poll(() => lists).toBeGreaterThan(0);
  const now = nameOf(old).replace("Old", "New");
  await change(page, "POST", `${pathOf(old)}/rename`, { new_name: now });
  isRenamed = true;
  rename();
  const news = async () => {
    await expect.poll(() => held.length).toBeGreaterThan(0);
    await page.unroute("**/api/v1/preferences");
    holds = false;
    held.forEach((send) => send());
  };
  return { other, old, now, news };
}

test("a rename elsewhere is no deletion, also if the last choice is right only a moment later", async ({ page }) => {
  const { old, now, news } = await renamedElsewhere(page, 1);
  await expect(open(page)).toHaveText(now);
  await news();
  await page.waitForTimeout(500);
  expect(await seen(page)).toEqual([nameOf(old), now]);
  await expect(toast(page, "was deleted")).toBeHidden();
});

test("a page that took a rename for a deletion goes back and says so, but not from one that was chosen", async ({ page }) => {
  const { other, now, news } = await renamedElsewhere(page, Infinity);
  await expect(open(page)).toHaveText(nameOf(other));
  await expect(toast(page, "was deleted.")).toContainText(`You are now in '${nameOf(other)}'.`);
  await news();
  await expect(open(page)).toHaveText(now);
  await expect(toast(page, "it has a new name")).toContainText(`You are in '${now}' again.`);
  await expect(toast(page, "You are now in")).toHaveCount(0);
  await page.locator(".chooser button").click();
  await page.getByRole("menu").getByText(nameOf(other), { exact: true }).click();
  await expect(open(page)).toHaveText(nameOf(other));
  const later = now.replace("New", "Newer");
  await change(page, "POST", `${pathOf(`${now}.json`)}/rename`, { new_name: later });
  await page.locator(".chooser button").click();
  await expect(page.getByRole("menu").getByText(later, { exact: true })).toBeVisible();
  await expect(open(page)).toHaveText(nameOf(other));
});

for (const what of ["something was saved", "a form was opened"] as const) {
  test(`it stays once ${what} in the collection shown since`, async ({ page }) => {
    const { other, now, news } = await renamedElsewhere(page, Infinity, `/cards/${CARD.card_id}`);
    await expect(toast(page, "was deleted.")).toContainText(`You are now in '${nameOf(other)}'.`);
    await page.getByRole("button", { name: "Add copy" }).click();
    const form = page.getByRole("dialog", { name: "Add copy" });
    const add = form.getByRole("button", { name: "Add", exact: true });
    await form.getByLabel("Printing").selectOption({ index: 1 });
    if (what === "something was saved") {
      await add.click();
      await expect(form).toHaveCount(0);
    }
    await news();
    await page.waitForTimeout(800);
    if (what === "a form was opened") {
      await add.click();
      await expect(form).toHaveCount(0);
    }
    expect((await seen(page)).at(-1)).toBe(nameOf(other));
    await expect.poll(() => copiesIn(page, other)).toBe(1);
    expect(await copiesIn(page, `${now}.json`)).toBe(1); // the one it had
    await expect(toast(page, "it has a new name")).toHaveCount(0);
  });
}

// Here, because it needs the real choices of the server too.
/** The scan session first, then the choice, in every test: so none waits for another one that waits for it. */
const scanTest = withSession.extend<{ choice: void }>({ choice: [({ page, alone: session }, use) => aloneWithChoice(page, () => use(session)), WAITS] });

async function otherDevice(browser: Browser): Promise<Page> {
  const page = await (await browser.newContext({ baseURL: test.info().project.use.baseURL! })).newPage();
  await signIn(page);
  return page;
}

scanTest("new cards stay with the collection of the first one, whatever a second device opens", async ({ page, browser }) => {
  const file = await emptySession(page, "Mine");
  await page.context().unroute("**/api/v1/preferences");
  await change(page, "PATCH", "/scan/session", { collection: null });
  const look = await otherDevice(browser);
  const other = await makeCollection(look, "Only looked at");
  await choose(page, file);
  await page.goto("/scan");
  await expect(page.locator(".scan-new")).toContainText(nameOf(file));
  await scanned(page, { number: 12 });
  await look.goto("/cards");
  await look.locator(".chooser button").click();
  await look.getByRole("menu").getByText(nameOf(other), { exact: true }).click();
  await expect(open(look)).toHaveText(nameOf(other));
  await scanned(page, { number: 28 }); // leaves the page to draw the picture
  await page.goto("/scan");
  await expect(page.locator(".scan-new")).toContainText(nameOf(file));
  await page.getByRole("button", { name: "Save 2 cards" }).click();
  await expect.poll(() => saved(page, file), { timeout: 15_000 }).toBe(2);
  expect(await saved(page, other)).toBe(0);
  await expect(page.locator(".scan-new")).toContainText(nameOf(other)); // nothing waits now: what is open counts again
  await look.context().close();
});

scanTest("with several collections and none chosen, the scan page asks and does not say that there is none", async ({ page }) => {
  const file = await emptySession(page, "One of several");
  await makeCollection(page, "Another one");
  await page.route("**/api/v1/scan/session?*", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), target: { collection: null, gone: null } } });
  });
  await scanned(page, { number: 12 });
  await page.goto("/scan");
  await expect(page.getByLabel("Save these cards to").getByRole("option", { name: nameOf(file), exact: true })).toBeAttached();
  await expect(page.getByText("There is no collection yet")).toHaveCount(0);
});

scanTest("a scan waits until the server knows the collection that was opened on this page", async ({ page }) => {
  const file = await emptySession(page, "Before");
  await page.context().unroute("**/api/v1/preferences");
  await change(page, "PATCH", "/scan/session", { collection: null });
  const wanted = await makeCollection(page, "Wanted");
  await choose(page, file);
  const { fakeCamera, pictureFile } = await import("../scan/fakeCamera");
  await fakeCamera(page, { none: true });
  await page.goto("/cards");
  const picture = await pictureFile(page, 12);
  await expect(open(page)).toHaveText(nameOf(file));
  let isBroken = true;
  await page.route("**/api/v1/preferences", (route) => (isBroken && route.request().method() === "PATCH" ? route.abort("connectionreset") : route.fallback()));
  let sent = 0;
  page.on("request", (request) => void (request.url().endsWith("/scan/captures") && sent++));
  await page.locator(".chooser button").click();
  await page.getByRole("menu").getByText(nameOf(wanted), { exact: true }).click();
  await expect(open(page)).toHaveText(nameOf(wanted));
  await page.locator("a[href='/scan']").filter({ visible: true }).first().click();
  await page.getByLabel("Pictures of cards").first().setInputFiles(picture);
  await page.waitForTimeout(2500);
  expect(sent).toBe(0);
  isBroken = false;
  await expect(page.locator(".scan-new")).toContainText(nameOf(wanted), { timeout: 20_000 });
  await page.getByRole("button", { name: "Save 1 card" }).click({ timeout: 20_000 });
  await expect.poll(() => saved(page, wanted), { timeout: 15_000 }).toBe(1);
  expect(await saved(page, file)).toBe(0);
});

scanTest("cards for an opened product go to the open collection as long as none was chosen for scans, and ask when that is deleted", async ({ page }) => {
  const file = await emptySession(page, "Never chosen");
  await noSealed(page);
  await change(page, "PATCH", "/scan/session", { collection: null });
  await choose(page, file);
  await opened(page, "Fictional box");
  const recorded = async () => (await openingsNow(page)).map(({ cards }) => cards.recorded);
  await scanned(page, { number: 12 });
  await expect.poll(recorded, { timeout: 15_000 }).toEqual([1]);
  expect(await saved(page, file)).toBe(1);

  const next = await makeCollection(page, "Next one", []);
  await change(page, "DELETE", pathOf(file), undefined);
  await scanned(page, { number: 28 });
  await page.goto("/scan");
  const where = page.getByLabel(`'${nameOf(file)}' was deleted. Save these cards to`);
  await expect(where).toHaveValue("");
  await expect(page.getByRole("button", { name: /^Save \d/ })).toBeHidden();
  expect(await recorded()).toEqual([1]);
  await where.selectOption(next);
  await expect.poll(recorded, { timeout: 15_000 }).toEqual([2]);
  expect(await saved(page, next)).toBe(1);
  await noSealed(page);
});
