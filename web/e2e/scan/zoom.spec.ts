import type { Locator, Page } from "@playwright/test";

import { expectAccessible, isPhone } from "../app/helpers";
import { emptySession, expect, scanned, test } from "./session";

/** One picture over the whole window, `PictureWindow`: at first all of it, then as near as somebody wants. */
const near = (page: Page) => page.locator(".dialog--picture");
const whole = (page: Page) => near(page).getByRole("button", { name: /Go nearer$|Show all of it$/ });
const moves = (page: Page) => near(page).locator(".picture-moves");
const boxOf = async (what: Locator) => (await what.boundingBox())!;

/** Where the picture is seen, once it has come to rest. */
async function seen(page: Page) {
  await page.waitForFunction(() => document.getAnimations().every((one) => one.playState !== "running" || one.effect?.getComputedTiming().endTime === Infinity));
  return boxOf(moves(page));
}
async function expectWhole(page: Page): Promise<void> {
  const { x, y, width, height } = await seen(page);
  const { width: wide, height: high } = page.viewportSize()!;
  expect(Math.min(x, y, wide - x - width, high - y - height)).toBeGreaterThanOrEqual(0);
  expect(Math.max(width / wide, height / high)).toBeGreaterThan(0.8);
}
/** Neither the window nor anything in it can be scrolled. */
const scrolls = (page: Page) => near(page).evaluate((dialog) => [dialog, ...dialog.querySelectorAll("*")].filter((one) => /auto|scroll/.test(getComputedStyle(one).overflow) && (one.scrollHeight > one.clientHeight + 1 || one.scrollWidth > one.clientWidth + 1)).map((one) => one.className));

async function start(page: Page, name: string): Promise<void> {
  await emptySession(page, name);
  await scanned(page, { number: 4, shows: "rarityUnclear" });
}

test("Review: a press on the card shows all of it, a press goes near to that place, the next one back", async ({ page }) => {
  await start(page, "Near");
  await page.goto("/review");
  const opener = page.getByRole("button", { name: "Your card, large" });
  await opener.click();
  await expectWhole(page);
  expect(await scrolls(page)).toEqual([]);
  await expectAccessible(page, ".dialog--picture");
  await expect(whole(page)).toHaveCSS("cursor", "zoom-in");

  // What was pressed stays under the pointer: here a place at a third of the width and three quarters of the height.
  const before = await seen(page);
  const at = { x: before.x + before.width / 3, y: before.y + before.height * 0.75 };
  await page.mouse.click(at.x, at.y);
  await expect(whole(page)).toHaveCSS("cursor", "zoom-out");
  const large = await seen(page);
  expect(large.width).toBeCloseTo(before.width * 3, 0);
  expect((at.x - large.x) / large.width).toBeCloseTo(1 / 3, 2);
  expect((at.y - large.y) / large.height).toBeCloseTo(0.75, 2);
  expect(await scrolls(page)).toEqual([]);

  // Moved by hand: that is no press.
  await page.mouse.move(at.x, at.y);
  await page.mouse.down();
  await page.mouse.move(at.x + 40, at.y - 60, { steps: 4 });
  await page.mouse.up();
  const moved = await seen(page);
  expect(moved.width).toBeCloseTo(large.width, 0);
  expect(moved.x - large.x).toBeGreaterThan(30);
  expect(moved.y - large.y).toBeLessThan(-50);

  // The other picture at the same place, to compare one line.
  await near(page).getByRole("radio", { name: "Catalog" }).check({ force: true });
  expect(await seen(page)).toEqual(moved);
  await expect(whole(page)).toHaveAccessibleName(/^The card in the catalog/);

  await page.mouse.click(at.x, at.y);
  await expectWhole(page);
  await page.mouse.click(5, page.viewportSize()!.height / 2); // beside it
  await expect(near(page)).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test("the wheel zooms at the pointer; keys zoom, move and lead back step by step", async ({ page }) => {
  test.skip(isPhone(page), "a mouse and keys");
  await start(page, "Near keys");
  await page.goto("/review");
  await page.getByRole("button", { name: "Your card, large" }).click();
  await expect(whole(page)).toBeFocused();
  const before = await seen(page);
  const at = { x: before.x + before.width * 0.8, y: before.y + before.height * 0.2 };
  await page.mouse.move(at.x, at.y);
  await page.mouse.wheel(0, -200);
  await expect.poll(async () => (await seen(page)).width).toBeGreaterThan(before.width * 1.2);
  const wheeled = await seen(page);
  expect((at.x - wheeled.x) / wheeled.width).toBeCloseTo(0.8, 2);
  await page.keyboard.press("Escape"); // first back to the whole card
  await expectWhole(page);
  await page.keyboard.press("Enter");
  const large = await seen(page);
  expect(large.width).toBeCloseTo(before.width * 3, 0);
  await page.keyboard.press("ArrowRight");
  expect((await seen(page)).x).toBeLessThan(large.x);
  await page.keyboard.press("+");
  expect((await seen(page)).width).toBeGreaterThan(large.width);
  await page.keyboard.press("Escape");
  await page.keyboard.press("ArrowRight"); // now to the other picture
  await expect(whole(page)).toHaveAccessibleName(/^The card in the catalog/);
  await page.keyboard.press("Escape");
  await expect(near(page)).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Which rarity is it?" })).toBeVisible();
});

test("a fast pull off the picture does not stay at the mouse, and the next press counts", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await start(page, "Near pull");
  await page.goto("/review");
  await page.getByRole("button", { name: "Your card, large" }).click();
  const { x, y, width, height } = await seen(page);
  await page.mouse.click(x + width / 2, y + height / 2);
  await seen(page);
  const close = await boxOf(near(page).getByRole("button", { name: "Close" }));
  await page.mouse.down();
  await page.mouse.move(close.x + 10, close.y + 10); // the first movement ends outside at once
  await page.mouse.up();
  const before = await seen(page);
  await page.mouse.move(x + width / 2, y + height / 2);
  await page.mouse.move(x + width / 2 + 80, y + height / 2 + 80, { steps: 4 });
  expect(await seen(page)).toEqual(before);
  await page.mouse.click(x + width / 2, y + height / 2);
  await expectWhole(page);
});

test("a finger on the set code shows the whole code", async ({ page }) => {
  test.skip(!isPhone(page), "a finger");
  await start(page, "Near finger");
  await page.goto("/review");
  await page.getByRole("button", { name: "Your card, large" }).click();
  const { x, y, width, height } = await seen(page);
  await page.touchscreen.tap(x + width * 0.7, y + height * 0.73); // rather its beginning than its middle
  await expect(whole(page)).toHaveAccessibleName(/Show all of it$/);
  const large = await seen(page);
  expect(large.x + large.width * 0.58).toBeGreaterThanOrEqual(0);
  expect(large.x + large.width * 0.94).toBeLessThanOrEqual(page.viewportSize()!.width);
});

test("the picture of a choice is looked at and not taken; only its button takes it", async ({ page }) => {
  await start(page, "Near choice");
  await page.goto("/review");
  await page.getByRole("list", { name: "What it could be" }).getByRole("button", { name: /large$/ }).first().click();
  await expect(whole(page)).toHaveAccessibleName(/^The card in the catalog/);
  await near(page).getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("heading", { name: "Which rarity is it?" })).toBeVisible();
});

test("the scan window: both pictures open large, and it stands as before afterwards", async ({ page }) => {
  await start(page, "Near window");
  await page.goto("/scan");
  await page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem").first().click({ position: { x: 90, y: 20 } });
  const opened = page.locator(".dialog").first();
  const opener = opened.getByRole("button", { name: "Catalog picture, large" });
  await opener.click();
  await expectWhole(page);
  const { x, y, width, height } = await seen(page);
  await page.mouse.click(x + width / 2, y + height / 2);
  await expect(whole(page)).toHaveAccessibleName(/Show all of it$/);
  await page.keyboard.press("Escape");
  await expectWhole(page);
  await page.keyboard.press("Escape");
  await expect(near(page)).toHaveCount(0);
  await expect(opened.getByRole("heading", { name: "Which rarity is it?" })).toBeVisible();
  await expect(opener).toBeFocused();
});

test("a picture opened while the question still loads stays open", async ({ page }) => {
  await start(page, "Near early");
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route(/\/api\/v1\/review\/items\/[^/]+$/, async (route) => {
    await held;
    await route.continue();
  });
  await page.goto("/scan");
  await page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem").first().click({ position: { x: 90, y: 20 } });
  const opened = page.locator(".dialog").first();
  await expect(opened.getByText("Loading the choices")).toBeAttached();
  await opened.getByRole("button", { name: "Your card, large" }).click();
  await expectWhole(page);
  await near(page).evaluate((one) => { one.dataset.same = "yes"; });
  release();
  await expect(opened.getByRole("heading", { name: "Which rarity is it?", includeHidden: true })).toBeAttached();
  await expect(near(page)).toHaveAttribute("data-same", "yes");
  await page.keyboard.press("Escape");
  await expect(near(page)).toHaveCount(0);
  await expect(opened.getByRole("button", { name: "Your card, large" })).toBeFocused();
});

test("sideways on a phone the whole card fits as well, and two fingers zoom", async ({ page, browserName }) => {
  test.skip(!isPhone(page), "a phone");
  await start(page, "Near sideways");
  await page.goto("/review");
  await page.getByRole("button", { name: "Your card, large" }).click();
  await expectWhole(page);
  if (browserName === "chromium") {
    const { x, y, width, height } = await seen(page);
    const [middleX, middleY] = [x + width / 2, y + height / 2];
    const client = await page.context().newCDPSession(page);
    const touch = (type: string, apart: number) => client.send("Input.dispatchTouchEvent", { type: type as "touchStart", touchPoints: apart ? [{ x: middleX - apart, y: middleY, id: 1 }, { x: middleX + apart, y: middleY, id: 2 }] : [] });
    await touch("touchStart", 40);
    for (const apart of [60, 80, 100, 120]) await touch("touchMove", apart);
    await touch("touchEnd", 0);
    const pinched = await seen(page);
    expect(pinched.width / width).toBeGreaterThan(2.2);
    expect(pinched.width / width).toBeLessThan(3.4);
    await whole(page).tap();
  }
  await page.setViewportSize({ width: 844, height: 390 });
  await expectWhole(page);
  expect(await scrolls(page)).toEqual([]);
  const card = await seen(page);
  const choice = await boxOf(near(page).locator(".picture-choice"));
  expect(choice.x + choice.width).toBeLessThanOrEqual(card.x);
});
