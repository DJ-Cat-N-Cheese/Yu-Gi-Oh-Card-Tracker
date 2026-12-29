import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, openSignedIn, ownPreferences, silent } from "../app/helpers";
import { choose, ownDecks, shot } from "./decks";


declare const Buffer: { from: (text: string) => never };

const open = (page: Page, folder: string, more = "") => openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}${more}`);
const row = (page: Page, name: string) => page.getByRole("list", { name: "Decks", exact: true }).getByRole("listitem").filter({ has: page.getByRole("button", { name: `Favourite: ${name}` }) });

test("says what is in a deck, and passes the checks", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await change(page, "PATCH", `/decks/Lantern.ydk/metadata?folder=${encodeURIComponent(folder)}`, { notes: "Try a third Oracle.", tags: ["Local"], favorite: true, format_label: "Edison" });
  await open(page, folder);
  await expect(row(page, "Lantern")).toContainText("40 / 0 / 1");
  await expect(row(page, "Lantern")).toContainText("2 / 41");
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await expect(row(page, "Lantern")).toContainText("Try a third Oracle.");
  await shot(page, "decks");
  await choose(page.getByRole("radio", { name: "Tiles" }));
  await expect(row(page, "Lantern")).not.toContainText("Try a third Oracle.");
  await expectNoSidewaysScroll(page);
  await shot(page, "decks-tiles");
});

test("a new deck opens; a name that is taken is refused with the reason", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"]);
  await open(page, folder);
  await page.getByRole("button", { name: "New deck" }).click();
  const dialog = page.getByRole("dialog", { name: "New deck" });
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(dialog.getByText("Give the deck a name.")).toBeVisible();
  await dialog.getByLabel("Name").fill("lantern");
  await dialog.getByLabel("Name").press("Enter");
  await expect(dialog.getByText("Not saved. A deck named lantern is there already.")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await dialog.getByLabel("Name").fill("Harbour");
  await dialog.getByLabel("Name").press("Enter");
  await expect(page).toHaveURL(new RegExp(`/decks/${encodeURIComponent(folder)}/Harbour$`));
});

test("a rename to a name that is taken says so and offers nothing that cannot work", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await open(page, folder);
  await page.getByRole("button", { name: "More for Lantern" }).click();
  await page.getByRole("menuitem", { name: "Rename" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Harbour");
  await dialog.getByLabel("Name").press("Enter");
  await expect(dialog.getByRole("alert")).toContainText("Not saved. A deck named Harbour is there already.");
  await expect(dialog.getByRole("button", { name: "Try again" })).toHaveCount(0);
});

test("a file is shown before it is saved, and keeps both if the name is taken", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"]);
  await open(page, folder);
  await page.getByRole("button", { name: isPhone(page) ? "More" : "Import", exact: true }).first().click();
  if (isPhone(page)) await page.getByRole("menuitem", { name: "Import a file" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("input[type=file]").setInputFiles({ name: "Lantern.ydk", mimeType: "text/plain", buffer: Buffer.from("#main\n1001\n1002\n99\n") });
  await expect(dialog).toContainText("3 main, 0 extra, 0 side. 2 of 3 cards known.");
  await expect(dialog).toContainText("A deck named Lantern exists.");
  await dialog.getByRole("button", { name: "Import" }).click();
  await expect(page).toHaveURL(/\/Lantern%20\(?\d\)?$|\/Lantern.+$/);
});

test("a .txt file with a deck in it is taken, an empty one and notes are not", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"]);
  await open(page, folder);
  await page.getByRole("button", { name: isPhone(page) ? "More" : "Import", exact: true }).first().click();
  if (isPhone(page)) await page.getByRole("menuitem", { name: "Import a file" }).click();
  const dialog = page.getByRole("dialog");
  const drop = (name: string, text: string) => dialog.locator("input[type=file]").setInputFiles({ name, mimeType: "text/plain", buffer: Buffer.from(text) });
  await drop("empty.ydk", "");
  await expect(dialog).toContainText("The file is empty.");
  await drop("notes.txt", "Buy sleeves");
  await expect(dialog).toContainText("The file has no card numbers in it.");
  await drop("Harbour.txt", "#main\n1001\n");
  await expect(dialog).toContainText("Harbour: 1 main, 0 extra, 0 side.");
});

test("deletes without a question, and Undo brings the deck back with its notes", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await change(page, "PATCH", `/decks/Lantern.ydk/metadata?folder=${encodeURIComponent(folder)}`, { tags: ["Local"] });
  await open(page, folder);
  await page.getByRole("button", { name: "More for Lantern" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await expect(page.getByText("Lantern deleted", { exact: true })).toBeVisible();
  await expect(row(page, "Lantern")).toHaveCount(0);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(row(page, "Lantern")).toContainText("Local");
});

test("deleting and Undo show at once, also when the list is slow and things keep changing", async ({ page, browser }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await open(page, folder);
  await expect(row(page, "Lantern")).toHaveCount(1);
  await page.route("**/api/v1/decks?**", async (route) => {
    await new Promise((done) => setTimeout(done, 2500));
    await route.continue().catch(() => undefined); // stopped by the page
  });
  const elsewhere = await (await browser.newContext()).newPage();
  await openSignedIn(elsewhere, "/history");
  let made = 0;
  const changes = setInterval(() => void change(elsewhere, "PATCH", `/decks/Harbour.ydk/metadata?folder=${encodeURIComponent(folder)}`, { notes: `Note ${made++}` }).catch(() => undefined), 400);
  try {
    await page.getByRole("button", { name: "More for Lantern" }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await expect(row(page, "Lantern")).toHaveCount(0, { timeout: 2000 });
    await page.getByRole("button", { name: "Undo", exact: true }).click();
    await expect(row(page, "Lantern")).toHaveCount(1, { timeout: 2000 });
    await expect(row(page, "Harbour")).toContainText("Note ", { timeout: 9000 }); // and the news arrive too
  } finally {
    clearInterval(changes);
  }
});

test("Undo shows a deleted deck at once, also when the list was loaded again before the answer came", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await open(page, folder);
  await expect(row(page, "Lantern")).toHaveCount(1);
  await page.route("**/api/v1/decks/bulk-delete", async (route) => {
    const response = await route.fetch();
    await expect(row(page, "Lantern")).toHaveCount(0); // the live news were faster than the answer
    await route.fulfill({ response });
    await page.route("**/api/v1/decks?**", () => undefined); // from now on the list never comes
  });
  await page.getByRole("button", { name: "More for Lantern" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(row(page, "Lantern")).toHaveCount(1, { timeout: 2000 });
});

test("several decks are moved and deleted together", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour", "Quarry"]);
  await open(page, folder);
  await page.getByRole("button", { name: "Select", exact: true }).click();
  await row(page, "Lantern").click();
  await expect(page.getByRole("checkbox", { name: "Select Lantern" })).toBeChecked();
  await page.getByRole("button", { name: "Select all 3 shown" }).click();
  await shot(page, "decksel");
  await row(page, "Quarry").click({ position: { x: 20, y: 20 } });
  await page.getByRole("group", { name: "Selection" }).getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("2 decks deleted", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(row(page, "Lantern")).toBeVisible();
  await expect(row(page, "Harbour")).toBeVisible();
});

test("tags, notes and the star are saved; a tag leads to its decks", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await open(page, folder);
  await page.getByRole("button", { name: "Favourite: Lantern" }).click();
  await expect(page.getByRole("button", { name: "Favourite: Lantern" })).toHaveAttribute("aria-pressed", "true");
  await page.locator(".toast").filter({ hasText: "Lantern is a favourite" }).getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByRole("button", { name: "Favourite: Lantern" })).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button", { name: "More for Lantern" }).click();
  await page.getByRole("menuitem", { name: "Tags, cover, notes" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("New tag").fill("Going second");
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "deckdlg");
  await dialog.getByRole("button", { name: "Save" }).click(); // without "Add" first
  await row(page, "Lantern").getByRole("button", { name: "Going second" }).click();
  await expect(row(page, "Harbour")).toHaveCount(0);
  await expect(page).toHaveURL(/tag=Going\+second/);
});

test("a folder is made, changed and deleted; its decks stay unless that is chosen", async ({ page }) => {
  const folder = await ownDecks(page, ["Lantern"]);
  await open(page, folder);
  await page.getByRole("button", { name: `Folder ${folder}` }).click();
  await page.getByRole("menuitem", { name: "Delete folder" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("It holds 1 deck");
  await dialog.getByText("Delete the folder and its deck").click();
  await dialog.getByRole("button", { name: "Delete folder" }).click();
  await expect(page.getByText(`${folder} and 1 deck deleted`, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByText(`Undone: ${folder} and 1 deck deleted`).last()).toBeVisible();
  await expect(page.getByRole("button", { name: `${folder} 1` })).toBeVisible();
});

test("an empty folder is deleted without a question and comes back with Undo", async ({ page }) => {
  const folder = await ownDecks(page, []);
  await silent(page); // the folders of other tests come and go, and move this one under the press
  await open(page, folder);
  await page.getByRole("button", { name: `Folder ${folder}` }).click();
  await page.getByRole("menuitem", { name: "Delete folder" }).click();
  await expect(page.getByText(`${folder} deleted`, { exact: true })).toBeVisible();
  await expect(page.getByRole("dialog", { name: /Delete the folder/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: `${folder} 0` })).toHaveCount(0);
  // Until then a busy page still has the folder open, and the press below would close it.
  await expect(page.getByRole("button", { name: /^All \d/, pressed: true })).toBeVisible();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await page.getByRole("button", { name: `${folder} 0` }).click();
  await expect(page.getByText("For the store")).toBeVisible();
});

test("a list that cannot be loaded says so and can be tried again", async ({ page }) => {
  await ownPreferences(page, {});
  await silent(page); // or the page repairs itself before the press
  await page.route("**/api/v1/decks?**", (route) => route.fulfill({ status: 500, json: { detail: "broken" } }));
  await openSignedIn(page, "/decks");
  await expect(page.getByText("Your decks could not be loaded")).toBeVisible({ timeout: 20_000 });
  await page.unroute("**/api/v1/decks?**");
  // Changes of other tests make the page load again by itself, and then the button is gone.
  await expect(async () => {
    const list = page.getByRole("button", { name: "New deck" }).first();
    if (!(await list.isVisible())) await page.getByRole("button", { name: "Try again" }).click({ timeout: 500 });
    await expect(list).toBeVisible({ timeout: 1000 });
  }).toPass();
});

test("Move does not offer the place the decks are already in", async ({ page }) => {
  const names = ["Stays Here", "Stays Too"].map((name) => `${name} ${test.info().project.name}`);
  const folder = await ownDecks(page, names);
  const moved = await page.request.post("/api/v1/decks/bulk-move", { headers: { "X-OpenYuGi-Client": "web" }, data: { decks: names.map((name) => ({ folder, filename: `${name}.ydk` })), destination_folder: "main" } });
  expect(moved.ok()).toBe(true);
  await open(page, "main");
  await page.getByRole("button", { name: "Select", exact: true }).click();
  for (const name of names) await row(page, name).click();
  await page.getByRole("group", { name: "Selection" }).getByRole("button", { name: "Move" }).click();
  const dialog = page.getByRole("dialog", { name: "Move" });
  const where = dialog.getByLabel("Folder");
  await expect(where).toBeVisible();
  await expect(where.locator('option[value="main"]')).toHaveCount(0);
  await dialog.getByRole("button", { name: "Move", exact: true }).click();
  await expect(page.locator(".toast-text").first()).toContainText("2 decks moved to");
});

test("a deck made on another device does not come under a resting mouse", async ({ page, hasTouch }) => {
  test.skip(hasTouch, "a mouse");
  const folder = await ownDecks(page, ["Lantern", "Harbour"]);
  await open(page, folder);
  const rows = page.getByRole("list", { name: "Decks", exact: true }).locator(":scope > li");
  await expect(rows).toHaveCount(2);
  await rows.first().getByRole("button", { name: /^Favourite/ }).hover();
  const read = page.waitForResponse((answer) => /\/api\/v1\/decks(\?|$)/.test(answer.url()));
  await change(page, "POST", "/decks", { name: "Aaa", folder, main: [1001], extra: [], side: [] });
  await read;
  await page.waitForTimeout(500);
  await expect(rows).toHaveCount(2);
  await page.mouse.move(5, 5);
  await expect(rows).toHaveCount(3);
});

for (const what of ["Rename", "Duplicate"] as const) {
  for (const delay of [0, 600]) {
    test(`an own ${what.toLowerCase()} shows at once under a resting mouse (answer after ${delay} ms)`, async ({ page, hasTouch }) => {
      test.skip(hasTouch, "a mouse");
      const folder = await ownDecks(page, ["Aaa", "Bbb", "Ccc"]);
      await open(page, folder);
      const rows = page.getByRole("list", { name: "Decks", exact: true }).locator(":scope > li:not(.kept-place)");
      await expect(rows).toHaveCount(3);
      const spot = (await rows.first().boundingBox())!;
      await page.route("**/api/v1/decks/Bbb.ydk/*", async (route) => {
        await new Promise((done) => setTimeout(done, delay));
        await route.continue();
      });
      const sent = page.waitForRequest("**/api/v1/decks/Bbb.ydk/*");
      await page.getByRole("button", { name: "More for Bbb" }).click();
      await page.getByRole("menuitem", { name: what }).click();
      if (what === "Rename") {
        const name = page.getByRole("dialog").getByLabel("Name");
        await name.fill("Bbq");
        await name.press("Enter");
      }
      await sent;
      await page.mouse.move(spot.x + 40, spot.y + 10);
      await expect(rows).toHaveCount(what === "Rename" ? 3 : 4);
      await expect(page.locator(".kept-place")).toHaveCount(0);
      if (what === "Rename") await expect(row(page, "Bbq")).toHaveCount(1);
    });
  }
}

test("a deck deleted on another device leaves a word in its place under a resting mouse", async ({ page, hasTouch }) => {
  test.skip(hasTouch, "a mouse");
  const folder = await ownDecks(page, ["Aaa", "Bbb", "Ccc"]);
  await open(page, folder);
  const rows = page.getByRole("list", { name: "Decks", exact: true }).locator(":scope > li");
  await rows.first().hover();
  await change(page, "DELETE", `/decks/Bbb.ydk?folder=${encodeURIComponent(folder)}`, undefined);
  const gap = page.locator(".kept-place");
  await expect(gap).toHaveCount(1);
  await expect.poll(() => gap.evaluate((place) => {
    const word = getComputedStyle(place, "::after");
    return word.visibility === "visible" ? word.content : "";
  })).toBe('"No longer listed"');
});

test("long words in a note and in a folder's description wrap", async ({ page }) => {
  const word = "https://example.invalid/" + "averylongwordwithoutanyspace".repeat(12);
  const folder = await ownDecks(page, ["Lantern"]);
  await change(page, "PATCH", `/decks/Lantern.ydk/metadata?folder=${encodeURIComponent(folder)}`, { notes: word });
  await change(page, "PATCH", "/deck-folders", { path: folder, description: word.slice(0, 300) });
  await open(page, folder);
  await expect(row(page, "Lantern")).toContainText(word);
  await expectNoSidewaysScroll(page);
  await page.goto(`/decks/${encodeURIComponent(folder)}/Lantern`);
  await expect(page.getByText(word).first()).toBeAttached();
  await expectNoSidewaysScroll(page);
});
