import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { ACCOUNT, later, openSignedIn, signIn } from "./helpers";

const name = "User name";
const password = "Password";

test("sign in, stay signed in, sign out", async ({ page, context }) => {
  await page.goto("/history");
  await expect(page.getByRole("heading", { name: "Sign in to your collection" })).toBeVisible();
  await page.getByLabel(name).fill(ACCOUNT.username);
  await page.getByLabel(password, { exact: true }).fill(ACCOUNT.password);
  await page.keyboard.press("Enter");

  await expect(page.getByRole("heading", { level: 1, name: "History", exact: true })).toBeFocused(); // the page that was asked for
  const cookie = (await context.cookies()).find((entry) => entry.name.startsWith("openyugi_session_"));
  expect(cookie).toMatchObject({ httpOnly: true, sameSite: "Strict" });
  expect(cookie!.expires).toBeGreaterThan(Date.now() / 1000);

  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "History", exact: true })).toBeVisible();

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

/** Ends the session of this browser as if another device had done it; the page itself does not know yet. */
async function endElsewhere(page: Page): Promise<void> {
  const device = await page.context().request.get("/api/v1/session/devices");
  const current = (await device.json()).find((entry: { current: boolean }) => entry.current);
  await page.request.delete(`/api/v1/session/devices/${current.id}`, { headers: { "X-OpenYuGi-Client": "web" } });
}

async function signInAgain(page: Page): Promise<void> {
  const window = page.getByRole("dialog", { name: "Sign in again" });
  await expect(window).toBeVisible();
  await expect(window.getByText("What you typed is still there.")).toBeVisible();
  await expect(window.getByLabel(name)).toBeFocused();
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await expect(window).toBeVisible();
  await window.getByLabel(name).fill(ACCOUNT.username);
  await window.getByLabel(password, { exact: true }).fill(ACCOUNT.password);
  await page.keyboard.press("Enter");
  await expect(window).toBeHidden();
}

/** Coming back to the tab makes the page ask again; the clock saves waiting for the 60 s check. */
async function noticeIt(page: Page): Promise<void> {
  await page.clock.fastForward(61_000);
}

test("nothing typed is lost when the session ends, on the page", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=fields");
  const field = page.getByLabel("Notes");
  await field.fill("Bought at the fair, two are damaged");
  await endElsewhere(page);
  await noticeIt(page);
  await signInAgain(page);
  await expect(field).toHaveValue("Bought at the fair, two are damaged");
  await expect(field).toBeFocused();
});

test("signing back in gives the field its focus even when another style sheet is still loading", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=fields");
  const field = page.getByLabel("Notes");
  await field.fill("Bought at the fair");
  await endElsewhere(page);
  await noticeIt(page);
  const [started, release] = [later(), later()];
  await page.route("**/late.css", async (route) => {
    started.resolve();
    await release.promise;
    await route.fulfill({ contentType: "text/css", body: ".late { color: green }" });
  });
  await page.route("**/api/v1/session", async (route) => {
    if (route.request().method() === "POST") {
      // As when the page loads the styles of another part while signing in.
      await page.evaluate(() => {
        const link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = "/late.css";
        document.head.append(link);
      });
      await started.promise;
    }
    await route.continue();
  });
  await signInAgain(page);
  release.resolve();
  await expect(field).toBeFocused();
  await page.keyboard.type(" today");
  await expect(field).toHaveValue("Bought at the fair today");
});

test("nothing typed is lost when the session ends, in an open window", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=windows");
  await page.getByRole("button", { name: "Move cards" }).click();
  const window = page.getByRole("dialog", { name: "Move 3 cards" });
  await window.getByLabel("Storage").fill("Red Box, third row");
  await endElsewhere(page);
  await noticeIt(page);
  await signInAgain(page);
  await expect(window.getByLabel("Storage")).toHaveValue("Red Box, third row");
  await expect(window.getByLabel("Storage")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(window).toBeHidden();
});

test("signing out on purpose clears the other tabs too", async ({ page, context }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=fields");
  await page.getByLabel("Notes").fill("Only for me");
  const other = await context.newPage();
  await other.goto("/more");
  await other.getByRole("button", { name: "Log out" }).filter({ visible: true }).first().click();
  for (const tab of [other, page]) {
    await expect(tab.getByRole("heading", { name: "Sign in to your collection" })).toBeVisible();
    await expect(tab.getByRole("dialog")).toBeHidden();
    expect(await tab.locator("body").evaluate((body) => body.querySelector(".side, .top, textarea"))).toBeNull();
  }
  await openSignedIn(other, "/more");
  await page.clock.fastForward(61_000);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange", { bubbles: true })));
  await expect(page.getByLabel("Notes")).toBeVisible();
  await expect(page.getByLabel("Notes")).not.toHaveValue("Only for me");
});

/** From now on the server calls the account by another name, as after a change on another device. */
async function rename(page: Page): Promise<void> {
  await page.route("**/api/v1/session", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: body.signed_in ? { ...body, username: "second" } : body });
  });
}

test("somebody else who signs in gets a new page, without anything of the one before", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=fields");
  await page.getByLabel("Notes").fill("Only for me");
  await page.evaluate(() => Object.assign(window, { before: true }));
  await endElsewhere(page);
  await noticeIt(page);
  await rename(page);
  await signInAgain(page);
  await expect(page.getByLabel("Notes")).toBeVisible();
  await expect(page.getByLabel("Notes")).not.toHaveValue("Only for me");
  expect(await page.evaluate(() => "before" in window)).toBe(false);
});

test("somebody else who signs in in another tab gets a new page here too", async ({ page, context }) => {
  await openSignedIn(page, "/dev/components?part=fields");
  await page.getByLabel("Notes").fill("Only for me");
  await endElsewhere(page);
  await rename(page);
  const other = await context.newPage();
  await other.goto("/more");
  await other.getByLabel(name).fill(ACCOUNT.username);
  await other.getByLabel(password, { exact: true }).fill(ACCOUNT.password);
  await other.keyboard.press("Enter");
  await expect(page.getByLabel("Notes")).not.toHaveValue("Only for me");
});

test("an answer of 401 during work shows why", async ({ page }) => {
  await page.route("**/api/v1/history/status", async (route) => { // it ends in this moment
    await page.context().clearCookies();
    await route.fulfill({ status: 401, json: { detail: "x", code: "not_authenticated" } });
  });
  await page.request.post("/api/v1/session", { data: ACCOUNT, headers: { "X-OpenYuGi-Client": "web" } });
  await page.goto("/settings");
  await expect(page.getByText("Your session has ended.")).toBeVisible();
});

/** The server goes away before the page has loaded its later files, and does not know the browser when it is back. */
test("the sign-in form is there after a restart, also if later files were never loaded", async ({ page }) => {
  await signIn(page);
  let away = false;
  await page.route("**/*", (route) => (away ? route.abort("connectionrefused") : route.continue()));
  await page.addInitScript(() => (window.requestIdleCallback = () => 0)); // nothing is fetched ahead
  await page.goto("/dev/components?part=fields");
  await page.getByLabel("Notes").fill("Two pictures wait");
  away = true;
  await page.evaluate(() => window.dispatchEvent(new Event("offline")));
  await expect(page.getByText("Connection lost, trying again")).toBeVisible();
  await page.context().clearCookies();
  away = false;
  await signInAgain(page);
  await expect(page.getByLabel("Notes")).toHaveValue("Two pictures wait");
});

test("without the file of the sign-in page it says so, and one press tries again", async ({ page, browserName }) => {
  let gone = true;
  await page.route("**/assets/SignInPage*", (route) => (gone ? route.abort() : route.continue()));
  await page.goto("/cards");
  await expect(page.getByRole("alert").filter({ hasText: "The sign-in page could not be loaded." })).toBeVisible();
  gone = false;
  await page.getByRole("button", { name: "Load again" }).click();
  await expect(page.getByLabel("Password", { exact: true })).toBeVisible({ timeout: browserName === "webkit" ? 15_000 : 5000 });
});

test("the old sign-in address never leads to another site", async ({ page }) => {
  await openSignedIn(page, "/login?next=//evil.example/x");
  expect(new URL(page.url()).pathname).toBe("/");
  expect(new URL(page.url()).hostname).toBe("127.0.0.1");
});

test("a tab whose session another tab has replaced goes on without asking", async ({ page, context }) => {
  await openSignedIn(page, "/more");
  await page.route("**/api/v1/preferences", (route) => route.fulfill({ status: 401, json: { detail: "Sign in", code: "unauthorized" } }), { times: 1 });
  await signIn(await context.newPage()); // the cookie is new; the answer to the old one is on its way
  await page.reload();
  await expect(page.getByRole("heading", { name: "More" })).toBeVisible();
  await expect(page.getByRole("dialog", { name: "Sign in again" })).toHaveCount(0);
});

test("an answer to the old session never shows the sign-in window, and what it refused is loaded again", async ({ page }) => {
  await page.addInitScript(() => {
    const seen = { window: false };
    Object.assign(window, { seen });
    new MutationObserver(() => {
      if (document.querySelector("dialog[aria-label='Sign in again']")) seen.window = true;
    }).observe(document, { childList: true, subtree: true });
  });
  await signIn(page); // no page yet: its requests would take the refusals below
  let refused = 0;
  let asked = 0;
  await page.route("**/api/v1/session", async (route) => { // slow enough to see what the page does until then
    asked++;
    await new Promise((done) => { setTimeout(done, 700); });
    await route.fallback();
  });
  await page.route("**/api/v1/collections", (route) => (refused++ === 0 ? route.fulfill({ status: 401, json: { detail: "Sign in", code: "unauthorized" } }) : route.fallback()));
  await page.goto("/cards");
  await expect.poll(() => refused).toBeGreaterThan(1); // loaded again
  expect(asked).toBeGreaterThan(1);
  await expect(page.getByRole("dialog", { name: "Sign in again" })).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { seen: { window: boolean } }).seen.window)).toBe(false);
});

test("a second refusal soon after the first does not leave the sign-in window open", async ({ page }) => {
  await signIn(page); // no page yet: its requests would take the refusals below
  let refused = 0;
  await page.route("**/api/v1/preferences", (route) => (refused++ < 2 ? route.fulfill({ status: 401, json: { detail: "Sign in", code: "unauthorized" } }) : route.continue()));
  await page.goto("/more");
  await expect.poll(() => refused).toBeGreaterThan(2);
  await expect(page.getByRole("dialog", { name: "Sign in again" })).toHaveCount(0);
});

test("the last searches are gone when the session ended by itself", async ({ page }) => {
  await openSignedIn(page, "/settings");
  const kept = () => page.evaluate(() => localStorage.getItem("openyugi-recent"));
  await page.evaluate(() => localStorage.setItem("openyugi-recent", JSON.stringify({ searches: ["dragon"], cards: [1024] })));
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  expect(await kept()).toContain("dragon");
  await page.context().clearCookies();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Sign in to your collection" })).toBeVisible();
  expect(await kept()).toBeNull();
});

test("an open page quietly renews its session and rechecks on return", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=fields");
  const notes = page.getByLabel("Notes");
  await notes.fill("Keep the draft");
  const checks: string[] = [];
  await page.route("**/api/v1/session", (route) => {
    if (route.request().headers()["x-openyugi-client"] === "web") checks.push(route.request().method());
    return route.continue();
  });
  const hour = 60 * 60 * 1000;
  // The page also asks at this address whether the server is there. That answer says nothing about the renewal.
  const renewal = page.waitForResponse((answer) => answer.url().endsWith("/api/v1/session") && answer.request().headers()["x-openyugi-client"] === "web");
  await page.clock.fastForward(hour + 100);
  await expect.poll(() => checks).toEqual(["GET"]);
  // The answer has to be there before the next hour passes: one that comes after it counts as new, and nothing is asked.
  await (await renewal).finished();
  await page.clock.runFor(1_000); // and the page has taken it
  const visible = (shown: boolean) => page.evaluate((show) => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: show ? "visible" : "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  }, shown);
  await visible(false);
  await page.clock.fastForward(hour + 100);
  expect(checks).toEqual(["GET"]);
  await visible(true);
  await expect.poll(() => checks).toEqual(["GET", "GET"]);
  await expect(notes).toHaveValue("Keep the draft");
});

test("resuming after sleep recovers from an unavailable server without signing in or submitting again", async ({ page }) => {
  await page.clock.install();
  await openSignedIn(page, "/dev/components?part=fields");
  const notes = page.getByLabel("Notes");
  await notes.fill("Unsaved work");
  // An answer that is still on its way would come after the sleep and count as new, and nothing is asked.
  await page.waitForLoadState("networkidle");
  const checks: string[] = [];
  let away = true;
  await page.route("**/api/v1/session", (route) => {
    if (route.request().headers()["x-openyugi-client"] === "web") checks.push(route.request().method());
    return away ? route.fulfill({ status: 503, contentType: "text/html", body: "Unavailable" }) : route.continue();
  });
  await page.clock.fastForward(35_000);
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
  await expect.poll(() => checks).toEqual(["GET"]);
  await expect(page.getByText("Connection lost, trying again")).toBeVisible();
  await expect(notes).toHaveValue("Unsaved work");
  await expect(page.getByRole("dialog", { name: "Sign in again" })).toHaveCount(0);
  away = false;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(page.getByText("Connection lost, trying again")).toBeHidden();
  await expect.poll(() => checks).toEqual(["GET", "GET"]);
  await expect(notes).toHaveValue("Unsaved work");
  await expect(page.getByRole("dialog", { name: "Sign in again" })).toHaveCount(0);
});
