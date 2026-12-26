import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { isPhone, openSignedIn, ownCollection, type TestCopy } from "../app/helpers";
import { stored } from "../storage/helpers";

// Card 1024 is "Azure Wizard 24", see collection.spec.ts.
const WIZARD: TestCopy = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", language: "EN", condition: "Near Mint", first_edition: false };
const RARE: TestCopy = { ...WIZARD, set_code: "DS23-EN024", rarity: "Rare", quantity: 3 };
const KNIGHT: TestCopy = { card_id: 1012, set_code: "DS22-DE012", rarity: "Common", language: "DE", condition: "Good", first_edition: true };

const tiles = (page: Page) => page.locator(".wall:not(.wall--measure) .tile");
const tile = (page: Page, name: string) => tiles(page).filter({ hasText: name }).first();
const summary = (page: Page) => page.locator(".card-summary");
const show = (page: Page, what: RegExp) => page.locator("main label").filter({ hasText: what }).first().click();

const choose = async (page: Page, menu: string, entry: string) => {
  await page.locator("main").getByRole("button", { name: menu, exact: true }).click();
  await page.getByRole("menu").getByText(entry, { exact: true }).click();
};

test("the summary tells about all printings of a card, or about just the one", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await stored(page, "Summary", [{ name: "Blue Binder", type: "Binder", layout_type: "binder", pages: 6, rows: 3, cols: 3 }], [
    { copy: { ...WIZARD, language: "DE", first_edition: true, quantity: 2 }, storage: "Blue Binder", position: "P3-S2" },
    { copy: RARE, storage: null },
  ] as never);
  await openSignedIn(page, "/cards");
  await show(page, /cards?$/);
  await tile(page, "Azure Wizard 24").hover();
  await expect(summary(page)).toContainText("You own 5");
  await expect(summary(page).getByText(/^\d × DS/)).toHaveText([/3 × DS23-EN024, Rare/, /2 × DS18-EN024, Common/]); // the largest first
  await expect(summary(page)).toContainText("Fictional text of card 24.");
  await page.mouse.move(2, 2);
  await expect(summary(page)).toHaveCount(0);
  await show(page, /printings?$/);
  await tile(page, "DS18-EN024").hover();
  await expect(summary(page)).toContainText("You own 2");
  await expect(summary(page)).toContainText("2 × Near Mint, German, 1st edition");
  await expect(summary(page)).toContainText("Blue Binder, Page 3");
  await expect(summary(page)).not.toContainText("DS23");
});

test("the mouse can go into the summary, scroll and mark text there; leaving both, Escape or scrolling closes it", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await page.route(/\/catalog\/[^/]+\/texts/, async (route) => {
    const answer = await route.fetch();
    const texts = (await answer.json()) as { text: (string | null)[] };
    await route.fulfill({ response: answer, json: { ...texts, text: texts.text.map((one) => one && `${one} `.repeat(80)) } });
  });
  await ownCollection(page, "Into", [WIZARD, KNIGHT]);
  await openSignedIn(page, "/cards");
  await page.setViewportSize({ width: page.viewportSize()!.width, height: 560 });
  const card = tile(page, "Azure Wizard 24");
  await card.hover();
  await expect(summary(page)).toBeVisible();
  const [of, box] = [(await card.boundingBox())!, (await summary(page).boundingBox())!];
  expect(box.x >= of.x + of.width || box.x + box.width <= of.x).toBe(true); // the card stays free
  await page.waitForTimeout(300);
  const head = (await summary(page).locator("b").first().boundingBox())!;
  await page.mouse.move(head.x + 1, head.y + 8, { steps: 12 });
  await page.waitForTimeout(800);
  await expect(summary(page)).toContainText("Azure Wizard 24");
  await page.mouse.down();
  await page.mouse.move(head.x + 90, head.y + 8, { steps: 5 });
  await page.mouse.up();
  expect(await page.evaluate(() => getSelection()!.toString())).toMatch(/^Azure/);
  await page.keyboard.press("Control"); // as in Ctrl C
  await expect(summary(page)).toBeVisible();
  const words = page.locator(".card-summary-words");
  await page.mouse.wheel(0, 60);
  await expect.poll(() => words.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
  await expect(summary(page)).toBeVisible();
  await page.mouse.move(2, 2);
  await expect(summary(page)).toHaveCount(0);

  await card.hover();
  await expect(summary(page)).toBeVisible();
  await page.waitForTimeout(300);
  await page.mouse.move(head.x + 1, head.y + 8, { steps: 12 });
  await page.mouse.down();
  await page.mouse.move(2, 2, { steps: 5 });
  await expect(summary(page)).toBeVisible(); // as long as the text is being marked
  await page.mouse.up();
  await expect(summary(page)).toHaveCount(0);

  await card.hover();
  await expect(summary(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(summary(page)).toHaveCount(0);
  await page.mouse.move(2, 2);
  await card.hover();
  await expect(summary(page)).toBeVisible();
  await page.evaluate(() => window.scrollBy(0, 200));
  await expect(summary(page)).toHaveCount(0);
  // It opens again for the card under the mouse, and never over the bar at the top.
  await expect(summary(page)).toBeVisible();
  const bar = (await page.locator(".top").boundingBox())!;
  expect((await summary(page).boundingBox())!.y).toBeGreaterThanOrEqual(bar.y + bar.height);
});

test("in a small window it is high enough to read, inside the window, and its end can be reached", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await page.route(/\/catalog\/[^/]+\/texts/, async (route) => {
    const answer = await route.fetch();
    const texts = (await answer.json()) as { text: (string | null)[] };
    await route.fulfill({ response: answer, json: { ...texts, text: texts.text.map((one) => one && `${one} `.repeat(80)) } });
  });
  await ownCollection(page, "Small window", [WIZARD]);
  await openSignedIn(page, "/cards?owned=all");
  await page.setViewportSize({ width: 460, height: 360 });
  await expect(tiles(page).first()).toBeVisible();
  const card = tiles(page).nth(2);
  await card.evaluate((one) => one.scrollIntoView({ block: "center", behavior: "instant" }));
  await card.hover();
  await expect(summary(page)).toBeVisible();
  const box = (await summary(page).boundingBox())!;
  const bar = (await page.locator(".top").boundingBox())!;
  expect(box.height).toBeGreaterThanOrEqual(270);
  expect(box.y).toBeGreaterThanOrEqual(bar.y + bar.height);
  expect(box.y + box.height).toBeLessThanOrEqual(360);
  const words = page.locator(".card-summary-words");
  await page.waitForTimeout(300);
  const at = (await words.locator("b").first().boundingBox())!;
  await page.mouse.move(at.x + 1, at.y + 8, { steps: 8 });
  await page.waitForTimeout(500); // the mouse on it keeps it
  await page.mouse.down();
  await page.mouse.move(at.x + 80, at.y + 8, { steps: 5 });
  await page.mouse.up();
  expect(await page.evaluate(() => getSelection()!.toString())).not.toBe("");
  await expect(page).toHaveURL(/\/cards\?/);
  await expect(summary(page)).toBeVisible();
  await words.evaluate((element) => { element.scrollTop = element.scrollHeight; });
  const end = (await words.locator("> :last-child").boundingBox())!;
  expect(end.y + end.height).toBeLessThanOrEqual(box.y + box.height);
});

for (const [width, height] of [[460, 360], [700, 480], [720, 700]] as const) {
  for (const view of ["pictures", "list"] as const) {
    test(`a press opens the card while its summary shows, ${view} at ${width}x${height}`, async ({ page }) => {
      test.skip(isPhone(page), "a mouse");
      await ownCollection(page, `Press ${view} ${width}`, [WIZARD]);
      await openSignedIn(page, "/cards?owned=all");
      if (view === "list") await choose(page, "What is shown", "List");
      await page.setViewportSize({ width, height });
      const cards = page.locator("#content [data-card]:not(.wall--measure *)");
      await expect(cards.nth(3)).toBeVisible();
      // By its number: the fourth one may be another when the cards are laid out for the small window.
      const number = (await cards.nth(3).getAttribute("data-card"))!;
      const code = new URLSearchParams(number.split("?")[1]).get("code")!;
      const card = page.locator(`#content [data-card="${number}"]:not(.wall--measure *)`);
      for (const part of [0.25, 0.5, 0.75]) {
        await expect(async () => { // coming back, the page still scrolls to where it was, which closes the summary
          await page.mouse.move(2, 2);
          await card.evaluate((one) => one.scrollIntoView({ block: "center", behavior: "instant" }));
          const box = (await card.boundingBox())!;
          await page.mouse.move(box.x + box.width / 2, box.y + box.height * part, { steps: 3 });
          await expect(summary(page)).toBeVisible({ timeout: 1500 });
          await page.waitForTimeout(500); // the first moment lets every press through
          await expect(summary(page)).toContainText(code, { timeout: 1 }); // not a neighbour that has moved under the mouse
        }).toPass({ timeout: 15_000 });
        await page.mouse.down();
        await page.mouse.up();
        await expect(page).toHaveURL((url) => url.href.includes(`/cards/${number}`)); // the one that the summary names
        await expect(summary(page)).toHaveCount(0);
        await page.goBack();
        await expect(card).toBeVisible();
      }
    });
  }
}

test("while selecting, a press on the summary over the card ticks it once", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  await ownCollection(page, "Press ticks", [WIZARD]);
  await openSignedIn(page, "/cards");
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Select several" }).click();
  await page.setViewportSize({ width: 460, height: 360 });
  const card = tiles(page).first();
  await expect(async () => {
    await page.mouse.move(2, 2);
    await card.evaluate((one) => one.scrollIntoView({ block: "center", behavior: "instant" }));
    const box = (await card.boundingBox())!;
    const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
    await page.mouse.move(x, y);
    await expect(summary(page)).toBeVisible({ timeout: 1500 });
    await page.waitForTimeout(400);
    expect(await page.evaluate(([left, top]) => !!document.elementFromPoint(left!, top!)?.closest(".card-summary"), [x, y])).toBe(true);
  }).toPass({ timeout: 15_000 });
  await page.mouse.down();
  await page.mouse.up();
  await expect(card.locator("input").first()).toBeChecked();
});

test("moving quickly over the cards opens nothing, resting does, then the next comes at once; the texts are asked for once", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  let asked = 0;
  page.on("request", (request) => { if (/\/catalog\/[^/]+\/texts/.test(request.url())) asked += 1; });
  await ownCollection(page, "Quick", [WIZARD, RARE, KNIGHT]);
  await openSignedIn(page, "/cards");
  await show(page, /printings?$/);
  await expect(tiles(page)).toHaveCount(3);
  await page.evaluate(() => {
    const seen = window as unknown as { opened: number };
    seen.opened = 0;
    new MutationObserver((changes) => { seen.opened += changes.flatMap(({ addedNodes }) => [...addedNodes]).filter((node) => node instanceof Element && node.matches(".card-summary")).length; }).observe(document.body, { childList: true });
  });
  const boxes = await Promise.all([0, 1, 2].map(async (at) => (await tiles(page).nth(at).boundingBox())!));
  const [first, , last] = boxes.map(({ x, width }) => x + width / 2);
  const y = boxes[0]!.y + 80;
  let isQuick = false;
  for (let round = 0; round < 10 && !isQuick; round++) {
    await page.evaluate(() => { (window as unknown as { opened: number }).opened = 0; });
    const start = Date.now();
    await page.mouse.move(first!, y);
    await page.mouse.move(last!, y, { steps: 6 });
    await page.mouse.move(2, 2);
    isQuick = Date.now() - start < 350; // a busy computer takes longer, and then the mouse did rest
    await page.waitForTimeout(600);
  }
  if (isQuick) expect(await page.evaluate(() => (window as unknown as { opened: number }).opened)).toBe(0);
  await tiles(page).nth(1).hover();
  await expect(summary(page)).toBeVisible();
  // It opens to the right; the way back to the left is free.
  await page.waitForTimeout(400);
  const code = (await tiles(page).nth(0).locator(".code > span").last().textContent())!;
  await tiles(page).nth(0).hover();
  await expect(summary(page)).toContainText(code, { timeout: isQuick ? 390 : 5000 }); // sooner than the first
  expect(asked).toBe(1);
});

test("the keyboard opens it, too, and Escape closes it", async ({ page }) => {
  test.skip(isPhone(page), "a keyboard");
  await ownCollection(page, "Keys", [WIZARD, KNIGHT]);
  await openSignedIn(page, "/cards");
  const link = tile(page, "Azure Wizard 24").getByRole("link").first();
  await expect(link).toBeVisible();
  await page.keyboard.press("Shift"); // the keyboard is in use
  await link.focus();
  await expect(summary(page)).toContainText("You own 1");
  await page.keyboard.press("Escape");
  await expect(summary(page)).toHaveCount(0);
  await expect(link).toBeFocused();
});

test("a finger opens the card as before", async ({ page }) => {
  test.skip(!isPhone(page), "a finger");
  await ownCollection(page, "Finger", [WIZARD]);
  await openSignedIn(page, "/cards");
  const link = tile(page, "Azure Wizard 24").getByRole("link").first();
  await link.dispatchEvent("pointerover", { pointerType: "touch", bubbles: true });
  await page.waitForTimeout(700);
  await expect(summary(page)).toHaveCount(0);
  await link.tap();
  await expect(page).toHaveURL(/\/cards\/1024/);
});
