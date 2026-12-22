import { AxeBuilder } from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

/** The account of a fresh installation; the test server has no other data. */
export const ACCOUNT = { username: "admin", password: "admin" };

/** Sign in without the form, then open `address`. */
export async function openSignedIn(page: Page, address: string): Promise<void> {
  const answer = await page.request.post("/api/v1/session", { data: ACCOUNT, headers: { "X-OpenYuGi-Client": "web" } });
  expect(answer.status()).toBe(200);
  await page.goto(address);
  await expect(page.locator("h1")).toBeVisible();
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
  // The page object is the same; only the declared type of @axe-core/playwright is behind @playwright/test.
  const axe = new AxeBuilder({ page: page as unknown as ConstructorParameters<typeof AxeBuilder>[0]["page"] }).include(part)
    // Two invisible elements of the library at the ends of an open window. They pass the focus on at once; in Safari
    // they need a role and have no name.
    .exclude("[data-base-ui-focus-guard]");
  const { violations } = await axe.analyze();
  expect(violations.map(({ id, nodes }) => `${id}: ${nodes.map((node) => node.html.slice(0, 160)).join(" | ")}`)).toEqual([]);
}

export const isPhone = (page: Page): boolean => (page.viewportSize()?.width ?? 0) < 700;
