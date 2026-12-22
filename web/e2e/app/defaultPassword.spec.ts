import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { ACCOUNT, expectAccessible, openSignedIn } from "./helpers";

/** The test server has an own password; its answers are changed to those of a new installation. */
async function asNewInstallation(page: Page): Promise<{ changes: unknown[] }> {
  const seen = { changes: [] as unknown[] };
  let isDefault = true;
  await page.route("**/api/v1/session", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, default_password: body.signed_in && isDefault } });
  });
  await page.route("**/api/v1/session/account", async (route) => {
    seen.changes.push(route.request().postDataJSON());
    isDefault = false;
    await route.fulfill({ json: { signed_in: true, username: "admin", default_password: false } });
  });
  return seen;
}

test("after signing in, a new installation asks for an own password, and Later works", async ({ page }) => {
  const seen = await asNewInstallation(page);
  await page.goto("/");
  await page.getByLabel("User name").fill(ACCOUNT.username);
  await page.getByLabel("Password", { exact: true }).fill(ACCOUNT.password);
  await page.keyboard.press("Enter");
  const window = page.getByRole("dialog", { name: "Choose your own password" });
  await expect(window).toBeVisible();
  await expectAccessible(page);
  await window.getByRole("button", { name: "Later" }).click();
  await expect(window).toBeHidden();

  // It stays on Home, and nowhere else.
  await page.getByRole("button", { name: "Choose a password" }).click();
  await window.getByLabel("New password", { exact: true }).fill("short");
  await window.getByRole("button", { name: "Save password" }).click();
  await expect(window.getByLabel("New password", { exact: true })).toHaveAccessibleDescription(/Use at least 8 characters/);
  await expect(window.getByLabel("The same again")).toHaveAccessibleDescription("The two passwords differ.");
  expect(seen.changes).toEqual([]);
  await window.getByLabel("New password", { exact: true }).fill("a long password");
  await window.getByLabel("The same again").fill("a long password");
  await page.keyboard.press("Enter");
  await expect(window).toBeHidden();
  await expect(page.getByText("Password changed.").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Choose a password" })).toBeHidden();
  expect(seen.changes).toEqual([{ username: "admin", current_password: "admin", new_password: "a long password" }]);
});

test("the note does not follow to other pages, and an own password is not asked about", async ({ page }) => {
  await openSignedIn(page, "/");
  await expect(page.getByRole("button", { name: "Choose a password" })).toBeHidden();
  await asNewInstallation(page);
  await page.reload();
  await expect(page.getByRole("button", { name: "Choose a password" })).toBeVisible();
  await expect(page.getByRole("dialog")).toBeHidden(); // only right after signing in
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Choose a password" })).toBeHidden();
});
