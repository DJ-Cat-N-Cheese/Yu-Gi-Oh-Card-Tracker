import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, isPhone, openSignedIn } from "./helpers";

const OVERLAYS = /\/assets\/overlays-.*\.js/;
const open = (page: Page) => openSignedIn(page, "/dev/components?part=windows");
const press = (page: Page, name: string, exact = true) => page.getByRole("button", { name, exact }).click();

test("a window takes the focus, keeps it, and gives it back", async ({ page }) => {
  await open(page);
  const opener = page.getByRole("button", { name: "Move cards" });
  await opener.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Move 3 cards" });
  await expect(dialog.getByLabel("Storage")).toBeFocused();
  // Every place the focus was at, not only the last one. The keys come as fast as the browser takes them.
  await page.evaluate(() => {
    document.addEventListener("focusin", ({ target }) => {
      const inside = (target as Element).closest("[role=dialog], [data-base-ui-focus-guard]");
      if (!inside) document.body.dataset.left = (target as Element).outerHTML;
    });
  });
  const inside = () => dialog.evaluate((element) => element.contains(document.activeElement));
  for (const key of ["Tab", "Shift+Tab"]) {
    for (let step = 0; step < 15; step += 1) {
      await page.keyboard.press(key);
      expect(await inside(), `${key}, ${step + 1}`).toBe(true);
    }
    for (let step = 0; step < 15; step += 1) await page.keyboard.press(key);
    expect(await inside()).toBe(true);
  }
  await expect(page.locator("body")).not.toHaveAttribute("data-left");
  await expectAccessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(opener).toBeFocused();
});

test("a window that just opened leaves the focus where somebody already put it", async ({ page }) => {
  await openSignedIn(page, "/money/purchases");
  const button = page.getByRole("button", { name: "Add entry" }).first();
  // Faster than the window, which takes the focus a moment after it is there.
  await button.evaluate(async (opener) => {
    await new Promise<void>((done) => {
      const observer = new MutationObserver(() => {
        const field = [...document.querySelectorAll<HTMLInputElement>("[role=dialog] input")].find((one) => one.labels?.[0]?.textContent === "Seller");
        if (!field) return;
        observer.disconnect();
        field.focus();
        done();
      });
      observer.observe(document.body, { childList: true, subtree: true });
      (opener as HTMLElement).click();
    });
    for (let frame = 0; frame < 5; frame += 1) await new Promise(requestAnimationFrame);
  });
  await expect(page.getByRole("dialog", { name: "Add entry" }).getByLabel("Seller")).toBeFocused();
});

test("a window that already has the focus itself still gives it to its first field", async ({ page }) => {
  await openSignedIn(page, "/money/purchases");
  // As after a save that was followed by opening it again: the window has the focus before it looks for a field.
  await page.getByRole("button", { name: "Add entry" }).first().evaluate(async (opener) => {
    await new Promise<void>((done) => {
      const observer = new MutationObserver(() => {
        const popup = document.querySelector<HTMLElement>("[role=dialog]");
        if (!popup?.querySelector("input")) return;
        observer.disconnect();
        popup.focus();
        done();
      });
      observer.observe(document.body, { childList: true, subtree: true });
      (opener as HTMLElement).click();
    });
  });
  await expect(page.getByRole("dialog", { name: "Add entry" }).getByRole("radio", { name: "Bought" })).toBeFocused();
});

test("a window closes with its button and with a press outside", async ({ page }) => {
  await open(page);
  const dialog = page.getByRole("dialog");
  await press(page, "Move cards");
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", { name: "Move cards" })).toBeFocused();
  await press(page, "Move cards");
  await expect(dialog).toBeVisible();
  await page.mouse.click(5, 5);
  await expect(dialog).toBeHidden();
});

test("if the opener is gone, the focus goes to the heading of the page", async ({ page }) => {
  await open(page);
  await press(page, "Delete this button");
  await press(page, "Delete now");
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(page.locator("#content h1")).toBeFocused();
});

test("a long title and a long list stay inside the window", async ({ page }) => {
  await open(page);
  await press(page, "Long window");
  const dialog = page.getByRole("dialog");
  await dialog.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)));
  const box = (await dialog.boundingBox())!;
  const size = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(size.width + 0.5);
  expect(box.y + box.height).toBeLessThanOrEqual(size.height + 0.5);
  expect(await dialog.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
  await expect(dialog.getByRole("button", { name: "Close" })).toBeInViewport();
});

/** A finger that moves in steps, as Playwright has only taps. */
async function drag(page: Page, selector: string, distance: number, end: "touchend" | "touchcancel"): Promise<void> {
  await page.locator(selector).evaluate(
    async (element, [by, last]) => {
      const box = element.getBoundingClientRect();
      const x = box.left + box.width / 2;
      const fire = (type: string, y: number) => {
        const touch = new Touch({ identifier: 1, target: element, clientX: x, clientY: y });
        const lifted = type === last;
        element.dispatchEvent(new TouchEvent(type, { bubbles: true, cancelable: true, touches: lifted ? [] : [touch], targetTouches: lifted ? [] : [touch], changedTouches: [touch] }));
      };
      const start = box.top + 10;
      fire("touchstart", start);
      for (let step = 1; step <= 10; step += 1) {
        await new Promise((resolve) => setTimeout(resolve, 30));
        fire("touchmove", start + (by * step) / 10);
      }
      await new Promise((resolve) => setTimeout(resolve, 200)); // standing still, so only the distance counts
      fire("touchmove", start + by);
      fire(last, start + by);
    },
    [distance, end] as const,
  );
}

test("a sheet can be dragged away, and comes back if the drag was short", async ({ page, browserName }) => {
  test.skip(!isPhone(page) || browserName === "webkit", "Sheets are for phones; WebKit here has no Touch() to make a finger with");
  await open(page);
  await press(page, "Move cards");
  const sheet = page.getByRole("dialog");
  await expect(sheet).toBeVisible();
  await page.waitForTimeout(400);
  await drag(page, ".sheet .grip", 40, "touchend");
  await expect(sheet).toBeVisible();
  await expect.poll(() => sheet.evaluate((element) => Math.round(element.getBoundingClientRect().bottom - window.innerHeight))).toBeLessThanOrEqual(0);
  await drag(page, ".sheet .grip", 300, "touchend");
  await expect(sheet).toBeHidden();
});

test("a menu works with the keyboard", async ({ page }) => {
  await open(page);
  const button = page.getByRole("button", { name: "More actions" });
  await button.focus();
  await page.keyboard.press("Enter");
  const menu = page.getByRole("menu", { name: "More actions" });
  await expect(menu).toBeVisible();
  await expect(button).toHaveAttribute("aria-expanded", "true");
  const inside = () => menu.evaluate((element) => element.contains(document.activeElement));
  await expect.poll(inside).toBe(true); // else the arrow keys would scroll the page
  await expectAccessible(page, ".menu");
  expect(await inside()).toBe(true);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("e"); // jumps to Edit
  await expect(menu.getByRole("menuitem", { name: "Edit" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(menu).toBeHidden();
  await expect(page.getByTestId("done")).toHaveText("Edit");
  await expect(button).toBeFocused();
  await expect(button).toHaveAttribute("aria-expanded", "false");
});

test("the button of a menu also closes it, and an entry can open a window or a page", async ({ page }) => {
  await open(page);
  const button = page.getByRole("button", { name: "Sort" });
  const menu = page.getByRole("menu");
  await button.click();
  await expect(menu).toBeVisible();
  await button.click();
  await expect(menu).toBeHidden();
  await button.click();
  await expect(menu.getByRole("menuitem", { name: "Sell" })).toBeDisabled();
  await menu.getByRole("menuitem", { name: "Move to another storage" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(button).toBeFocused();
  await button.click();
  await menu.getByRole("menuitem", { name: "Open Cards" }).click();
  await expect(page).toHaveURL(/\/cards$/);
});

test("a message can be undone, is read out, and leaves by itself", async ({ page }) => {
  await open(page);
  await press(page, "Remove one");
  const visible = page.locator(".toast", { hasText: "1 copy removed" });
  await expect(visible).toBeVisible();
  await expect(page.locator('[data-messages="status"]')).toContainText("1 copy removed");
  await expect(page.getByTestId("count")).toHaveText("2 copies");
  await expectAccessible(page);
  await visible.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByTestId("count")).toHaveText("3 copies");
  await expect(visible).toBeHidden();
  await page.mouse.move(5, 300);
  await expect(page.locator(".toast")).toHaveCount(0, { timeout: 9000 });
});

test("a failure is urgent, stays, and stands at the top while a window is open", async ({ page }) => {
  await open(page);
  await press(page, "Move cards");
  await page.getByRole("dialog").getByRole("button", { name: "Check" }).click();
  const failure = page.locator(".toast--bad");
  await expect(failure).toBeVisible();
  await expect(page.locator('[data-messages="alert"]')).toContainText("The storage is full.");
  await failure.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)));
  expect((await failure.boundingBox())!.y).toBeLessThan(60);
  await page.waitForTimeout(6500);
  await expect(failure).toBeVisible();
  await failure.getByRole("button", { name: "Close message" }).click();
  await expect(failure).toBeHidden();
  await expect(page.getByRole("dialog", { name: "Move 3 cards" })).toBeVisible();
});

test("on a phone the end of the page can be scrolled out from under all failures, also long ones", async ({ page }) => {
  test.skip(!isPhone(page), "On a phone messages have the whole width");
  await open(page);
  const under = async () => {
    await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
    const last = (await page.getByTestId("count").boundingBox())!;
    return (await page.locator(".msgs").boundingBox())!.y - last.y - last.height;
  };
  await press(page, "Fail");
  await expect(page.locator(".toast--bad")).toHaveCount(1);
  await expect.poll(under).toBeGreaterThan(0);
  await press(page, "Fail at length");
  await expect(page.locator(".toast--bad")).toHaveCount(2);
  expect((await page.locator(".msgs").boundingBox())!.height).toBeGreaterThan(200); // more than there used to be room for
  await expect.poll(under).toBeGreaterThan(0);
  const pageHeight = () => page.evaluate(() => document.documentElement.scrollHeight);
  const tall = await pageHeight();
  for (const left of [1, 0]) {
    await page.getByRole("button", { name: "Close message" }).first().click();
    await expect(page.locator(".toast--bad")).toHaveCount(left);
  }
  await expect.poll(pageHeight).toBeLessThan(tall - 200); // and the room goes again
});

test("there is one polite and one urgent area, there from the start (N-05)", async ({ page }) => {
  await open(page);
  for (const role of ["status", "alert"]) {
    const area = page.locator(`[data-messages="${role}"]`);
    await expect(area).toHaveCount(1);
    await expect(area).toHaveText("");
  }
  await page.evaluate(() => {
    const areas = [...document.querySelectorAll("[data-messages]")];
    Object.assign(window, { areas });
  });
  await press(page, "Remove one");
  await press(page, "Fail");
  await expect(page.locator('[data-messages="alert"]')).toContainText("could not be saved");
  expect(await page.evaluate(() => (window as unknown as { areas: Element[] }).areas.every((area) => area.isConnected && area.textContent !== ""))).toBe(true);
});

test("a tooltip comes at once for the keyboard and after a moment for the mouse", async ({ page, browserName }) => {
  test.skip(isPhone(page), "No tooltips on touch");
  await open(page);
  const tip = page.locator(".tip");
  await page.waitForResponse(OVERLAYS).catch(() => undefined);
  if (browserName !== "webkit") {
    await page.getByRole("button", { name: "Main action" }).focus();
    await page.keyboard.press("Tab");
    for (let step = 0; step < 12 && !(await tip.isVisible()); step += 1) await page.keyboard.press("Tab");
    await expect(tip).toHaveText("More actions");
    await page.keyboard.press("Escape");
    await expect(tip).toBeHidden();
  }
  await page.mouse.move(5, 300);
  await page.getByRole("button", { name: "More actions" }).hover();
  await expect(tip).toHaveCount(0);
  await expect(tip).toHaveText("More actions");
  await page.mouse.move(5, 300);
  await expect(tip).toBeHidden();
});

test("holding a tile opens its menu and not the card", async ({ page, browserName }) => {
  test.skip(!isPhone(page) || browserName === "webkit", "Needs a real touch, which only Chromium can send here");
  await open(page);
  const tile = page.getByRole("link", { name: "Hold me" });
  await tile.scrollIntoViewIfNeeded();
  const box = (await tile.boundingBox())!;
  const touch = await page.context().newCDPSession(page);
  const points = [{ x: box.x + 30, y: box.y + 40 }];
  await touch.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: points });
  await page.waitForTimeout(700);
  await touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await expect(page.getByRole("menu", { name: "Hold me" })).toBeVisible();
  await expect(page).toHaveURL(/dev\/components/);
});

/** Holds the file back until told. */
async function holdBack(page: Page): Promise<() => void> {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  await page.route(OVERLAYS, async (route) => {
    await gate;
    await route.continue();
  });
  return release;
}

test.describe("before the part has arrived", () => {
  test("a window shows that it is coming, then opens", async ({ page }) => {
    const release = await holdBack(page);
    await open(page);
    await press(page, "Move cards");
    await expect(page.locator(".waiting")).toContainText("Move 3 cards", { timeout: 300 });
    release();
    await expect(page.getByRole("dialog", { name: "Move 3 cards" })).toBeVisible();
    await expect(page.locator(".waiting")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: "Move cards" })).toBeFocused();
  });

  test("so do a menu, the search and a message", async ({ page }) => {
    const release = await holdBack(page);
    await open(page);
    await press(page, "More actions");
    await expect(page.locator(".menu-waiting")).toBeVisible({ timeout: 300 });
    await press(page, "More actions"); // and it can be taken back
    await expect(page.locator(".menu-waiting")).toHaveCount(0);
    await press(page, "Fail");
    await expect(page.locator('[data-messages="alert"]')).toContainText("could not be saved", { timeout: 300 });
    await page.locator(".top").getByRole("button", { name: /^(Search|Find a card)/ }).filter({ visible: true }).click();
    await expect(page.locator(".waiting")).toContainText("Search", { timeout: 300 });
    release();
    await expect(page.getByRole("combobox", { name: "Find a card, set, deck or page" })).toBeFocused();
    await expect(page.locator(".toast--bad")).toBeVisible();
  });

  test("a part that cannot be loaded says so", async ({ page }) => {
    await page.route(OVERLAYS, (route) => route.abort());
    await open(page);
    await press(page, "Move cards");
    await expect(page.getByRole("alert").filter({ hasText: "could not be loaded" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Reload the page" })).toBeVisible();
    await page.locator(".waiting").getByRole("button", { name: "Close" }).click();
    await expect(page.locator(".waiting")).toHaveCount(0);
  });
});

/** Safari uses no style sheet that has come while another one is still on its way: the window stood below the page without any style, and then flew in from the corner. */
for (const end of ["comes", "is lost"]) test(`a window never shows without its styles while other styles are on their way, and one ${end}`, async ({ page }) => {
  const waiting: (() => void)[] = [];
  const isAsked = page.waitForRequest(/\/assets\/QuickSearchList-.*\.css/);
  await page.route(/\/assets\/QuickSearchList-.*\.css/, async (route) => {
    await new Promise<void>((go) => waiting.push(go));
    await (end === "comes" ? route.continue() : route.abort());
  });
  await page.route(/\/assets\/overlays-.*\.css/, async (route) => {
    await isAsked;
    await route.continue();
  });
  await page.addInitScript(() => {
    const seen = new Set<string>();
    Object.assign(window, { seenPlaces: seen });
    const look = () => {
      requestAnimationFrame(look);
      const window = document.querySelector("[role=dialog]");
      if (window) seen.add(`${getComputedStyle(window).position}, ${Math.round(window.getBoundingClientRect().x)} from the left`);
    };
    requestAnimationFrame(look);
  });
  const hasCome = page.waitForResponse(/\/assets\/overlays-.*\.css/);
  await open(page);
  await press(page, "Move cards");
  await hasCome;
  await expect(page.getByRole("dialog", { name: "Move 3 cards" })).toBeVisible(); // and it does not wait for the other one
  await page.waitForTimeout(500);
  expect(waiting).toHaveLength(1);
  for (const go of waiting) go();
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => [...(window as unknown as { seenPlaces: Set<string> }).seenPlaces])).toEqual([expect.stringMatching(isPhone(page) ? /^relative, 0 / : /^fixed, /)]);
  await expect.poll(() => page.evaluate(() => document.adoptedStyleSheets.length)).toBe(0); // the copy is gone
});

test("a message that comes while a window closes stands where it will stay", async ({ page }) => {
  await openSignedIn(page, "/cards");
  const top = async (state: string) => page.evaluate((ending) => {
    const window = document.body.appendChild(document.createElement("div"));
    window.className = "dialog";
    if (ending) window.setAttribute("data-ending-style", "");
    const messages = document.body.appendChild(document.createElement("div"));
    messages.className = "msgs";
    messages.textContent = "A message";
    const at = messages.getBoundingClientRect().top;
    messages.remove();
    window.remove();
    return at > innerHeight / 2 ? "below" : "above";
  }, state === "closing");
  await expect.poll(() => top("open")).toBe("above"); // the styles of windows come a moment after the page
  expect(await top("closing")).toBe("below");
});

test("Tab closes an open menu and does not go on into the page behind it", async ({ page }) => {
  await open(page);
  const button = page.getByRole("button", { name: "More actions" });
  for (const key of ["Tab", "Shift+Tab"]) {
    await button.focus();
    await page.keyboard.press("Enter");
    const menu = page.getByRole("menu", { name: "More actions" });
    await expect(menu).toBeVisible();
    await expect.poll(() => menu.evaluate((element) => element.contains(document.activeElement))).toBe(true);
    await page.keyboard.press(key);
    await expect(menu).toBeHidden();
    await expect(button).toBeFocused();
  }
});
