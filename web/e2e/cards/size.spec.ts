import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { isPhone, openSignedIn, ownCollection, type TestCopy } from "../app/helpers";

// Card 1024 is "Azure Wizard 24", see collection.spec.ts.
const WIZARD: TestCopy = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", language: "EN", condition: "Near Mint", first_edition: false };
const art = (page: Page) => page.locator(".wall:not(.wall--measure) .tile .art").first();
const widthOf = async (page: Page) => (await art(page).boundingBox())!.width;

const storedSize = (page: Page) => page.evaluate(async () => ((await (await fetch("/api/v1/preferences")).json()) as { choices?: Record<string, unknown> }).choices?.["wall.pictures"]);

test("the pictures are large, and the small ones are a choice that stays", async ({ page }) => {
  await ownCollection(page, "Size", [WIZARD]);
  await openSignedIn(page, "/cards");
  await expect(art(page)).toBeVisible();
  const large = await widthOf(page);
  if (page.viewportSize()!.width === 1440) expect(large).toBeGreaterThan(190);
  await page.locator("main").getByRole("button", { name: "What is shown", exact: true }).click();
  await expect(page.getByRole("menu").getByText("List", { exact: true })).toBeVisible();
  if (isPhone(page)) return expect(page.getByRole("menu").getByText("Small pictures")).toHaveCount(0); // three in a row either way
  await page.getByRole("menu").getByText("Small pictures").click();
  await expect.poll(() => widthOf(page)).toBeLessThan(large - 20);
  // The stand-in for the choices does not get what a page sends while it is left, so this waits; the next test is about that.
  await expect.poll(() => storedSize(page)).toBe("small");
  await page.reload();
  await expect(art(page)).toBeVisible();
  expect(await widthOf(page)).toBeLessThan(large - 20);
});

test("a choice that waits for the one before it is sent when the page is left", async ({ page }) => {
  test.skip(isPhone(page), "there is one size of pictures there");
  await ownCollection(page, "Left", [WIZARD]);
  const sent: string[] = [];
  await page.route("**/api/v1/preferences", (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    sent.push(route.request().postData()!);
    if (sent.length > 1) return route.fallback();
    return undefined; // the first one gets no answer: a slow line
  });
  await openSignedIn(page, "/cards");
  await page.locator("main").getByRole("button", { name: "What is shown", exact: true }).click();
  await page.getByRole("menu").getByText("Small pictures").click();
  await expect.poll(() => sent.length).toBe(1);
  expect(sent[0]).not.toContain("wall.pictures");
  await page.evaluate(() => dispatchEvent(new PageTransitionEvent("pagehide")));
  await expect.poll(() => sent.at(-1)).toContain('"wall.pictures":"small"');
});

test.describe("on a screen with twice the points", () => {
  test.use({ deviceScaleFactor: 2 });
  test("a picture that stays in view becomes sharp; one without a large file stays as it is", async ({ page }) => {
    test.skip(isPhone(page), "the pictures are small there");
    const asked: string[] = [];
    await page.route("**/media/cards/*?size=large", async (route) => {
      asked.push(route.request().url());
      if (route.request().url().includes("/1024?")) return route.fulfill({ response: await route.fetch({ url: route.request().url().split("?")[0]! }) });
      return route.fulfill({ status: 404 });
    });
    await ownCollection(page, "Sharp", [WIZARD, { ...WIZARD, card_id: 1012, set_code: "DS22-EN012" }]);
    await openSignedIn(page, "/cards");
    const picture = (name: string) => page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: name }).locator(".art img");
    await expect(picture("Azure Wizard 24")).toHaveAttribute("src", "/media/cards/1024"); // at once
    await expect(picture("Azure Wizard 24")).toHaveAttribute("src", "/media/cards/1024?size=large");
    await expect.poll(() => asked.length).toBe(2);
    await expect(page.locator('.tile img[src="/media/cards/1012"]')).toBeVisible();
  });
});

test("a tile that stands for a card has its flags beside the price, right under the name", async ({ page }) => {
  await ownCollection(page, "Flags", [...["EN", "DE", "FR", "IT", "ES"].map((language) => ({ ...WIZARD, language })), { ...WIZARD, card_id: 1012, set_code: "DS22-EN012" }]);
  await openSignedIn(page, "/cards");
  await page.locator("main label").filter({ hasText: /cards?$/ }).first().click();
  const tile = page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "Azure Wizard 24" });
  await expect(tile.locator(".code")).toHaveCount(0);
  await expect(tile.locator(".flag").filter({ visible: true })).toHaveCount(isPhone(page) ? 1 : 3);
  await expect(tile.getByText(isPhone(page) ? "+4" : "+2", { exact: true }).filter({ visible: true })).toBeVisible();
  await expect(tile.locator(".price-amount")).toBeVisible();
  // All at once: the page may still move while it loads.
  const { name, flag, price, all } = await tile.evaluate((element) => {
    const box = (what: string) => {
      const { top, bottom, height } = [...element.querySelectorAll(what)].find((one) => one.getClientRects().length > 0)!.getBoundingClientRect();
      return { top, bottom, middle: top + height / 2 };
    };
    return { name: box(".name"), flag: box(".flag"), price: box(".price"), all: element.getBoundingClientRect().bottom };
  });
  expect(Math.abs(flag.middle - price.middle)).toBeLessThan(4);
  expect(price.top - name.bottom).toBeLessThan(12);
  expect(all - price.bottom).toBeLessThan(isPhone(page) ? 32 : 6); // on a phone the number of scans has the next line
  // A long price, or a wider font: it stays in the tile and in this line.
  await page.evaluate((spacing) => {
    const wide = new CSSStyleSheet();
    wide.replaceSync(`.price-amount { letter-spacing: ${spacing}px; }`);
    document.adoptedStyleSheets.push(wide);
  }, isPhone(page) ? 5 : 12);
  const long = await tile.evaluate((element) => {
    const [amount, first] = [element.querySelector(".price-amount")!.getBoundingClientRect(), [...element.querySelectorAll(".flag")].find((one) => one.getClientRects().length > 0)!.getBoundingClientRect()];
    return { over: amount.right - element.getBoundingClientRect().right, apart: Math.abs(amount.top + amount.height / 2 - first.top - first.height / 2), between: amount.left - first.right };
  });
  expect(long.over).toBeLessThan(1);
  expect(long.apart).toBeLessThan(4);
  expect(long.between).toBeGreaterThan(0);
});
