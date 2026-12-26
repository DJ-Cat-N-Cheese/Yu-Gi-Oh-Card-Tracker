import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, openSignedIn } from "./helpers";

// The figure that is only "N copies": while the value has no price yet, "Value today" also says "N copies without a price".
const copies = async (page: Page) => Number((await page.getByRole("list", { name: "Figures" }).getByRole("listitem").filter({ hasText: /^\s*[\d,]+ cop(y|ies)\s*$/ }).textContent())!.match(/([\d,]+) cop/)![1]!.replace(",", ""));

test("a changed collection is shown without a reload", async ({ page }) => {
  await openSignedIn(page, "/dev/components?part=library");
  const tile = page.locator(".virtual .tile").first();
  await expect(tile).toBeVisible();
  const before = await copies(page);
  const add = page.getByRole("button", { name: "Add a copy of the first card" });
  await add.click();
  // Other tests add copies too, so "more" and not "one more".
  await expect.poll(() => copies(page)).toBeGreaterThan(before);
  await add.click();
  await expect.poll(async () => Number(await tile.locator(".count > [aria-hidden]").textContent())).toBeGreaterThan(1);
});

test("the same list as cards, printings and stacks", async ({ page }) => {
  await openSignedIn(page, "/dev/components?part=library");
  await expect(page.locator(".virtual .tile").first()).toBeVisible();
  await page.getByRole("radio", { name: "Equal copies" }).click({ force: true });
  const row = page.locator(".virtual .row", { hasText: "English" }).first();
  await expect(row).toHaveAttribute("data-tip", /^English, Near Mint/); // in words, but no mark for what is usual
  await expect(row.locator(".flag")).toBeVisible();
  await expect(row.locator(".mark")).toHaveCount(0);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("radio", { name: "A printing" }).click({ force: true });
  await expect(page.locator(".virtual .tile .code").first()).toContainText("DS");
});
