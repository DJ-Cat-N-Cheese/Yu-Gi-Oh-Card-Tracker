import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, makeCollection, openSignedIn, ownCollection } from "../app/helpers";

const CARD = { card_id: 1024, set_code: "DS18-EN024", rarity: "Common", storage_location: "Box" };
const nameOf = (file: string) => file.replace(".json", "");
const toast = (page: Page, text: string) => page.locator(".toast", { hasText: text });
const files = async (page: Page) => ((await (await page.request.get("/api/v1/collections")).json()) as { collections: string[] }).collections;

const field = (page: Page) => page.getByRole("textbox", { name: "Name of the new collection" });

async function start(page: Page) {
  const first = await ownCollection(page, "First", [{ ...CARD, quantity: 1 }], ["Box"]);
  const second = await makeCollection(page, "Second", [{ ...CARD, quantity: 3 }], ["Box"]);
  const together = nameOf(first).replace("First", "Together");
  await openSignedIn(page, "/collections/merge");
  return { first, second, together };
}

test("two collections become a new one, on a slow line too; Undo takes it away and both stay", async ({ page }) => {
  const { first, second, together } = await start(page);
  const merge = page.getByRole("button", { name: "Merge", exact: true });
  await merge.click();
  await expect(page.getByLabel("Second collection", { exact: true })).toHaveAttribute("aria-invalid", "true");
  await expect(toast(page, "Second collection")).toBeVisible();
  await page.mouse.move(5, 5); // a message under the pointer stays open
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await expect(toast(page, "Second collection")).toBeHidden({ timeout: 2000 }); // it is no longer missing
  await expect(page.getByText("In both: Box")).toBeVisible();
  await expect(page.getByText("4 copies together")).toBeVisible();
  await field(page).fill(together);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  let sent = 0;
  await page.route("**/api/v1/collections/merge", async (route) => {
    sent++;
    await new Promise((done) => setTimeout(done, 700));
    await route.continue();
  });
  await merge.click();
  await merge.click({ force: true });
  await expect(toast(page, `${together} made, 4 copies`)).toBeVisible();
  expect(sent).toBe(1);
  await expect(page).toHaveURL(/\/cards$/);
  await expect(page.locator(".figures")).toContainText("4 copies");
  expect(await files(page)).toEqual(expect.arrayContaining([first, second, `${together}.json`]));
  await toast(page, "made").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, `merged into ${together}`)).toHaveText(/^Undone: /);
  const left = await files(page);
  expect(left).toEqual(expect.arrayContaining([first, second]));
  expect(left).not.toContain(`${together}.json`);
});

test("Undo does not take away what another device has changed since", async ({ page }) => {
  const { second, together } = await start(page);
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await field(page).fill(together);
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(toast(page, "made")).toBeVisible();
  await change(page, "POST", `/collections/${encodeURIComponent(together)}.json/batch`, { operations: [{ op: "add", quantity: 1, card_id: 1012, set_code: "DS22-DE012", rarity: "Common" }] });
  await toast(page, "made").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, "Cannot be undone: the cards were changed since")).toBeVisible();
  expect(await files(page)).toContain(`${together}.json`);
});

test("the two old ones can be deleted from the message, and come back", async ({ page }) => {
  const { first, second, together } = await start(page);
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await field(page).fill(together);
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(toast(page, "are still there and count as well")).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await toast(page, "made").getByRole("button", { name: "Delete the two old ones" }).click();
  await expect(toast(page, "Deleted")).toBeVisible();
  expect(await files(page)).not.toContain(first);
  expect(await files(page)).not.toContain(second);
  await toast(page, "Deleted").getByRole("button", { name: "Undo" }).click();
  await expect(toast(page, "Undone")).toBeVisible();
  expect(await files(page)).toEqual(expect.arrayContaining([first, second, `${together}.json`]));
  await page.mouse.move(5, 5);
  // The choice of the earlier collection takes a while to arrive: an older answer must not take it back.
  await page.route("**/api/v1/preferences", async (route) => {
    if (route.request().method() === "PATCH") await new Promise((done) => setTimeout(done, 1000));
    await route.fallback();
  });
  // One step further back, the way of every change. The collection that was open before is open again.
  await expect(toast(page, "Undone")).toBeHidden({ timeout: 10_000 });
  await page.keyboard.press("ControlOrMeta+z");
  await expect(toast(page, "Undone")).toBeVisible();
  expect(await files(page)).not.toContain(`${together}.json`);
  await expect(page.locator(".figures")).toContainText("1 copy");
});

test("another merge arriving where a finger is aimed never changes which sources are deleted", async ({ page }) => {
  const { first, second, together } = await start(page);
  const a = await makeCollection(page, "Third", [{ ...CARD }], ["Box"]);
  const b = await makeCollection(page, "Fourth", [{ ...CARD }], ["Box"]);
  const older = await page.request.post("/api/v1/collections/merge", {
    data: { first, second, name: together }, headers: { "X-OpenYuGi-Client": "web" },
  });
  expect(older.ok()).toBe(true);
  const { merge_id } = await older.json() as { merge_id: string };
  await page.reload();
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await expect(page.getByText("4 copies together")).toBeVisible();
  const button = page.getByRole("button", { name: new RegExp(`merged into ${together}$`) });
  await button.scrollIntoViewIfNeeded();
  const box = (await button.boundingBox())!;
  const newer = nameOf(a).replace("Third", "Together");
  await change(page, "POST", "/collections/merge", { first: a, second: b, name: newer });
  const next = page.getByRole("button", { name: new RegExp(`merged into ${newer}$`) });
  await expect(next).toBeVisible();
  const place = await next.boundingBox();
  const sent: string[] = [];
  await page.route("**/delete-sources", async (route) => {
    const id = route.request().url().split("/").at(-2)!;
    sent.push(id);
    if (id !== merge_id) return route.abort();
    await route.continue();
  });
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await expect.poll(() => sent).toEqual([merge_id]);
  await expect(toast(page, "Deleted")).toBeVisible();
  await expect(button).toHaveCount(0);
  await expect(page.getByText("No longer available", { exact: true })).toHaveCount(2);
  await expect(page.getByLabel("Second collection", { exact: true })).toHaveValue("");
  expect(await next.boundingBox()).toEqual(place);
  const left = await files(page);
  expect(left).not.toContain(first);
  expect(left).not.toContain(second);
  expect(left).toEqual(expect.arrayContaining([a, b]));
});

test("the old ones can be deleted later too, and a lost answer is not called a failure", async ({ page }) => {
  const { first, second, together } = await start(page);
  await page.getByLabel("Second collection").selectOption(second);
  await field(page).fill(together);
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(toast(page, "made")).toBeVisible();
  await page.goto("/collections/merge");
  const later = page.getByRole("button", { name: new RegExp(`merged into ${together}$`) });
  await expect(later).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  let sent = 0;
  await page.route("**/delete-sources", async (route) => {
    if (++sent > 1) return route.continue();
    await route.fetch();
    await route.abort("connectionreset");
  });
  await later.dblclick();
  await expect(toast(page, "The connection broke off before the answer came. Trying again is safe")).toHaveCount(1);
  await expect(toast(page, "Not deleted")).toHaveCount(0);
  expect(sent).toBe(1);
  expect(await files(page)).not.toContain(first);
  await toast(page, "The connection broke off").getByRole("button", { name: "Try again" }).click();
  await expect(toast(page, "Deleted")).toBeVisible();
  await expect(later).toHaveCount(0);
  await toast(page, "Deleted").getByRole("button", { name: "Undo" }).click();
  await expect(later).toBeVisible();
  // Changed since: it says so, and the menu of the collection is the way.
  await change(page, "POST", `/collections/${encodeURIComponent(second)}/batch`, { operations: [{ op: "add", quantity: 1, card_id: 1012, set_code: "DS22-DE012", rarity: "Common" }] });
  // Visible ones only: a row that is out of date keeps its place, with its old words hidden.
  await expect(page.getByText(`${nameOf(second)} changed since the merge`).filter({ visible: true })).toBeVisible();
  await expect(later).toHaveCount(0);
  // One row says it; there is no second one with the old words.
  await expect(page.getByRole("list", { name: "Earlier merges" }).getByRole("listitem").filter({ hasText: together })).toHaveCount(1);
});

test("after an interruption the page offers to bring back the old ones, and does nothing by itself", async ({ page }) => {
  const { first, second, together } = await start(page);
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await field(page).fill(together);
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await toast(page, "made").getByRole("button", { name: "Delete the two old ones" }).click();
  await expect(toast(page, "Deleted")).toBeVisible();
  // What the server says if it was stopped while the second one was still away.
  let sent = 0;
  await page.route("**/api/v1/collections/merges", (route) => (sent > 0 ? route.continue() : route.fulfill({ json: { merges: [{ merge_id: "a", file: `${together}.json`, left: [first], back: [second], changed: [] }] } })));
  await page.route("**/collections/merges/a/restore-sources", async (route) => {
    if (++sent === 1) await new Promise((done) => setTimeout(done, 400));
    await route.fulfill({ json: { files: [second] } });
  });
  await page.goto("/collections/merge");
  await expect(page.getByText(`${nameOf(first)} is still there, ${nameOf(second)} is missing`)).toBeVisible();
  await expect(page.getByRole("button", { name: `Delete the old one: ${nameOf(first)}, merged into ${together}` })).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  expect(sent).toBe(0);
  const back = page.getByRole("button", { name: `Bring back the old collections: ${nameOf(second)}` });
  await back.dblclick();
  await expect(toast(page, `Brought back ${nameOf(second)}`)).toBeVisible();
  await expect(back).toHaveCount(0);
  expect(sent).toBe(1);
});

test("Merge after a lost answer finds out what became of the first", async ({ page }) => {
  const { second, together } = await start(page);
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await field(page).fill(together);
  let sent = 0;
  await page.route("**/api/v1/collections/merge", async (route) => {
    if (++sent > 1) return route.continue();
    await route.fetch();
    await route.abort("connectionreset");
  });
  const merge = page.getByRole("button", { name: "Merge", exact: true });
  await merge.click();
  await expect(page.getByText("The connection broke off")).toBeVisible();
  await expect.poll(() => files(page)).toContain(`${together}.json`);
  await merge.click();
  await expect(page).toHaveURL(/\/cards$/);
  await expect(page.locator(".figures")).toContainText("4 copies");
});

test("the menu of the collection leads to merging", async ({ page }) => {
  await start(page);
  await page.goto("/cards");
  await page.locator(".chooser").getByRole("button").click();
  await page.getByRole("menuitem", { name: "Merge collections" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Merge collections" })).toBeVisible();
  await page.goto("/import");
  await expectNoSidewaysScroll(page);
  if (isPhone(page)) await page.goto("/more");
  await page.getByRole("link", { name: "Merge", exact: true }).first().click();
  await expect(page).toHaveURL(/\/collections\/merge$/);
});

test("a name that another device took meanwhile is said at the field, and nothing is lost", async ({ page }) => {
  const { second, together } = await start(page);
  await page.getByLabel("Second collection", { exact: true }).selectOption(second);
  await field(page).fill(together);
  await page.route("**/api/v1/collections/merge", (route) => route.fulfill({ status: 409, json: { detail: "There is a collection with this name", code: "conflict", field: "name" } }));
  await page.getByRole("button", { name: "Merge", exact: true }).click();
  await expect(page.getByText("There is a collection with this name").first()).toBeVisible();
  await expect(field(page)).toHaveValue(together);
  await expect(page.getByLabel("Second collection", { exact: true })).toHaveValue(second);
});

test("an earlier merge can report a changed source just before disappearing without moving the next Delete", async ({ page }) => {
  const { first, second, together } = await start(page);
  const old = { merge_id: "old", file: `${together}.json`, left: [first, `Large binder of trade cards ${second}`], back: [], changed: [] as string[] };
  const next = { ...old, merge_id: "next", file: "Other result.json", left: ["Third.json", "Fourth.json"] };
  let merges = [old, next];
  await page.route("**/api/v1/collections/merges", (route) => route.fulfill({ json: { merges } }));
  await page.reload();
  const earlier = page.getByRole("button", { name: new RegExp(`merged into ${together}$`) });
  const button = page.getByRole("button", { name: /merged into Other result$/ });
  await earlier.scrollIntoViewIfNeeded();
  await expect(button).toBeVisible();
  const place = await button.boundingBox();
  merges = [{ ...old, changed: [first] }, next];
  await change(page, "POST", `/collections/${encodeURIComponent(first)}/batch`, { operations: [{ op: "add", ...CARD, quantity: 1 }] });
  await expect(page.getByText(`${nameOf(first)} changed since the merge`).filter({ visible: true })).toBeVisible();
  await expect(earlier).toHaveCount(0);
  expect(await button.boundingBox()).toEqual(place);
  merges = [next];
  await change(page, "POST", `/collections/${encodeURIComponent(second)}/batch`, { operations: [{ op: "add", ...CARD, quantity: 1 }] });
  await expect(page.getByText("No longer listed")).toHaveCount(1);
  expect(await button.boundingBox()).toEqual(place);
});

test("a merge with short names that changes keeps the next Delete where it is", async ({ page }) => {
  const { first } = await start(page);
  const old = { merge_id: "old", file: "Both.json", left: ["Main.json", "Trade.json"], back: [] as string[], changed: [] as string[] };
  const next = { ...old, merge_id: "next", file: "Other result.json", left: ["Third.json", "Fourth.json"] };
  let merges = [old, next];
  await page.route("**/api/v1/collections/merges", (route) => route.fulfill({ json: { merges } }));
  await page.reload();
  const button = page.getByRole("button", { name: /merged into Other result$/ });
  await button.scrollIntoViewIfNeeded();
  const place = await button.boundingBox();
  merges = [{ ...old, changed: ["Main.json"] }, next];
  await change(page, "POST", `/collections/${encodeURIComponent(first)}/batch`, { operations: [{ op: "add", ...CARD, quantity: 1 }] });
  await expect(page.getByText("Main changed since the merge").filter({ visible: true })).toBeVisible();
  expect(await button.boundingBox()).toEqual(place);
});

test("an old one that another device deleted brings no new button, so the next Delete stays", async ({ page }) => {
  const { first } = await start(page);
  const old = { merge_id: "old", file: "Both.json", left: ["Main.json", "Trade.json"], back: [] as string[], changed: [] as string[] };
  const next = { ...old, merge_id: "next", file: "Other result.json", left: ["Third.json", "Fourth.json"] };
  let merges = [old, next];
  await page.route("**/api/v1/collections/merges", (route) => route.fulfill({ json: { merges } }));
  await page.reload();
  const button = page.getByRole("button", { name: /merged into Other result$/ });
  await button.scrollIntoViewIfNeeded();
  const place = await button.boundingBox();
  merges = [{ ...old, left: ["Main.json"], back: ["Trade.json"] }, next];
  await change(page, "POST", `/collections/${encodeURIComponent(first)}/batch`, { operations: [{ op: "add", ...CARD, quantity: 1 }] });
  const said = page.getByText("Main is still there, Trade is missing").filter({ visible: true });
  await expect(said).toBeVisible();
  await expect(page.getByRole("button", { name: "Bring back the old collections: Trade" })).toHaveCount(0);
  expect(await button.boundingBox()).toEqual(place);
  await page.reload(); // a fresh visit offers it
  await expect(page.getByRole("button", { name: "Bring back the old collections: Trade" })).toBeVisible();
});

test("a new sentence with long names keeps what it says about them", async ({ page }) => {
  const { first } = await start(page);
  const long = "Large binder of the cards that are kept for trading with others";
  const old = { merge_id: "old", file: "Both.json", left: [`${long}.json`, "Trade.json"], back: [] as string[], changed: [] as string[] };
  let merges = [old];
  await page.route("**/api/v1/collections/merges", (route) => route.fulfill({ json: { merges } }));
  await page.reload();
  await expect(page.getByRole("button", { name: /merged into Both$/ })).toBeVisible();
  merges = [{ ...old, left: ["Trade.json"], back: [`${long}.json`] }];
  await change(page, "POST", `/collections/${encodeURIComponent(first)}/batch`, { operations: [{ op: "add", ...CARD, quantity: 1 }] });
  const word = page.getByText("is missing", { exact: true });
  await expect(word).toBeVisible();
  // Whole, and inside the line's box: the name before it gives way.
  expect(await word.evaluate((element) => {
    const box = element.closest(".cards-merge-was")!.getBoundingClientRect();
    const at = element.getBoundingClientRect();
    return at.right <= box.right + 1 && at.bottom <= box.bottom + 1 && element.scrollWidth <= element.clientWidth + 1;
  })).toBe(true);
});

test("one long source disappearing cannot retarget a press on a different merge", async ({ page }) => {
  const { first } = await start(page);
  const rows = [3, 2, 1, 0].map((n) => ({
    merge_id: String(n), file: `Together${n}.json`, back: [], changed: [],
    left: [n === 3 ? `${"Wide ".repeat(21)}A.json` : `Upper ${n}.json`, `Second collection number ${n}.json`],
  }));
  await page.route("**/api/v1/collections/merges", (route) => route.fulfill({ json: { merges: rows } }));
  await page.reload();
  const button = page.getByRole("button", { name: /merged into Together1$/ });
  await button.evaluate((element) => window.scrollBy(0, element.getBoundingClientRect().y - window.innerHeight * 0.75));
  const box = (await button.boundingBox())!;
  const sent: string[] = [];
  await page.route("**/delete-sources", (route) => {
    sent.push(route.request().url().split("/").at(-2)!);
    return route.abort();
  });
  rows[0]!.left.shift();
  await change(page, "POST", `/collections/${encodeURIComponent(first)}/batch`, { operations: [{ op: "add", ...CARD, quantity: 1 }] });
  await expect(page.getByRole("button", { name: /^Delete the old one: .*merged into Together3$/ })).toBeVisible();
  const after = await button.boundingBox();
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await expect.poll(() => sent).toEqual(["1"]);
  expect(after).toEqual(box);
});
