import { expect, type Page, type Route } from "@playwright/test";

import { test } from "../quiet";
import { openSignedIn } from "./helpers";

const ADDRESS = "**/api/v1/collections";

/** Catches the change only; the frame reads the list from the same address. */
const onCreate = (page: Page, handle: (route: Route) => unknown) =>
  page.route(ADDRESS, async (route) => void (await (route.request().method() === "POST" ? handle(route) : route.fallback())));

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
  await onCreate(page, (route) => {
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
  await onCreate(page, async (route) => {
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

for (const [status, detail] of [[401, "Sign in"], [429, "Too many requests"]] as const) {
  test(`after a lost answer, a refusal with ${status} does not end the change`, async ({ page }) => {
    const name = await fillIn(page);
    const keys: (string | undefined)[] = [];
    await onCreate(page, async (route) => {
      keys.push(route.request().headers()["idempotency-key"]);
      if (keys.length === 1) {
        await route.fetch(); // the server does it
        return route.abort("connectionreset");
      }
      return keys.length === 2 ? route.fulfill({ status, json: { detail, code: "refused" } }) : route.continue();
    });
    await page.getByRole("button", { name: "Create" }).click();
    await page.getByRole("alert").getByRole("button", { name: "Try again" }).click();
    const note = page.getByRole("alert").filter({ hasText: "not known yet whether this was saved" });
    await expect(note).toBeVisible();
    // A 401 that is only in the test does not open the sign-in window: the session is there.
    await note.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByText(`${name} created`).first()).toBeVisible();
    await expect(note).toBeHidden();
    expect(keys).toHaveLength(3);
    expect(new Set(keys).size).toBe(1);
  });
}

test("another change does not take an unknown one away", async ({ page }) => {
  const name = await fillIn(page);
  await onCreate(page, (route) => (route.request().postData()?.includes(`${name} two`) ? route.continue() : route.abort("connectionreset")));
  const create = page.getByRole("button", { name: "Create" });
  const note = page.getByRole("alert").filter({ hasText: "nothing is done twice" });
  await create.click();
  await expect(note).toBeVisible();
  await page.getByLabel("Name of the collection").fill(`${name} two`);
  await create.click();
  await expect(page.getByText(`${name} two created`).first()).toBeVisible();
  await expect(note).toBeVisible();
});

test("if the server cannot say, somebody looks and decides", async ({ page }) => {
  const name = await fillIn(page);
  const keys: (string | undefined)[] = [];
  await onCreate(page, (route) => {
    keys.push(route.request().headers()["idempotency-key"]);
    if (keys.length > 2) return route.continue();
    return route.fulfill({ status: 409, json: { detail: "Unknown", code: "outcome_unknown" }, headers: { "Idempotency-Replayed": "true" } });
  });
  const create = page.getByRole("button", { name: "Create" });
  const note = page.getByRole("alert").filter({ hasText: "Look before you do it again" });
  await create.click();
  await note.getByRole("button", { name: "It is saved" }).click();
  await expect(note).toBeHidden();
  const field = page.getByLabel("Name of the collection");
  await expect(field).toHaveValue(""); // as after every save, so nobody sends it again by accident
  await field.fill(name);
  await create.click();
  await note.getByRole("button", { name: "Do it again" }).click();
  await expect.poll(() => collections(page)).toContain(name);
  expect(new Set(keys).size).toBe(3); // each time a person's decision
});

test("leaving the page with an unknown change says what to do", async ({ page }) => {
  await fillIn(page);
  await onCreate(page, (route) => route.abort("connectionreset"));
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "nothing is done twice" })).toBeVisible();
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByText("It may already be saved. Look before you do it again.").first()).toBeVisible();
});

test("a refused change says so, and another input is a new change", async ({ page }) => {
  const name = await fillIn(page);
  const create = page.getByRole("button", { name: "Create" });
  await create.click();
  await expect(page.getByText(`${name} created`).first()).toBeVisible();
  await page.getByLabel("Name of the collection").fill(name);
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
  await onCreate(page, async (route) => {
    await page.waitForFunction(() => document.querySelector("h1")?.textContent === "Decks"); // answered too late
    await route.fulfill({ status: 409, json: { detail: "The name is taken.", code: "conflict" } });
  });
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByRole("link", { name: "Decks" }).filter({ visible: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Decks" })).toBeVisible();
  await expect(page.getByText("Not saved. The name is taken.").first()).toBeVisible();
});
