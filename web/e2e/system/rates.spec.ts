import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { animationsDone, change, expectAccessible, expectNoSidewaysScroll, later, openSignedIn } from "../app/helpers";
import type { components } from "../../src/api/schema";
import { line, message, record } from "../money/helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

// All projects share one server: each has a currency of its own. The rates of the demo data are invented.
const OWN: Record<string, [string, string]> = { "chromium-390": ["SEK", "11"], "chromium-820": ["CZK", "25"], "chromium-1440": ["PLN", "4"], "webkit-390": ["DKK", "7.5"], "webkit-1440": ["NOK", "12"] };
const own = () => OWN[test.info().project.name] ?? ["HUF", "400"];
const shot = async (page: Page, name: string) => {
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/rates-${name}-${test.info().project.name}.png` });
};
const byHand = (page: Page) => page.getByRole("list", { name: "Rates entered by hand" });
const dialog = (page: Page) => page.getByRole("dialog", { name: "Exchange rate" });

/** Without signing in once more, which would end the session of the open page. */
const entryOf = async (page: Page, id: string) => (await page.request.get(`/api/v1/money/entries/${id}`)).json() as Promise<components["schemas"]["EntryDetail"]>;

async function openRates(page: Page): Promise<void> {
  await openSignedIn(page, "/updates");
  await openFold(page);
}
/** The questions of other tests come in above and can move it away under the pointer. */
async function openFold(page: Page): Promise<void> {
  const list = page.getByRole("list", { name: "Exchange rates today" });
  await expect(async () => {
    if (!(await list.isVisible())) await page.getByText("Exchange rates", { exact: true }).last().click();
    await expect(list).toBeVisible({ timeout: 1000 });
  }).toPass();
}
async function enter(page: Page, currency: string, day: string, value: string): Promise<void> {
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption(currency);
  await dialog(page).getByLabel("Day").fill(day);
  await dialog(page).getByLabel(`${currency} for 1 €`).fill(value);
}
const words = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
/** On a busy computer a save takes seconds. */
const expectSaved = (page: Page) => expect(dialog(page)).toHaveCount(0, { timeout: 15_000 });
const save = (page: Page) => dialog(page).getByRole("button", { name: "Save" }).click();

test("a rate by hand counts, reaches saved orders only when asked, and each step can be undone", async ({ page }) => {
  const [currency, listed] = own();
  const turn = test.info().repeatEachIndex * 3 + test.info().retry; // each run has a Saturday of its own
  const [friday, day] = [8, 9].map((past) => new Date(Date.UTC(2026, 9, 1 + past + 7 * (turn % 10))).toISOString().slice(0, 10)) as [string, string];
  const order = await record(page, { type: "buy", date: day, currency, lines: [line(1, 1, "100.00")] });
  const typed = await record(page, { type: "buy", date: day, currency, fx_rate: "0.5", lines: [line(1, 1, "100.00")] });
  expect(await entryOf(page, order)).toMatchObject({ fx_source: "ecb", fx_day: friday });
  const before = (await entryOf(page, order)).fx_rate;

  await openRates(page);
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption(currency);
  await dialog(page).getByLabel("Day").fill(day);
  const field = dialog(page).getByLabel(`${currency} for 1 €`);
  await expect(field).toHaveValue(listed); // nothing to look up
  await expect(dialog(page)).toContainText(`European Central Bank, ${words(friday)}: ${listed}`);
  await field.fill("0,05");
  await expect(dialog(page)).toContainText("Is it the rate for 1 €?");
  await expectAccessible(page, ".dialog");
  await shot(page, "dialog");
  await field.fill((Number(listed) * 1.1).toFixed(2).replace(".", ","));
  await expect(dialog(page)).not.toContainText("Is it the rate for 1 €?");
  await save(page);
  await expectSaved(page);
  await expect(byHand(page).getByRole("listitem").filter({ hasText: `${currency}, ${words(day)}` })).toBeVisible();
  expect((await entryOf(page, order)).fx_rate).toBe(before);

  await expectNoSidewaysScroll(page);
  await shot(page, "offer");
  await message(page).getByRole("button", { name: "Use for 1 saved order" }).click();
  await expect(message(page)).toContainText("New rate for 1 purchase or sale");
  expect(await entryOf(page, order)).toMatchObject({ fx_source: "hand", fx_day: day });
  expect((await entryOf(page, typed)).fx_rate).toBe("0.5");
  await message(page).getByRole("button", { name: "Undo" }).first().click();
  await expect(message(page)).toContainText("Undone: New rate for 1 purchase or sale");
  expect((await entryOf(page, order)).fx_rate).toBe(before);
  await message(page).getByRole("button", { name: "Close message" }).first().focus(); // where the focus may stay after Undo
  await page.keyboard.press("ControlOrMeta+z"); // the step before
  await expect(byHand(page).getByText(`${currency}, ${words(day)}`)).toHaveCount(0);
});

test("the rate of the European Central Bank can be used again", async ({ page }) => {
  const [currency, listed] = own();
  await openRates(page);
  const value = listed + (listed.includes(".") ? "5" : ".5");
  await enter(page, currency, "2.11.2026", value);
  await save(page);
  const row = byHand(page).getByRole("listitem").filter({ hasText: `${currency}, 2 Nov 2026` });
  await expectSaved(page);
  await expect(row).toContainText(`ECB: ${listed}`);
  await expect(row.getByText(value, { exact: true })).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await row.evaluate((element) => element.scrollIntoView({ block: "center" }));
  await shot(page, "by-hand");
  await row.getByRole("button", { name: /^Use the ECB rate again/ }).click();
  await expect(row).toHaveCount(0);
  await message(page).getByRole("button", { name: "Undo" }).first().click();
  await expect(row).toHaveCount(1);
  await row.getByRole("button", { name: `${currency}, 2 Nov 2026`, exact: true }).click();
  await dialog(page).getByRole("button", { name: `Use the ECB rate again: ${listed}` }).click();
  await expect(row).toHaveCount(0);
});

test("a rate typed just when the known one comes is the typed one", async ({ page }) => {
  const [currency, listed] = own();
  await openRates(page);
  let answer!: () => void;
  const answered = new Promise<void>((done) => (answer = done));
  await page.route(/exchange-rates\/[A-Z]+\?date=2026-11-03/, async (route) => {
    await answered;
    await route.continue();
  });
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption(currency);
  await dialog(page).getByLabel("Day").fill("3.11.2026");
  const field = dialog(page).getByLabel(`${currency} for 1 €`);
  await expect(field).toHaveValue("");
  await field.focus();
  answer();
  await expect(field).toHaveValue(listed);
  const typed = `${Number(listed) + 0.25}`;
  await page.keyboard.type(typed);
  await expect(field).toHaveValue(typed);
});

test("what is typed takes the place of the known rate, however somebody gets into the field", async ({ page }) => {
  const [currency, listed] = own();
  await openRates(page);
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption(currency);
  const field = dialog(page).getByLabel(`${currency} for 1 €`);
  const typed = `${Number(listed) + 0.25}`;
  for (const [day, enterField] of [["4.11.2026", () => field.evaluate((input) => input.focus())], ["5.11.2026", () => field.click()]] as const) {
    await dialog(page).getByLabel("Currency").selectOption("GBP"); // and back: nothing is typed any more
    await dialog(page).getByLabel("Currency").selectOption(currency);
    await dialog(page).getByLabel("Day").fill(day);
    await expect(field).toHaveValue(listed);
    await enterField();
    await expect.poll(() => field.evaluate((input: HTMLInputElement) => input.selectionEnd! - input.selectionStart!)).toBe(listed.length);
    await page.keyboard.type(typed);
    await expect(field).toHaveValue(typed);
  }
});

test("typing immediately replaces a listed rate, but an intentional cursor position is kept", async ({ page }) => {
  const [currency, listed] = own();
  await openRates(page);
  await page.getByRole("button", { name: "Enter a rate" }).click();
  const field = dialog(page).getByLabel(`${currency} for 1 €`);
  const start = async () => {
    await dialog(page).getByLabel("Currency").selectOption("GBP");
    await dialog(page).getByLabel("Currency").selectOption(currency);
    await dialog(page).getByLabel("Day").fill("5.11.2026");
    await expect(field).toHaveValue(listed);
    await field.click();
  };
  await start();
  await page.keyboard.type("12.25");
  await expect(field).toHaveValue("12.25");

  await start();
  await page.keyboard.insertText("12.25");
  await expect(field).toHaveValue("12.25");

  await start();
  for (const _ of listed) await page.keyboard.press("ArrowRight");
  await page.keyboard.type("1");
  await expect(field).toHaveValue(`${listed}1`);

  await start();
  await field.click();
  await page.keyboard.type("2");
  await expect(field).toHaveValue(`${listed}2`);
});

test("dragging over a digit with the press that goes into the field marks that part only", async ({ page }) => {
  const [currency, listed] = ["HUF", "400"]; // long enough to mark only a part
  await openRates(page);
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption(currency);
  await dialog(page).getByLabel("Day").fill("6.11.2026");
  const field = dialog(page).getByLabel(`${currency} for 1 €`);
  await expect(field).toHaveValue(listed);
  const box = (await field.boundingBox())!;
  // From behind the rate back into it: over its last digits, not over all of them.
  const width = await field.evaluate((input: HTMLInputElement) => {
    const style = getComputedStyle(input);
    const paint = document.createElement("canvas").getContext("2d")!;
    paint.font = `${style.fontSize} ${style.fontFamily}`;
    return { start: parseFloat(style.paddingLeft) + parseFloat(style.borderLeftWidth), text: paint.measureText(input.value).width };
  });
  await page.mouse.move(box.x + width.start + width.text + 20, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + width.start + width.text / 2, box.y + box.height / 2, { steps: 4 });
  await page.mouse.up();
  const marked = await field.evaluate((input: HTMLInputElement) => input.selectionEnd! - input.selectionStart!);
  expect(marked).toBeGreaterThan(0);
  expect(marked).toBeLessThan(listed.length);
});

test("a press into the field that is let go beside it still marks the whole rate", async ({ page }) => {
  const [currency, listed] = ["HUF", "400"];
  await openRates(page);
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption(currency);
  await dialog(page).getByLabel("Day").fill("6.11.2026");
  const field = dialog(page).getByLabel(`${currency} for 1 €`);
  await expect(field).toHaveValue(listed);
  const box = (await field.boundingBox())!;
  await page.mouse.move(box.x + box.width - 4, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width + 6, box.y + box.height / 2);
  await page.mouse.up();
  await page.keyboard.type("5");
  await expect(field).toHaveValue("5");
});

test("a currency the bank does not have, and what is no rate", async ({ page }) => {
  await openRates(page);
  await page.getByRole("button", { name: "Enter a rate" }).click();
  await dialog(page).getByLabel("Currency").selectOption("Another currency");
  await save(page);
  await expect(dialog(page)).toContainText("Enter its three letters, for example TWD");
  const code = `T${"ABCDEFGHIJ"[test.info().project.name.length % 10]}${"ABCDEFGHIJ"[test.info().retry % 10]}`;
  await dialog(page).getByLabel("Its three letters").fill(code.toLowerCase());
  await expect(dialog(page)).toContainText("Not known for this day");
  await save(page);
  await expect(dialog(page)).toContainText("Enter a rate, for example 1.08");
  await dialog(page).getByLabel(`${code} for 1 €`).fill("36,5");
  await save(page);
  const row = byHand(page).getByRole("listitem").filter({ hasText: code });
  await expect(row).toContainText("36.5");
  await expect(row).toContainText("Not from the ECB");
  await row.getByRole("button", { name: /^Remove/ }).click();
  await expect(row).toHaveCount(0);
});

test("on a slow line it is saved once, and a rate that another device changed is not taken back", async ({ page }) => {
  const [currency] = own();
  const at = `/exchange-rates/${currency}/2026-11-10`;
  const answer = later();
  let sent = 0;
  await page.route(`**/api/v1${at}`, async (route) => {
    sent++;
    if (sent === 1) return route.abort(); // the line is cut
    await answer.promise;
    return route.continue();
  });
  await openRates(page);
  await enter(page, currency, "10.11.2026", "9");
  await save(page);
  await expect(dialog(page).getByRole("alert")).toContainText("Try again");
  await expect(byHand(page).getByText(`${currency}, 10 Nov 2026`)).toHaveCount(0);
  await dialog(page).getByRole("button", { name: "Try again" }).click();
  await expect(dialog(page).getByRole("button", { name: "Save" })).toHaveAttribute("aria-busy", "true");
  answer.resolve();
  await expectSaved(page);
  await expect(byHand(page).getByText(`${currency}, 10 Nov 2026`)).toBeVisible();
  expect(sent).toBe(2);

  await change(page, "PUT", at, { per_eur: "8" }); // another device
  await message(page).getByRole("button", { name: "Undo" }).first().click();
  await expect(message(page)).toContainText("Cannot be undone");
  await expect(byHand(page).getByRole("listitem").filter({ hasText: `${currency}, 10 Nov 2026` })).toContainText("8");
  await page.unroute(`**/api/v1${at}`);
  await change(page, "DELETE", at, undefined);
});

test("says where the rates are from, and when none came", async ({ page }) => {
  const [currency] = own();
  let more: object = {};
  await page.route("**/api/v1/exchange-rates", async (route) => {
    const answer = await route.fetch();
    const json = await answer.json() as { today: object[] };
    const day = (json.today[0] as { day: string }).day;
    // The demo data has no dollar, for the sake of other tests.
    await route.fulfill({ json: { ...json, on: true, by_hand: [], without_rate: 0, used: [currency], today: [...json.today, { currency: "USD", day, per_eur: "1.1234", eur: "0.890154887", source: "ecb" }], ...more } });
  });
  await openRates(page);
  const today = page.getByRole("list", { name: "Exchange rates today" });
  await expect(today.getByRole("listitem").first()).toContainText("USD");
  await expect(today.getByRole("listitem").nth(1)).toContainText(currency);
  await expect(page.getByText(/^European Central Bank, \d/)).toBeVisible();
  await expectAccessible(page);
  await page.getByText("Exchange rates", { exact: true }).last().evaluate((element) => element.scrollIntoView({ block: "center" }));
  await shot(page, "page");
  await page.getByRole("button", { name: /more currencies/ }).click();
  await expect(today).toContainText("HUF");
  await page.getByRole("button", { name: "Fewer currencies" }).click();
  await expect(today).not.toContainText("HUF");

  more = { newest_day: "2026-10-01", problem: "European Central Bank: no connection", without_rate: 3, hand_problem: "rates-by-hand.json is damaged" };
  await page.reload();
  await openFold(page);
  await expect(page.getByText(/No newer rates came\. The last ones are from 1 Oct 2026: European Central Bank: no connection/)).toBeVisible();
  await expect(page.getByText("3 purchases and sales without an exchange rate")).toBeVisible();
  await expect(page.getByText(/entered by hand cannot be read/)).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("the reply to a closed rate leaves the reopened form alone", async ({ page }) => {
  const [currency, value] = own();
  await openRates(page);
  await enter(page, currency, "2024-06-05", value);
  const [asked, release] = [later(), later()];
  await page.route(`**/exchange-rates/${currency}/2024-06-05`, async (route) => {
    if (route.request().method() !== "PUT") return route.continue();
    asked.resolve();
    await release.promise;
    await route.continue();
  });
  await save(page);
  await asked.promise;
  await dialog(page).getByRole("button", { name: "Cancel" }).click();
  await expect(dialog(page)).toHaveCount(0);
  await enter(page, currency, "2024-06-06", "18.25");
  release.resolve();
  await expect(page.locator(".toast", { hasText: `1 € = ${value} ${currency}` })).toBeVisible();
  await animationsDone(page);
  expect(await dialog(page).isVisible()).toBe(true);
  await expect(dialog(page).getByLabel(`${currency} for 1 €`)).toHaveValue("18.25");
});
