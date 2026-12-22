import { AxeBuilder } from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";

declare const process: { pid: number }; // no Node types are installed

const WEB = { "X-OpenYuGi-Client": "web" };

/** The account of the test server, see e2e/server.py. */
export const ACCOUNT = { username: "admin", password: "fictional-password" };

export async function signIn(page: Page): Promise<void> {
  const answer = await page.request.post("/api/v1/session", { data: ACCOUNT, headers: WEB });
  expect(answer.status()).toBe(200);
}

/** Sign in without the form, then open `address`. */
export async function openSignedIn(page: Page, address: string): Promise<void> {
  await signIn(page);
  await page.goto(address);
  await expect(page.locator("h1")).toBeVisible();
}

export interface TestCopy {
  card_id: number;
  set_code: string;
  rarity: string;
  quantity?: number;
  condition?: string;
  language?: string;
  first_edition?: boolean;
  storage_location?: string;
  purchase_price?: number;
}

/**
 * A collection and last choices for this test alone; all tests share one server. Call it before the page opens.
 * Returns the file name.
 */
export async function ownCollection(page: Page, name: string, copies: TestCopy[] = [], storages: string[] = []): Promise<string> {
  const file = await makeCollection(page, name, copies, storages);
  await ownPreferences(page, { collection: file });
  return file;
}

let made = 0;
export async function makeCollection(page: Page, name: string, copies: TestCopy[] = [], storages: string[] = []): Promise<string> {
  await signIn(page);
  const own = `${name} ${test.info().project.name} ${process.pid} ${made++}`;
  const path = `/collections/${encodeURIComponent(own)}.json`;
  await change(page, "POST", "/collections", { name: own });
  for (const storage of storages) await change(page, "POST", `${path}/storage`, { name: storage, type: "Binder" });
  if (copies.length > 0) await change(page, "POST", `${path}/batch`, { operations: copies.map((copy) => ({ op: "add", quantity: 1, ...copy })) });
  return `${own}.json`;
}

/** Something changes behind the back of the page: another device, the scanner, an agent. */
export async function change(page: Page, method: string, path: string, data: unknown): Promise<void> {
  const answer = await page.request.fetch(`/api/v1${path}`, { method, data, headers: WEB });
  expect(answer.ok(), await answer.text()).toBe(true);
}

export async function ownPreferences(page: Page, start: Record<string, unknown>): Promise<void> {
  const stored: Record<string, unknown> = { cards: {}, new_copies: {}, ...start };
  await page.context().route("**/api/v1/preferences", async (route) => {
    const changes = (route.request().method() === "PATCH" ? route.request().postDataJSON() : {}) as Record<string, unknown>;
    // As the server does: which ones were open before.
    const [was, former] = [stored.collection, (stored.former_collections ?? []) as unknown[]];
    if (changes.collection) Object.assign(stored, { former_collections: [...new Set([was, ...former])].filter((one) => one && one !== changes.collection), replaced_collection: null });
    for (const [key, value] of Object.entries(changes)) stored[key] = typeof value === "object" && value !== null ? { ...(stored[key] as object), ...value } : value;
    await route.fulfill({ json: stored });
  });
}

/** Nothing on the page may be wider than the window. */
export async function expectNoSidewaysScroll(page: Page): Promise<void> {
  const wide = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    const scrolls = (element: Element): boolean =>
      element.parentElement !== null && (/auto|scroll|hidden/.test(getComputedStyle(element.parentElement).overflowX) || scrolls(element.parentElement));
    return [...document.querySelectorAll("body *")]
      .filter((element) => element.getBoundingClientRect().right > width + 1 && !scrolls(element))
      .map((element) => element.outerHTML.slice(0, 120));
  });
  expect(wide).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

/** `part`: only this part, e.g. an open list; the library hides the rest of the page while it is open. */
export async function expectAccessible(page: Page, part = "html"): Promise<void> {
  // What fades in has not its contrast yet.
  await page.waitForFunction(() => document.getAnimations().every((one) => one.playState !== "running" || one.effect?.getComputedTiming().endTime === Infinity));
  // The page object is the same; only the declared type of @axe-core/playwright is behind @playwright/test.
  const axe = new AxeBuilder({ page: page as unknown as ConstructorParameters<typeof AxeBuilder>[0]["page"] }).include(part)
    // Two invisible elements of the library at the ends of an open window. They pass the focus on at once; in Safari
    // they need a role and have no name.
    .exclude("[data-base-ui-focus-guard]");
  const { violations } = await axe.analyze();
  expect(violations.map(({ id, nodes }) => `${id}: ${nodes.map((node) => node.html.slice(0, 160)).join(" | ")}`)).toEqual([]);
}

export const isPhone = (page: Page): boolean => (page.viewportSize()?.width ?? 0) < 700;

/** For an answer that comes when the test says so. */
export function later(): { promise: Promise<void>; resolve: () => void } {
  const waiting: { resolve?: () => void } = {};
  const promise = new Promise<void>((resolve) => (waiting.resolve = resolve));
  return { promise, resolve: () => waiting.resolve?.() };
}
