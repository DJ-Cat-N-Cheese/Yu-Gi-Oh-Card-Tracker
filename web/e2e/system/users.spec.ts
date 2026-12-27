import { expect, type Browser, type Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, openSignedIn } from "../app/helpers";
import { test } from "../quiet";

declare const process: { pid: number }; // no Node types are installed

// Multi-user. Accounts cannot be deleted yet: every account made here has a name of its own and is deactivated
// at the end, so that it leaves nothing that can sign in.
const name = (what: string) => `e2e-${what}-${process.pid}-${test.info().project.name}`.toLowerCase().replace(/[^a-z0-9-]/g, "-");
const PASSWORD = "e2e-password-123";

async function signInAs(browser: Browser, baseURL: string, username: string): Promise<Page> {
  const context = await browser.newContext({ baseURL });
  const page = await context.newPage();
  const answer = await page.request.post("/api/v1/session", { data: { username, password: PASSWORD }, headers: { "X-OpenYuGi-Client": "web", Origin: baseURL } });
  expect(answer.status()).toBe(200);
  return page;
}

async function deactivate(admin: Page, username: string) {
  const accounts = (await (await admin.request.get("/api/v1/users", { headers: { "X-OpenYuGi-Client": "web" } })).json()) as { id: string; username: string }[];
  const account = accounts.find((one) => one.username === username);
  if (account) await change(admin, "PATCH", `/users/${account.id}`, { active: false });
}

test("an administrator makes an account, and its user sees only the own data", async ({ page, browser, baseURL }) => {
  const username = name("user");
  const collection = `Admin Only ${process.pid} ${test.info().project.name}`;
  await openSignedIn(page, "/settings?tab=users");
  await change(page, "POST", "/collections", { name: collection });
  const part = page.getByRole("region", { name: "New account" });
  await part.getByLabel("User name").fill(username);
  await part.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await part.getByRole("button", { name: "Make the account" }).click();
  await expect(page.getByRole("list", { name: "Accounts", exact: true })).toContainText(username);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  try {
    const user = await signInAs(browser, baseURL!, username);
    await user.goto("/settings");
    await expect(user.getByRole("heading", { name: "Settings" })).toBeVisible();
    const titles = user.locator(".settings nav a, .settings-folds summary h2");
    await expect(titles.first()).toBeVisible();
    const shown = (await titles.allTextContents()).map((one) => one.trim());
    expect(shown.toSorted()).toEqual(["About", "Account", "Assistants and API", "Prices"]);
    expect((await (await user.request.get("/api/v1/session")).json() as { username: string; role: string })).toMatchObject({ username, role: "user" });
    const own = await (await user.request.get("/api/v1/collections")).json() as { collections: string[] };
    expect(own.collections).not.toContain(`${collection}.json`);  // never the other account's collections
    await user.goto("/settings?tab=account");
    await expect(user.getByRole("link", { name: "Download your data" })).toBeVisible();
    await expectAccessible(user);
    await user.context().close();
  } finally {
    await deactivate(page, username);
    await change(page, "DELETE", `/collections/${encodeURIComponent(collection)}.json`, undefined);
  }
});

test("an invitation link makes one account, without signing in first", async ({ page, browser, baseURL }) => {
  const username = name("guest");
  await openSignedIn(page, "/settings?tab=users");
  await page.getByRole("region", { name: "Invitations" }).getByRole("button", { name: "Make an invitation" }).click();
  const link = await page.getByLabel("Invitation link (shown once; send it privately)").inputValue();
  expect(link).toContain("/register?invitation=");
  const context = await browser.newContext({ baseURL });
  const stranger = await context.newPage();
  try {
    await stranger.goto(link);
    const form = stranger.getByRole("form", { name: "Make an account" });
    await form.getByLabel("User name").fill(username);
    await form.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await form.getByLabel("Password again").fill(PASSWORD);
    await expectAccessible(stranger);
    await form.getByRole("button", { name: "Make the account" }).click();
    await expect(stranger).toHaveURL(/\/$/);
    expect((await (await stranger.request.get("/api/v1/session")).json() as { username: string }).username).toBe(username);
    // The same link a second time: used up.
    const again = await context.request.post("/api/v1/session/register", { data: { invitation: new URL(link).searchParams.get("invitation"), username: `${username}-2`, password: PASSWORD },
      headers: { "X-OpenYuGi-Client": "web", Origin: baseURL! } });
    expect(again.status()).toBe(403);
  } finally {
    await context.close();
    await deactivate(page, username);
  }
});

test("an account is deleted only with its name typed, waits as deleted, comes back, and can be removed for good", async ({ page }) => {
  const username = name("gone");
  await openSignedIn(page, "/settings?tab=users");
  await change(page, "POST", "/users", { username, password: PASSWORD });
  await page.reload();
  const row = page.getByRole("list", { name: "Accounts", exact: true }).getByRole("listitem").filter({ hasText: username });
  await row.getByRole("button", { name: "Delete…" }).click();
  const remove = row.getByRole("button", { name: "Delete the account" });
  await expect(remove).toBeDisabled();
  await row.getByLabel(`Type ${username} to delete this account`).fill(username);
  await remove.click();
  await expect(page.getByRole("list", { name: "Accounts", exact: true })).not.toContainText(username);
  const deleted = page.getByRole("list", { name: "Deleted accounts" }).getByRole("listitem").filter({ hasText: username });
  await expect(deleted).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await deleted.getByRole("button", { name: "Bring back" }).click();
  await expect(page.getByRole("list", { name: "Accounts", exact: true }).getByRole("listitem").filter({ hasText: username })).toContainText("Deactivated");
  // Deleted again, and removed for good.
  const accounts = (await (await page.request.get("/api/v1/users", { headers: { "X-OpenYuGi-Client": "web" } })).json()) as { id: string; username: string }[];
  const id = accounts.find((one) => one.username === username)!.id;
  await change(page, "DELETE", `/users/${id}?confirm=${username}`, undefined);
  await page.reload();
  const again = page.getByRole("list", { name: "Deleted accounts" }).getByRole("listitem").filter({ hasText: username });
  await again.getByRole("button", { name: "Remove for good…" }).click();
  await again.getByLabel(`Type ${username} to remove its data for good`).fill(username);
  await again.getByRole("button", { name: "Remove for good" }).click();
  await expect(page.getByRole("list", { name: "Deleted accounts" }).getByText(username)).toHaveCount(0);
});
