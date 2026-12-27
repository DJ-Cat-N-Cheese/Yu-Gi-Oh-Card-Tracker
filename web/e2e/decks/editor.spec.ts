import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later } from "../app/helpers";
import { choose, openDeck, savedDeck, shot } from "./decks";

const area = (page: Page, name: "Main Deck" | "Extra Deck" | "Side Deck") => page.getByRole("list", { name, exact: true });
const card = (page: Page, number: number, where: Parameters<typeof area>[1] = "Main Deck") => area(page, where).getByRole("button", { name: new RegExp(` ${number}, \\d+ cop`) });
const saved = (page: Page) => expect(page.getByText("Saved", { exact: true })).toBeVisible();

test("shows the deck and passes the checks", async ({ page }) => {
  await openDeck(page, "Lantern");
  await expect(page.getByText("2 of 41").filter({ visible: true })).toBeVisible();
  if (isPhone(page)) {
    await shot(page, "editor-first");
    await page.getByRole("button", { name: /2 of 41 yours/ }).click();
  }
  await expect(page.getByText("Worth", { exact: true })).toBeVisible();
  await expect(card(page, 3)).toBeVisible();
  await expect(card(page, 3)).toHaveAccessibleName(/2 missing/);
  await expect(card(page, 2)).not.toHaveAccessibleName(/missing/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "editor", true);
  await card(page, 3).click();
  await expect(page.getByRole("dialog")).toContainText("You have no copy of this card");
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "editor-card");
});

test("cards are added, counted, moved and saved; Undo takes a step back", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1003, 1004]);
  const inWindow = page.viewportSize()!.width < 1100;
  if (inWindow) await page.getByRole("button", { name: "Add cards" }).click();
  await page.getByRole("searchbox", { name: "Find a card" }).or(page.getByLabel("Find a card")).first().fill("Knight 13");
  await page.getByRole("button", { name: "Look in all cards" }).click();
  await page.getByRole("button", { name: /^Add .*Knight 13$/ }).click();
  await shot(page, "editor-add");
  await page.getByLabel("Find a card").press("Enter");
  if (inWindow) await page.getByRole("dialog").getByRole("button", { name: "Done" }).click();
  await expect(card(page, 13)).toHaveAccessibleName(/2 copies/);
  await saved(page);
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1002, 1003, 1004, 1013, 1013]);

  await card(page, 13).click();
  await page.getByRole("dialog").getByRole("button", { name: "To Side Deck" }).click();
  await page.keyboard.press("Escape");
  await expect(card(page, 13, "Side Deck")).toBeVisible();
  await expect(card(page, 13)).toHaveAccessibleName(/1 copy/);
  await page.getByRole("button", { name: "Undo", exact: true }).first().click();
  await expect(card(page, 13, "Side Deck")).toHaveCount(0);
  await saved(page);
  expect(await savedDeck(page, folder, "Lantern")).toEqual({ main: [1002, 1003, 1004, 1013, 1013], extra: [], side: [1005] });
});

test("the move button stays under the finger when the card text arrives", async ({ page }) => {
  const text = later();
  await page.route("**/api/v1/app/catalog/*/texts?*", async (route) => {
    await text.promise;
    await route.continue();
  });
  const folder = await openDeck(page, "Lantern", [1013, 1013]);
  await card(page, 13).click();
  const window = page.getByRole("dialog");
  const move = window.getByRole("button", { name: "To Side Deck" });
  await move.click({ trial: true });
  await page.evaluate(() => document.fonts.ready);
  // The dialog opens and the trial press briefly scales the button itself. Measure only the text change.
  await move.evaluate((button) => Promise.all([...button.getAnimations(), ...button.closest("[role=dialog]")!.getAnimations()]
    .filter((one) => one.effect?.getComputedTiming().endTime !== Infinity)
    .map((one) => one.finished.catch(() => undefined))));
  const before = (await move.boundingBox())!;
  text.resolve();
  await expect(window.getByText("Fictional text of card 13.")).toBeVisible();
  const after = await move.boundingBox();
  const x = before.x + before.width / 2;
  const y = before.y + before.height / 2;
  if (isPhone(page)) await page.touchscreen.tap(x, y);
  else await page.mouse.click(x, y);
  await page.keyboard.press("Escape");
  expect(after).toEqual(before);
  await expect(card(page, 13, "Side Deck")).toBeVisible();
  await saved(page);
  expect(await savedDeck(page, folder, "Lantern")).toEqual({ main: [1013], extra: [], side: [1005, 1013] });
});

test("with the keyboard: plus and minus change the copies", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1003]);
  await card(page, 3).focus();
  await page.keyboard.press("+");
  await expect(card(page, 3)).toHaveAccessibleName(/2 copies/);
  await page.keyboard.press("-");
  await page.keyboard.press("-");
  await expect(card(page, 3)).toHaveCount(0);
  await saved(page);
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1002]);
});

test("Move: tap the card, then the place", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1003, 1004]);
  await page.locator(".page-head").getByRole("button", { name: "More" }).click();
  await page.getByRole("menuitem", { name: "Move cards" }).click();
  await card(page, 4).click();
  await card(page, 2).click();
  await saved(page);
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1004, 1002, 1003]);
  await card(page, 3).click();
  await page.getByRole("region", { name: "Side Deck" }).getByRole("button", { name: "Put it here" }).click();
  await saved(page);
  expect(await savedDeck(page, folder, "Lantern")).toEqual({ main: [1004, 1002], extra: [], side: [1005, 1003] });
  await page.keyboard.press("Escape");
  await expect(page.getByText("Tap the card you want to move")).toHaveCount(0);
});

test("as a list: plus and minus, a swipe to the left takes the card out, Undo brings it back", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002, 1002, 1003, 1003, 1003]);
  await choose(page.getByRole("radio", { name: "List" }));
  await expect(area(page, "Main Deck").getByRole("button", { name: /^One .* 2 less$/ })).toBeVisible();
  await area(page, "Main Deck").getByRole("button", { name: /^One .* 2 less$/ }).click();
  await expect(card(page, 2)).toHaveAccessibleName(/1 copy/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "editor-lines");
  const swipe = async (by: number) => {
    const row = (await card(page, 3).boundingBox())!;
    const y = row.y + row.height / 2;
    await card(page, 3).evaluate((element, [x, top, moved]) => {
      const send = (type: string, to: number) => element.dispatchEvent(new PointerEvent(type, { bubbles: true, isPrimary: true, pointerId: 1, pointerType: "touch", clientX: to, clientY: top! }));
      HTMLElement.prototype.setPointerCapture = () => undefined; // only a real finger can be captured
      send("pointerdown", x!);
      for (let step = 1; step <= 5; step++) send("pointermove", x! - (moved! * step) / 5);
      send("pointerup", x! - moved!);
    }, [row.x + row.width - 5, y, by]);
  };
  await swipe(60);
  await expect(card(page, 3)).toHaveAccessibleName(/3 copies/);
  await swipe(((await area(page, "Main Deck").boundingBox())!.width) * 0.45);
  await expect(card(page, 3)).toHaveCount(0);
  await saved(page);
  expect((await savedDeck(page, folder, "Lantern")).main).toEqual([1002]);
  await page.getByRole("button", { name: "Undo", exact: true }).last().click();
  await expect(card(page, 3)).toHaveAccessibleName(/3 copies/);
  await expect(page).toHaveURL(/look=list/);
});

test("taking a copy out leaves the other cards where they are, although the deck is too small then", async ({ page }) => {
  await openDeck(page, "Lantern", undefined, "?look=list"); // 40 cards, as many as it needs
  const board = area(page, "Main Deck");
  const less = board.getByRole("button", { name: /^One Silent Dragon 2 less$/ });
  await expect(less).toBeAttached();
  await expect(page.getByRole("button", { name: "Change where cards are counted" }).or(page.locator(".decks-brief")).first()).toBeAttached();
  const places = () => board.evaluate((element) => element.getBoundingClientRect().top + window.scrollY);
  const before = await places();
  await less.evaluate((element: HTMLElement) => element.click());
  await expect(page.getByRole("list", { name: "Problems" })).toContainText("39");
  expect(await places()).toBe(before);
});

test("a filter takes several values", async ({ page }) => {
  await openDeck(page, "Lantern", [1002]);
  if (page.viewportSize()!.width < 1100) await page.getByRole("button", { name: "Add cards" }).click();
  await page.getByRole("button", { name: "Owned", exact: true }).click();
  await page.getByRole("button", { name: "Filters", exact: true }).click();
  const filters = page.getByRole("dialog", { name: "Filters" });
  const chosen = filters.getByRole("group", { name: /chosen/ }).getByRole("button");
  for (const [index, kind] of ["Spell", "Trap"].entries()) {
    await filters.getByRole("combobox").first().click();
    await page.getByRole("option", { name: kind, exact: true }).first().click();
    await expect(chosen).toHaveCount(index + 1); // the list is drawn again after each choice: the next one waits for it
  }
  await expect(chosen).toHaveCount(2);
  const both = Number((await filters.getByRole("button", { name: /^Show / }).innerText()).replace(/\D/g, ""));
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "editor-filters");
  await filters.getByRole("button", { name: /Remove .*Trap/ }).click();
  await expect(filters.getByRole("group", { name: /chosen/ }).getByRole("button")).toHaveCount(1);
  expect(Number((await filters.getByRole("button", { name: /^Show / }).innerText()).replace(/\D/g, ""))).toBeLessThan(both);
});

test("drags a card to another area, and out of the deck", async ({ page }) => {
  test.skip(isPhone(page), "with the mouse");
  // The moment that a slow device hits: the picture has just flown back to where the card came from, and lies over the next one.
  await page.addInitScript(() => {
    const animate = Element.prototype.animate;
    Element.prototype.animate = function (frames, options) {
      return Array.isArray(frames) && typeof options === "object" ? animate.call(this, [frames.at(-1)!, frames.at(-1)!], { ...options, duration: 2_000 }) : animate.call(this, frames, options);
    };
  });
  const folder = await openDeck(page, "Lantern", [1002, 1003, 1003]);
  await card(page, 3).scrollIntoViewIfNeeded();
  const drag = async (to: { x: number; y: number }) => {
    const from = (await card(page, 3).boundingBox())!;
    await page.mouse.move(from.x + 30, from.y + 30);
    await page.mouse.down();
    await page.mouse.move(from.x + 50, from.y + 50, { steps: 3 });
    await page.mouse.move(to.x, to.y, { steps: 8 });
    await page.mouse.up();
  };
  const side = (await area(page, "Side Deck").boundingBox())!;
  await drag({ x: side.x + side.width - 20, y: side.y + 40 });
  await expect(card(page, 3, "Side Deck")).toBeVisible();
  const main = (await area(page, "Main Deck").boundingBox())!;
  await drag({ x: main.x + main.width - 40, y: 20 });
  await expect(card(page, 3)).toHaveCount(0);
  await saved(page);
  expect(await savedDeck(page, folder, "Lantern")).toEqual({ main: [1002], extra: [], side: [1005, 1003] });
});

test("not saved: the page goes back to what the server has and says why", async ({ page }) => {
  await openDeck(page, "Lantern", [1002, 1003]);
  await page.route("**/api/v1/decks/Lantern.ydk?**", (route) => (route.request().method() === "PUT" ? route.fulfill({ status: 400, json: { detail: "The disk is full" } }) : route.continue()));
  await card(page, 3).focus();
  await page.keyboard.press("+");
  await expect(page.getByText(/The disk is full/)).toBeVisible();
  await expect(card(page, 3)).toHaveAccessibleName(/1 copy/);
});

test("the deck stays on the page when loading it again fails", async ({ page }) => {
  await openDeck(page, "Lantern", [1002, 1003]);
  await expect(card(page, 3)).toBeVisible(); // it was loaded once
  let failed = 0;
  await page.route("**/api/v1/decks/Lantern.ydk?**", (route) => {
    if (route.request().method() !== "GET") return route.continue();
    failed++;
    return route.fulfill({ status: 500, json: { detail: "broken" } });
  });
  await change(page, "PATCH", "/decks/Lantern.ydk/metadata?folder=" + encodeURIComponent(decodeURIComponent(page.url().split("/").at(-2)!)), { notes: "from elsewhere" });
  await expect.poll(() => failed, { timeout: 20_000 }).toBeGreaterThan(0);
  await expect(card(page, 3)).toBeVisible();
});

test("on a phone the list stays where it is, however long the automatic sentence is", async ({ page }) => {
  test.skip(!isPhone(page));
  let sentence = "Mostly Dragons.";
  await page.route("**/api/v1/decks/summary*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), automatic_text: sentence } });
  });
  await openDeck(page, "Lantern", [1002, 1003, 1004]);
  await page.locator(".decks-brief").click();
  const text = page.locator(".decks-automatic");
  await expect(text).toContainText(sentence);
  const top = async () => (await area(page, "Main Deck").boundingBox())!.y + (await page.evaluate(() => scrollY));
  const before = await top();
  sentence = "Mostly Dragon monsters, 9 of 17 with an effect.";
  await card(page, 3).focus();
  await page.keyboard.press("+");
  await expect(text).toContainText(sentence);
  expect(await text.evaluate((one) => { const all = document.createRange(); all.selectNodeContents(one); return new Set([...all.getClientRects()].map(({ bottom }) => Math.round(bottom / 10))).size; })).toBeGreaterThan(1);
  expect(await top()).toBe(before);
});

test("a ban list is chosen for the deck and kept", async ({ page }) => {
  await openDeck(page, "Lantern");
  const own = `House ${test.info().project.name}`;
  await change(page, "PUT", `/banlists/${encodeURIComponent(own)}`, { cards: { 1003: "Forbidden", 1004: "Limited" }, type: "classical" });
  if (isPhone(page)) await page.locator(".decks-brief").click();
  await page.getByRole("button", { name: "Change the ban list" }).click();
  await page.getByRole("dialog").getByText(own).click();
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "editor-list");
  await page.getByRole("dialog").getByRole("button", { name: "Use this list" }).click();
  await expect(page.getByRole("list", { name: "Problems" })).toContainText("is forbidden");
  await expect(card(page, 4)).toHaveAccessibleName(/Limited to 1/);
  await page.reload();
  if (isPhone(page)) await page.locator(".decks-brief").click();
  await expect(page.getByRole("list", { name: "Problems" })).toContainText("2 copies, 1 allowed");
});

test("rename keeps the deck open under its new name", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002]);
  await page.locator(".page-head").getByRole("button", { name: "More" }).click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  await page.getByRole("dialog").getByLabel("Name").fill("Harbour");
  await page.getByRole("dialog").getByRole("button", { name: "Rename" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Harbour" })).toBeVisible();
  await expect(page).toHaveURL(/\/Harbour$/);
  await card(page, 2).focus();
  await page.keyboard.press("+");
  await saved(page);
  expect((await savedDeck(page, folder, "Harbour")).main).toEqual([1002, 1002]);
  expect((await page.request.get(`/api/v1/decks/Lantern.ydk?folder=${encodeURIComponent(folder)}`)).status()).toBe(404);
});

test("test hand: draw, draw one, mulligan, new hand", async ({ page }) => {
  // The demo catalog has none: these ten are hand traps, half of the deck.
  await page.route("**/api/v1/decks/summary*", async (route) => {
    const answer = await route.fetch();
    const cards = Array.from({ length: 10 }, (_, at) => ({ card_id: 1001 + at, name: `Card ${1001 + at}`, copies: 2 }));
    await route.fulfill({ response: answer, json: { ...(await answer.json() as object), hand_traps: { copies: 20, cards }, opening_hand: { cards: 5, monster: 0.9, spell_or_trap: 0.9, hand_trap: 0.9764 } } });
  });
  await openDeck(page, "Lantern", undefined, "?tab=hand");
  await page.getByRole("button", { name: "Draw a hand" }).click();
  const hand = page.getByRole("list", { name: "Hand" }).getByRole("listitem");
  await expect(hand).toHaveCount(5);
  const drawn = page.getByRole("group", { name: "This hand" });
  const agrees = async () => {
    const kinds = await hand.locator("small").allTextContents();
    const traps = kinds.filter((kind) => kind.endsWith(", hand trap")).length;
    await expect(drawn).toContainText(`${traps} hand trap`);
    for (const kind of ["monster", "spell", "trap"]) await expect(drawn).toContainText(`${kinds.filter((one) => one.split(",")[0] === kind).length} ${kind}`);
    const counts = [.../(\d+) monsters?(\d+) spells?(\d+) traps?/.exec((await drawn.textContent())!)!].slice(1).map(Number);
    expect(counts.reduce((sum, count) => sum + count, 0)).toBe(kinds.length);
  };
  await agrees();
  const place = async () => (await drawn.boundingBox())!;
  await page.getByRole("button", { name: "Draw one" }).click();
  await expect(hand).toHaveCount(6);
  await agrees();
  const before = await place();
  await page.getByRole("button", { name: "Mulligan" }).click();
  await agrees();
  expect(await place()).toMatchObject({ y: before.y, height: before.height });
  await page.getByRole("button", { name: "New hand" }).click();
  await expect(hand).toHaveCount(5);
  await page.getByRole("button", { name: "Draw one" }).click();
  await expect(hand).toHaveCount(6);
  await expect(page.getByText("6 of 40 drawn.")).toBeVisible();
  await page.getByRole("button", { name: "Mulligan" }).click();
  await expect(page.getByText(/6 of 40 drawn\. 1 mulligan\./)).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "hand", true);
  await page.getByRole("tab", { name: "Deck", exact: true }).click();
  await expect(page.getByRole("tabpanel", { name: "Deck" })).toBeVisible();
  await page.getByRole("tab", { name: "Test hand" }).click();
  await expect(hand).toHaveCount(6); // still there
  await page.getByRole("button", { name: "New hand" }).click();
  await expect(hand).toHaveCount(5);
});

test("a line of the pull list opens the storage at the slot, in the collection it counts from", async ({ page }) => {
  await openDeck(page, "Lantern", undefined, "?tab=pull");
  await page.getByRole("region", { name: "Oak Box" }).getByRole("link", { name: /, at P2-S7$/ }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Oak Box" })).toBeVisible();
  await expect(page.locator('[data-slot="P2-S7"]')).toHaveClass(/storage-here/);
  await expect(page.locator('[data-slot="P2-S7"]')).toBeInViewport();
  await expect(page).toHaveURL(/\/storage\/Oak%20Box\?at=P2-S7$/);
});

test("the pull list is printed without the frame and its buttons", async ({ page }) => {
  await page.addInitScript(() => { window.print = () => void (document.title = "printed"); });
  await openDeck(page, "Lantern", undefined, "?tab=pull");
  await page.getByRole("button", { name: "Print", exact: true }).click();
  expect(await page.title()).toBe("printed");
  await page.emulateMedia({ media: "print" });
  const box = page.getByRole("region", { name: "Oak Box" });
  await expect(page.getByRole("heading", { level: 1, name: "Lantern" })).toBeInViewport();
  await expect(box).toContainText("2×");
  await expect(box.getByText("P2-S7")).toBeVisible();
  await expect(box.locator(".check").first()).toBeVisible();
  for (const gone of [".side", ".top", ".tabbar", ".tabs", ".page-head .btn", ".decks-pull .thumb"]) await expect(page.locator(gone).filter({ visible: true })).toHaveCount(0);
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(255, 255, 255)");
  await expect(box.getByRole("listitem").first()).toHaveCSS("color", /rgb\((0|34|68), /);
  await shot(page, "pull-print", true);
});

test("pull list and stats", async ({ page }) => {
  await openDeck(page, "Lantern", undefined, "?tab=pull");
  await expect(page.getByRole("region", { name: "Oak Box" })).toContainText("2×");
  await expect(page.getByRole("region", { name: "Oak Box" }).getByRole("link", { name: /, at P2-S7$/ })).toHaveAttribute("href", /^\/storage\/Oak%20Box\?at=P2-S7&open=Decks/);
  await page.getByRole("region", { name: "Oak Box" }).locator(".check").click();
  await expect(page.getByRole("checkbox", { name: /pulled/ })).toBeChecked();
  await page.getByRole("tab", { name: "Stats" }).click();
  await page.getByRole("tab", { name: "Pull list" }).click();
  await expect(page.getByRole("checkbox", { name: /pulled/ })).toBeChecked();
  await page.reload();
  await expect(page.getByRole("checkbox", { name: /pulled/ })).toBeChecked();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await shot(page, "pull");
  await page.getByRole("tab", { name: "Stats" }).click();
  await expect(page.getByRole("heading", { name: "Levels, ranks and links" })).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "stats", true);
});

test("the mouse resting on a card, or the keyboard, shows its text, the copies and the price", async ({ page }) => {
  const width = page.viewportSize()!.width;
  await openDeck(page, "Lantern", [1002, 1003]);
  const hint = page.locator(".card-summary");
  if (width < 1100) { // a finger opens the card instead
    await card(page, 2).click();
    await expect(page.getByRole("dialog")).toContainText("Cheapest: ");
    return shot(page, "card-window");
  }
  await card(page, 2).hover();
  await expect(hint).toContainText("You own 2, the deck needs 1");
  await expect(hint).toContainText("Oak Box");
  await expect(hint).toContainText("Cheapest: ");
  await expect(hint.locator(".card-summary-text")).not.toBeEmpty();
  await expect(hint).toBeInViewport({ ratio: 1 });
  await shot(page, "hint");
  await page.keyboard.press("Escape");
  await expect(hint).toHaveCount(0);
  await page.mouse.move(2, 2);
  await card(page, 2).focus();
  await page.keyboard.press("Shift"); // from here on the keyboard is in use
  await card(page, 3).focus();
  await expect(hint).toContainText("You have no copy of this card");
  await card(page, 3).press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(hint).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(card(page, 3)).toBeFocused();
  await page.getByRole("list", { name: "Cards found" }).getByRole("link").first().hover();
  await expect(hint).toContainText("Silent Dragon 2");
  await shot(page, "hint-found");
  // Without room for it on either side: above or below the card.
  await page.mouse.move(2, 2);
  await page.setViewportSize({ width: 390, height: 900 });
  await card(page, 2).hover();
  await expect(hint).toContainText("Silent Dragon 2");
  await expect(hint).toBeInViewport({ ratio: 1 });
  const [box, of] = [(await hint.boundingBox())!, (await card(page, 2).boundingBox())!];
  expect(box.y >= of.y + of.height || box.y + box.height <= of.y).toBe(true);
  await shot(page, "hint-narrow");
});

test("a small mark says how many of the needed copies are there", async ({ page }) => {
  await openDeck(page, "Lantern", [1002, 1002, 1002, 1003, 1004, 1004]);
  await expect(card(page, 2)).toHaveAccessibleName(/3 copies, 1 missing/);
  await expect(card(page, 2)).toContainText("2/3");
  await expect(card(page, 3)).toContainText("0/1");
  await expect(card(page, 4)).toContainText("0/2");
  const [mark, all] = [(await card(page, 4).locator(".decks-count").boundingBox())!, (await card(page, 4).boundingBox())!];
  expect(mark.width * mark.height).toBeLessThan((all.width * all.height) / 8);
  await choose(page.getByRole("radio", { name: "List" }));
  await expect(card(page, 2)).toContainText("2/3");
});

test("dragging a card closes its summary, and none opens on the way", async ({ page }) => {
  test.skip(page.viewportSize()!.width < 1100, "a mouse");
  await openDeck(page, "Lantern", [1002, 1003, 1004]);
  const hint = page.locator(".card-summary");
  await card(page, 2).hover();
  await expect(hint).toBeVisible();
  const to = (await card(page, 4).boundingBox())!;
  await page.mouse.down();
  await expect(hint).toHaveCount(0);
  await page.mouse.move(to.x + 10, to.y + 40, { steps: 8 });
  await page.waitForTimeout(700); // longer than the mouse has to rest
  await expect(hint).toHaveCount(0);
  await page.mouse.up();
  await saved(page);
});

test("the order and Owned of the card search hold for the next deck, and the list names the last one", async ({ page }) => {
  const folder = await openDeck(page, "Lantern", [1002]);
  const adding = async () => {
    if (page.viewportSize()!.width < 1100) await page.getByRole("button", { name: "Add cards" }).click();
  };
  await adding();
  const owned = page.getByRole("button", { name: "Owned", exact: true });
  await expect(owned).toHaveAttribute("aria-pressed", "true");
  const kept = page.waitForResponse((answer) => answer.request().method() === "PATCH" && (answer.request().postData() ?? "").includes("deck_search.sort"));
  await owned.click();
  await page.getByRole("button", { name: "Sort: Name" }).click();
  await page.getByRole("menuitemcheckbox", { name: "Attack (ATK)" }).click();
  await kept;
  await page.reload();
  await adding();
  await expect(owned).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByRole("button", { name: "Sort: Attack (ATK)" })).toBeVisible();
  await page.goto("/decks");
  await expect(page.getByText("Last open: ").getByRole("link", { name: "Lantern" })).toHaveAttribute("href", `/decks/${encodeURIComponent(folder)}/Lantern`);
  await shot(page, "list-last");
});

test("between phone and desktop: a problem of the deck is said once", async ({ page }) => {
  await openDeck(page, "Lantern", [1002, 1003, 1004]);
  await page.setViewportSize({ width: 820, height: 1100 });
  await expect(page.getByText("3 cards in the Main Deck, at least 40").filter({ visible: true })).toHaveCount(1);
  await shot(page, "problem-820");
});

test("a card picture that came too late shows without a reload", async ({ page }) => {
  await page.clock.install();
  let here = false;
  await page.route("**/media/cards/1003*", (route) => here
    ? route.fulfill({ contentType: "image/svg+xml", body: "<svg xmlns='http://www.w3.org/2000/svg' width='268' height='391'/>" })
    : route.fulfill({ status: 404, body: "" }));
  await openDeck(page, "Lantern");
  await expect(card(page, 2).locator("img")).toBeVisible();
  await expect(card(page, 3).locator("img")).toHaveCount(0);
  here = true;
  await page.clock.runFor(2500);
  await expect(card(page, 3).locator("img")).toBeVisible();
});

test("two tab presses before the next screen keep the last choice", async ({ page }) => {
  await openDeck(page, "Light", undefined, "?tab=hand&keep=1");
  const hand = page.getByRole("tab", { name: "Test hand" });
  await expect(hand).toHaveAttribute("aria-selected", "true");
  await hand.evaluate((tab) => {
    const deck = tab.closest('[role="tablist"]')!.querySelector<HTMLElement>('[role="tab"]')!;
    deck.click();
    (tab as HTMLElement).click();
  });
  await expect(page).toHaveURL(/tab=hand&keep=1/);
  await expect(hand).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("button", { name: "Draw a hand" })).toBeVisible();
});
