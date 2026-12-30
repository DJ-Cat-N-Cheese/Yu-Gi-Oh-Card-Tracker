import { expect, type Locator, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, later, openSignedIn } from "../app/helpers";
import { demoCopies, places, stored } from "./helpers";

const isWide = (page: Page) => page.viewportSize()!.width >= 1100;
const main = (page: Page) => page.locator("main");
const toast = (page: Page, text: string | RegExp) => page.locator(".toast").filter({ hasText: text }).first();
const count = async (page: Page, file: string, end: string) => (await places(page, file)).filter((one) => one.includes(end)).length;

async function middle(element: Locator): Promise<[number, number]> {
  await element.scrollIntoViewIfNeeded();
  const { x, y, width, height } = (await element.boundingBox())!;
  return [x + width / 2, y + height / 2];
}
/** From somewhere else, so that the presses there count from the first one on. */
async function goTo(page: Page, element: Locator): Promise<void> {
  const [x, y] = await middle(element);
  await page.mouse.move(x + 30, y - 30);
  await page.mouse.move(x, y);
}
/** Nothing is empty any more and the others have glided there, so the next card stands where the last one was. */
async function closed(page: Page): Promise<void> {
  await expect(page.locator(".kept-place")).toHaveCount(0);
  // As long as a card glides, a press means what was there before. A busy machine is late with that.
  await page.waitForFunction(() => document.getAnimations().every((one) => one.playState !== "running" || one.effect?.getTiming().iterations === Infinity));
  await page.waitForTimeout(500);
}
/** Fast presses that a busy machine makes slowly mean something else: then a test about them says nothing. */
function fastEnough(before: number): number {
  const now = Date.now();
  test.skip(now - before > 280, "this machine is too busy to press fast");
  return now;
}
/** At one place, without moving the mouse. */
async function presses(page: Page, times: number, pause: number, button: "left" | "right"): Promise<void> {
  let last = Date.now();
  for (let press = 0; press < times; press++) {
    await page.mouse.down({ button });
    last = fastEnough(press === 0 || pause > 200 ? Date.now() : last);
    await page.mouse.up({ button });
    await page.waitForTimeout(pause);
  }
}

test("fast right clicks in a box only take copies of the first card, as a picture and as a line", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 6);
  const file = await stored(page, "Fast", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy: { ...copy, quantity: 2 }, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  await goTo(page, tiles.first().locator(".art"));
  await presses(page, 6, 120, "right");
  await expect(toast(page, "Took 2 copies out")).toBeVisible();
  await expect(tiles).toHaveCount(5);
  await expect.poll(() => count(page, file, "Staples - x2")).toBe(5);
  expect(await count(page, file, ": - - x2")).toBe(1);
  // The place of the first card closes after a moment, and then the next press means the card that is there now ...
  await closed(page);
  await presses(page, 1, 0, "right");
  await expect.poll(() => count(page, file, "Staples - x1")).toBe(1);
  // ... and at once for another card when the mouse has moved there.
  await goTo(page, tiles.nth(1).locator(".art"));
  await presses(page, 1, 0, "right");
  await expect.poll(() => count(page, file, "Staples - x1")).toBe(2);

  await main(page).getByRole("button", { name: "What is shown" }).click();
  await page.getByRole("menu").getByText("List", { exact: true }).click();
  await page.keyboard.press("Escape");
  const lines = page.locator(".lines-list li");
  await expect(lines).toHaveCount(5);
  await goTo(page, lines.first().locator(".lines-cells"));
  await presses(page, 5, 120, "right"); // it had one copy left
  await expect(lines).toHaveCount(4);
  await expect.poll(() => count(page, file, "Staples - x1")).toBe(1);
  expect(await count(page, file, "Staples - x2")).toBe(3);
});

test("while cards are chosen to move, the right button does nothing", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Chosen", [{ name: "Staples", type: "Box" }], [{ copy: { ...copy!, quantity: 3 }, storage: "Staples" }]);
  await openSignedIn(page, "/storage/Staples");
  await main(page).getByRole("button", { name: "Move", exact: true }).click();
  const tile = page.locator(".wall:not(.wall--measure) .tile").first();
  await tile.click({ button: "right" });
  await tile.click();
  await tile.click({ button: "right" });
  await page.waitForTimeout(600);
  expect(await count(page, file, "Staples - x3")).toBe(1);
  await page.getByRole("button", { name: "Clear", exact: true }).click();
  await page.getByRole("button", { name: "Done" }).click();
  await tile.click({ button: "right" });
  await expect.poll(() => count(page, file, "Staples - x2")).toBe(1);
});

test("in the whole collection fast presses stay with the first card: right button, minus and keyboard", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 8);
  const file = await stored(page, "Lines", [], copies.map((copy) => ({ copy: { ...copy, quantity: 2 }, storage: null })));
  await openSignedIn(page, "/add/collection");
  const lines = main(page).getByRole("list", { name: "Copies" }).getByRole("listitem");
  await expect(lines).toHaveCount(8);
  await goTo(page, lines.first().locator(".add-line"));
  await presses(page, 12, 120, "right");
  await expect(lines).toHaveCount(7);
  await closed(page);
  expect(await count(page, file, "x2")).toBe(7);

  await goTo(page, lines.first().getByRole("button", { name: "One less" }));
  await presses(page, 12, 120, "left");
  await expect(lines).toHaveCount(6);
  await closed(page);
  await page.waitForTimeout(600);
  expect(await count(page, file, "x2")).toBe(6);

  // An answer that takes long: the line goes long after the last press, and its place still counts for nobody.
  await page.route("**/entries?*", async (route) => {
    await new Promise((done) => setTimeout(done, 1500));
    await route.continue();
  });
  await goTo(page, lines.first().getByRole("button", { name: "One less" }));
  await presses(page, 18, 120, "left"); // some before the line goes, some after it
  await expect(lines).toHaveCount(5);
  await closed(page);
  await page.waitForTimeout(700);
  expect(await count(page, file, "x2")).toBe(5);
  await page.unroute("**/entries?*");

  await lines.first().getByRole("button", { name: "One less" }).focus();
  for (let press = 0; press < 10; press++) {
    await page.keyboard.press("Enter");
    await page.waitForTimeout(150);
  }
  await expect(lines).toHaveCount(4);
  await lines.first().getByRole("textbox").focus();
  for (let press = 0; press < 10; press++) {
    await page.keyboard.press("ArrowDown");
    await page.waitForTimeout(150);
  }
  await expect(lines).toHaveCount(3);
  await page.waitForTimeout(600);
  expect(await places(page, file)).toHaveLength(3);
  expect(await count(page, file, "x2")).toBe(3);
});

test("in Changed now fast presses stay with the first line", async ({ page }) => {
  test.skip(!isWide(page), "room for both lists");
  const file = await stored(page, "Now", []);
  await openSignedIn(page, "/add?q=azure%20wizard");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  for (const index of [0, 1, 2, 3]) await tiles.nth(index).locator(".tile-open").click();
  const lines = page.getByRole("complementary", { name: /^Changed now/ }).getByRole("listitem");
  await expect(lines).toHaveCount(4);
  await goTo(page, lines.first().locator(".add-line"));
  await presses(page, 9, 150, "right");
  await expect(lines).toHaveCount(3);
  await closed(page);
  await goTo(page, lines.first().getByRole("button", { name: "One less" }));
  await presses(page, 9, 150, "left");
  await expect(lines).toHaveCount(2);
  await page.waitForTimeout(600);
  expect(await places(page, file)).toHaveLength(2);
});

test("Undo of the last copy, pressed before the answer is there, brings it back", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Late", [], [{ copy: copy!, storage: null }]);
  await openSignedIn(page, "/add/collection");
  const line = main(page).getByRole("list", { name: "Copies" }).getByRole("listitem").first();
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/entries?*", async (route) => {
    await held;
    await route.continue();
  });
  const sent = page.waitForRequest((request) => request.method() === "PATCH" && request.url().includes("/entries"));
  await line.getByRole("button", { name: "One less" }).click();
  await sent;
  await line.getByRole("button", { name: "Undo" }).click();
  const taken = page.waitForResponse((answer) => answer.url().includes("/entries"));
  release();
  expect((await (await taken).json()) as unknown).toMatchObject({ removed: [expect.any(String)] });
  await expect.poll(async () => (await places(page, file)).length).toBe(1);
  await expect(line.getByRole("textbox")).toHaveValue("1");
});

test("a press at the same place counts as soon as the next card is there", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 5);
  const file = await stored(page, "Slow", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(5);
  await goTo(page, tiles.first().locator(".art"));
  for (const left of [4, 3, 2, 1]) {
    await presses(page, 1, 0, "right");
    await expect(tiles).toHaveCount(left);
    await closed(page);
  }
  await expect.poll(() => count(page, file, ": Staples")).toBe(1);

  await page.goto("/add/collection");
  const lines = main(page).getByRole("list", { name: "Copies" }).getByRole("listitem");
  await expect(lines).toHaveCount(5);
  await goTo(page, lines.first().getByRole("button", { name: "One less" }));
  for (const left of [4, 3, 2, 1]) {
    await presses(page, 1, 0, "left");
    await expect(lines).toHaveCount(left);
    await closed(page);
  }
  await expect.poll(async () => (await places(page, file)).length).toBe(1);
});

test("fast presses do not reach the next card when the hand slips", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 6);
  const file = await stored(page, "Slips", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy: { ...copy, quantity: 2 }, storage: "Staples" })));
  const others = async () => (await places(page, file)).filter((one) => one.includes("Staples - x2")).length;
  /** Presses with a step of so many pixels after each. */
  const slipping = async (element: Locator, pixels: number, button: "left" | "right") => {
    const [x, y] = await middle(element);
    await page.mouse.move(x - 30, y - 5);
    let last = Date.now();
    for (let press = 0; press < 12; press++) {
      last = fastEnough(last);
      await page.mouse.move(x + (press % 2 ? pixels : 0), y);
      await presses(page, 1, 120, button);
    }
  };
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  await slipping(tiles.first().locator(".art"), 6, "right");
  await expect.poll(others).toBe(5);
  await closed(page);
  await slipping(tiles.first().locator(".art"), 15, "right");
  await expect.poll(others).toBe(4);
  await page.waitForTimeout(500);
  expect(await others()).toBe(4);

  await page.goto("/add/collection?storages=Staples");
  const lines = main(page).getByRole("list", { name: "Copies" }).getByRole("listitem");
  await expect(lines).toHaveCount(4);
  await slipping(lines.first().getByRole("button", { name: "One less" }), 5, "left");
  await expect(lines).toHaveCount(3);
  await page.waitForTimeout(700);
  expect(await others()).toBe(3);
});

test("with a finger fast taps on minus stay with the first line", async ({ page, hasTouch }) => {
  test.skip(!hasTouch, "a finger");
  const copies = await demoCopies(page, 4);
  const file = await stored(page, "Taps", [], copies.map((copy) => ({ copy: { ...copy, quantity: 2 }, storage: null })));
  await openSignedIn(page, "/add/collection");
  const lines = main(page).getByRole("list", { name: "Copies" }).getByRole("listitem");
  await expect(lines).toHaveCount(4);
  const [x, y] = await middle(lines.first().getByRole("button", { name: "One less" }));
  let last = Date.now();
  for (let tap = 0; tap < 12; tap++) {
    last = fastEnough(last);
    await page.touchscreen.tap(x + (tap % 3) * 5, y);
    await page.waitForTimeout(120);
  }
  await expect(lines).toHaveCount(3);
  await page.waitForTimeout(700);
  expect(await count(page, file, "x2")).toBe(3);
  await closed(page);
  await page.touchscreen.tap(x, y);
  await expect.poll(() => count(page, file, "x1")).toBe(1);
});

test("plus while the last copy is being saved brings it back and counts, every press", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Back", [], [{ copy: copy!, storage: null }]);
  await openSignedIn(page, "/add/collection");
  const line = main(page).getByRole("list", { name: "Copies" }).getByRole("listitem").first();
  await page.route("**/entries?*", async (route) => {
    const answer = await route.fetch(); // the news of it may be here before the answer
    await new Promise((done) => setTimeout(done, 1500));
    await route.fulfill({ response: answer });
  });
  const sent = page.waitForRequest((request) => request.method() === "PATCH" && request.url().includes("/entries"));
  await line.getByRole("button", { name: "One less" }).click();
  await sent;
  for (let press = 1; press <= 8; press++) {
    await line.getByRole("button", { name: "One more" }).click();
    await expect(line.getByRole("textbox")).toHaveValue(`${press}`);
    await page.waitForTimeout(250); // some before the answer, some after it
  }
  await expect.poll(async () => (await places(page, file)).map((one) => one.split(" ").at(-1)), { timeout: 20_000 }).toEqual(["x8"]);
  await expect(line.getByRole("textbox")).toHaveValue("8");
  await expect(page.locator(".toast")).toHaveCount(0);
});

type Glides = Window & { glides: Promise<Animation> };
/** In the page `glides` then resolves as soon as cards begin to glide. */
const watchForGlides = (page: Page) => page.evaluate(() => {
  (window as unknown as Glides).glides = new Promise((found) => {
    new MutationObserver((_, observer) => {
      const glide = document.getAnimations().find((one) => one instanceof Animation && (one.effect as KeyframeEffect).target?.matches(".tile"));
      if (!glide) return;
      observer.disconnect();
      found(glide);
    }).observe(document.querySelector("main")!, { childList: true, subtree: true });
  });
});

/**
 * Six cards in a box; a right click takes the first one. `inPage` then runs in the page as soon as the others begin to glide,
 * with the place where the second card was. It gives the second and the third card: after the glide the third one lies there.
 */
async function takeFirstThen(page: Page, name: string, inPage: (place: { left: number; top: number }) => Promise<void>): Promise<[string, string]> {
  const copies = await demoCopies(page, 6);
  await stored(page, name, [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  const [x, y] = await middle(tiles.first().locator(".art"));
  const second = await stackOf(tiles.nth(1));
  const third = await stackOf(tiles.nth(2));
  const [left, top] = await middle(tiles.nth(1).locator(".art"));
  await watchForGlides(page);
  const done = page.evaluate(inPage, { left, top });
  await page.mouse.click(x, y, { button: "right" });
  await done;
  await expect(tiles).toHaveCount(4);
  return [second, third];
}
/** The card that lay under the place was taken, not the one that had glided away from it. */
async function expectTaken(page: Page, [second, third]: [string, string]): Promise<void> {
  await expect(page.locator(`.wall:not(.wall--measure) [data-stack="${second}"]`)).toHaveCount(1);
  await expect(page.locator(`.wall:not(.wall--measure) [data-stack="${third}"]`)).toHaveCount(0);
}

test("a swipe that begins while cards close a gap does not give a tap after it the card that went", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  // All of it in one go from the first frame on, with no further frame and no timer between: two timers ran late and together on a slow machine, and the tap
  // came so soon that it rightly meant what was there before.
  const cards = await takeFirstThen(page, "Swiped", async ({ left, top }) => {
    await (window as unknown as Glides).glides;
    await new Promise((drawn) => requestAnimationFrame(() => setTimeout(drawn))); // until drawn the cards are still seen where they were
    const begun = performance.now(); // or a moment before this
    const wait = (until: number) => { while (performance.now() < begun + until); };
    const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true };
    const send = (type: string, more: object, Kind = PointerEvent) => document.elementFromPoint(left, top)!.dispatchEvent(new Kind(type, { ...at, ...more }));
    wait(250);
    send("pointerdown", { pointerType: "touch" }); // while they still glide for the page: it means the row that was here
    send("pointercancel", { pointerType: "touch" });
    wait(450); // 0.3 s after the swipe the tap would come too late to mean the same
    for (const one of document.getAnimations()) one.finish(); // they have arrived, as a frame would have said
    send("pointerdown", { button: 2, buttons: 2, pointerType: "mouse" });
    send("pointerup", { button: 2, pointerType: "mouse" });
    send("contextmenu", { button: 2 }, MouseEvent as typeof PointerEvent);
    if (performance.now() - begun >= 550) throw new Error("too late after the swipe to say anything");
  });
  await expectTaken(page, cards);
});

test("cards that have glided while the page was busy are meant where they are seen", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  // The browser glides them although the page is busy; only afterwards does the page learn that they have arrived.
  const cards = await takeFirstThen(page, "Busy", async ({ left, top }) => {
    const glide = await (window as unknown as Glides).glides;
    await glide.ready;
    await new Promise((drawn) => requestAnimationFrame(() => requestAnimationFrame(drawn)));
    const begun = glide.startTime as number;
    while (performance.now() < begun + 900);
    await glide.finished;
    await new Promise((turn) => setTimeout(turn, 20)); // a press is handled after what the page does when they have arrived
    const target = document.elementFromPoint(left, top)!;
    const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true, button: 2, pointerType: "mouse" };
    target.dispatchEvent(new PointerEvent("pointerdown", { ...at, buttons: 2 }));
    target.dispatchEvent(new PointerEvent("pointerup", at));
    target.dispatchEvent(new MouseEvent("contextmenu", at));
  });
  await expectTaken(page, cards);
});

test("a press where the place was empty, after the others have arrived there, takes the card that is seen", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 6);
  await stored(page, "Arrived", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  const [x, y] = await middle(tiles.first().locator(".art"));
  const [left, top] = await middle(tiles.nth(3).locator(".art"));
  const second = await stackOf(tiles.nth(1));
  await watchForGlides(page);
  // The first card and the fourth are taken. Then the second one glides to where the first was, away from the last press.
  const done = page.evaluate(async ({ first, fourth }) => {
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- it runs in the page
    const take = (clientX: number, clientY: number) => {
      const target = document.elementFromPoint(clientX, clientY)!;
      const at = { clientX, clientY, bubbles: true, cancelable: true, composed: true, button: 2, pointerType: "mouse" };
      target.dispatchEvent(new PointerEvent("pointerdown", { ...at, buttons: 2 }));
      target.dispatchEvent(new PointerEvent("pointerup", at));
      target.dispatchEvent(new MouseEvent("contextmenu", at));
    };
    new MutationObserver((_, observer) => {
      if (!document.querySelector(".kept-place")) return;
      observer.disconnect();
      take(fourth.x, fourth.y);
    }).observe(document.querySelector("main")!, { childList: true, subtree: true });
    await (window as unknown as Glides).glides;
    await new Promise((drawn) => requestAnimationFrame(() => setTimeout(drawn))); // until drawn the cards are still seen where they were
    const begun = performance.now(); // or a moment before this
    while (performance.now() < begun + 300); // they are there after 0.2 s; until 0.4 s a press elsewhere still means what was there
    for (const one of document.getAnimations()) one.finish();
    take(first.x, first.y);
  }, { first: { x, y }, fourth: { x: left, y: top } });
  await page.mouse.click(x, y, { button: "right" });
  await done;
  await expect(tiles).toHaveCount(3);
  await expect(page.locator(`.wall:not(.wall--measure) [data-stack="${second}"]`)).toHaveCount(0);
});

for (const reducedMotion of ["no-preference", "reduce"] as const) {
  test(`a press handled before the closed place is drawn means the card that was still seen there (motion: ${reducedMotion})`, async ({ page }) => {
    test.skip(!isWide(page), "a mouse");
    await page.emulateMedia({ reducedMotion });
    const copies = await demoCopies(page, 6);
    await stored(page, "Unseen", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
    await openSignedIn(page, "/storage/Staples");
    const tiles = page.locator(".wall:not(.wall--measure) .tile");
    await expect(tiles).toHaveCount(6);
    const [x, y] = await middle(tiles.first().locator(".art"));
    const second = await stackOf(tiles.nth(1));
    const third = await stackOf(tiles.nth(2));
    const [left, top] = await middle(tiles.nth(1).locator(".art"));
    // Busy from the moment the place closes, so that nothing is drawn: the second card is still seen when it is pressed.
    await page.evaluate(() => {
      let opened = false;
      new MutationObserver((_, observer) => {
        if (document.querySelector(".kept-place")) return void (opened = true);
        if (!opened) return;
        observer.disconnect();
        console.log("closed");
        const end = performance.now() + 700;
        while (performance.now() < end);
      }).observe(document.querySelector("main")!, { childList: true, subtree: true });
    });
    const busy = page.waitForEvent("console", (message) => message.text() === "closed");
    await page.mouse.click(x, y, { button: "right" });
    await busy;
    await page.mouse.click(left, top, { button: "right" }); // handled as soon as the page is free
    await expect(tiles).toHaveCount(4);
    await expect(page.locator(`.wall:not(.wall--measure) [data-stack="${third}"]`)).toHaveCount(1);
    await expect(page.locator(`.wall:not(.wall--measure) [data-stack="${second}"]`)).toHaveCount(0);
  });
}

test("an empty place closes soon although the mouse moves on it, and a press while the others glide there means none of them", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 6);
  const file = await stored(page, "Glide", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  const [x, y] = await middle(tiles.first().locator(".art"));
  await page.mouse.move(x, y);
  // The first press is a real one; what comes after it is measured in the page, where the test itself costs no time. The page
  // must be watching before that press: on a busy machine the press can be faster.
  const seen = await page.evaluateHandle(([left, top]) => ({ result: new Promise<{ closedAt: number; open: number; atOnce: number; gliding: number; late: number; moved: number; drawn: number }>((resolve) => {
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- it runs in the page
    const gap = () => document.querySelector(".kept-place");
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- it runs in the page
    const glides = () => document.getAnimations().filter((one) => one instanceof Animation && (one.effect as KeyframeEffect).target?.matches(".tile")).length;
    let opened = 0;
    let step = 0;
    const move = setInterval(() => gap()?.dispatchEvent(new PointerEvent("pointermove", { clientX: left + (step++ % 9), clientY: top, bubbles: true, pointerType: "mouse" })), 16);
    new MutationObserver((_, observer) => {
      if (gap()) opened ||= performance.now();
      else if (opened) {
        observer.disconnect();
        clearInterval(move);
        const closedAt = performance.now();
        const atOnce = glides();
        requestAnimationFrame(() => {
          const late = performance.now() - closedAt;
          const gliding = glides();
          const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true, button: 2 };
          const target = document.elementFromPoint(left, top)!;
          target.dispatchEvent(new PointerEvent("pointerdown", { ...at, buttons: 2, pointerType: "mouse" }));
          target.dispatchEvent(new PointerEvent("pointerup", { ...at, pointerType: "mouse" }));
          target.dispatchEvent(new MouseEvent("contextmenu", at));
          // The page counts from when the picture is drawn, which is after this frame's callbacks.
          setTimeout(() => resolve({ closedAt, open: closedAt - opened, atOnce, gliding, late, moved: step, drawn: performance.now() }));
        });
      }
    }).observe(document.querySelector("main")!, { childList: true, subtree: true });
  }) }), [x, y] as const);
  await page.mouse.click(x, y, { button: "right" });
  const { open, atOnce, gliding, late, moved, drawn } = await seen.evaluate(({ result }) => result);
  expect(moved).toBeGreaterThan(0); // a busy machine manages only a few while the place is open
  expect(open).toBeLessThan(3000); // about 300 ms, on a busy machine more; before, it stayed as long as the mouse moved
  expect(atOnce, "the others glide from the moment the place closes").toBe(5);
  // The glide takes 200 ms, and its last frame can come one frame before the clock says so.
  test.skip(gliding === 0 && late > 180, "this machine draws the next picture only when the glide is over");
  expect(gliding, `after ${late} ms`).toBe(5);
  await expect(tiles).toHaveCount(5);
  // Afterwards a press means the card that is there now: as soon as the glide has ended both by the clock, 200 ms after it was first seen,
  // and to the eye, on a busy machine later. Its last frame can come some ms before the clock. Seen and pressed in the same frame.
  await page.evaluate(([left, top, begun]) => new Promise<void>((resolve, reject) => {
    const since = performance.now();
    const look = () => {
      const running = document.getAnimations().filter((one) => one instanceof Animation && (one.effect as KeyframeEffect).target?.matches(".tile")).length;
      if (running > 0 && performance.now() - since > 10_000) return reject(new Error(`${running} cards still glide after 10 s`));
      if (running > 0 || performance.now() - begun < 200) return requestAnimationFrame(look);
      const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true, button: 2 };
      const target = document.elementFromPoint(left, top)!;
      target.dispatchEvent(new PointerEvent("pointerdown", { ...at, buttons: 2, pointerType: "mouse" }));
      target.dispatchEvent(new PointerEvent("pointerup", { ...at, pointerType: "mouse" }));
      target.dispatchEvent(new MouseEvent("contextmenu", at));
      resolve();
    };
    look();
  }), [x, y, drawn] as const);
  await expect(tiles).toHaveCount(4);
  await expect.poll(() => count(page, file, ": Staples")).toBe(4);
});

/**
 * In the page, where the test itself costs no time: presses at this point so long after the empty place has closed. `mac`:
 * the menu event comes while the button is still down. Wait for it before the press that empties the place: otherwise that
 * can be faster, and the page looks for a place that is there already. The function it gives says when the last press really came.
 */
async function pressAfterClosing(page: Page, x: number, y: number, times: number[], mac = false): Promise<() => Promise<number>> {
  const watching = await page.evaluateHandle(([left, top, waits, isMac]) => ({ last: new Promise<number>((resolve) => {
    let isOpen = false;
    new MutationObserver((_, observer) => {
      if (document.querySelector(".kept-place")) isOpen = true;
      else if (isOpen) {
        observer.disconnect();
        const since = performance.now();
        const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true, button: 2 };
        const send = (event: MouseEvent) => document.elementFromPoint(left, top)!.dispatchEvent(event);
        const up = () => send(new PointerEvent("pointerup", { ...at, pointerType: "mouse" }));
        for (const wait of waits) {
          setTimeout(() => {
            const late = performance.now() - since;
            send(new PointerEvent("pointerdown", { ...at, buttons: 2, pointerType: "mouse" }));
            if (!isMac) up();
            send(new MouseEvent("contextmenu", at));
            if (isMac) setTimeout(up, 80);
            if (wait === waits.at(-1)) resolve(late);
          }, wait);
        }
      }
    }).observe(document.querySelector("main")!, { childList: true, subtree: true });
  }) }), [x, y, times, mac] as const);
  return () => watching.evaluate(({ last }) => last);
}
const stackOf = async (tile: Locator) => (await tile.locator("[data-stack]").or(tile.and(tile.page().locator("[data-stack]"))).first().getAttribute("data-stack"))!;

test("whoever aims at the neighbour while it glides away takes that one, and not the card after it", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 8);
  const file = await stored(page, "Aim", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  let left = 8;
  for (const late of [30, 200, 330]) {
    await expect(tiles).toHaveCount(left);
    const [meant, after] = [await stackOf(tiles.nth(1)), await stackOf(tiles.nth(2))];
    const first = await middle(tiles.first().locator(".art"));
    const next = await middle(tiles.nth(1).locator(".art"));
    await page.mouse.move(...first);
    const pressed = await pressAfterClosing(page, ...next, [late]);
    await page.mouse.click(...first, { button: "right" });
    await page.mouse.move(...next);
    test.skip((await pressed()) > 390, "this machine is too busy");
    left -= 2;
    await expect(tiles).toHaveCount(left);
    await closed(page);
    await expect(page.locator(`[data-stack="${meant}"]`)).toHaveCount(0);
    await expect(page.locator(`[data-stack="${after}"]`)).not.toHaveCount(0);
  }
  await expect.poll(() => count(page, file, ": Staples")).toBe(2);
});

test("on a busy computer the glide stops half way: a press then still means the card that was there before", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 6);
  const file = await stored(page, "Busy", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  const [meant, after] = [await stackOf(tiles.nth(1)), await stackOf(tiles.nth(2))];
  const first = await middle(tiles.first().locator(".art"));
  const next = await middle(tiles.nth(1).locator(".art"));
  const watching = await page.evaluateHandle(([left, top, stack]) => ({ pressed: new Promise<"half way" | "over" | "another card">((resolve) => {
    let isOpen = false;
    const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true, button: 2 };
    const send = (event: MouseEvent) => document.elementFromPoint(left, top)!.dispatchEvent(event);
    const press = () => {
      const glides = document.getAnimations().filter((one) => one instanceof Animation && (one.effect as KeyframeEffect).target?.matches(".tile"));
      for (const glide of glides) glide.currentTime = 120; // of 200: the next card is under the mouse
      const under = document.elementFromPoint(left, top)?.closest(".tile");
      if (glides.length === 0) return resolve("over"); // this frame came more than 200 ms late
      if (!under || under.matches(`[data-stack="${stack}"]`) || under.querySelector(`[data-stack="${stack}"]`)) return resolve("another card");
      for (const until = performance.now() + 450; performance.now() < until;); // the cards stand still half way
      send(new PointerEvent("pointerdown", { ...at, buttons: 2, pointerType: "mouse" }));
      send(new PointerEvent("pointerup", { ...at, pointerType: "mouse" }));
      send(new MouseEvent("contextmenu", at));
      resolve("half way");
    };
    new MutationObserver((_, observer) => {
      if (document.querySelector(".kept-place")) isOpen = true;
      else if (isOpen) {
        observer.disconnect();
        requestAnimationFrame(press);
      }
    }).observe(document.querySelector("main")!, { childList: true, subtree: true });
  }) }), [...next, meant] as const);
  await page.mouse.move(...first);
  await page.mouse.click(...first, { button: "right" });
  await page.mouse.move(...next);
  const where = await watching.evaluate(({ pressed }) => pressed);
  test.skip(where === "over", "this machine is too busy");
  expect(where, "the next card is under the mouse").toBe("half way");
  await expect(tiles).toHaveCount(4);
  await expect(page.locator(`[data-stack="${meant}"]`)).toHaveCount(0);
  await expect(page.locator(`[data-stack="${after}"]`)).not.toHaveCount(0);
  await expect.poll(() => count(page, file, ": Staples")).toBe(4);
});

test("the browser stands still when the glide begins: fast presses stay with the card that the first one hit", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 5);
  const file = await stored(page, "Still", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy: { ...copy, quantity: 4 }, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(5);
  const next = await middle(tiles.nth(1).locator(".art"));
  const [first, meant, after] = [await stackOf(tiles.first()), await stackOf(tiles.nth(1)), await stackOf(tiles.nth(2))];
  const watching = await page.evaluateHandle(([left, top, gone, stack]) => ({ pressed: new Promise<string>((resolve) => {
    let isOpen = false;
    const at = { clientX: left, clientY: top, bubbles: true, cancelable: true, composed: true, button: 2 };
    const send = (event: MouseEvent) => document.elementFromPoint(left, top)!.dispatchEvent(event);
    const press = () => {
      send(new PointerEvent("pointerdown", { ...at, buttons: 2, pointerType: "mouse" }));
      send(new PointerEvent("pointerup", { ...at, pointerType: "mouse" }));
      send(new MouseEvent("contextmenu", at));
    };
    const isThere = () => !!document.elementFromPoint(left, top)?.closest(`[data-stack="${stack}"]`) || !!document.elementFromPoint(left, top)?.closest(".tile")?.querySelector(`[data-stack="${stack}"]`);
    const still = () => {
      const glides = document.getAnimations().filter((one) => one instanceof Animation && (one.effect as KeyframeEffect).target?.matches(".tile"));
      for (const glide of glides) glide.currentTime = 0; // the card is still drawn at its old place
      if (glides.length === 0) return resolve("late: the glide is over");
      if (!isThere()) return resolve("the card is not at its old place");
      for (const until = performance.now() + 190; performance.now() < until;); // nothing is drawn anew meanwhile
      const since = performance.now();
      press();
      for (const glide of glides) glide.finish(); // what comes next is drawn after the glide
      if (isThere()) return resolve("the next card is not there");
      setTimeout(() => {
        const late = performance.now() - since;
        if (late < 290) press();
        resolve(late < 290 ? "" : `late ${late}`);
      }, 230); // by the clock more than 400 ms after the glide began, but less than 300 after the first press
    };
    new MutationObserver((_, observer) => {
      if (document.querySelector(".kept-place")) isOpen = true;
      // If news comes before the answer to an earlier press, the card itself is back in its place for a moment.
      else if (isOpen && !document.querySelector(`[data-stack="${gone}"]`)) {
        observer.disconnect();
        requestAnimationFrame(still);
      }
    }).observe(document.querySelector("main")!, { childList: true, subtree: true });
  }) }), [...next, first, meant] as const);
  await goTo(page, tiles.first().locator(".art"));
  await presses(page, 4, 100, "right"); // the first card is gone then
  await page.mouse.move(...next);
  const problem = await watching.evaluate(({ pressed }) => pressed);
  test.skip(problem.startsWith("late"), "this machine is too busy");
  expect(problem).toBe("");
  await expect.poll(() => count(page, file, "Staples - x2")).toBe(1);
  expect(await count(page, file, "Staples - x4")).toBe(3);
  await expect(page.locator(`[data-stack="${meant}"]`).first()).toBeVisible();
  await expect(page.locator(`[data-stack="${after}"]`).first()).toBeVisible();
});

test("on a Mac, where the menu event comes before the button is up, the place of a card that glided away closes too", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 5);
  const file = await stored(page, "Mac", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(5);
  const first = await middle(tiles.first().locator(".art"));
  const next = await middle(tiles.nth(1).locator(".art"));
  const pressed = await pressAfterClosing(page, ...next, [150], true);
  await page.mouse.click(...first, { button: "right" });
  await page.mouse.move(...next);
  await pressed(); // from here on the mouse does not move
  await expect(tiles).toHaveCount(3);
  await expect(page.locator(".kept-place")).toHaveCount(0, { timeout: 1500 });
  await expect.poll(() => count(page, file, ": Staples")).toBe(3);
});

test("fast presses on a card that glides away take copies of it only", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 5);
  const file = await stored(page, "Several", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy: { ...copy, quantity: 4 }, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(5);
  const next = await middle(tiles.nth(1).locator(".art"));
  await goTo(page, tiles.first().locator(".art"));
  const pressed = await pressAfterClosing(page, ...next, [150, 270, 390]);
  await presses(page, 4, 100, "right"); // the first card is gone then
  await page.mouse.move(...next);
  test.skip((await pressed()) > 450, "this machine is too busy");
  await page.waitForTimeout(700);
  await expect(tiles).toHaveCount(4);
  await expect.poll(() => count(page, file, "Staples - x1")).toBe(1);
  expect(await count(page, file, "Staples - x4")).toBe(3);
});

test("one press after another on different cards: each takes the card that was aimed at, none is lost", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 12);
  const file = await stored(page, "Rhythm", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(12);
  // Somebody looks at a card, and presses there 150 ms later. The places close and the cards glide in between.
  const { aimed, all, isFast } = await page.evaluate(async () => {
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- it runs in the page
    const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- it runs in the page
    const cards = () => [...document.querySelectorAll<HTMLElement>(".wall:not(.wall--measure) [data-stack]")];
    const whole = cards().map(({ dataset }) => dataset.stack!);
    const chosen: string[] = [];
    let inTime = true;
    // Between the end of the last glide and the next closing: nobody can be sure of a card that is moving.
    for (const pause of [230, 250, 270, 230, 250, 270]) {
      const card = cards()[2]!;
      const { x, y, width, height } = card.getBoundingClientRect();
      chosen.push(card.dataset.stack!);
      // Much later, or if the card was moving when it was looked at, this place may rightly mean the next one.
      const looked = performance.now();
      if (document.getAnimations().some((one) => one instanceof Animation && (one.effect as KeyframeEffect).target?.matches(".tile"))) inTime = false;
      await wait(150);
      if (performance.now() - looked > 190) inTime = false;
      const at = { clientX: x + width / 2, clientY: y + height / 2, bubbles: true, cancelable: true, composed: true, button: 2 };
      const target = document.elementFromPoint(at.clientX, at.clientY)!;
      target.dispatchEvent(new PointerEvent("pointermove", { ...at, button: -1, pointerType: "mouse" }));
      target.dispatchEvent(new PointerEvent("pointerdown", { ...at, buttons: 2, pointerType: "mouse" }));
      target.dispatchEvent(new PointerEvent("pointerup", { ...at, pointerType: "mouse" }));
      target.dispatchEvent(new MouseEvent("contextmenu", at));
      await wait(pause);
    }
    return { aimed: chosen, all: whole, isFast: inTime };
  });
  test.skip(!isFast, "this machine is too busy");
  expect(new Set(aimed).size).toBe(6);
  await closed(page);
  const left = await page.locator(".wall:not(.wall--measure) [data-stack]").evaluateAll((cards) => cards.map((card) => (card as HTMLElement).dataset.stack!));
  expect(left).toEqual(all.filter((stack) => !aimed.includes(stack)));
  await expect.poll(() => count(page, file, ": Staples")).toBe(6);
});

test("cards that are taken out go at once, with the numbers, however slow the server is", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 6);
  const file = await stored(page, "Behind", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(6);
  const gate = later();
  let asked = 0;
  await page.route("**/batch?*", async (route) => {
    await gate.promise;
    await (asked++ === 1 ? route.fulfill({ status: 409, json: { detail: "Somebody else has this card", code: "conflict" } }) : route.continue());
  });
  const figures = main(page).locator(".storage-top");
  for (const left of [5, 4, 3]) {
    await goTo(page, tiles.last().locator(".art"));
    await page.mouse.click(...(await middle(tiles.last().locator(".art"))), { button: "right" });
    await expect(tiles).toHaveCount(left);
    await expect(figures).toContainText(`${left} copies`);
  }
  expect(asked).toBe(0);
  gate.resolve();
  // The second was refused: only that card is back, and it is said.
  await expect.poll(() => count(page, file, ": Staples")).toBe(4);
  await expect(tiles).toHaveCount(4);
  await expect(page.getByText(/Not saved\. Somebody else has this card/).first()).toBeVisible();
});

test("the search finds the name of a section", async ({ page }) => {
  const copies = await demoCopies(page, 3);
  await stored(page, "Sections", [{ name: "Staples", type: "Box" }], copies.map((copy, at) => ({ copy, storage: "Staples", ...(at === 0 && { position: "Div: Hand traps" }) })));
  await openSignedIn(page, "/cards?q=traps");
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(1);
});

/** The server has the change at once and tells everybody; only the answer to whoever asked is late. */
const lateAnswers = (page: Page, delay: number) => page.route("**/batch?*", async (route) => {
  const answer = await route.fetch();
  await new Promise((done) => setTimeout(done, delay));
  await route.fulfill({ response: answer });
});

for (const [cards, pause] of [[2, 60], [2, 130], [1, 130]] as const) {
  test(`with late answers every press counts just once and no card comes back for a moment: cards in turn ${cards}, every ${pause} ms`, async ({ page }) => {
    test.skip(!isWide(page), "a mouse");
    const copies = await demoCopies(page, 4);
    const file = await stored(page, `Late ${cards} ${pause}`, [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy: { ...copy, quantity: 4 }, storage: "Staples" })));
    await openSignedIn(page, "/storage/Staples");
    const tiles = page.locator(".wall:not(.wall--measure) .tile");
    await expect(tiles).toHaveCount(4);
    const [first, second] = [await stackOf(tiles.nth(0)), await stackOf(tiles.nth(1))];
    await lateAnswers(page, 350);
    // Each number the page shows for the two cards, whenever it changes: it only ever goes down.
    const shown = await page.evaluateHandle((stacks) => {
      const seen = stacks.map(() => [] as number[]);
      const look = () => stacks.forEach((stack, at) => {
        const tile = [...document.querySelectorAll<HTMLElement>(".wall:not(.wall--measure) .tile")].find((one) => one.matches(`[data-stack="${stack}"]`) || one.querySelector(`[data-stack="${stack}"]`));
        const isThere = tile && !tile.closest(".kept-place") && !tile.querySelector(".kept-place");
        const now = isThere ? Number(/^(\d+)/.exec(tile.querySelector(".count .sr, .sr.count, .sr")?.textContent ?? "")?.[1] ?? 1) : 0;
        if (seen[at]!.at(-1) !== now) seen[at]!.push(now);
      });
      look();
      new MutationObserver(look).observe(document.querySelector("main")!, { childList: true, subtree: true, characterData: true });
      return seen;
    }, [first, second]);
    // The second one first: when it goes, the other one keeps its place.
    const spots = [await middle(tiles.nth(1).locator(".art")), await middle(tiles.nth(0).locator(".art"))].slice(0, cards);
    for (let press = 0; press < 4; press++) {
      for (const place of spots) {
        await page.mouse.move(...place);
        await page.mouse.click(...place, { button: "right" });
        await page.waitForTimeout(pause);
      }
    }
    await expect(tiles).toHaveCount(4 - cards);
    await expect.poll(async () => (await places(page, file)).map((one) => one.slice(one.indexOf(":"))).toSorted(), { timeout: 15_000 }).toEqual([1, 2, 3, 4].map((one) => (one <= cards ? ": - - x4" : ": Staples - x4")));
    await page.waitForTimeout(800);
    expect(await shown.jsonValue()).toEqual([cards === 2 ? [4, 3, 2, 1, 0] : [4], [4, 3, 2, 1, 0]]);
    await expect(page.getByText(/Not saved/)).toHaveCount(0);
  });
}

test("a change by another device to the same card is still refused with a message, and the late answers of others count", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const copies = await demoCopies(page, 2);
  const file = await stored(page, "Two devices", [{ name: "Staples", type: "Box" }], copies.map((copy) => ({ copy: { ...copy, quantity: 4 }, storage: "Staples" })));
  await openSignedIn(page, "/storage/Staples");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(2);
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/batch?*", async (route) => { await held; await route.continue(); });
  await tiles.nth(0).locator(".art").click({ button: "right" });
  await tiles.nth(1).locator(".art").click({ button: "right" });
  const { card_id, set_code, rarity } = copies[0]!;
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "remove", quantity: 1, entry: { card_id, set_code, rarity, storage_location: "Staples" } }] });
  await page.waitForTimeout(500);
  release();
  await expect(page.getByText(/Not saved/).first()).toBeVisible();
  await expect.poll(() => count(page, file, "Staples - x3")).toBe(2); // one went on the other device, one here
  expect(await count(page, file, ": - - x1")).toBe(1);
});

test("moves from two pages of one collection are not shown twice while they wait", async ({ page }) => {
  test.skip(!isWide(page), "a mouse");
  const [first, second, third] = await demoCopies(page, 3);
  await stored(page, "Two pages", [{ name: "One", type: "Box" }, { name: "Two", type: "Box" }], [
    { copy: { ...first!, quantity: 2 }, storage: "One" }, { copy: { ...second!, quantity: 3 }, storage: "One" }, { copy: { ...third!, quantity: 2 }, storage: "Two" },
  ]);
  const go = (address: string) => page.evaluate((to) => {
    history.pushState({}, "", to);
    dispatchEvent(new PopStateEvent("popstate"));
  }, address);
  await openSignedIn(page, "/storage/One");
  const tiles = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tiles).toHaveCount(2);
  const releases: (() => void)[] = [];
  await page.route("**/batch?*", async (route) => {
    const held = later();
    releases.push(() => held.resolve());
    await held.promise;
    await route.continue().catch(() => undefined);
  });
  const named = (copy: { set_code: string }) => tiles.filter({ hasText: copy.set_code });
  await named(first!).locator(".art").click({ button: "right" });
  await named(second!).locator(".art").click({ button: "right" }); // waits for the one before
  await expect(named(second!).locator(".count")).toContainText("2");
  // Another page in between: each box then has a page of its own.
  await go("/storage");
  await expect(page.getByRole("heading", { level: 1, name: "Storage" })).toBeVisible();
  await go("/storage/Two");
  await expect(named(third!)).toHaveCount(1);
  await named(third!).locator(".art").click({ button: "right" });
  await expect.poll(() => releases.length).toBe(2);
  releases[0]!();
  await expect.poll(() => releases.length).toBe(3); // the second move of the first box is on its way
  await go("/storage");
  await expect(page.getByRole("heading", { level: 1, name: "Storage" })).toBeVisible();
  await go("/storage/One");
  await expect(tiles).toHaveCount(2);
  await expect(named(second!).locator(".count")).toContainText("2");
  releases.slice(1).forEach((release) => release());
});
