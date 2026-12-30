import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { animationsDone, change, dragAtOnce, expectAccessible, expectNoSidewaysScroll, isPhone, middleOf, openSignedIn, pressHeldNoMore, type TestCopy } from "../app/helpers";
import { demoCopies, places, remembered, stored } from "./helpers";

const BINDER = { name: "Blue", type: "Binder", layout_type: "binder", pages: 6, rows: 3, cols: 3 };
const BOX = { name: "Staples", type: "Box", layout_type: "box", dividers: ["Traps", "Spells"] };
const slot = (page: Page, name: string) => page.locator(`[data-slot="${name}"]`);
const button = (page: Page, name: string) => page.locator("main").getByRole("button", { name, exact: true });
const bar = (page: Page) => page.getByRole("group", { name: "Selection" });
const toast = (page: Page, text: string | RegExp) => page.locator(".toast").filter({ hasText: text });
const menu = async (page: Page, name: string, entry: string) => {
  await button(page, name).click();
  await page.getByRole("menu").getByText(new RegExp(`^${entry}`)).first().click();
  await expect(page.getByRole("menu")).toHaveCount(0);
};
const undo = (page: Page) => page.locator(".toast").getByRole("button", { name: "Undo" }).first().click();
const tiles = (page: Page) => page.locator(".wall:not(.wall--measure) .tile");
declare const process: { env: Record<string, string | undefined> }; // no Node types are installed
let copies: TestCopy[] = [];
test.beforeEach(async ({ page }) => {
  copies = await demoCopies(page, 24);
});

test("the storages are found, sorted and lead to their cards; cards without one have a tile", async ({ page }) => {
  await stored(page, "All", [BINDER, BOX, { name: "Tin 10" }, { name: "Tin 9", description: "Under the desk" }], [
    { copy: { ...copies[0]!, quantity: 2 }, storage: "Blue" }, { copy: copies[1]!, storage: "Staples" }, { copy: copies[2]!, storage: null },
  ]);
  await openSignedIn(page, "/storage");
  const names = page.locator(".storage-name");
  await expect(names).toHaveText(["Blue", "Staples", "Tin 9", "Tin 10", "No storage yet"]);
  await expect(page.getByRole("list", { name: "Storages" }).getByRole("listitem").first()).toContainText("Binder, 6 pages of 9");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  const add = await button(page, "New storage").evaluate((element) => {
    const { right, height } = element.getBoundingClientRect();
    return { free: document.documentElement.clientWidth - right, height, one: parseFloat(getComputedStyle(element).minHeight) };
  });
  expect(add.free, "as far from the edge as the rest of the page").toBeGreaterThanOrEqual(16);
  expect(add.height, "in one line").toBe(add.one);
  // The sums of a large collection. Only the text changes, so the page itself notices nothing.
  await page.locator(".storage-top .figures b").evaluateAll((all) => all.forEach((one) => (one.lastChild!.nodeValue = "1,234,567.89")));
  await expectNoSidewaysScroll(page);
  await menu(page, "Sort: Name", "Reversed");
  await expect(names).toHaveText(["Tin 10", "Tin 9", "Staples", "Blue", "No storage yet"]);
  await page.locator("main").getByRole("searchbox").fill("desk");
  await expect(names).toHaveText(["Tin 9"]);
  await page.locator("main").getByRole("button", { name: "Clear search" }).click();
  await names.filter({ hasText: "No storage yet" }).click();
  await expect(tiles(page)).toHaveCount(1);
});

test("a storage is made with its pages and photo, edited, and comes back after deleting", async ({ page }) => {
  const file = await stored(page, "Make", [{ name: "Blue" }], [{ copy: copies[0]!, storage: "Blue" }]);
  await openSignedIn(page, "/storage");
  await button(page, "New storage").click();
  const dialog = page.getByRole("dialog", { name: /storage|Edit|Delete/ });
  await dialog.getByLabel("Name", { exact: true }).fill(" Blue ");
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(dialog.getByText("There is a storage with this name")).toBeVisible();
  await dialog.getByLabel("Name", { exact: true }).fill("Red");
  await dialog.getByRole("radio", { name: "Binder" }).click({ force: true });
  await dialog.getByLabel("Pages", { exact: true }).last().fill("4");
  await expectAccessible(page, "[role=dialog]");
  const picture = await page.request.get("/media/cards/1001");
  await dialog.locator("input[type=file]").setInputFiles({ name: "red.jpg", mimeType: "image/jpeg", buffer: await picture.body() });
  await expect(dialog.getByRole("img", { name: "This storage" })).toBeVisible();
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(toast(page, "Saved Red")).toBeVisible();
  const tile = page.getByRole("listitem").filter({ hasText: "Red" });
  await expect(tile).toContainText("Binder, 4 pages of 9");
  await expect(tile.locator("img.storage-photo")).toBeVisible();

  await page.goto("/storage/Blue");
  await menu(page, "More", "Edit");
  await dialog.getByLabel("Name", { exact: true }).fill("Navy");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.locator("h1")).toHaveText("Navy");
  expect(await places(page, file)).toEqual([expect.stringContaining(": Navy - x1")]);
  await menu(page, "More", "Delete");
  await dialog.getByText("Move them to another storage").click();
  await dialog.getByRole("button", { name: "Delete storage" }).click();
  await expect(page).toHaveURL(/\/storage$/);
  expect(await places(page, file)).toEqual([expect.stringContaining(": Red - x1")]);
  await undo(page);
  await expect(toast(page, "Undone")).toBeVisible();
  expect(await places(page, file)).toEqual([expect.stringContaining(": Navy - x1")]);
  await expect(page.locator(".storage-name")).toHaveText(["Navy", "Red"]);
});

test("names that differ in signs, emoji or capitals are different storages, as the server has it", async ({ page }) => {
  await stored(page, "Signs", [{ name: "Trades +" }, { name: "⭐" }, { name: "Binder A" }], []);
  await openSignedIn(page, "/storage");
  const dialog = page.getByRole("dialog", { name: "New storage" });
  for (const name of ["Trades -", "🐉", "binder a."]) {
    await button(page, "New storage").click();
    await dialog.getByLabel("Name", { exact: true }).fill(name);
    await dialog.getByRole("button", { name: "Create" }).click();
    await expect(dialog).toHaveCount(0);
  }
  await expect(page.locator(".storage-name")).toHaveCount(6);
});

test("Undo of a new name leads back to the storage under its old one", async ({ page }) => {
  await stored(page, "Back", [{ name: "Box A" }], [{ copy: copies[0]!, storage: "Box A" }]);
  await openSignedIn(page, "/storage/Box%20A");
  await menu(page, "More", "Edit");
  const dialog = page.getByRole("dialog", { name: /Edit/ });
  await dialog.getByLabel("Name", { exact: true }).fill("Box B");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.locator("h1")).toHaveText("Box B");
  await undo(page);
  await expect(page).toHaveURL(/\/storage\/Box%20A$/);
  await expect(page.locator("h1")).toHaveText("Box A");
});

test("an older storage with a slash in its name can be opened, renamed and deleted", async ({ page }) => {
  const file = await stored(page, "Slash", [], [{ copy: copies[0]!, storage: null }]);
  for (const name of ["Rares/Holos", "Old/Tin"]) expect((await page.request.post(`/e2e/old-storage?${new URLSearchParams({ file, name })}`)).ok()).toBe(true);
  await openSignedIn(page, "/storage");
  await page.locator(".storage-name").filter({ hasText: "Rares/Holos" }).click();
  await expect(page.locator("h1")).toHaveText("Rares/Holos");
  await expect(tiles(page)).toHaveCount(1);
  await page.reload();
  await expect(page.locator("h1")).toHaveText("Rares/Holos");
  const dialog = page.getByRole("dialog", { name: /Edit/ });
  await menu(page, "More", "Edit");
  await dialog.getByLabel("Name", { exact: true }).fill("Rares");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.locator("h1")).toHaveText("Rares");
  expect(await places(page, file)).toEqual([expect.stringContaining(": Rares - x1")]);
  await page.goto("/storage/Old%2FTin");
  await menu(page, "More", "Delete"); // an empty one goes without a question
  await expect(page).toHaveURL(/\/storage$/);
  await expect(page.locator(".storage-name")).toHaveText(["Rares"]);
});

test("a binder opens where a link points, a tap opens the card, and the pages turn", async ({ page }) => {
  await stored(page, "Open", [BINDER], [
    { copy: copies[23]!, storage: "Blue", position: "P1-S2" }, { copy: copies[1]!, storage: "Blue", position: "P5-S4" },
  ]);
  await openSignedIn(page, "/storage/Blue?at=P5-S4");
  await expect(slot(page, "P5-S4")).toHaveClass(/storage-here/);
  await expect(slot(page, "P5-S4")).toBeInViewport();
  await expect(slot(page, isPhone(page) ? "P4-S1" : "P5-S1")).toHaveCount(isPhone(page) ? 0 : 1);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await page.locator("main").getByRole("textbox", { name: "Page, 1 to 6" }).fill("1");
  await page.keyboard.press("Enter");
  await expect(slot(page, "P1-S2")).toBeVisible();
  await page.locator("main").getByRole("searchbox").fill("p5-s4");
  await button(page, "Page 5").click();
  await expect(slot(page, "P5-S4")).not.toHaveClass(/faded/);
  await page.locator("main").getByRole("searchbox").fill("Azure Wizard");
  await expect(page.locator("main").getByText("1 card found")).toBeVisible();
  await button(page, "Page 1").click();
  await slot(page, "P1-S2").getByRole("link", { name: /^Page 1, slot 2: Azure Wizard 24/ }).click();
  await expect(page.locator("h1")).toHaveText("Azure Wizard 24");
  // And from the copy back to its slot.
  await page.locator("main").getByRole("link", { name: "Blue", exact: true }).click();
  await expect(slot(page, "P1-S2")).toHaveClass(/storage-here/);
});

test("Move: tap the card, then the place; a taken slot asks, Undo brings it back, Esc ends it", async ({ page }) => {
  const file = await stored(page, "Slots", [BINDER, BOX], [
    { copy: { ...copies[23]!, quantity: 3 }, storage: "Blue", position: "P1-S1" }, { copy: copies[1]!, storage: "Blue", position: "P1-S2" }, { copy: copies[2]!, storage: "Blue" },
  ]);
  const [other, loose] = (await places(page, file)).filter((one) => !one.startsWith("Azure Wizard")).map((one) => one.split(":")[0]!).toSorted((a, b) => (a.endsWith(" 2") ? -1 : b.endsWith(" 2") ? 1 : 0));
  await openSignedIn(page, "/storage/Blue");
  await button(page, "Move").click();
  await expect(bar(page)).toContainText("Tap a card, then its new place");
  await slot(page, "P1-S1").getByRole("button").click();
  await expect(bar(page)).toContainText("3 copies");
  await slot(page, "P1-S9").getByRole("button").click();
  await expect(toast(page, "Moved Azure Wizard 24 to Page 1, slot 9")).toBeVisible();
  expect(await places(page, file)).toContain("Azure Wizard 24: Blue P1-S9 x3");
  // One of three goes to another slot.
  await slot(page, "P1-S9").getByRole("button").click();
  await bar(page).getByRole("spinbutton").or(bar(page).getByRole("textbox")).fill("1");
  await page.keyboard.press("Enter");
  await expect(bar(page)).toContainText("1 copy");
  await slot(page, "P1-S5").getByRole("button").click();
  await expect(slot(page, "P1-S5").locator("img")).toHaveCount(1);
  await expect.poll(() => places(page, file)).toContain("Azure Wizard 24: Blue P1-S5 x1");
  // Two different cards.
  await slot(page, "P1-S5").getByRole("button").click();
  await slot(page, "P1-S2").getByRole("button").click();
  await page.getByRole("menu").getByText("Swap places").click();
  await expect.poll(() => places(page, file)).toEqual(expect.arrayContaining(["Azure Wizard 24: Blue P1-S2 x1", `${other}: Blue P1-S5 x1`]));
  // Moves share one message and its Undo while it is open. This one is to stand alone.
  await expect(page.locator(".toast")).toHaveCount(0, { timeout: 15_000 });
  await slot(page, "P1-S5").getByRole("button").click();
  await slot(page, "P1-S2").getByRole("button").click();
  await page.getByRole("menu").getByText("Put both into this slot").click();
  await expect(slot(page, "P1-S2")).toContainText("2 kinds");
  await expect.poll(() => places(page, file)).toContain(`${other}: Blue P1-S2 x1`);
  await undo(page);
  await expect(toast(page, "Undone")).toBeVisible();
  await expect.poll(() => places(page, file)).toEqual(expect.arrayContaining(["Azure Wizard 24: Blue P1-S2 x1", "Azure Wizard 24: Blue P1-S9 x2", `${other}: Blue P1-S5 x1`]));
  await page.keyboard.press("Escape");
  await expect(bar(page)).toHaveCount(0);
  await button(page, "Fill free slots in order").click();
  await expect.poll(() => places(page, file)).toContain(`${loose}: Blue P1-S1 x1`);
});

test("a tap on a place over a wrong number of copies moves nothing and says why", async ({ page }) => {
  const file = await stored(page, "Wrong slot", [BINDER], [{ copy: { ...copies[23]!, quantity: 3 }, storage: "Blue", position: "P1-S1" }]);
  await openSignedIn(page, "/storage/Blue");
  await button(page, "Move").click();
  await slot(page, "P1-S1").getByRole("button").click();
  await bar(page).getByRole("textbox").fill("1,5");
  await slot(page, "P1-S2").getByRole("button").click();
  await expect(page.getByText("Enter a whole number from 1 to 3")).toBeInViewport();
  await expect(slot(page, "P1-S2").locator("img")).toHaveCount(0);
  expect(await places(page, file)).toEqual(["Azure Wizard 24: Blue P1-S1 x3"]);
});

test("dragging: into a slot, onto a section, and to the next page", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  const file = await stored(page, "Drag", [BINDER, BOX], [{ copy: copies[23]!, storage: "Blue", position: "P1-S1" }, { copy: copies[11]!, storage: "Staples" }]);
  await openSignedIn(page, "/storage/Blue");
  await page.mouse.move(...(await middleOf(slot(page, "P1-S1"))));
  await page.mouse.down();
  await page.mouse.move(...(await middleOf(slot(page, "P1-S2"))), { steps: 6 });
  await expect(slot(page, "P1-S2")).toHaveAttribute("data-over", "true");
  await page.mouse.up();
  await expect.poll(() => places(page, file)).toContain("Azure Wizard 24: Blue P1-S2 x1");
  await expect(page).toHaveURL(/\/storage\/Blue/); // the drag did not open the card
  await page.mouse.move(...(await middleOf(slot(page, "P1-S2"))));
  await page.mouse.down();
  await page.mouse.move(...(await middleOf(button(page, "Next page"))), { steps: 6 });
  await expect(slot(page, "P3-S1").or(slot(page, "P2-S1")).first()).toBeVisible();
  await expect(slot(page, "P1-S1")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.mouse.up();
  await page.goto("/storage/Staples");
  await page.mouse.move(...(await middleOf(tiles(page).first().locator(".art"))));
  await page.mouse.down();
  await page.mouse.move(...(await middleOf(page.getByRole("tab", { name: /^Spells/ }))), { steps: 6 });
  await page.mouse.up();
  await expect.poll(() => places(page, file)).toContain("Azure Knight 12: Staples Div: Spells x1");
  await expect(page.getByRole("tab", { name: "Spells 1" })).toBeVisible();
});

test("a card lands where the mouse lets go, also if the page has not drawn the way there yet", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  const file = await stored(page, "Quick", [BINDER], [{ copy: copies[23]!, storage: "Blue", position: "P1-S1" }]);
  await openSignedIn(page, "/storage/Blue");
  await expect(slot(page, "P1-S1").locator("img")).toHaveCount(1);
  const [one, two, three] = [await middleOf(slot(page, "P1-S1")), await middleOf(slot(page, "P1-S2")), await middleOf(slot(page, "P1-S3"))];
  // Escape puts it back, however fast.
  await dragAtOnce(page, one, two, true);
  await page.waitForTimeout(300);
  expect(await places(page, file)).toEqual(["Azure Wizard 24: Blue P1-S1 x1"]);
  await dragAtOnce(page, one, two);
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: Blue P1-S2 x1"]);
  await expect(page).toHaveURL(/\/storage\/Blue/);
  // Over one slot first, long enough to be drawn, and let go over the next.
  await expect(slot(page, "P1-S2").locator("img")).toHaveCount(1);
  await page.mouse.move(...two);
  await page.mouse.down();
  await page.mouse.move(...one, { steps: 6 });
  await expect(slot(page, "P1-S1")).toHaveAttribute("data-over", "true");
  await page.evaluate(([x, y]) => {
    for (const name of ["mousemove", "mouseup"]) document.elementFromPoint(x, y)!.dispatchEvent(new MouseEvent(name, { bubbles: true, cancelable: true, clientX: x, clientY: y }));
  }, three);
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: Blue P1-S3 x1"]);
  await page.mouse.up();
});

test("a box: sections, renaming one, putting cards in from no storage, and taking out", async ({ page }) => {
  const file = await stored(page, "Box", [BOX, { name: "Tin" }], [
    { copy: copies[23]!, storage: "Staples", position: "Div: Traps" }, { copy: { ...copies[11]!, quantity: 2 }, storage: "Staples" }, { copy: copies[1]!, storage: null },
  ]);
  await openSignedIn(page, "/storage/Staples");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await page.getByRole("tab", { name: "Traps 1" }).click();
  await expect(tiles(page)).toHaveCount(1);
  await expect(page).toHaveURL(/section=/);
  await page.getByRole("tab", { name: "No section 2" }).click();
  await button(page, "Move").click();
  await tiles(page).first().click();
  await bar(page).getByRole("button", { name: "Move", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Spells", exact: true }).click();
  await expect(toast(page, "Moved 2 copies to Spells")).toBeVisible();
  await expect(page.getByRole("tab", { name: "Spells 2" })).toBeVisible();
  await bar(page).getByRole("button", { name: "Done" }).click();

  await menu(page, "More", "Edit");
  const dialog = page.getByRole("dialog", { name: "Edit Staples" });
  await dialog.getByRole("textbox", { name: "Name of the section" }).first().fill("Hand traps");
  await dialog.getByRole("textbox", { name: "New section" }).fill("Fields, Extra");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("tab", { name: "Hand traps 1" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Extra 0" })).toBeAttached();
  expect(await places(page, file)).toContain("Azure Wizard 24: Staples Div: Hand traps x1");

  await button(page, "Cards: In this box").click();
  await page.getByRole("menu").getByText("In no storage").click();
  await expect(tiles(page)).toHaveCount(1);
  await tiles(page).first().click();
  await bar(page).getByRole("button", { name: "Put in here" }).click();
  await expect(page.locator("main").getByText("Every card has a storage")).toBeVisible();
  await bar(page).getByRole("button", { name: "Done" }).click();
  await expect(tiles(page)).toHaveCount(1); // in the section that was open
  await page.getByRole("tab", { name: "All 4" }).click();
  await expect(tiles(page)).toHaveCount(3);
  await button(page, "Move").click();
  await tiles(page).filter({ hasText: "Azure Knight 12" }).click();
  await bar(page).getByRole("spinbutton").or(bar(page).getByRole("textbox")).fill("1");
  await page.keyboard.press("Enter");
  await bar(page).getByRole("button", { name: "Take out" }).click();
  await expect(toast(page, "Took 1 copy out").first()).toBeVisible();
  await expect.poll(() => places(page, file)).toEqual(expect.arrayContaining(["Azure Knight 12: - - x1", "Azure Knight 12: Staples Div: Spells x1"]));
});

test("an empty collection and an unknown storage say what to do", async ({ page }) => {
  await stored(page, "None", []);
  await openSignedIn(page, "/storage");
  await expect(page.locator("main")).toContainText("Add your binders and boxes to find cards again.");
  await page.goto("/storage/Gone");
  await expect(page.locator("main")).toContainText("This storage is not in the open collection");
});

test("on a slow line a second move waits for the first, and both are saved; Undo takes back both", async ({ page }) => {
  const file = await stored(page, "Slow", [BINDER], [
    { copy: copies[23]!, storage: "Blue", position: "P1-S1" }, { copy: copies[1]!, storage: "Blue", position: "P1-S2" }, { copy: copies[2]!, storage: "Blue", position: "P1-S3" },
  ]);
  const before = await places(page, file);
  await openSignedIn(page, "/storage/Blue");
  await page.route("**/batch?*", async (route) => {
    await new Promise((done) => setTimeout(done, 1200));
    await route.continue();
  });
  await button(page, "Move").focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#content .tile button").first()).toBeFocused();
  for (const [from, to] of [["P1-S1", "P1-S5"], ["P1-S2", "P1-S6"], ["P1-S3", "P1-S7"], ["P1-S5", "P1-S9"]] as const) {
    await slot(page, from).getByRole("button").click();
    await slot(page, to).getByRole("button").click();
    await expect(slot(page, to).locator("img")).toHaveCount(1);
    await expect(slot(page, from).locator("img")).toHaveCount(0);
  }
  await expect(toast(page, "Moved 4 copies")).toBeVisible({ timeout: 12_000 });
  const after = (await places(page, file)).map((line) => line.split(" ").at(-2));
  expect(after.toSorted()).toEqual(["P1-S6", "P1-S7", "P1-S9"]);
  for (const place of after) await expect(slot(page, place!).locator("img")).toHaveCount(1);
  await undo(page);
  await expect(toast(page, "Undone: Moved 4 copies")).toBeVisible();
  expect(await places(page, file)).toEqual(before);
});

test("a section that is still in its field is saved too", async ({ page }) => {
  await stored(page, "Typed", [BOX], []);
  await openSignedIn(page, "/storage/Staples");
  await menu(page, "More", "Edit");
  await page.getByRole("dialog", { name: "Edit Staples" }).getByRole("textbox", { name: "New section" }).fill("Fields, Extra");
  await page.locator(".storage-form").evaluate((form: HTMLFormElement) => form.requestSubmit()); // the field has not lost the focus
  await expect(page.getByRole("tab", { name: "Extra 0" })).toBeAttached();
  await expect(page.getByRole("tab", { name: "Fields 0" })).toBeAttached();
});

test("a refused move goes back, says so, and the next ones are saved all the same", async ({ page }) => {
  const file = await stored(page, "Refused", [BINDER], [{ copy: copies[23]!, storage: "Blue", position: "P1-S1" }, { copy: copies[1]!, storage: "Blue", position: "P1-S2" }]);
  await openSignedIn(page, "/storage/Blue");
  let sent = 0;
  await page.route("**/batch?*", async (route) => {
    await new Promise((done) => setTimeout(done, 800));
    await (sent++ === 0 ? route.fulfill({ status: 409, json: { detail: "Somebody else has this card", code: "conflict" } }) : route.continue());
  });
  await button(page, "Move").click();
  for (const [from, to] of [["P1-S1", "P1-S5"], ["P1-S2", "P1-S6"]] as const) {
    await slot(page, from).getByRole("button").click();
    await slot(page, to).getByRole("button").click();
  }
  await expect(toast(page, "Not saved. Somebody else has this card")).toBeVisible();
  await expect.poll(async () => (await places(page, file)).map((line) => line.split(" ").at(-2)).toSorted()).toEqual(["P1-S1", "P1-S6"]);
  await expect(slot(page, "P1-S1").locator("img")).toHaveCount(1);
  await expect(slot(page, "P1-S5").locator("img")).toHaveCount(0);
});

test("that a move was refused is still said after the next one", async ({ page }) => {
  const file = await stored(page, "Said", [BINDER], [{ copy: copies[23]!, storage: "Blue", position: "P1-S1" }, { copy: copies[1]!, storage: "Blue", position: "P1-S2" }]);
  await openSignedIn(page, "/storage/Blue");
  await page.route("**/batch?*", (route) => route.fulfill({ status: 409, json: { detail: "Somebody else has this card", code: "conflict" } }), { times: 1 });
  await button(page, "Move").click();
  await slot(page, "P1-S1").getByRole("button").click();
  await slot(page, "P1-S5").getByRole("button").click();
  const note = page.locator("main").getByText("Not saved. Somebody else has this card");
  await expect(note).toBeVisible();
  await expect(toast(page, "Not saved. Somebody else has this card")).toHaveCount(0); // not twice
  await slot(page, "P1-S2").getByRole("button").click();
  await slot(page, "P1-S6").getByRole("button").click();
  await expect(toast(page, "Not saved. Somebody else has this card")).toBeVisible();
  await expect(note).toHaveCount(0);
  await expect.poll(async () => (await places(page, file)).map((line) => line.split(" ").at(-2)).toSorted()).toEqual(["P1-S1", "P1-S6"]);
});

test("a copy in another condition is not put into the slot without a question; a full binder offers no free slots", async ({ page }) => {
  const played = { ...copies[1]!, condition: "Played" };
  const file = await stored(page, "Kinds", [{ ...BINDER, pages: 1, rows: 1, cols: 2 }], [
    { copy: copies[1]!, storage: "Blue", position: "P1-S1" }, { copy: copies[2]!, storage: "Blue", position: "P1-S2" }, { copy: copies[3]!, storage: "Blue" },
  ]);
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", quantity: 1, ...played, storage_location: "Blue" }] });
  await openSignedIn(page, "/storage/Blue");
  await expect(page.locator("main").getByText("No slot is free")).toBeVisible();
  await button(page, "Move").click();
  await page.getByRole("list", { name: "Without a slot" }).getByRole("button", { name: (await places(page, file)).find((line) => line.includes("P1-S1"))!.split(":")[0]! }).click();
  await slot(page, "P1-S1").getByRole("button").click();
  await expect(page.getByRole("menu").getByText("Put both into this slot")).toBeVisible();
});

test("Edit saves only what was changed here; what another device did stays, and a clash shows the present state", async ({ page }) => {
  const file = await stored(page, "Two", [BOX], [{ copy: copies[23]!, storage: "Staples", position: "Div: Traps" }]);
  const path = `/collections/${encodeURIComponent(file)}/storage/Staples`;
  const now = async () => (await (await page.request.get(`/api/v1${path}`)).json()) as { description: string; dividers: string[]; type: string };
  await openSignedIn(page, "/storage/Staples");
  await menu(page, "More", "Edit");
  const dialog = page.getByRole("dialog", { name: "Edit Staples" });
  await expect(dialog.getByLabel("Description")).toBeVisible();
  // Something else in the collection does not matter.
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/cards`, { ...copies[2]!, quantity: 1 });
  await change(page, "PATCH", path, { description: "Top shelf", dividers: ["Traps", "Spells", "Other device"], layout_type: "box" });
  await dialog.getByRole("textbox", { name: "Name of the section" }).first().fill("Hand traps");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(dialog.getByText(/It was changed meanwhile/)).toBeVisible();
  await expect(dialog.getByLabel("Description")).toHaveValue("Top shelf");
  await expect(dialog.getByRole("textbox", { name: "Name of the section" })).toHaveCount(3);
  expect((await now()).dividers).toEqual(["Traps", "Spells", "Other device"]); // nothing is saved yet
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(toast(page, "Saved Staples")).toBeVisible();
  expect(await now()).toMatchObject({ description: "Top shelf", dividers: ["Hand traps", "Spells", "Other device"] });
  expect(await places(page, file)).toContain("Azure Wizard 24: Staples Div: Hand traps x1");
});

test("a photo that fails is sent again by the same button", async ({ page }) => {
  await stored(page, "Photo", []);
  await openSignedIn(page, "/storage");
  await page.locator("main").getByRole("button", { name: "New storage" }).first().click();
  const dialog = page.getByRole("dialog", { name: "New storage" });
  await dialog.getByLabel("Name", { exact: true }).fill("Red");
  const picture = await page.request.get("/media/cards/1001");
  await dialog.locator("input[type=file]").setInputFiles({ name: "red.jpg", mimeType: "image/jpeg", buffer: await picture.body() });
  await page.route("**/image?*", (route) => route.abort(), { times: 1 });
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(dialog.getByText(/The connection broke off/)).toBeVisible();
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("listitem").filter({ hasText: "Red" }).locator("img.storage-photo")).toBeVisible();
});

test("the right button takes one copy out or puts one in, each with Undo; text fields keep the browser's menu", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  const file = await stored(page, "Right", [BINDER, BOX], [
    { copy: { ...copies[23]!, quantity: 3 }, storage: "Blue", position: "P1-S1" }, { copy: copies[1]!, storage: "Blue", position: "P1-S2" }, { copy: copies[2]!, storage: "Blue", position: "P1-S2" },
    { copy: { ...copies[11]!, quantity: 2 }, storage: "Staples" },
  ]);
  await openSignedIn(page, "/storage/Blue");
  await page.evaluate(() => window.addEventListener("contextmenu", (event) => { document.documentElement.dataset.menu = event.defaultPrevented ? "ours" : "browser"; }));
  const whose = page.locator("html");
  await slot(page, "P1-S1").click({ button: "right" });
  await expect(whose).toHaveAttribute("data-menu", "ours");
  await expect(toast(page, "Took 1 copy of Azure Wizard 24 out")).toBeVisible();
  await expect.poll(() => places(page, file)).toEqual(expect.arrayContaining(["Azure Wizard 24: - - x1", "Azure Wizard 24: Blue P1-S1 x2"]));
  await undo(page);
  await expect.poll(() => places(page, file)).toContain("Azure Wizard 24: Blue P1-S1 x3");
  // Two kinds in one slot: which one?
  await slot(page, "P1-S2").click({ button: "right" });
  const which = page.getByRole("menu", { name: "Take one copy out" });
  await expect(which.getByRole("menuitem")).toHaveCount(2);
  await which.getByRole("menuitem").first().click();
  await expect.poll(async () => (await places(page, file)).filter((one) => one.includes("Blue P1-S2")).length).toBe(1);
  // An empty slot, a text field and the menu key have the browser's own menu.
  await slot(page, "P1-S7").click({ button: "right" });
  await expect(whose).toHaveAttribute("data-menu", "browser");
  await page.locator("main").getByRole("textbox", { name: "Page, 1 to 6" }).click({ button: "right" });
  await expect(whose).toHaveAttribute("data-menu", "browser");

  await page.goto("/storage/Staples");
  await tiles(page).first().click({ button: "right" });
  await expect.poll(() => places(page, file)).toContain("Azure Knight 12: Staples - x1");
  await button(page, "Cards: In this box").click();
  await page.getByRole("menu").getByText("In no storage").click();
  await tiles(page).filter({ hasText: "Azure Knight 12" }).click({ button: "right" });
  await expect.poll(() => places(page, file)).toContain("Azure Knight 12: Staples - x2");
  // The list has it too.
  await bar(page).getByRole("button", { name: "Done" }).click();
  await button(page, "What is shown").click();
  await page.getByRole("menu").getByText("List", { exact: true }).click();
  await page.keyboard.press("Escape");
  await page.locator(".lines-list li").filter({ hasText: "Azure Knight 12" }).click({ button: "right" });
  await expect.poll(() => places(page, file)).toContain("Azure Knight 12: Staples - x1");
});

test("the slots show language, condition, edition and code, until that is switched off", async ({ page }) => {
  await stored(page, "Signs", [BINDER], [
    { copy: { ...copies[23]!, language: "DE", set_code: "DS18-DE024", condition: "Good", first_edition: true, quantity: 2 }, storage: "Blue", position: "P1-S1" }, { copy: copies[1]!, storage: "Blue", position: "P1-S2" }, { copy: copies[2]!, storage: "Blue" },
  ]);
  await openSignedIn(page, "/storage/Blue");
  const first = slot(page, "P1-S1");
  await expect(first.locator(".code")).toContainText("DS18-DE024");
  await expect(first.locator(".art .marks")).toContainText("GD");
  await expect(first.locator(".art .marks")).toContainText("1st");
  await expect(first.locator(".code .stamp")).toBeVisible();
  await expect(first.getByRole("link", { name: `DS18-DE024, ${copies[23]!.rarity}` })).toBeVisible();
  await expect(first.getByRole("link", { name: /Good/ })).toBeVisible();
  await expect(slot(page, "P1-S2").locator(".art .marks")).toHaveCount(0); // near mint is not said
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/signs-${test.info().project.name}.png`, fullPage: true });
  await button(page, "What is shown").click();
  await page.getByRole("menuitemcheckbox", { name: /^Signs on the cards/ }).click();
  await expect(first.locator(".code")).toHaveCount(0);
  await remembered(page, '"storage.signs":false');
  await page.reload();
  await expect(first).toBeVisible();
  await expect(first.locator(".code")).toHaveCount(0);
});

test("the order of the storages and of the cards in them is remembered; the address comes first", async ({ page }) => {
  await stored(page, "Order", [BINDER, BOX], [{ copy: copies[23]!, storage: "Staples" }, { copy: copies[11]!, storage: "Staples" }]);
  await openSignedIn(page, "/storage");
  const names = page.locator(".storage-name");
  await menu(page, "Sort: Name", "Reversed");
  await expect(names.first()).toHaveText("Staples");
  await remembered(page, '"storages.sort":"-name"');
  await page.goto("/storage");
  await expect(names.first()).toHaveText("Staples");
  await page.goto("/storage?sort=name");
  await expect(names.first()).toHaveText("Blue");

  await page.goto("/storage/Staples");
  await expect(tiles(page).first()).toContainText("Azure Knight 12");
  await menu(page, "Sort: Name", "Reversed");
  await expect(tiles(page).first()).toContainText("Azure Wizard 24");
  await remembered(page, '"storage.sort":"-name"');
  await page.goto("/storage/Staples");
  await expect(tiles(page).first()).toContainText("Azure Wizard 24");
  await page.goto("/storage/Staples?sort=name");
  await expect(tiles(page).first()).toContainText("Azure Knight 12");
});

test("a link to a place marks it in a box and in the list of a binder too", async ({ page }) => {
  await stored(page, "At", [BINDER, BOX], [{ copy: copies[23]!, storage: "Blue", position: "P5-S4" }, { copy: copies[1]!, storage: "Blue", position: "P1-S1" }, { copy: copies[11]!, storage: "Staples", position: "Div: Spells" }]);
  await openSignedIn(page, "/storage/Blue?look=list&at=P5-S4");
  await expect(page.locator("[data-here]")).toHaveCount(1);
  await expect(page.locator("[data-here]")).toContainText("Azure Wizard 24");
  await page.goto(`/storage/Staples?at=${encodeURIComponent("Div: Spells")}`);
  await expect(page.getByRole("tab", { name: "Spells 1" })).toHaveAttribute("aria-selected", "true");
  await expect(tiles(page)).toHaveCount(1);
});

test("a link finds its card far down a long list, as pictures and as lines, and marks it", async ({ page }) => {
  const many = await demoCopies(page, 140);
  await stored(page, "Long", [BOX], many.map((copy) => ({ copy, storage: "Staples" })));
  const wanted = 1100; // the hundredth
  await openSignedIn(page, `/storage/Staples?card=${wanted}`);
  const marked = page.locator("[data-here]");
  await expect(marked).toHaveCount(1);
  await expect(marked).toBeInViewport({ ratio: 0.5 });
  await expect(marked.getByRole("link")).toHaveAttribute("href", new RegExp(`/cards/${wanted}\\?`));
  await menu(page, "What is shown", "List");
  const line = page.locator(".row--here");
  await expect(line).toHaveCount(1);
  await expect(line).toBeInViewport({ ratio: 1 });
  await remembered(page, '"look":"list"');
  await page.reload();
  await expect(line).toBeInViewport({ ratio: 1 });
  await expect(line.getByRole("link").first()).toHaveAttribute("href", new RegExp(`/cards/${wanted}\\?`));
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/here-line-${test.info().project.name}.png` });
});

test("Take out does nothing while the number of copies does not fit", async ({ page }) => {
  const file = await stored(page, "Wrong", [BOX], [{ copy: { ...copies[11]!, quantity: 2 }, storage: "Staples" }]);
  await openSignedIn(page, "/storage/Staples");
  await button(page, "Move").click();
  await tiles(page).first().click();
  await bar(page).getByRole("textbox", { name: /^How many copies/ }).fill("1,5");
  await bar(page).getByRole("button", { name: "Take out" }).click();
  await expect(page.getByText("Enter a whole number from 1 to 2")).toBeVisible();
  await expect(toast(page, /^Took/)).toHaveCount(0);
  expect(await places(page, file)).toEqual([expect.stringMatching(/Staples.* x2$/)]);
});

test("long words in a description wrap", async ({ page }) => {
  const word = "https://example.invalid/" + "averylongwordwithoutanyspace".repeat(12);
  await stored(page, "Long", [{ name: "Blue", description: word }], []);
  await openSignedIn(page, "/storage/Blue");
  await expect(page.getByText(word)).toBeVisible();
  await expectNoSidewaysScroll(page);
});

test("slot numbers that do not fit are left out, and read out all the same", async ({ page }) => {
  test.skip(!isPhone(page), "a narrow screen");
  await stored(page, "Wide", [{ ...BINDER, rows: 2, cols: 20 }], []);
  await openSignedIn(page, "/storage/Blue");
  await expect(slot(page, "P1-S20")).toContainText("Page 1, slot 20, empty");
  await expect(slot(page, "P1-S20").locator("small")).toBeHidden();
});

test("on a short page the message of a move does not lie over the selection bar", async ({ page }) => {
  await stored(page, "Short", [{ name: "Tin", type: "Box" }], [{ copy: copies[0]!, storage: "Tin" }, { copy: copies[1]!, storage: "Tin" }, { copy: copies[2]!, storage: "Tin" }]);
  await openSignedIn(page, "/storage/Tin");
  await button(page, "Move").click();
  await tiles(page).first().click();
  await bar(page).getByRole("button", { name: "Take out" }).click();
  await expect(toast(page, "Took")).toBeVisible();
  // The place of the card that went closes, the others move, and until they have been seen there a press means what was there.
  await expect(tiles(page)).toHaveCount(2);
  await expect(page.locator(".kept-place")).toHaveCount(0);
  await pressHeldNoMore(page);
  await tiles(page).first().click();
  await animationsDone(page);
  await bar(page).getByRole("button", { name: "Move", exact: true }).click({ trial: true, timeout: 2000 });
  await expect(toast(page, "Took")).toBeVisible(); // the message was there all along
});
