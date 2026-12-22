import { expect, type Page, test } from "@playwright/test";

import { openSignedIn } from "./helpers";

const ADDRESS = "**/api/v1/collections";

async function fillIn(page: Page): Promise<string> {
  await openSignedIn(page, "/dev/components?part=saving");
  const name = `Saving ${Math.random().toString(36).slice(2, 10)}`;
  await page.getByLabel("Name of the collection").fill(name);
  return name;
}

async function collections(page: Page): Promise<string> {
  return JSON.stringify(await (await page.request.get("/api/v1/collections")).json());
}

test("pressing Enter several times sends one change", async ({ page }) => {
  const name = await fillIn(page);
  let sent = 0;
  await page.route(ADDRESS, (route) => {
    sent += 1;
    return route.continue();
  });
  // All in one task, faster than the page can draw the busy button.
  await page.getByLabel("Name of the collection").evaluate((field: HTMLInputElement) => {
    for (let press = 0; press < 3; press += 1) field.form?.requestSubmit();
  });
  await expect(page.getByText(`${name} created`).first()).toBeVisible();
  expect(sent).toBe(1);
});

test("a change whose answer was lost is made once", async ({ page }) => {
  const name = await fillIn(page);
  const keys: (string | undefined)[] = [];
  let loseAnswer = true;
  await page.route(ADDRESS, async (route) => {
    keys.push(route.request().headers()["idempotency-key"]);
    if (!loseAnswer) return route.continue();
    loseAnswer = false;
    await route.fetch(); // the server does it
    return route.abort("connectionreset");
  });
  await page.getByRole("button", { name: "Create" }).click();
  const note = page.getByRole("alert").filter({ hasText: "nothing is done twice" });
  await expect(note).toBeVisible();
  expect(await collections(page)).toContain(name);
  await note.getByRole("button", { name: "Try again" }).click();
  // Without the key the server would refuse it: the name is taken.
  await expect(page.getByText(`${name} created`).first()).toBeVisible();
  await expect(note).toBeHidden();
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBe(keys[1]);
});

test("a refused change says so, and another input is a new change", async ({ page }) => {
  const name = await fillIn(page);
  const create = page.getByRole("button", { name: "Create" });
  await create.click();
  await expect(page.getByText(`${name} created`).first()).toBeVisible();
  await create.click();
  const note = page.getByRole("alert").filter({ hasText: "Not saved. Collection already exists" });
  await expect(note).toBeVisible();
  await page.getByLabel("Name of the collection").fill(`${name} two`);
  await create.click();
  await expect(note).toBeHidden();
  await expect(page.getByText(`${name} two created`).first()).toBeVisible();
});

test("a failure is shown even if its page was left", async ({ page }) => {
  await fillIn(page);
  await page.route(ADDRESS, async (route) => {
    await page.waitForFunction(() => document.querySelector("h1")?.textContent === "Decks"); // answered too late
    await route.fulfill({ status: 409, json: { detail: "The name is taken.", code: "conflict" } });
  });
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Decks" })).toBeVisible();
  await expect(page.getByText("Not saved. The name is taken.").first()).toBeVisible();
});
