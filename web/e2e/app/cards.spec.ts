import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, later, openSignedIn, ownCollection, type TestCopy } from "./helpers";

// Card 1024 is "Azure Wizard 24": DS18-EN024 Common, DS23-EN024 Rare, DS12-EN024 Super Rare.
const WIZARD: TestCopy = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", language: "EN", condition: "Near Mint", first_edition: false };
const KNIGHT: TestCopy = { card_id: 1012, set_code: "DS22-EN012", rarity: "Common", language: "DE", condition: "Good", first_edition: true };
const wall = (page: Page) => page.locator(".wall:not(.wall--measure) .tile");
const copies = (page: Page) => page.getByRole("list", { name: "My copies" });
const open = async (page: Page) => {
  await openSignedIn(page, "/cards/1024");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Azure Wizard 24");
};

test.describe("Collection", () => {
  test("shows what is owned, with marks and both numbers", async ({ page }) => {
    await ownCollection(page, "Marks", [{ ...WIZARD, quantity: 3 }, KNIGHT]);
    await openSignedIn(page, "/cards");
    await expect(wall(page)).toHaveCount(2);
    await expect(page.getByRole("list", { name: "Figures" })).toContainText("4 copies");
    await expect(page.getByRole("radio", { name: "2 printings" })).toBeChecked();
    const good = wall(page).filter({ hasText: "DS22-DE012" }).or(wall(page).filter({ hasText: "DS22-EN012" }));
    await expect(good.locator(".art .mark")).toHaveText(["GD", "1st"]);
    await expect(good).toContainText("German");
    await expectNoSidewaysScroll(page);
    await expectAccessible(page);
  });

  test("search, filter, sort and view survive a reload and going back", async ({ page }) => {
    await ownCollection(page, "Address", [WIZARD, KNIGHT]);
    await openSignedIn(page, "/cards");
    await page.getByRole("button", { name: "Language", exact: true }).click();
    await page.getByRole("dialog").getByText("German", { exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Show" }).click();
    await expect(wall(page)).toHaveCount(1);
    await page.getByRole("button", { name: /^Sort/ }).click();
    await page.getByRole("menuitemcheckbox", { name: "Name" }).click();
    await expect(page.getByRole("menu")).toHaveCount(0);
    await page.getByRole("radio", { name: "1 card", exact: true }).click({ force: true });
    await page.getByRole("searchbox", { name: "Search", exact: true }).fill("azure");
    await expect(page).toHaveURL(/q=azure/);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0); // nothing sticks out
    await page.reload();
    await expect(wall(page)).toHaveCount(1);
    await expect(page).toHaveURL(/languages=DE.*sort=name.*view=cards/);
    await wall(page).getByRole("link").click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Azure Knight 12");
    await page.goBack();
    await expect(page.getByRole("searchbox", { name: "Search", exact: true })).toHaveValue("azure");
    await page.getByRole("button", { name: "Clear language" }).click();
    await expect(wall(page)).toHaveCount(2);
  });

  test("of two quick choices both count", async ({ page }) => {
    await ownCollection(page, "Quick", [WIZARD, KNIGHT]);
    await openSignedIn(page, "/cards?languages=DE");
    await expect(wall(page)).toHaveCount(1);
    await page.getByRole("radio", { name: "1 card", exact: true }).waitFor({ state: "attached" });
    await page.evaluate(async () => {
      const cards = [...document.querySelectorAll<HTMLInputElement>("input[type=radio]")].find((one) => one.labels?.[0]?.textContent === "1 card" || one.getAttribute("aria-label") === "1 card")!;
      const clear = document.querySelector<HTMLElement>('[aria-label="Clear language"]')!;
      cards.click();
      for (let turn = 0; turn < 50; turn++) await Promise.resolve(); // the address is new, the page is not drawn yet
      clear.click();
    });
    await expect(page).toHaveURL(/view=cards/);
    await expect(page).not.toHaveURL(/languages/);
    await expect(wall(page)).toHaveCount(2);
  });

  test("a sort order counts also if the page is left at once", async ({ page }) => {
    await ownCollection(page, "Leave", [WIZARD, KNIGHT]);
    await openSignedIn(page, "/cards");
    await expect(wall(page)).toHaveCount(2);
    await page.getByRole("button", { name: /^Sort/ }).click();
    const entry = page.getByRole("menuitemcheckbox", { name: "Copies" });
    await entry.waitFor();
    await entry.evaluate((element: HTMLElement) => {
      element.click();
      document.querySelector<HTMLElement>('a[href="/decks"]')!.click();
    });
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Decks");
    await page.locator('a[href="/cards"]').filter({ visible: true }).first().click();
    await expect(page.getByRole("button", { name: "Sort: Copies" })).toBeVisible();
    await change(page, "PATCH", "/preferences", { cards: { sort: null } });
  });

  test("says why there is nothing, and leads out of it", async ({ page }) => {
    await ownCollection(page, "Empty");
    await openSignedIn(page, "/cards");
    await expect(page.getByRole("heading", { name: "No cards yet" })).toBeVisible();
    await page.getByRole("searchbox", { name: "Search", exact: true }).fill("azure wizard 24");
    await page.getByRole("button", { name: "Look in all cards" }).click();
    await expect(wall(page).first()).toContainText("Azure Wizard 24");
    await expect(wall(page).first()).toContainText("Not owned");
  });

  test("shows a change made elsewhere without reloading, and keeps the search", async ({ page }) => {
    const file = await ownCollection(page, "Live", [WIZARD]);
    await openSignedIn(page, "/cards");
    await page.getByRole("searchbox", { name: "Search", exact: true }).fill("azure");
    await expect(wall(page)).toHaveCount(1);
    await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...KNIGHT, quantity: 2 });
    await expect(wall(page)).toHaveCount(2);
    await expect(page.getByRole("searchbox", { name: "Search", exact: true })).toHaveValue("azure");
  });

  test("going back finds the same place", async ({ page }) => {
    await openSignedIn(page, "/cards");
    await wall(page).first().waitFor();
    await page.evaluate(() => window.scrollTo(0, 3000));
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(2500);
    // One that is in view: the wall first has to draw what came there, and may still hold cards of the place before.
    const inView = () => page.locator(".tile-open").evaluateAll((all) => all.find((one) => {
      const { top, bottom } = one.getBoundingClientRect();
      return top >= 0 && bottom <= window.innerHeight;
    })?.getAttribute("href"));
    await expect.poll(inView).toBeTruthy();
    const address = await inView();
    const link = page.locator(`.tile-open[href="${address}"]`).first();
    const name = await link.locator(".name").textContent();
    const before = await page.evaluate(() => window.scrollY);
    await link.evaluate((element: HTMLElement) => element.click());
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(name!);
    await page.goBack();
    await expect(page.locator(".name", { hasText: name! }).first()).toBeAttached();
    expect(Math.abs((await page.evaluate(() => window.scrollY)) - before)).toBeLessThan(5);
    await expect(link).toBeInViewport({ ratio: 1 });
  });

  for (const [when, arrives] of [["before the Undo arrived", false], ["after it was done", true]] as const) {
    test(`a connection that breaks ${when} never loses the Undo and never does it twice`, async ({ page }) => {
      const file = await ownCollection(page, `Cut ${arrives}`, [{ ...WIZARD, quantity: 2 }]);
      await openSignedIn(page, "/cards/1024");
      await copies(page).getByRole("button", { name: "One less" }).click();
      const messages = page.getByRole("region", { name: "Messages" });
      const stored = async () => ((await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { quantity: number[] } }).entries.quantity;
      await expect.poll(stored).toEqual([1]);
      let sent = 0;
      await page.route("**/api/v1/undo", async (route) => {
        if (sent++ > 0) return route.fallback();
        if (arrives) await route.fetch();
        await route.abort("connectionreset");
      });
      await page.keyboard.press("ControlOrMeta+z");
      await messages.getByRole("button", { name: "Try again" }).click();
      await expect.poll(stored).toEqual([2]);
      await expect(messages).toContainText("Undone");
      expect(sent).toBe(2);
      await expect(copies(page).getByRole("spinbutton").or(copies(page).getByRole("textbox")).first()).toHaveValue("2");
    });
  }

  test("while loading, grey shapes keep the place, but not for a fast answer", async ({ page }) => {
    await ownCollection(page, "Slow", [WIZARD]);
    const { promise: wait, resolve: answer } = later();
    await page.route("**/compact", async (route) => {
      await wait;
      await route.continue();
    });
    await openSignedIn(page, "/cards?owned=all"); // with long figures
    await expect(page.getByRole("status").filter({ hasText: "Loading your cards" })).toBeAttached();
    await page.locator(".loading").evaluate((element) => Promise.all(element.getAnimations().map((one) => one.finished)));
    const place = await page.locator(".bone--card").first().boundingBox();
    answer();
    const there = await wall(page).first().locator(".art").boundingBox();
    expect(Math.abs(there!.y - place!.y)).toBeLessThan(3);
    expect(Math.abs(there!.height - place!.height)).toBeLessThan(2);
  });

  test("a failure says so and can be tried again", async ({ page }) => {
    await ownCollection(page, "Broken", [WIZARD]);
    await page.route("**/compact", (route) => route.fulfill({ status: 500, json: { detail: "The disk is full.", code: "server_error" } }));
    await openSignedIn(page, "/cards");
    await expect(page.getByRole("heading", { name: "Your cards could not be loaded" })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText("The disk is full.")).toBeVisible();
    await page.unroute("**/compact");
    await page.getByRole("button", { name: "Try again", exact: true }).click();
    await expect(wall(page)).toHaveCount(1);
  });
});

test.describe("Card", () => {

  test("opens with the catalog picture, its facts, copies and price history", async ({ page }) => {
    await ownCollection(page, "Card", [{ ...WIZARD, storage_location: "Red Box" }, { ...WIZARD, language: "DE", set_code: "DS18-DE024" }], ["Red Box"]);
    await open(page);
    await expect(page.getByRole("img", { name: "Azure Wizard 24" })).toHaveAttribute("src", /^\/media\/cards\/1024(\?size=large)?$/);
    await expect(copies(page)).toContainText("Red Box");
    await expect(copies(page)).toContainText("No storage");
    await expect(copies(page).getByRole("listitem")).toHaveCount(2);
    await expect(page.getByRole("region", { name: /Price history/ })).toBeVisible();
    await expect(page.locator(".chart-now b")).toHaveText((await page.locator(".card-price .price-amount").textContent())!);
    await expectNoSidewaysScroll(page);
    await expectAccessible(page);
    await page.getByRole("tab", { name: "Printings 3" }).click();
    await page.getByRole("button", { name: /^DS23-EN024/ }).click();
    await expect(page).toHaveURL(/code=DS23-EN024/);
    await expect(page.locator(".card-price")).toContainText("DS23-EN024");
    await page.getByRole("tab", { name: "Card text" }).click();
    await expect(page.getByText("Fictional text of card 24.")).toBeVisible();
  });

  test("several quick presses are one change", async ({ page }) => {
    await ownCollection(page, "Quick", [WIZARD]);
    await open(page);
    const sent: unknown[] = [];
    page.on("request", (request) => request.method() === "PATCH" && request.url().endsWith("entries?response=summary") && sent.push(request.postDataJSON()));
    const more = copies(page).getByRole("button", { name: "One more" });
    // In the page itself: on a busy machine three clicks from here can be further apart than the page waits.
    await more.evaluate(async (button: HTMLElement) => {
      for (let press = 0; press < 3; press += 1) {
        button.click();
        await new Promise(requestAnimationFrame);
      }
    });
    await expect(page.getByRole("tab", { name: "My copies 4" })).toBeVisible();
    expect(sent).toMatchObject([{ entry: { expected_quantity: 1 }, changes: { quantity: 4 } }]);
  });

  test("beside a changed number stands Undo: back to before the first press", async ({ page }) => {
    await ownCollection(page, "Back", [WIZARD]);
    await open(page);
    const row = copies(page).getByRole("listitem");
    const height = (await row.boundingBox())!.height;
    await row.getByRole("button", { name: "One more" }).click();
    await expect(page.getByRole("tab", { name: "My copies 2" })).toBeVisible(); // saved
    await row.getByRole("button", { name: "One more" }).click();
    await expect(page.getByRole("tab", { name: "My copies 3" })).toBeVisible();
    expect((await row.boundingBox())!.height).toBe(height);
    await row.getByRole("button", { name: "Undo" }).click();
    await expect(page.getByRole("tab", { name: "My copies 1" })).toBeVisible();
    await expect(row.getByRole("button", { name: "Undo" })).toHaveCount(0);
    await expect(row.getByRole("button", { name: "One more" })).toBeFocused();
  });

  test("after a refusal the Undo of before is back, and the next press is a step of its own", async ({ page }) => {
    await ownCollection(page, "Refused", [WIZARD]);
    await open(page);
    const row = copies(page).getByRole("listitem").first();
    const more = row.getByRole("button", { name: "One more" });
    await more.click();
    await expect(page.getByRole("tab", { name: "My copies 2" })).toBeVisible();
    await page.route("**/entries?response=summary", (route) => route.fulfill({ status: 422, json: { detail: "Not now.", code: "invalid" } }), { times: 1 });
    await more.click();
    await expect(page.getByText("Not saved. Not now.")).toBeVisible();
    await expect(row.getByRole("textbox")).toHaveValue("2");
    await expect(row.getByRole("button", { name: "Undo" })).toBeVisible();
    await more.click();
    await expect(page.getByRole("tab", { name: "My copies 3" })).toBeVisible();
    await row.getByRole("button", { name: "Undo" }).click();
    await expect(page.getByRole("tab", { name: "My copies 2" })).toBeVisible();
  });

  test("a lost answer is saved once", async ({ page }) => {
    const file = await ownCollection(page, "Lost", [WIZARD]);
    await open(page);
    let lose = true;
    await page.route("**/entries?response=summary", async (route) => {
      if (!lose) return route.continue();
      lose = false;
      await route.fetch();
      await route.abort("connectionreset");
    });
    await copies(page).getByRole("button", { name: "One more" }).click();
    await expect(page.getByText("Trying again is safe")).toBeVisible();
    await expect(copies(page).getByRole("textbox")).toBeDisabled();
    await page.getByRole("button", { name: "Try again", exact: true }).click();
    await expect(page.getByText("Trying again is safe")).toHaveCount(0);
    await expect(copies(page).getByRole("textbox")).toHaveValue("2");
    const stored = await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json() as { entries: { quantity: number[] } };
    expect(stored.entries.quantity).toEqual([2]);
  });

  test("somebody else was faster: nothing is overwritten, and the page shows the number of now", async ({ page }) => {
    const file = await ownCollection(page, "Conflict", [WIZARD]);
    await open(page);
    let first = true;
    await page.route("**/entries?response=summary", async (route) => {
      if (first) await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...WIZARD, quantity: 5 });
      first = false;
      await route.continue();
    });
    await copies(page).getByRole("button", { name: "One more" }).click();
    await expect(page.getByText("Not saved. Now 6 copies. Try again.")).toBeVisible();
    await expect(copies(page).getByRole("textbox")).toHaveValue("6");
    await page.getByRole("button", { name: "OK", exact: true }).click();
    await copies(page).getByRole("button", { name: "One more" }).click();
    await expect(page.getByRole("tab", { name: "My copies 7" })).toBeVisible();
  });

  test("leaving at once still saves", async ({ page }) => {
    await ownCollection(page, "Leave", [WIZARD]);
    await openSignedIn(page, "/cards");
    await wall(page).getByRole("link").click();
    await copies(page).getByRole("button", { name: "One more" }).click();
    await page.goBack();
    await expect(wall(page).locator(".count")).toContainText("2");
  });

  test("a number that was typed is saved when the app is closed", async ({ page, context }) => {
    const file = await ownCollection(page, "Closed", [WIZARD]);
    await openSignedIn(page, "/cards");
    await wall(page).getByRole("link").click();
    await copies(page).getByRole("textbox").fill("9");
    const other = await context.newPage();
    await page.goto("about:blank");
    await expect.poll(async () => (await (await other.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()).entries.quantity).toEqual([9]);
  });

  test("adds a German copy, removes it, and takes that back", async ({ page }) => {
    await ownCollection(page, "Add", [], ["Red Box"]);
    await open(page);
    await page.getByRole("button", { name: "Add copy" }).click();
    const form = page.getByRole("dialog", { name: "Add copy" });
    // Nobody chose a printing, so none is filled in, and Add says what is missing.
    const which = form.getByLabel("Printing");
    await form.getByRole("button", { name: "Add", exact: true }).click();
    await expect(which).toBeFocused();
    await expect(form).toContainText("Choose the printing you have");
    await which.selectOption({ index: 1 });
    await expect(form).not.toContainText("Choose the printing you have");
    await form.getByLabel("Language").selectOption("German");
    await form.getByLabel("Storage").selectOption("Red Box");
    await expectAccessible(page, "[role=dialog]");
    await form.getByRole("button", { name: "Add", exact: true }).click();
    await expect(form).toHaveCount(0);
    await page.getByRole("tab", { name: "My copies 1" }).click();
    const row = copies(page).getByRole("listitem");
    await expect(row).toContainText("-DE024");
    await expect(row).toContainText("Red Box");
    await row.getByRole("button", { name: "One less" }).click();
    await expect(page.getByText(/^You have no copy of this card( here)?\.$/)).toBeVisible();
    await page.getByRole("region", { name: "Messages" }).getByRole("dialog", { name: /^(?!Undone).*DE024 removed/ }).getByRole("button", { name: "Undo" }).click();
    await expect(copies(page).getByRole("listitem")).toContainText("Red Box");
    // The same with the keyboard.
    await row.getByRole("button", { name: "One less" }).click();
    await expect(page.getByText(/^You have no copy of this card( here)?\.$/)).toBeVisible();
    await expect(page.getByRole("dialog", { name: /^(?!Undone).*DE024 removed/ })).toBeVisible();
    await page.keyboard.press("ControlOrMeta+z");
    await expect(copies(page).getByRole("listitem")).toContainText("Red Box");
  });

  test("without a connection, a copy that may be saved already keeps its note", async ({ page, context }) => {
    const file = await ownCollection(page, "Open try", [WIZARD]);
    await open(page);
    await page.getByRole("button", { name: "Add copy" }).click();
    const form = page.getByRole("dialog", { name: "Add copy" });
    const add = form.getByRole("button", { name: "Add", exact: true });
    await form.getByLabel("Printing").selectOption({ index: 1 });
    await page.route("**/cards?response=summary", async (route) => {
      await route.fetch();
      await route.abort("connectionreset");
    }, { times: 1 });
    await add.click();
    await expect(form.getByText("Trying again is safe")).toBeVisible();
    await expect(page.getByText("Connection lost, trying again")).toBeHidden(); // that one answer was lost, the server is there
    // The bar comes with the first request that fails. Nothing is sent any more once the page's own question to the
    // server has failed too.
    const unanswered = page.waitForEvent("requestfailed", (request) => request.url().endsWith("/api/v1/session"));
    await context.setOffline(true);
    await expect(page.getByText("Connection lost, trying again")).toBeVisible();
    await unanswered;
    await form.getByRole("button", { name: "One more" }).click();
    await add.click();
    const notSent = page.locator(".toast").filter({ hasText: "No connection. This was not sent." });
    await expect(notSent).toBeVisible();
    await add.click();
    await expect(notSent).toHaveCount(1); // however often somebody presses
    await expect(form.getByText("Trying again is safe")).toBeVisible();
    await expect(page.getByText("Nothing was changed")).toHaveCount(0);
    await context.setOffline(false);
    await expect(page.getByText("Connection lost, trying again")).toBeHidden({ timeout: 15_000 });
    await form.getByRole("button", { name: "Try again" }).click();
    await expect(form).toHaveCount(0);
    const stored = await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json() as { entries: { quantity: number[] } };
    expect(stored.entries.quantity.reduce((sum, one) => sum + one)).toBe(2);
  });

  test("Add copy takes over a printing only if somebody chose it", async ({ page }) => {
    await ownCollection(page, "Chosen", [WIZARD]);
    await openSignedIn(page, "/cards?view=cards");
    const chosen = async () => {
      await page.getByRole("button", { name: "Add copy" }).click();
      const value = await page.getByRole("dialog", { name: "Add copy" }).getByLabel("Printing").evaluate((field: HTMLSelectElement) => field.selectedOptions[0]!.text);
      await page.getByRole("button", { name: "Cancel" }).click();
      return value;
    };
    await wall(page).getByRole("link").click();
    expect(await chosen()).toBe("Choose a printing");
    await page.getByRole("tab", { name: "Printings 3" }).click();
    await page.getByRole("list", { name: "Printings" }).getByRole("button", { name: /DS18-EN024/ }).first().click();
    expect(await chosen()).toContain("DS18-EN024");
    await page.goto("/cards?view=printings");
    await wall(page).getByRole("link").click();
    expect(await chosen()).toContain("DS18-EN024");
  });

  test("two of the same share one message and one Undo, by keyboard and from the menu too", async ({ page }) => {
    await ownCollection(page, "Joined", [WIZARD]);
    await page.clock.install();
    await openSignedIn(page, "/cards?view=printings");
    await wall(page).getByRole("link").click();
    const add = async () => {
      await page.getByRole("button", { name: "Add copy" }).click();
      const form = page.getByRole("dialog", { name: "Add copy" });
      await form.getByLabel("Condition").selectOption("Good");
      await form.getByRole("button", { name: "Add", exact: true }).click();
      await expect(form).toHaveCount(0);
    };
    await add();
    await expect(page.locator(".toast")).toContainText("1 copy added");
    await add();
    await expect(page.locator(".toast")).toHaveCount(1);
    await expect(page.locator(".toast")).toContainText("2 copies added");
    await expect(page.locator('[data-messages="status"]')).toContainText("2 copies added. Undo is under More.");
    const button = page.getByRole("button", { name: "Add copy" });
    // The message stays 8 seconds; how slow this machine is must not matter.
    await page.clock.pauseAt(await page.evaluate(() => Date.now() + 100));
    await button.focus();
    await page.keyboard.press("F6");
    await expect(page.locator(".toast").getByRole("button", { name: "Undo" })).toBeFocused();
    await page.keyboard.press("F6");
    await expect(button).toBeFocused();
    await page.keyboard.press("F6");
    await expect(page.locator(".toast").getByRole("button", { name: "Undo" })).toBeFocused();
    await page.keyboard.press("Enter");
    await page.clock.resume();
    await expect(page.getByRole("tab", { name: "My copies 1" })).toBeVisible({ timeout: 15_000 });
    await expect(page.locator(".toast", { hasText: "Undone" })).toBeVisible();

    await add();
    await expect(page.getByRole("tab", { name: "My copies 2" })).toBeVisible();
    await page.locator(".toast", { hasText: /^1 copy added/ }).getByRole("button", { name: "Close message" }).click();
    const menu = page.locator("#content").getByRole("button", { name: "More", exact: true });
    await menu.click();
    await page.getByRole("menuitem", { name: "Undo last" }).click();
    await expect(page.getByRole("tab", { name: "My copies 1" })).toBeVisible();
    await menu.click();
    await expect(page.getByRole("menuitem", { name: "Undo last" })).toBeDisabled();
  });

  test("an unknown card says so", async ({ page }) => {
    await openSignedIn(page, "/cards/999999");
    await expect(page.getByRole("heading", { name: "Card not found" })).toBeVisible();
  });
});
