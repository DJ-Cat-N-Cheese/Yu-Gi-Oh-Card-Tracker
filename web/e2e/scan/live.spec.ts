import { openSignedIn, tapAsItComes } from "../app/helpers";
import { fakeCamera } from "./fakeCamera";
import { emptySession, expect, scanned, test } from "./session";

test("review of scanned cards: a card scanned elsewhere does not come under a resting mouse", async ({ page, context, hasTouch }) => {
  test.skip(hasTouch, "a mouse");
  await emptySession(page, "Resting mouse");
  const other = await context.newPage();
  await fakeCamera(other);
  await openSignedIn(other, "/");
  await scanned(other, { number: 71 }, { number: 72 });
  await page.goto("/scan/session");
  const rows = page.getByRole("list", { name: "Scanned cards" }).getByRole("listitem");
  await expect(rows).toHaveCount(2);
  await rows.first().getByRole("button", { name: /^More for/ }).hover();
  await scanned(other, { number: 73 });
  await expect(page.getByRole("button", { name: "Select all 3" })).toBeVisible();
  await expect(rows).toHaveCount(2);
  await page.mouse.move(5, 5);
  await expect(rows).toHaveCount(3);
});

for (const [how, drawnIn] of [["", 0], [", also while a slow device still draws it", 700]] as const) {
  test(`the scan page: a tap just after a card from elsewhere came in means the line that was there${how}`, async ({ page, context }) => {
    await emptySession(page, "Tap as it comes");
    const other = await context.newPage();
    await fakeCamera(other);
    await openSignedIn(other, "/");
    await scanned(other, { number: 74 });
    await page.goto("/scan");
    const rows = page.getByRole("list", { name: "Cards of this session" }).getByRole("listitem");
    await expect(rows).toHaveCount(1);
    const name = (await rows.first().getByRole("button", { name: /^More for/ }).getAttribute("aria-label"))!.replace("More for ", "");
    await rows.first().getByRole("button", { name: /^More for/ }).scrollIntoViewIfNeeded();
    const button = (await rows.first().getByRole("button", { name: /^More for/ }).boundingBox())!;
    const tapped = tapAsItComes(page, '[aria-label="Cards of this session"] > li', { x: button.x + button.width / 2, y: button.y + button.height / 2 }, { drawnIn });
    await scanned(other, { number: 75 });
    await tapped;
    await expect(page.getByRole("menu", { name: `More for ${name}` }).or(page.getByRole("dialog", { name: `More for ${name}` }))).toBeVisible();
  });
}
