import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { dragAtOnce, expectAccessible, expectNoSidewaysScroll, isPhone, middleOf, openSignedIn } from "./helpers";

const PARTS = ["basics", "fields", "windows", "cards", "rows", "choices", "charts"];
const open = (page: Page, part: string) => openSignedIn(page, `/dev/components?part=${part}`);

for (const part of PARTS) {
  test(`${part}: accessible, fits, no errors`, async ({ page }) => {
    const problems: string[] = [];
    page.on("console", (message) => message.type() === "error" && !message.text().includes("404") && problems.push(message.text()));
    page.on("pageerror", (error) => problems.push(String(error)));
    await open(page, part);
    await expect(page.locator(".dev-section").first()).toBeVisible();
    await page.waitForTimeout(300);
    await expectNoSidewaysScroll(page);
    await expectAccessible(page);
    expect(problems).toEqual([]);
  });
}

test("the grey places of a loading page change nothing but their opacity, so they are not painted anew in every frame", async ({ page }) => {
  await open(page, "basics");
  const bones = page.locator(".bone:not(.price .bone)");
  await expect(bones.first()).toBeVisible();
  const changed = await bones.evaluateAll((all) => all.flatMap((one) => one.getAnimations().flatMap((animation) =>
    (animation.effect as KeyframeEffect).getKeyframes().flatMap((frame) => Object.keys(frame).filter((name) => !["offset", "computedOffset", "easing", "composite"].includes(name))))));
  expect([...new Set(changed)]).toEqual(["opacity"]);
});

test("a long price has room in a tile at every width (N-06), and only the mark is there (N-07)", async ({ page }) => {
  await open(page, "cards");
  for (const text of ["about €12,345.00, uncertain", "€12,345.00"]) {
    const price = page.locator(".tile .price", { hasText: text }).first();
    const [box, tile] = await Promise.all([price.boundingBox(), price.locator("xpath=ancestor::li").boundingBox()]);
    expect(box!.x).toBeGreaterThanOrEqual(tile!.x - 0.5);
    expect(box!.x + box!.width).toBeLessThanOrEqual(tile!.x + tile!.width + 0.5);
  }
  const uncertain = page.locator(".tile .price--low");
  await expect(uncertain.locator(".sr")).toHaveText("about €12,345.00, uncertain");
  await expect(uncertain.locator(".price-sign")).toHaveText("≈ ");
  await expect(page.locator(".wall").first()).not.toContainText("source lists");
});

test("a card with several prices says that this is the lowest", async ({ page }) => {
  await open(page, "cards");
  await expect(page.locator(".tile", { hasText: "Azure Dragon" }).locator(".price")).toContainText("from");
  await expect(page.locator(".tile", { hasText: "Magicians' Souls" }).locator(".price")).not.toContainText("from");
});

test("marks say what is unusual, and in words on keyboard focus and while a finger is held", async ({ page, browserName }, { project }) => {
  await open(page, "cards");
  const tile = page.locator(".tile", { hasText: "Magicians' Souls" }).first();
  await expect(tile.locator(".art .mark")).toHaveText(["GD1", "1st"]); // one of them is Good, all are 1st edition
  await expect(tile.locator(".flag")).toHaveCount(2);
  await expect(tile).toContainText("English, German, Japanese");
  const words = page.locator(".tip");
  await tile.getByRole("link").focus();
  await expect(async () => {
    // The part with the bubbles comes a moment after the page.
    // Safari goes to links with Alt+Tab.
    const tab = browserName === "webkit" ? "Alt+Tab" : "Tab";
    await page.keyboard.press(`Shift+${tab}`);
    await page.keyboard.press(tab);
    await expect(words).toContainText("German, Near Mint, 1st edition", { timeout: 500 });
  }).toPass();
  await page.keyboard.press("Escape");
  await expect(words).toHaveCount(0);
  if (browserName !== "chromium" || !project.use.hasTouch) return;
  const box = (await tile.boundingBox())!;
  const point = { x: box.x + 30, y: box.y + 40 };
  const session = await page.context().newCDPSession(page);
  await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
  await expect(words).toContainText("German, Near Mint, 1st edition");
  await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await page.waitForTimeout(300);
  await expect(words).toBeVisible();
  await expect(page).toHaveURL(/components/); // the held link was not opened
});

test("a tile shows its number from two copies on, and says one", async ({ page }) => {
  await open(page, "cards");
  await expect(page.locator(".tile", { hasText: "Azure Dragon" }).locator(".count")).toHaveText("33 copies");
  const single = page.locator(".tile", { hasText: "Magicians' Souls" });
  await expect(single.locator(".count")).toHaveCount(0);
  await expect(single).toContainText("1 copy");
});

test("a new row stays marked", async ({ page }) => {
  await open(page, "rows");
  await expect(page.getByRole("listitem").filter({ hasText: "Just came in" }).getByText("New", { exact: true })).toBeVisible();
});

test("a choice whose words do not fit scrolls inside itself (N-03)", async ({ page }) => {
  await open(page, "choices");
  const choice = page.getByRole("group", { name: "Long words" });
  const box = (await choice.boundingBox())!;
  expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  await page.getByRole("radio", { name: "Rows" }).click({ force: true });
  await page.getByRole("radio", { name: "Rows" }).press("ArrowLeft");
  await expect(page.getByRole("radio", { name: "Cards" })).toBeChecked();
});

test("tabs, filters and pages", async ({ page }) => {
  await open(page, "choices");
  await page.getByRole("tab", { name: "Your copies" }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("[role=tabpanel]:not([inert])")).toHaveText("Nine printings");
  await page.getByRole("button", { name: "Rarity" }).click();
  await expect(page.getByRole("button", { name: "Rarity: Quarter Century Secret Rare" })).toBeVisible();
  await page.getByRole("button", { name: "Clear rarity" }).click();
  await expect(page.getByRole("button", { name: "Clear rarity" })).toHaveCount(0);
  const number = page.getByRole("textbox", { name: "Page, 1 to 24" });
  await number.fill("99");
  await number.press("Enter");
  await expect(number).toHaveValue("24");
  await expect(page.getByRole("button", { name: "Next page" })).toBeDisabled();
});

test("one of 1,200 sets is found by typing and can be cleared", async ({ page }) => {
  await open(page, "fields");
  const field = page.getByRole("combobox", { name: "Set" });
  await field.click();
  expect(await page.getByRole("option").count()).toBeLessThan(40);
  await field.fill("set 1187");
  await expect(page.getByRole("option")).toHaveCount(1);
  await expectAccessible(page, ".combo");
  await field.press("ArrowDown");
  await field.press("Enter");
  await expect(page.getByTestId("set")).toHaveText("Chosen: S1187");
  await page.getByRole("button", { name: "Clear set" }).click();
  await expect(page.getByTestId("set")).toHaveText("Chosen: any");
});

test("a range: with the keys, typed, and without a limit at its end", async ({ page }) => {
  await open(page, "fields");
  const from = page.getByRole("slider", { name: "Level or rank from" });
  await from.focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByTestId("level")).toHaveText("Level 5 to any");
  await page.keyboard.press("Home");
  await expect(page.getByTestId("level")).toHaveText("Level any to any");
  await page.getByLabel("To", { exact: true }).fill("8");
  await page.getByLabel("To", { exact: true }).press("Enter");
  await expect(page.getByTestId("level")).toHaveText("Level any to 8");
});

test("a quantity is typed, stepped and kept within its limits", async ({ page }) => {
  await open(page, "fields");
  const field = page.getByRole("textbox", { name: "Copies" });
  await field.fill("250");
  await field.press("Enter");
  // What does not fit is said and stays as it was typed; no other number is made of it.
  const wrong = page.getByText("Enter a whole number from 0 to 99");
  await expect(wrong).toBeVisible();
  await expect(field).toHaveValue("250");
  await expect(page.getByTestId("copies")).toHaveText("3 copies");
  await field.fill("99");
  await field.press("Enter");
  await expect(wrong).toBeHidden();
  await expect(page.getByTestId("copies")).toHaveText("99 copies");
  await field.press("ArrowDown");
  await expect(page.getByTestId("copies")).toHaveText("98 copies");
  await field.fill("many");
  await field.blur();
  await expect(wrong).toBeVisible();
  await expect(field).toHaveValue("many");
  await expect(page.getByTestId("copies")).toHaveText("98 copies");
  await field.fill("98");
  await field.press("Enter");
  await page.getByRole("button", { name: "One more" }).click();
  await expect(page.getByTestId("copies")).toHaveText("99 copies");
});

test("files of the wrong kind are refused, also when they are dropped", async ({ page }) => {
  await open(page, "fields");
  await page.locator(".file").evaluate((element) => {
    const data = new DataTransfer();
    data.items.add(new File(["x"], "cards.exe"));
    element.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: data }));
  });
  await expect(page.getByText("cards.exe is not a .csv or .json file.")).toBeVisible();
  await expect(page.getByTestId("files")).toHaveText("No file");
  await page.locator(".file").evaluate((element) => {
    const data = new DataTransfer();
    data.items.add(new File(["x"], "cards.CSV"));
    element.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: data }));
  });
  await expect(page.getByTestId("files")).toHaveText("cards.CSV");
});

test("a row leads to its page, its button does something else", async ({ page }) => {
  await open(page, "rows");
  await page.getByRole("button", { name: "More for Azure Dragon" }).click();
  await expect(page.getByRole("menuitem", { name: "Edit" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page).toHaveURL(/dev\/components/);
  const row = page.getByRole("listitem").filter({ hasText: "Azure Dragon" }).first();
  await row.locator(".num").click({ force: true }); // the link covers it, and that is the point
  await expect(page).toHaveURL(/\/cards\/1001$/);
});

test("rows are moved with the keyboard, the buttons and the mouse", async ({ page }) => {
  await open(page, "rows");
  const order = page.getByTestId("order");
  const handle = page.getByRole("button", { name: "Move Main deck", exact: true });
  await handle.scrollIntoViewIfNeeded();
  // After a move the rows glide to their new places; the next move needs the places they end at.
  const settled = () => page.evaluate(() => Promise.allSettled(document.getAnimations().map((animation) => animation.finished)));
  // What is announced says when the list is ready for the next key; a fixed time is too short on a busy machine.
  const liftAndMoveDown = async (from: number) => {
    await settled();
    await page.keyboard.press("Space");
    await expect(page.getByText(`Main deck, place ${from} of 4.`, { exact: true })).toBeAttached(); // after "lifted": the places are measured
    // The library misses a key that comes within about 20 ms of the lifting, which only a program can do.
    await expect(async () => {
      await page.keyboard.press("ArrowDown");
      await expect(page.getByText(`Main deck, place ${from + 1} of 4.`, { exact: true })).toBeAttached({ timeout: 1500 });
    }).toPass();
  };
  await handle.focus();
  await liftAndMoveDown(1);
  await page.keyboard.press("Space");
  await expect(order).toHaveText("Extra deck, Main deck, Side deck, Notes");
  await liftAndMoveDown(2);
  await page.keyboard.press("Escape");
  await expect(order).toHaveText("Extra deck, Main deck, Side deck, Notes");
  await page.getByRole("button", { name: "Move Notes up" }).click();
  await expect(order).toHaveText("Extra deck, Main deck, Notes, Side deck");
  if (isPhone(page)) return;
  await settled();
  const [from, to] = await Promise.all([page.getByRole("button", { name: "Move Side deck", exact: true }).boundingBox(), page.getByRole("button", { name: "Move Extra deck", exact: true }).boundingBox()]);
  await page.mouse.move(from!.x + 15, from!.y + 15);
  await page.mouse.down();
  await page.mouse.move(from!.x + 15, from!.y - 20, { steps: 4 });
  await page.mouse.move(to!.x + 15, to!.y + 5, { steps: 12 });
  await page.mouse.up();
  await expect(order).toHaveText("Side deck, Extra deck, Main deck, Notes");
});

test("with a finger a row is moved after holding it; a swipe scrolls", async ({ page, browserName }) => {
  test.skip(!isPhone(page) || browserName === "webkit", "Needs a real touch, which only Chromium can send here");
  await open(page, "rows");
  const order = page.getByTestId("order");
  const handle = page.getByRole("button", { name: "Move Main deck", exact: true });
  await handle.evaluate((element) => element.scrollIntoView({ block: "center" }));
  const touch = await page.context().newCDPSession(page);
  const move = async (wait: number, by: number) => {
    const box = (await handle.boundingBox())!;
    const x = box.x + 20;
    const y = box.y + 20;
    const down = touch.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
    // A swipe moves at once: waiting for the answer can take longer on a slow machine than a finger has to rest to drag.
    if (wait) {
      await down;
      await page.waitForTimeout(wait);
    }
    for (let step = 1; step <= 10; step += 1) {
      await touch.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x, y: y + (by * step) / 10 }] });
      await page.waitForTimeout(20);
    }
    await touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await down;
  };
  const before = await page.evaluate(() => window.scrollY);
  await move(0, -120);
  await expect.poll(() => page.evaluate(() => window.scrollY)).not.toBe(before);
  await expect(order).toHaveText("Main deck, Extra deck, Side deck, Notes");
  await handle.evaluate((element) => element.scrollIntoView({ block: "center" }));
  await page.waitForTimeout(300);
  await move(400, 70);
  await expect(order).toHaveText("Extra deck, Main deck, Side deck, Notes");
});

test("a heading of the table sorts, and again the other way round", async ({ page }) => {
  await open(page, "rows");
  const names = page.getByRole("table").getByRole("cell").filter({ hasText: /[A-Z]/ });
  await page.getByRole("button", { name: "Copies", exact: true }).click();
  await expect(names).toHaveText(["Hollow Wizard", "Azure Dragon", "Ember Knight"]);
  await expect(page.getByRole("columnheader", { name: "Copies" })).toHaveAttribute("aria-sort", "descending");
  await page.getByRole("button", { name: "Copies", exact: true }).click();
  await expect(names).toHaveText(["Ember Knight", "Azure Dragon", "Hollow Wizard"]);
});

test("a long list keeps few rows in the page and its place when coming back", async ({ page }) => {
  await open(page, "long");
  const rows = page.locator(".virtual .row");
  await expect(rows.first()).toBeVisible();
  expect(await rows.count()).toBeLessThan(60);
  await page.evaluate(() => window.scrollTo(0, 40_000));
  await expect(rows.first()).not.toContainText("Row 1:");
  await page.waitForTimeout(300);
  const first = await page.evaluate(() => [...document.querySelectorAll(".virtual .row")].find((row) => row.getBoundingClientRect().top > 100)!.textContent);
  await page.getByRole("listitem").filter({ hasText: first! }).getByRole("link").click();
  await expect(page).toHaveURL(/\/cards$/);
  await page.goBack();
  await expect(page.getByRole("listitem").filter({ hasText: first! })).toBeInViewport();
});

test("a long list has no holes when something opens above it", async ({ page }) => {
  await open(page, "long");
  await expect(page.locator(".virtual .row").first()).toBeVisible();
  await page.getByText("Opens above the list").click();
  await expect(page.getByText("700 px")).toBeVisible();
  for (const from of [5_000, 20_000]) {
    await page.evaluate((top) => window.scrollTo(0, top), from);
    await expect(async () => {
      const gaps = await page.evaluate(() => {
        const boxes = [...document.querySelectorAll(".virtual .row")].map((row) => row.getBoundingClientRect());
        return { above: Math.min(...boxes.map((box) => box.top)), below: window.innerHeight - Math.max(...boxes.map((box) => box.bottom)) };
      });
      expect(gaps.above).toBeLessThanOrEqual(0);
      expect(gaps.below).toBeLessThanOrEqual(0);
    }).toPass({ timeout: 2_000 });
  }
});

test("a long wall fills its columns", async ({ page }) => {
  await open(page, "long");
  await page.getByRole("radio", { name: "2,000 cards" }).click({ force: true });
  const tiles = page.locator(".virtual .tile");
  await expect(tiles.first()).toBeVisible();
  const tops = await tiles.evaluateAll((all) => all.slice(0, 3).map((tile) => Math.round(tile.getBoundingClientRect().top)));
  expect(new Set(tops).size).toBe(1);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await page.waitForTimeout(200);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect(page.getByRole("link", { name: "Card 2000" })).toBeInViewport();
});

test.describe("price history", () => {
  test("the keyboard walks through the days and reads them out", async ({ page }) => {
    await open(page, "charts");
    const chart = page.locator(".dev-section").first();
    const slider = chart.getByRole("slider");
    await expect(slider).toHaveAttribute("aria-valuetext", /^22 December 2026, about €[\d.]+, between €[\d.]+ and €[\d.]+$/);
    await slider.focus();
    await page.keyboard.press("ArrowLeft");
    await expect(chart.locator(".chart-tip")).toContainText("21 December 2026");
    await expect(slider).toHaveAttribute("aria-valuetext", /^21 December 2026/);
  });

  test("another time, another currency, and the table", async ({ page }) => {
    await open(page, "charts");
    const chart = page.locator(".dev-section").first();
    await chart.locator("label", { hasText: "Compare" }).click();
    await expect(chart.getByRole("heading", { name: "Change in percent" })).toBeVisible();
    await chart.locator("label", { hasText: "US dollar" }).click();
    await expect(chart.locator(".chart-now b")).toContainText("$");
    await chart.locator("label", { hasText: "Euro" }).click();
    await chart.locator("label", { hasText: "All" }).click();
    await chart.getByText("As a table").click();
    await expect(chart.getByRole("row").filter({ hasText: "Sold 1 for €17.00" })).toContainText("23 October 2026");
    await expectAccessible(page);
  });

  test("a finger shows a day, the page keeps its place below", async ({ page }) => {
    await open(page, "charts");
    const chart = page.locator(".dev-section").first();
    const plot = chart.locator(".chart-plot");
    await plot.scrollIntoViewIfNeeded();
    const height = (await chart.boundingBox())!.height;
    const box = (await plot.boundingBox())!;
    if (isPhone(page)) await page.touchscreen.tap(box.x + box.width * 0.8, box.y + 60);
    else await page.mouse.move(box.x + box.width * 0.8, box.y + 60);
    await expect(chart.locator(".chart-tip")).toBeVisible();
    expect((await chart.boundingBox())!.height).toBe(height);
  });

  test("an unconfirmed version is a range without comparison (N-01), and empty times offer a way out", async ({ page }) => {
    await open(page, "charts");
    const unsure = page.locator(".dev-section").nth(2);
    await expect(unsure.locator(".chart-now b")).toHaveText(/^€[\d.]+ to €[\d.]+$/);
    await expect(unsure.locator(".chart-stroke")).toHaveCount(0);
    await expect(unsure.getByRole("radio", { name: "Compare" })).toBeDisabled();
    const old = page.locator(".dev-section").nth(3);
    await old.getByRole("button", { name: "Show all" }).click();
    await expect(old.locator(".chart-svg")).toBeVisible();
    await page.locator(".dev-section").nth(4).getByRole("button", { name: "Enter a price" }).click();
    await expect(page.locator(".toast")).toContainText("Enter a price");
  });
});

test("a row that is only there to be ticked is ticked anywhere, and its number field still works", async ({ page }) => {
  await open(page, "rows");
  const row = page.getByRole("listitem").filter({ hasText: "With a tick box" });
  const box = row.getByRole("checkbox");
  const { width, height } = (await row.boundingBox())!;
  const before = await box.isChecked();
  for (const [index, part] of [0.15, 0.35, 0.5].entries()) {
    await row.click({ position: { x: width * part, y: height / 2 } });
    expect(await box.isChecked()).toBe(index % 2 === 0 ? !before : before);
  }
  await row.getByRole("button", { name: "One more" }).click();
  expect(await box.isChecked()).toBe(!before);
});

test("the mouse resting on a small card picture shows it large, a finger does not", async ({ page }) => {
  await open(page, "cards");
  const tile = page.getByRole("listitem").filter({ hasText: "Azure Dragon" }).first();
  if (isPhone(page)) {
    await tile.getByRole("link").dispatchEvent("pointerover", { pointerType: "touch", bubbles: true });
    await page.waitForTimeout(800);
    return expect(page.locator(".large-picture")).toHaveCount(0);
  }
  await tile.hover();
  await expect(page.locator(".large-picture")).toHaveAttribute("src", /size=large/);
  await page.keyboard.press("Escape");
  await expect(page.locator(".large-picture")).toHaveCount(0);
});

test("a card dragged so fast that nothing was drawn lands where it was let go", async ({ page }) => {
  await open(page, "rows");
  const card = (name: string) => page.getByRole("button", { name, exact: true });
  await card("Crimson").scrollIntoViewIfNeeded();
  await dragAtOnce(page, await middleOf(card("Crimson")), await middleOf(card("Azure")));
  await expect(page.getByRole("list", { name: "Left area" }).getByRole("button")).toHaveText(["Amber", "Crimson", "Azure"]);
});

test("while something takes long the spinner has its place: before the words with an icon, else instead of them", async ({ page }) => {
  await openSignedIn(page, "/dev/components?part=basics");
  const buttons = page.getByRole("region", { name: "Buttons" });
  for (const name of ["Saving", "Save copy", "Import"]) {
    const button = buttons.getByRole("button", { name, exact: true }); // it keeps its name
    await expect(button.locator(".spin")).toBeVisible();
    const looks = await button.evaluate((element) => {
      const words = document.createRange();
      words.selectNodeContents(element.lastChild!);
      const [text, spinner] = [words.getBoundingClientRect(), element.querySelector(".spin")!.getBoundingClientRect()];
      const { webkitTextFillColor: fill } = getComputedStyle(element);
      const width = element.getBoundingClientRect().width;
      element.querySelector<HTMLElement>(".spin")!.style.display = "none";
      return { isHidden: fill === "rgba(0, 0, 0, 0)", isBeside: spinner.right <= text.left, isSameWidth: Math.abs(element.getBoundingClientRect().width - width) < 0.5 };
    });
    expect(looks, name).toEqual(name === "Import" ? { isHidden: false, isBeside: true, isSameWidth: true } : { isHidden: true, isBeside: false, isSameWidth: true });
  }
});
