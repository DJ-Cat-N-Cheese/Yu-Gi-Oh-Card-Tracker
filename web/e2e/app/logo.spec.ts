import { expect } from "@playwright/test";

import { test } from "../quiet";
import { isPhone, openSignedIn } from "./helpers";

test("the icons for the browser tab and the home screen are there", async ({ page, request }) => {
  await page.goto("/");
  const links = await page.locator("link[rel~=icon], link[rel=apple-touch-icon], link[rel=manifest]").evaluateAll((all) => all.map((link) => (link as HTMLLinkElement).href));
  expect(links.length).toBeGreaterThanOrEqual(3);
  const manifest = await (await request.get(links.find((link) => link.endsWith(".webmanifest"))!)).json();
  for (const address of [...links, ...manifest.icons.map((icon: { src: string }) => new URL(icon.src, page.url()).href)]) {
    const answer = await request.get(address);
    expect(answer.status(), address).toBe(200);
    expect(answer.headers()["content-type"], address).not.toContain("html"); // the page answers unknown addresses
  }
});

test("the large logo is loaded only where it is shown", async ({ page }) => {
  const loaded: string[] = [];
  page.on("request", (sent) => loaded.push(sent.url()));
  await page.goto("/");
  await expect(page.getByRole("img", { name: "OpenYuGi" }).filter({ visible: true })).toHaveCount(1);
  await page.waitForLoadState("networkidle");
  const large = () => loaded.filter((url) => /sign-in.*\.svg/.test(url)).length;
  expect(large()).toBe(isPhone(page) || page.viewportSize()!.width < 900 ? 0 : 1);
  loaded.length = 0;
  await openSignedIn(page, "/cards");
  expect(large()).toBe(0);
});
