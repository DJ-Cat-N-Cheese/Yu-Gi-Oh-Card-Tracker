import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, isPhone, makeCollection, openSignedIn, ownCollection } from "./helpers";

const COPY = { card_id: 1001, set_code: "DS11-EN001", rarity: "Rare" };
const ANOTHER = { card_id: 1002, set_code: "DS12-EN002", rarity: "Super Rare" };
const figures = (page: Page) => page.getByRole("list", { name: "Figures" });
const add = (page: Page, file: string, copy = COPY) => change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...copy, quantity: 1 });
const nameOf = (file: string) => file.replace(".json", "");

test("two pages and an agent change the same collection, and everybody sees everything", async ({ page, context }) => {
  const file = await ownCollection(page, "Shared", [COPY]);
  const other = await context.newPage();
  // Before its channel is open, a page rightly loads again what it may have missed.
  const news: string[] = []; // for the report, if it fails
  for (const [name, each] of Object.entries({ page, other })) {
    each.on("websocket", (socket) => socket.on("framereceived", ({ payload }) => void news.push(`${Date.now()} ${name} hears ${payload}`)));
    each.on("request", (request) => void (request.url().includes("/collections/") && news.push(`${Date.now()} ${name} ${request.method()} ${request.url()}`)));
    each.on("response", (answer) => void (answer.url().includes("/collections/") && news.push(`${Date.now()} ${name} gets ${answer.status()} ${answer.url()}`)));
  }
  const hears = [page, other].map(async (each) => (await each.waitForEvent("websocket")).waitForEvent("framereceived"));
  await openSignedIn(page, "/dev/components?part=library");
  await other.goto("/dev/components?part=library");
  await Promise.all(hears);
  for (const each of [page, other]) await expect(figures(each)).toContainText("1 copy");
  let loaded = 0;
  for (const each of [page, other]) each.on("request", (request) => void (loaded += request.url().endsWith("/compact") ? 1 : 0));

  await page.getByRole("button", { name: "Add a copy of the first card" }).click();
  for (const each of [page, other]) await expect(figures(each)).toContainText("2 copies");
  await other.getByRole("button", { name: "Add a copy of the first card" }).click();
  // No revision may be missing when the next change arrives. The other order is tested below.
  for (const each of [page, other]) await expect(figures(each)).toContainText("3 copies");
  await add(page, file, ANOTHER);
  for (const each of [page, other]) await expect(figures(each)).toContainText("4 copies");
  expect(loaded, news.join("\n")).toBe(0); // only the changes were sent
});

test("when an agent gets in first and the news is late, the missing revision is loaded", async ({ page, context }) => {
  const file = await ownCollection(page, "Overlapping", [COPY]);
  const other = await context.newPage();
  const waiting: (() => void)[] = [];
  let ready = false;
  let hold = true;
  let delayed = 0;
  await page.routeWebSocket(/\/api\/v1\/live/, (socket) => {
    const server = socket.connectToServer();
    socket.onMessage((message) => server.send(message));
    server.onMessage((message) => {
      if (ready && hold) {
        if ((JSON.parse(String(message)) as { topic: string }).topic === `collection:${file}`) delayed += 1;
        waiting.push(() => socket.send(message));
      }
      else socket.send(message);
      ready = true;
    });
  });
  await openSignedIn(page, "/dev/components?part=library");
  await other.goto("/dev/components?part=library");
  await expect.poll(() => ready).toBe(true);
  for (const each of [page, other]) await expect(figures(each)).toContainText("1 copy");

  // Commit the agent's change while the page's POST is in flight. Its reply skips one revision.
  await page.route("**/collections/*/cards?response=summary", async (route) => {
    await add(page, file, ANOTHER);
    await route.continue();
  });
  const reload = page.waitForResponse("**/collections/*/compact");
  await page.getByRole("button", { name: "Add a copy of the first card" }).click();
  expect((await reload).ok()).toBe(true);
  await expect(figures(page)).toContainText("3 copies");
  await expect.poll(() => delayed).toBe(2);
  hold = false;
  for (const send of waiting) send();
  await add(page, file);
  for (const each of [page, other]) await expect(figures(each)).toContainText("4 copies");
});

test("what changed while the connection was away is there afterwards", async ({ page, context }) => {
  const file = await ownCollection(page, "Away", [COPY]);
  await openSignedIn(page, "/dev/components?part=library");
  await expect(figures(page)).toContainText("1 copy");
  await context.setOffline(true);
  await expect(page.getByText("Connection lost, trying again")).toBeVisible();
  await add(page, file);
  await context.setOffline(false);
  await expect(figures(page)).toContainText("2 copies", { timeout: 15_000 });
});

test("without WebSockets the news still arrives", async ({ page }) => {
  const file = await ownCollection(page, "Polling", [COPY]);
  await page.addInitScript(() => {
    window.WebSocket = class extends EventTarget {
      constructor() {
        super();
        setTimeout(() => this.dispatchEvent(new CloseEvent("close", { code: 1006 })));
      }
      close() {}
    } as unknown as typeof WebSocket;
  });
  const waiting = page.waitForRequest("**/api/v1/live/poll?*");
  await openSignedIn(page, "/dev/components?part=library");
  await waiting;
  await add(page, file);
  await expect(figures(page)).toContainText("2 copies");
});

test("the collection is chosen at the top and stays chosen", async ({ page }) => {
  test.skip(isPhone(page), "On a phone the choice is only on the pages of cards; see wishes.spec.ts");
  const first = await ownCollection(page, "First", [COPY]);
  const second = await makeCollection(page, "Second", [{ ...COPY, quantity: 3 }]);
  await openSignedIn(page, "/dev/components?part=library");
  await expect(figures(page)).toContainText("1 copy");
  await page.getByRole("button", { name: `Collection: ${nameOf(first)}` }).click();
  await expect(page.getByRole("menuitemcheckbox", { checked: true })).toHaveText(nameOf(first));
  await page.getByRole("menuitemcheckbox", { name: nameOf(second), exact: true }).click();
  await expect(figures(page)).toContainText("3 copies");
  await page.reload();
  await expect(figures(page)).toContainText("3 copies");
  await expect(page.locator(".chooser")).toBeInViewport();
});

test("the page goes on with a collection renamed on another device, and opens another one if it was removed", async ({ page }) => {
  test.skip(isPhone(page), "On a phone the choice is only on the pages of cards; see wishes.spec.ts");
  const file = await ownCollection(page, "Second", [{ ...COPY, quantity: 3 }]);
  await openSignedIn(page, "/dev/components?part=library");
  await expect(figures(page)).toContainText("3 copies");
  const renamed = file.replace("Second", "Renamed");
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/rename`, { new_name: renamed });
  await expect(page.getByRole("button", { name: `Collection: ${nameOf(renamed)}` })).toBeVisible();
  await expect(figures(page)).toContainText("3 copies");
  await change(page, "DELETE", `/collections/${encodeURIComponent(renamed)}`, undefined);
  await expect(page.getByRole("button", { name: /Collection: (?!Renamed)/ })).toBeVisible();
});
