import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, isPhone, openSignedIn } from "./helpers";

const field = (page: Page, name: string) => page.getByLabel(name, { exact: true });
const press = (page: Page) => (isPhone(page) ? "tap" : "click");

test.beforeEach(({ page }) => openSignedIn(page, "/dev/components?part=fields"));

test("an amount is read as people write it, and stands clearly after leaving", async ({ page }) => {
  const price = field(page, "Price paid");
  await price.fill("€ 1.234,5");
  await expect(price).toHaveAccessibleDescription("= €1,234.50");
  await price.blur();
  await expect(price).toHaveValue("1234.50");
  await price.fill("12,");
  await page.waitForTimeout(900);
  await expect(price).not.toHaveAttribute("aria-invalid", "true"); // it can still become right
  await price.blur();
  await expect(price).toHaveAccessibleDescription("Enter an amount, for example 12.50");
  await expect(price).toHaveValue("12,");
  await price.fill("abc"); // cannot become right any more: said without leaving
  await expect(price).toHaveAccessibleDescription("Enter an amount, for example 12.50");
});

for (const answer of ["€1.00", "€1,000.00"]) {
  test(`the first tap on ${answer} counts while the field has the focus`, async ({ page }) => {
    const price = field(page, "Price paid");
    await price.fill("");
    await price.focus();
    await page.keyboard.type("1.000");
    await page.getByRole("button", { name: answer, exact: true })[press(page)]();
    await expect(price).toHaveValue(answer === "€1.00" ? "1.00" : "1000.00");
    await expect(price).toBeFocused();
    await expect(page.getByRole("button", { name: answer, exact: true })).toHaveCount(0);
  });
}

test("what is only likely is asked, and Save waits for the answer", async ({ page }) => {
  const price = field(page, "Price paid");
  await price.fill("12€50");
  await page.getByRole("button", { name: "€12.50", exact: true })[press(page)]();
  await expect(price).toHaveValue("12.50");
  const dollars = field(page, "Price in dollars");
  await dollars.fill("€12");
  await dollars.blur();
  await expect(dollars).toHaveAccessibleDescription("Enter the amount in $, for example 12.50");
});

test("a question stays when the field is left", async ({ page }) => {
  const price = field(page, "Price paid");
  await price.fill("1.000");
  await price.blur();
  await expectAccessible(page);
  await page.getByRole("button", { name: "€1.00", exact: true })[press(page)]();
  await expect(price).toHaveValue("1.00");
});

test("a day is read, asked if two are possible, and not in the future", async ({ page }) => {
  const day = field(page, "Bought on");
  await day.fill("22.12.24");
  await expect(page.getByText("= 22 December 2024")).toBeVisible();
  const below = page.getByRole("button", { name: "Open the calendar" }).locator("xpath=following::*[self::input or self::button][1]");
  const place = (await below.boundingBox())!.y;
  await day.blur();
  await expect(day).toHaveValue("22 December 2024");
  await expect(page.getByText("22 December 2024")).toBeHidden(); // not said twice
  expect((await below.boundingBox())!.y).toBe(place); // and nothing moves
  await day.fill("03/04/2024");
  await expect(page.getByText("Which day?")).toBeVisible();
  await page.getByRole("button", { name: "4 March 2024" })[press(page)]();
  await expect(day).toHaveValue("4 March 2024");
  await day.fill("31.12.2999");
  await expect(day).toHaveAccessibleDescription("This day has not come yet");
});

test("the calendar fills the same field", async ({ page }) => {
  await expect(page.getByRole("button", { name: "Open the calendar" })).toBeVisible();
  await page.locator(".date-native").evaluate((native: HTMLInputElement) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(native, "2024-02-29");
    native.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await expect(field(page, "Bought on")).toHaveValue("29 February 2024");
});

test("a set code is found, and asked instead of guessed", async ({ page }) => {
  const code = field(page, "Set code");
  await code.fill("lob–en001");
  await expect(code).toHaveAccessibleDescription("= LOB-EN001");
  await code.fill("L0B EN001");
  await expect(page.getByText("Did you mean")).toBeVisible();
  await expect(code).toHaveValue("L0B EN001");
  await code.fill("ds10 001");
  await page.getByRole("button", { name: "DS10-DE001" })[press(page)]();
  await expect(code).toHaveValue("DS10-DE001");
});

test("Save says what is missing and what to check, and works with the first press", async ({ page }) => {
  await page.goto("/dev/components?part=basics");
  await page.getByRole("button", { name: "Save the box" })[press(page)]();
  await expect(page.locator(".toast")).toContainText("2 fields are missing: Name of the box, Paid");
  await expect(field(page, "Name of the box")).toBeFocused();
  await field(page, "Name of the box").fill("Blue Binder");
  await field(page, "Paid").fill("1.000");
  await page.getByRole("button", { name: "Save the box" })[press(page)]();
  await expect(page.locator(".toast").first()).toContainText("Check: Paid");
  await field(page, "Paid").fill("3,5");
  await page.getByRole("button", { name: "Save the box" })[press(page)]();
  await expect(page.locator(".toast", { hasText: "Blue Binder saved" })).toBeVisible();
});
