import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, openSignedIn, type TestCopy } from "../app/helpers";
import { demoCopies, places, stored } from "./helpers";

const BINDER = { name: "Blue", type: "Binder", layout_type: "binder", pages: 6, rows: 3, cols: 3 };
const seen = (page: Page) => page.locator("[data-slot]:not(.storage-empty)").evaluateAll((all) => all.map((one) => (one as HTMLElement).dataset.slot!).toSorted());

test("a refused move goes back, also when another one waits and another device has changed the collection meanwhile", async ({ page }) => {
  const [first, second, other] = (await demoCopies(page, 3)) as [TestCopy, TestCopy, TestCopy];
  const file = await stored(page, "Back", [BINDER], [{ copy: first, storage: "Blue", position: "P1-S1" }, { copy: second, storage: "Blue", position: "P1-S2" }]);
  await openSignedIn(page, "/storage/Blue");
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  let sent = 0;
  await page.route("**/batch?*", async (route) => {
    await held;
    await (sent++ === 0 ? route.fulfill({ status: 409, json: { detail: "Somebody else has this card", code: "conflict" } }) : route.continue());
  });
  await page.locator("main").getByRole("button", { name: "Move", exact: true }).click();
  for (const slot of ["P1-S1", "P1-S7", "P1-S2", "P1-S8"]) await page.locator(`[data-slot="${slot}"]`).getByRole("button").click();
  await expect.poll(() => seen(page)).toEqual(["P1-S7", "P1-S8"]);
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", quantity: 1, ...other, storage_location: "Blue" }] });
  await expect(page.locator(".storage-loose li")).toHaveCount(1);
  release();
  await expect.poll(async () => (await places(page, file)).map((one) => one.split(" ").at(-2)).toSorted()).toEqual(["-", "P1-S1", "P1-S8"]);
  await expect.poll(() => seen(page)).toEqual(["P1-S1", "P1-S8"]);
  await expect(page.getByText(/^.+: Not saved\. Somebody else has this card/).first()).toBeVisible(); // which of the two
});
