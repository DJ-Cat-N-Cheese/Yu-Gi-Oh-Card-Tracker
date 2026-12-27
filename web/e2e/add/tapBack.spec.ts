import { expect, type Page } from "@playwright/test";

import { change, openSignedIn, silent } from "../app/helpers";
import { test } from "../quiet";
import { demoCopies, places, stored } from "../storage/helpers";

// A tap on a card whose copy was just taken out brings that copy back. Whatever happens in between, each tap counts once.

type Copy = Awaited<ReturnType<typeof demoCopies>>[number];
const tileOf = (page: Page, code: string) => page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: code }).first();
const minus = (page: Page, { set_code }: Copy) => tileOf(page, set_code).getByRole("button", { name: /^Remove one / }).click();
const plus = (page: Page, { set_code }: Copy) => tileOf(page, set_code).getByRole("button", { name: /^Add / }).click();
const toast = (page: Page, text: string) => page.locator(".toast").filter({ hasText: text });
const pathOf = (file: string) => `/collections/${encodeURIComponent(file)}`;
const nameOf = (file: string) => file.replace(/\.json$/, "");
const add = (page: Page, file: string, copy: Copy, more: object = {}) => change(page, "POST", `${pathOf(file)}/batch`, { operations: [{ op: "add", not_in_catalog: true, ...copy, quantity: 1, ...more }] });

/** How many copies, and what each cost in cents. */
const state = async (page: Page, file: string) => {
  const { entries } = (await (await page.request.get(`/api/v1${pathOf(file)}/compact`)).json()) as { entries: { quantity: number[]; paid_cents: (number | null)[] } };
  return entries.quantity.map((copies, one) => [copies, entries.paid_cents[one]]);
};
const comesTo = (page: Page, file: string, copies: number, cents: number | null = 350) => expect.poll(() => state(page, file), { timeout: 15_000 }).toEqual(copies > 0 ? [[copies, cents]] : []);

const randomFrom = (seed: number) => () => (seed = (seed * 16807) % 2147483647) / 2147483647;

/** A collection with copies that cost 3.50 each, open on the page for adding. */
async function start(page: Page, name: string, quantity: number): Promise<{ file: string; copy: Copy }> {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, name, []);
  await add(page, file, copy!, { quantity, purchase_price: 3.5, purchase_date: "2026-01-02" });
  await openSignedIn(page, `/add?q=${copy!.set_code}`);
  return { file, copy: copy! };
}
/** One goes out, and the page knows it. */
async function takeOne(page: Page, file: string, copy: Copy, left: number): Promise<void> {
  await minus(page, copy);
  await comesTo(page, file, left);
  await expect(toast(page, "1 copy removed")).toBeVisible();
}

test("calm presses count, also while the collection takes long to load", async ({ page }) => {
  const { file, copy } = await start(page, "Slow load", 3);
  await page.route("**/compact*", async (route) => {
    const response = await route.fetch();
    await page.waitForTimeout(900);
    await route.fulfill({ response });
  });
  await takeOne(page, file, copy, 2);
  await page.waitForTimeout(600);
  for (const [press, pause] of [[plus, 1200], [minus, 800], [plus, 950], [plus, 0]] as const) {
    await press(page, copy);
    await page.waitForTimeout(pause);
  }
  await expect.poll(async () => (await state(page, file))[0]?.[0], { timeout: 15_000 }).toBe(4);
  await expect(toast(page, "Cannot be undone")).toHaveCount(0);
  await page.waitForTimeout(3000);
  expect((await state(page, file))[0]?.[0]).toBe(4);
});

test("a new collection with the name that another one had gets the copy itself", async ({ page }) => {
  const { file, copy } = await start(page, "Old name", 1);
  await takeOne(page, file, copy, 0);
  const kept = `${nameOf(file)} kept`;
  await change(page, "POST", `${pathOf(file)}/rename`, { new_name: kept });
  const place = page.locator("main .add-new");
  await expect(place).toContainText(kept);
  await place.getByRole("button", { name: "Change" }).click();
  const window = page.getByRole("dialog", { name: "New copies" });
  await window.getByLabel("Collection").selectOption({ label: "New collection" });
  await window.getByLabel("Name").fill(nameOf(file));
  await window.getByRole("button", { name: "Done" }).click();
  await expect(window).toHaveCount(0);
  await expect(place).not.toContainText(kept);
  await plus(page, copy);
  await comesTo(page, file, 1, null);
  expect(await state(page, `${kept}.json`)).toEqual([]);
});

test("after a rename the copy still comes back with its price", async ({ page }) => {
  const { file, copy } = await start(page, "Renamed", 1);
  await takeOne(page, file, copy, 0);
  const kept = `${nameOf(file)} kept`;
  await change(page, "POST", `${pathOf(file)}/rename`, { new_name: kept });
  await expect(page.locator("main .add-new")).toContainText(kept);
  await plus(page, copy);
  await comesTo(page, `${kept}.json`, 1);
});

for (const hears of [true, false]) {
  test(`renamed while the tap is on its way, and another one gets the name${hears ? "" : ", which the page hears late"}: the copy never lands there`, async ({ page }) => {
    if (!hears) await silent(page);
    const { file, copy } = await start(page, `Renamed late ${hears}`, 2);
    await takeOne(page, file, copy, 1);
    const kept = `${nameOf(file)} kept`;
    await page.route("**/api/v1/undo", async (route) => {
      await change(page, "POST", `${pathOf(file)}/rename`, { new_name: kept });
      await change(page, "POST", "/collections", { name: nameOf(file) });
      if (hears) await expect(page.locator(".chooser-name")).toHaveText(kept);
      await route.continue();
    }, { times: 1 });
    const answered = page.waitForResponse("**/api/v1/undo");
    await plus(page, copy);
    await answered;
    if (hears) await expect.poll(async () => (await state(page, `${kept}.json`)).reduce((sum, [copies]) => sum + copies!, 0)).toBe(2);
    else {
      await expect(page.getByText(/^Not saved/).first()).toBeVisible();
      expect(await state(page, `${kept}.json`)).toEqual([[1, 350]]);
    }
    expect(await state(page, file)).toEqual([]);
  });
}

test("a press queued behind a successful Undo never goes to a replacement collection", async ({ page }) => {
  await silent(page);
  const { file, copy } = await start(page, "Queued while renamed", 2);
  await takeOne(page, file, copy, 1);
  const [saved, release] = [waiting(), waiting()];
  await page.route("**/api/v1/undo", async (route) => {
    const answer = await route.fetch();
    saved.resolve();
    await release.promise;
    await route.fulfill({ response: answer });
  }, { times: 1 });
  await plus(page, copy);
  await saved.promise;
  await plus(page, copy);
  const kept = `${nameOf(file)} kept`;
  await change(page, "POST", `${pathOf(file)}/rename`, { new_name: kept });
  await change(page, "POST", "/collections", { name: nameOf(file) });
  const reply = page.waitForResponse("**/batch?*");
  release.resolve();
  await reply;
  expect(await state(page, file)).toEqual([]);
  await expect(page.getByText(/^Not saved/).first()).toBeVisible();
  expect(await state(page, `${kept}.json`)).toEqual([[2, 350]]);
});

for (const when of ["during the tap", "without news"] as const) {
  test(`another device adds one ${when}: both count`, async ({ page }) => {
    if (when === "without news") await silent(page);
    const { file, copy } = await start(page, `Other ${when}`, 2);
    await takeOne(page, file, copy, 1);
    if (when === "without news") await add(page, file, copy);
    else await page.route("**/api/v1/undo", async (route) => {
      await add(page, file, copy);
      await route.continue();
    }, { times: 1 });
    await plus(page, copy);
    await expect.poll(async () => (await places(page, file)).join()).toMatch(/x3$/);
    await expect(toast(page, "Cannot be undone")).toHaveCount(0);
  });
}

for (const isSaved of [true, false]) {
  test(`a second tap waits for the lost answer to putting a copy back, saved: ${isSaved}`, async ({ page }) => {
    const { file, copy } = await start(page, `Lost before retry ${isSaved}`, 1);
    await takeOne(page, file, copy, 0);
    const keys: string[] = [];
    let added = 0;
    await page.route("**/batch?*", async (route) => {
      added++;
      await route.continue();
    });
    await page.route("**/api/v1/undo", async (route) => {
      keys.push(route.request().headers()["idempotency-key"]!);
      if (keys.length > 1) return route.continue();
      if (isSaved) await route.fetch();
      await route.abort("connectionreset");
    });
    await plus(page, copy);
    const again = page.locator(".toast").getByRole("button", { name: "Try again" });
    await expect(again).toBeVisible();
    await plus(page, copy);
    await expect(tileOf(page, copy.set_code).getByRole("button", { name: /^Add / })).toHaveAccessibleName(/2 copies in the collection/);
    expect(added).toBe(0);
    await again.click();
    await comesTo(page, file, 2);
    expect(keys[0]).toBeTruthy();
    expect(keys).toEqual([keys[0], keys[0]]);
    expect(added).toBe(1);
    await expect(toast(page, "Cannot be undone")).toHaveCount(0);
  });

  test(`the answer to a tap is lost, ${isSaved ? "but it was saved" : "and nothing was saved"}: it never counts twice`, async ({ page }) => {
    const { file, copy } = await start(page, `Lost ${isSaved}`, 2);
    await takeOne(page, file, copy, 1);
    await page.route("**/api/v1/undo", async (route) => {
      if (isSaved) await route.fetch();
      await route.abort("connectionreset");
    }, { times: 1 });
    await plus(page, copy);
    const again = page.locator(".toast").getByRole("button", { name: "Try again" });
    await expect(again).toBeVisible();
    await page.waitForTimeout(1000);
    await comesTo(page, file, isSaved ? 2 : 1);
    await again.click();
    await expect(again).toHaveCount(0);
    await page.waitForTimeout(1000);
    await comesTo(page, file, 2);
    await plus(page, copy);
    await expect.poll(async () => (await state(page, file))[0]?.[0]).toBe(3);
  });
}

test("Ctrl+Z takes back the tap, not what was done before", async ({ page }) => {
  const { file, copy } = await start(page, "Take back", 2);
  await plus(page, copy); // before
  await expect.poll(async () => (await state(page, file)).map(([copies]) => copies).reduce((sum, one) => sum! + one!, 0)).toBe(3);
  await expect(toast(page, "1 copy added")).toBeVisible();
  const total = async () => (await state(page, file)).reduce((sum, [copies]) => sum + copies!, 0);
  await minus(page, copy);
  await expect.poll(total).toBe(2);
  await expect(toast(page, "1 copy removed")).toBeVisible();
  await plus(page, copy);
  await expect(toast(page, "1 copy put back")).toBeVisible();
  await expect.poll(total).toBe(3);
  await page.keyboard.press("ControlOrMeta+z");
  await expect(toast(page, "Undone: 1 copy put back")).toBeVisible();
  expect(await total()).toBe(2);
  // And the next tap brings it back once more.
  await plus(page, copy);
  await expect.poll(total).toBe(3);
});

test("several that went in one change are added new", async ({ page }) => {
  const { file, copy } = await start(page, "At once", 3);
  await page.route(/\/batch\?/, async (route) => {
    await page.waitForTimeout(500);
    await route.continue();
  });
  for (let time = 0; time < 3; time++) await minus(page, copy);
  await comesTo(page, file, 0);
  await page.waitForTimeout(1500);
  for (let time = 0; time < 3; time++) await plus(page, copy);
  await expect.poll(async () => (await state(page, file))[0]?.[0], { timeout: 15_000 }).toBe(3);
  await page.waitForTimeout(2000);
  expect((await state(page, file))[0]?.[0]).toBe(3);
});

const total = async (page: Page, file: string) => (await state(page, file)).reduce((sum, [copies]) => sum + copies!, 0);
const shows = (page: Page, { set_code }: Copy, copies: number) =>
  expect(tileOf(page, set_code).getByRole("button", { name: /^Add / })).toHaveAccessibleName(copies === 0 ? /None in/ : new RegExp(`\\b${copies} cop`));

const waiting = () => {
  let resolve!: () => void;
  return { promise: new Promise<void>((done) => { resolve = done; }), resolve: () => resolve() };
};

test("each press counts while the collection still loads after the change before", async ({ page }) => {
  const { file, copy } = await start(page, "Still loading", 2);
  await takeOne(page, file, copy, 1);
  let loads = 0;
  const arrived = waiting();
  await page.route("**/compact*", async (route) => {
    if (++loads > 1) await arrived.promise; // the first belongs to the Undo, which waits for it
    await route.continue().catch(() => undefined);
  });
  await plus(page, copy);
  await expect(toast(page, "1 copy put back")).toBeVisible();
  await expect.poll(() => loads).toBe(2);
  for (const [press, left] of [[plus, 3], [minus, 2], [minus, 1], [minus, 0], [plus, 1], [minus, 0]] as const) {
    await press(page, copy);
    await expect.poll(() => total(page, file)).toBe(left);
    await page.waitForTimeout(300); // the answer is here, the collection is not
    if (left === 1 && press === plus) arrived.resolve(); // the Undo waits for the collection
    await shows(page, copy, left);
  }
  await expect.poll(() => loads).toBeGreaterThan(2);
  await page.waitForTimeout(1000);
  await shows(page, copy, 0);
  expect(await total(page, file)).toBe(0);
  await expect(page.getByText(/^Not saved/)).toHaveCount(0);
});

test("a load that brings a change before its answer does not count it twice", async ({ page }) => {
  const { file, copy } = await start(page, "Loaded before", 3);
  await takeOne(page, file, copy, 2);
  let loads = 0;
  const [arrive, answer] = [waiting(), waiting()];
  await page.route("**/compact*", async (route) => {
    if (++loads === 2) await arrive.promise; // the first belongs to the Undo, which waits for it
    await route.continue().catch(() => undefined);
  });
  await plus(page, copy);
  await expect(toast(page, "1 copy put back")).toBeVisible();
  await expect.poll(() => loads).toBe(2);
  await page.route(/\/batch\?/, async (route) => {
    const response = await route.fetch();
    await answer.promise;
    await route.fulfill({ response });
  }, { times: 1 });
  await minus(page, copy);
  await expect.poll(() => total(page, file)).toBe(2);
  const loaded = page.waitForResponse("**/compact*");
  arrive.resolve();
  await (await loaded).finished();
  await page.waitForTimeout(300);
  await shows(page, copy, 2);
  await minus(page, copy);
  await minus(page, copy);
  answer.resolve();
  await expect.poll(() => total(page, file)).toBe(0);
  await shows(page, copy, 0);
  await expect(page.getByText(/^Not saved/)).toHaveCount(0);
});

for (const start0 of [3, 11, 29]) {
  test(`random presses at random speed give what was pressed (${start0})`, async ({ page }) => {
    test.setTimeout(150_000);
    const { file, copy } = await start(page, `Random ${start0}`, 4);
    const press = randomFrom(start0);
    const net = randomFrom(start0 * 77);
    await page.route(/\/(batch\?|compact|api\/v1\/undo)/, async (route) => {
      await page.waitForTimeout(40 + net() * 500);
      await route.continue().catch(() => undefined);
    });
    let wanted = 4;
    for (let time = 0; time < 50; time++) {
      const isLess = wanted > 0 && press() < 0.5;
      await (isLess ? minus : plus)(page, copy);
      wanted += isLess ? -1 : 1;
      if (press() < 0.4) await page.waitForTimeout(press() * 900);
    }
    await expect.poll(() => total(page, file), { timeout: 30_000 }).toBe(wanted);
    await page.waitForTimeout(2500);
    expect(await total(page, file)).toBe(wanted);
    await shows(page, copy, wanted);
  });
}
