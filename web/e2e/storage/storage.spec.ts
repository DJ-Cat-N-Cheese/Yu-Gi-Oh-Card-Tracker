import { expect, type Page, test } from "@playwright/test";

import { expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn, type TestCopy } from "../app/helpers";
import { demoCopies, places, stored } from "./helpers";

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
  await dialog.getByLabel("Name", { exact: true }).fill("blue");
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

test("dragging: into a slot, onto a section, and to the next page", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  const file = await stored(page, "Drag", [BINDER, BOX], [{ copy: copies[23]!, storage: "Blue", position: "P1-S1" }, { copy: copies[11]!, storage: "Staples" }]);
  await openSignedIn(page, "/storage/Blue");
  const middle = async (what: ReturnType<typeof slot>) => {
    const box = (await what.boundingBox())!;
    return [box.x + box.width / 2, box.y + box.height / 2] as const;
  };
  await page.mouse.move(...(await middle(slot(page, "P1-S1"))));
  await page.mouse.down();
  await page.mouse.move(...(await middle(slot(page, "P1-S2"))), { steps: 6 });
  await expect(slot(page, "P1-S2")).toHaveAttribute("data-over", "true");
  await page.mouse.up();
  await expect.poll(() => places(page, file)).toContain("Azure Wizard 24: Blue P1-S2 x1");
  await expect(page).toHaveURL(/\/storage\/Blue/); // the drag did not open the card
  await page.mouse.move(...(await middle(slot(page, "P1-S2"))));
  await page.mouse.down();
  await page.mouse.move(...(await middle(button(page, "Next page"))), { steps: 6 });
  await expect(slot(page, "P3-S1").or(slot(page, "P2-S1")).first()).toBeVisible();
  await expect(slot(page, "P1-S1")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.mouse.up();
  await page.goto("/storage/Staples");
  await page.mouse.move(...(await middle(tiles(page).first().locator(".art"))));
  await page.mouse.down();
  await page.mouse.move(...(await middle(page.getByRole("tab", { name: /^Spells/ }))), { steps: 6 });
  await page.mouse.up();
  await expect.poll(() => places(page, file)).toContain("Azure Knight 12: Staples Div: Spells x1");
  await expect(page.getByRole("tab", { name: "Spells 1" })).toBeVisible();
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
  await expect(toast(page, /Took 1 copy out|Moved/)).toBeVisible(); // one message for all moves while it is open
  await expect.poll(() => places(page, file)).toEqual(expect.arrayContaining(["Azure Knight 12: - - x1", "Azure Knight 12: Staples Div: Spells x1"]));
});

test("an empty collection and an unknown storage say what to do", async ({ page }) => {
  await stored(page, "None", []);
  await openSignedIn(page, "/storage");
  await expect(page.locator("main")).toContainText("Add your binders and boxes to find cards again.");
  await page.goto("/storage/Gone");
  await expect(page.locator("main")).toContainText("This storage is not in the open collection");
});
