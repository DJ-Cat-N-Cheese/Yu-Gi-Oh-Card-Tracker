import { expect, test } from "@playwright/test";

import { ACCOUNT, openSignedIn } from "./helpers";

const name = "User name";
const password = "Password";

test("sign in, stay signed in, sign out", async ({ page, context }) => {
  await page.goto("/history");
  await expect(page.getByRole("heading", { name: "Sign in to your collection" })).toBeVisible();
  await page.getByLabel(name).fill(ACCOUNT.username);
  await page.getByLabel(password, { exact: true }).fill(ACCOUNT.password);
  await page.keyboard.press("Enter");

  await expect(page.getByRole("heading", { name: "History" })).toBeVisible(); // the page that was asked for
  const cookie = (await context.cookies()).find((entry) => entry.name === "openyugi_session");
  expect(cookie).toMatchObject({ httpOnly: true, sameSite: "Strict" });

  await page.reload();
  await expect(page.getByRole("heading", { name: "History" })).toBeVisible();

  await page.goto("/more");
  await page.getByRole("button", { name: "Log out" }).filter({ visible: true }).first().click();
  await expect(page.getByRole("heading", { name: "Sign in to your collection" })).toBeVisible();
  await expect(page.getByText("Your session has ended")).toBeHidden();
  expect((await context.request.get("/api/v1/history/status")).status()).toBe(401);
});

test("a wrong password is explained at the field", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel(name).fill(ACCOUNT.username);
  await page.getByLabel(password, { exact: true }).fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  const field = page.getByLabel(password, { exact: true });
  await expect(field).toHaveAttribute("aria-invalid", "true");
  await expect(field).toHaveAccessibleDescription("That did not match. Check both fields and try again.");
  await expect(field).toBeFocused();
  await expect(page.getByLabel(name)).toHaveValue(ACCOUNT.username);

  await page.getByRole("button", { name: "Show password" }).click();
  await expect(field).toHaveAttribute("type", "text");
});

test("after too many tries the button waits as long as the server says", async ({ page }) => {
  await page.route("**/api/v1/session", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 429, headers: { "Retry-After": "2" }, json: { detail: "Too many", code: "too_many_attempts" } })
      : route.continue(),
  );
  await page.goto("/");
  await page.getByLabel(name).fill(ACCOUNT.username);
  await page.getByLabel(password, { exact: true }).fill("wrong");
  const button = page.getByRole("button", { name: "Sign in" });
  await button.click();
  await expect(page.getByRole("alert").filter({ hasText: /./ })).toContainText("You can try again in 2 seconds");
  await expect(button).toBeDisabled();
  await expect(button).toBeEnabled({ timeout: 4000 });
  await expect(page.getByRole("alert").filter({ hasText: /./ })).toContainText("You can try again now");
});

test("a session that ended elsewhere leads to sign-in and back to the same page", async ({ page }) => {
  await openSignedIn(page, "/settings");
  await page.context().clearCookies();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Sign in to your collection" })).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/settings");
});

test("an answer of 401 during work shows why", async ({ page }) => {
  await page.route("**/api/v1/history/status", (route) => route.fulfill({ status: 401, json: { detail: "x", code: "not_authenticated" } }));
  await page.request.post("/api/v1/session", { data: ACCOUNT, headers: { "X-OpenYuGi-Client": "web" } });
  await page.goto("/settings");
  await expect(page.getByText("Your session has ended. Sign in again to go on.")).toBeVisible();
});

test("the old sign-in address never leads to another site", async ({ page }) => {
  await openSignedIn(page, "/login?next=//evil.example/x");
  expect(new URL(page.url()).pathname).toBe("/");
  expect(new URL(page.url()).hostname).toBe("127.0.0.1");
});
