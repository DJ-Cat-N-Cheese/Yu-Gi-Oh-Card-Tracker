import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, makeCollection, openSignedIn, ownPreferences, tapAsItComes } from "../app/helpers";
import { CARD, printingsOf } from "./helpers";

const go = (page: Page, to: string) => page.evaluate((address) => { history.pushState(null, "", address); dispatchEvent(new PopStateEvent("popstate")); }, to);
const chosen = (page: Page) => page.getByRole("tab", { selected: true });
const ONE_MORE = '[aria-label="One more"]';
const mine = (page: Page) => page.getByRole("tab", { name: /^My copies/ });

/**
 * The page knows the collection, and somebody elsewhere changes it. The news waits until `tell`, so the card is opened
 * with what was known before. `owned`: copies that are there at first; else one comes.
 */
async function lateNews(page: Page, owned: boolean, to = `/cards/${CARD}`): Promise<{ tell: () => void }> {
  const file = await makeCollection(page, "Late");
  await ownPreferences(page, { collection: file });
  const [first] = await printingsOf(page, CARD);
  const copy = { set_code: first!.set_code, rarity: first!.rarity, card_id: CARD };
  const batch = (op: object) => change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [op] });
  if (owned) await batch({ op: "add", quantity: 1, ...copy });
  const waiting: (() => void)[] = [];
  let holding = false;
  await page.routeWebSocket(/\/api\/v1\/live/, (socket) => {
    const server = socket.connectToServer();
    server.onMessage((message) => (holding ? waiting.push(() => socket.send(message)) : socket.send(message)));
  });
  await openSignedIn(page, `/cards/${CARD}`);
  await expect(mine(page)).toHaveText(`My copies ${owned ? 1 : 0}`);
  await go(page, "/");
  await expect(page.getByRole("tab", { name: /^My copies/ })).toHaveCount(0);
  holding = true;
  await batch(owned ? { op: "set", quantity: 0, ...copy } : { op: "add", quantity: 1, ...copy });
  await expect.poll(() => waiting.length).toBeGreaterThan(0);
  await go(page, to);
  await expect(chosen(page)).toBeVisible();
  return {
    tell: () => {
      holding = false;
      for (const send of waiting.splice(0)) send();
    },
  };
}

test("a copy that the page hears of just after opening is what the card opens on", async ({ page }) => {
  const { tell } = await lateNews(page, false);
  await expect(chosen(page)).toHaveText(/^Printings/);
  tell();
  await expect(mine(page)).toHaveText("My copies 1");
  await expect(chosen(page)).toHaveText("My copies 1");
});

test("if the last copy went before the card was opened, it moves to the printings", async ({ page }) => {
  const { tell } = await lateNews(page, true);
  await expect(chosen(page)).toHaveText("My copies 1");
  tell();
  await expect(mine(page)).toHaveText("My copies 0");
  await expect(chosen(page)).toHaveText(/^Printings/);
});

for (const [what, act] of [
  ["pressed", (page: Page) => page.getByRole("heading", { level: 1 }).click()],
  ["typed", (page: Page) => page.keyboard.press("Shift")],
  ["scrolled with a wheel", (page: Page) => page.evaluate(() => dispatchEvent(new WheelEvent("wheel", { deltaY: 100 })))],
] as const) {
  test(`somebody who has ${what} on the page is not moved`, async ({ page }) => {
    const { tell } = await lateNews(page, false);
    await act(page);
    tell();
    await expect(mine(page)).toHaveText("My copies 1");
    await expect(chosen(page)).toHaveText(/^Printings/);
  });
}

test("a link that names the part keeps it", async ({ page }) => {
  const { tell } = await lateNews(page, false, `/cards/${CARD}?tab=printings`);
  tell();
  await expect(mine(page)).toHaveText("My copies 1");
  await expect(chosen(page)).toHaveText(/^Printings/);
});

test("a moment after opening nothing switches by itself", async ({ page }) => {
  const { tell } = await lateNews(page, false);
  await page.waitForTimeout(2500); // longer than the page follows what it hears
  tell();
  await expect(mine(page)).toHaveText("My copies 1");
  await expect(chosen(page)).toHaveText(/^Printings/);
});

test("a press means what was seen: a button that has just appeared does not take it", async ({ page }) => {
  const changes: string[] = [];
  const { tell } = await lateNews(page, false);
  page.on("request", (request) => { if (request.method() !== "GET" && request.url().includes("/api/v1/collections/")) changes.push(request.url()); });
  const tapped = tapAsItComes(page, ONE_MORE, undefined, { after: 200 }); // the finger was on its way to what stood there
  await page.evaluate(() => 0); // the page is watching by now
  tell();
  await tapped;
  await page.waitForTimeout(1500); // a press is sent a moment later
  expect(changes).toEqual([]);
  await page.getByRole("button", { name: "One more" }).click(); // seen by now
  await expect.poll(() => changes.length).toBe(1);
});

test("a device that draws the new part slowly: a press while it is drawn does not take the button that comes", async ({ page }) => {
  const changes: string[] = [];
  const { tell } = await lateNews(page, false);
  page.on("request", (request) => { if (request.method() !== "GET" && request.url().includes("/api/v1/collections/")) changes.push(request.url()); });
  const tapped = tapAsItComes(page, ONE_MORE, undefined, { drawnIn: 700 });
  await page.evaluate(() => 0); // the page is watching by now
  tell();
  await tapped;
  await expect(chosen(page)).toHaveText("My copies 1");
  await page.waitForTimeout(1500); // a press is sent a moment later
  expect(changes).toEqual([]);
});

/** Collections of other tests can have the card too, and the one with the most copies is opened. */
const SOME = /^My copies [1-9]/;

/** "All collections", and only another collection has the card; its copies are answered later than the page follows news. */
async function slowElsewhere(page: Page): Promise<{ answer: () => void }> {
  const open = await makeCollection(page, "Without");
  const other = await makeCollection(page, "With");
  await ownPreferences(page, { collection: open, owned_from: "all" });
  const [first] = await printingsOf(page, CARD);
  await change(page, "POST", `/collections/${encodeURIComponent(other)}/batch`, { operations: [{ op: "add", quantity: 1, set_code: first!.set_code, rarity: first!.rarity, card_id: CARD }] });
  const waiting: (() => Promise<void>)[] = [];
  let holding = true;
  await page.route((url) => decodeURIComponent(url.pathname).includes(other), (route) => (holding ? void waiting.push(() => route.continue()) : route.continue()));
  await openSignedIn(page, `/cards/${CARD}`);
  await expect(chosen(page)).toHaveText(/^Printings/);
  await expect.poll(() => waiting.length).toBeGreaterThan(0);
  await page.waitForTimeout(2500); // a slow line: longer than the page follows news
  return {
    answer: () => {
      holding = false;
      for (const release of waiting.splice(0)) void release();
    },
  };
}

test("when the page goes to the collection that has the card, the tab goes along, however late", async ({ page }) => {
  const changes: string[] = [];
  const { answer } = await slowElsewhere(page);
  page.on("request", (request) => { if (request.method() !== "GET" && request.url().includes("/api/v1/collections/")) changes.push(request.url()); });
  const tapped = tapAsItComes(page, ONE_MORE, undefined, { after: 200 }); // not yet seen
  await page.evaluate(() => 0); // the page is watching by now
  answer();
  await tapped;
  await expect(chosen(page)).toHaveText(SOME);
  await page.waitForTimeout(1500);
  expect(changes).toEqual([]);
});

test("somebody who has used the page keeps the tab when the other collection answers late", async ({ page }) => {
  const { answer } = await slowElsewhere(page);
  await page.keyboard.press("Shift");
  answer();
  await expect(mine(page)).toHaveText(SOME);
  await expect(chosen(page)).toHaveText(/^Printings/);
});
