import { expect, type Page } from "@playwright/test";

import { change, expectAccessible, expectNoSidewaysScroll, later, openSignedIn, ownCollection, ownPreferences, signIn } from "../app/helpers";
import { test } from "../quiet";

declare const process: { pid: number; env: Record<string, string | undefined> }; // no Node types are installed

const WEB = { "X-OpenYuGi-Client": "web" };
/** A card of the demo catalog for each project, for what an own card cannot show. */
const LISTED: Record<string, number> = { "chromium-390": 1041, "chromium-820": 1042, "chromium-1440": 1043, "webkit-390": 1044, "webkit-1440": 1045 };
let made = 0;

interface Own { id: number; name: string; code: string }

/** A card with printings in a set of its own, so that tests do not get in each other's way. */
async function ownCard(page: Page, numbers = 2): Promise<Own> {
  await signIn(page);
  const mark = `${test.info().project.name.replace(/[a-z]+-/, (kind) => kind.charAt(0))}${test.info().workerIndex}${made++}`.toUpperCase();
  const name = `Lantern Keeper ${mark}`;
  const { id } = await (await page.request.post("/api/v1/db/cards", { data: { name, type: "Effect Monster", frameType: "effect", desc: "Lights the way.", atk: 1200, def: 800, level: 4 }, headers: WEB })).json();
  const code = `T${(Number.parseInt(mark.slice(1), 10) % 46656).toString(36).toUpperCase()}${mark.charAt(0)}`; // at most 6 characters, as real ones
  for (let at = 1; at <= numbers; at++) await change(page, "POST", `/db/cards/${id}/variants`, { set_code: `${code}-EN00${at}`, set_rarity: "Common", set_name: `Test Set ${mark}` });
  return { id, name, code };
}

const open = (page: Page, params: Record<string, string>) => openSignedIn(page, `/catalog?${new URLSearchParams(params)}`);
const editor = (page: Page) => page.getByRole("region", { name: "Edit" });
const rows = (page: Page, list: string) => page.getByRole("list", { name: list, exact: true }).getByRole("listitem");
const printing = (code: string, rarity = "Common") => `${new URLSearchParams({ code, rarity })}`;
const undo = (page: Page) => page.getByRole("button", { name: "Undo" }).first();
/** The newest message, so that Undo is not clicked on an older one. */
const done = (page: Page, text: string | RegExp) => expect(page.locator(".toast-text").first()).toHaveText(text);
const stored = async (page: Page, id: number) => (await page.request.get(`/api/v1/db/cards/${id}`)).json();
const shot = async (page: Page, name: string) => {
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/catalog-${name}-${test.info().project.name}.png` });
};

test("a printing is found, changed and changed back", async ({ page }) => {
  const { id, name, code } = await ownCard(page);
  await open(page, {});
  await page.getByRole("searchbox", { name: "Search printings" }).fill(`${code}-EN001`);
  await expect(rows(page, "Printings")).toHaveCount(1);
  await expectNoSidewaysScroll(page);
  await rows(page, "Printings").getByRole("link", { name }).click();
  const save = editor(page).getByRole("button", { name: "Save", exact: true });
  await expect(save).toBeDisabled();
  await editor(page).getByLabel("Set code").fill(`${code}-EN009`);
  await editor(page).getByLabel("Rarity").selectOption("Ultra Rare");
  await shot(page, "printing");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await save.click();
  await done(page, `${code}-EN009 saved`);
  await expect(editor(page).getByText(`${code}-EN009, Ultra Rare`)).toBeVisible();
  await undo(page).click();
  await expect(page.locator(".toast-text").getByText(/^Undone: /)).toBeVisible();
  expect((await stored(page, id)).card_sets.map((one: { set_code: string; set_rarity: string }) => [one.set_code, one.set_rarity]).toSorted()).toEqual([[`${code}-EN001`, "Common"], [`${code}-EN002`, "Common"]]);
});

test("a refused change of a card leads to Updates", async ({ page }) => {
  const { id, code } = await ownCard(page, 1);
  await page.route("**/api/v1/db/cards/*/variants/*", (route) => route.fulfill({ status: 409, json: { detail: "The file with your own catalog changes is damaged. Go to Updates to repair it.", code: "own_changes_damaged" } }));
  await open(page, { view: "printings", card: `${id}`, printing: printing(`${code}-EN001`) });
  await editor(page).getByLabel("Rarity").selectOption("Ultra Rare");
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  const note = editor(page).getByRole("alert").filter({ hasText: "Go to Updates" });
  await expect(note.getByRole("button", { name: "Try again" })).toHaveCount(0);
  await expect(note.getByRole("link", { name: "Updates" })).toHaveAttribute("href", "/updates");
  await expectAccessible(page);
});

test("cards by most printings, sets by the last change", async ({ page }) => {
  const { name, code } = await ownCard(page, 9);
  const sort = async (entry: string) => {
    await page.getByRole("main").getByRole("button", { name: /^Sort:/ }).click();
    await page.getByRole("menuitemcheckbox", { name: entry }).click();
  };
  await open(page, { view: "cards" });
  await sort("Most printings");
  await expect(page).toHaveURL(/sort=-printings/);
  await expect(rows(page, "Cards").filter({ hasText: name })).toBeVisible();
  await change(page, "PATCH", `/db/sets/${code}`, { set_name: name.replace("Lantern Keeper", "Test Set"), name: `Changed ${code}` });
  await open(page, { view: "sets" });
  await sort("Last changed");
  await expect(rows(page, "Sets").filter({ hasText: `Changed ${code}` })).toBeVisible();
});

test("a printing is added, deleted, and comes back", async ({ page }) => {
  const { id, code } = await ownCard(page);
  await open(page, { card: `${id}`, printing: printing(`${code}-EN001`) });
  await editor(page).getByLabel("Rarity").selectOption("Secret Rare");
  await editor(page).getByRole("button", { name: "Save as new printing" }).click();
  await expect(editor(page).getByText(`${code}-EN001, Secret Rare`)).toBeVisible();
  expect((await stored(page, id)).card_sets).toHaveLength(3);
  await editor(page).getByRole("button", { name: "Delete printing" }).click();
  await done(page, `${code}-EN001 deleted`);
  expect((await stored(page, id)).card_sets).toHaveLength(2);
  await undo(page).click();
  await expect.poll(async () => (await stored(page, id)).card_sets.length).toBe(3);
});

test("every value of a card can be changed; what a second device changes meanwhile stays", async ({ page }) => {
  const { id } = await ownCard(page);
  await open(page, { view: "cards", card: `${id}` });
  const field = (label: string) => editor(page).getByLabel(label, { exact: true });
  await field("ATK").fill("a lot");
  await editor(page).getByRole("button", { name: "Save card" }).click();
  await expect(editor(page).getByText("Enter a number, ? or nothing.")).toBeVisible();
  await expect(field("ATK")).toBeFocused();
  await field("ATK").fill("?");
  await field("Archetype").fill("Lantern");
  await field("Type line").fill("Warrior, Effect");
  await change(page, "PATCH", `/db/cards/${id}`, { desc: "Changed on the other device." });
  await expect(field("Card text")).toHaveValue("Changed on the other device.");
  await expect(field("ATK")).toHaveValue("?");
  await shot(page, "card");
  await editor(page).getByRole("button", { name: "Save card" }).click();
  await done(page, "Card saved");
  expect(await stored(page, id)).toMatchObject({ atk: -1, archetype: "Lantern", typeline: ["Warrior", "Effect"], desc: "Changed on the other device.", def: 800 });
  await undo(page).click();
  await expect(field("ATK")).toHaveValue("1200");
  await expect(field("Card text")).toHaveValue("Changed on the other device.");
});

test("on a slow line nothing is sent twice, and a lost answer is not saved twice", async ({ page }) => {
  const { id, code } = await ownCard(page);
  await open(page, { card: `${id}`, printing: printing(`${code}-EN001`) });
  const gate = later();
  let sent = 0;
  await page.route(`**/api/v1/db/cards/${id}/variants?*`, async (route) => {
    sent++;
    if (sent > 1) return route.fallback();
    await gate.promise;
    await route.fetch(); // it arrives, but the answer is lost
    return route.abort();
  });
  await editor(page).getByLabel("Rarity").selectOption("Super Rare");
  const add = editor(page).getByRole("button", { name: "Save as new printing" });
  await add.click();
  await expect(editor(page).getByRole("button", { name: "Delete printing" })).toBeDisabled();
  await expect(editor(page).getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  expect(sent).toBe(1);
  gate.resolve();
  await expect(page.getByRole("alert").getByText(/Trying again is safe/)).toBeVisible();
  await page.getByRole("button", { name: "Try again" }).click();
  await done(page, `${code}-EN001 added`);
  expect((await stored(page, id)).card_sets).toHaveLength(3);
});

test("Undo is refused with the reason once somebody changed the card again", async ({ page }) => {
  const { id } = await ownCard(page);
  await open(page, { view: "cards", card: `${id}` });
  await editor(page).getByLabel("Archetype").fill("Lantern");
  await editor(page).getByRole("button", { name: "Save card" }).click();
  await done(page, "Card saved");
  await change(page, "PATCH", `/db/cards/${id}`, { archetype: "Torch" });
  await undo(page).click();
  await done(page, /Cannot be undone: .* was changed since/);
  expect((await stored(page, id)).archetype).toBe("Torch");
});

test("a new picture goes to several printings at once", async ({ page }) => {
  const { id } = await ownCard(page, 3);
  await open(page, { view: "cards", card: `${id}` });
  await editor(page).getByText("One artwork for many printings").click();
  await editor(page).getByRole("button", { name: "Add artwork" }).click();
  const picture = await page.request.get("/media/cards/1001");
  const window = page.locator(".dialog");
  await window.getByRole("button", { name: "Add artwork" }).click();
  await expect(window.getByText("Choose a picture first.")).toBeVisible();
  await window.getByText("Another file for the large view").click();
  await window.locator("input[type=file]").first().setInputFiles({ name: "new.jpg", mimeType: "image/jpeg", buffer: await picture.body() });
  await window.locator("input[type=file]").last().setInputFiles({ name: "large.jpg", mimeType: "image/jpeg", buffer: await picture.body() });
  await expect(window.getByText("large.jpg")).toBeVisible();
  await expect(window.getByText(/^\d+ × \d+ pixels$/)).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "add-artwork");
  await window.getByRole("button", { name: "Add artwork" }).click();
  await expect(page.locator(".dialog")).toBeHidden();
  await expect(editor(page).getByRole("button", { name: /^Artwork / })).toHaveCount(2);
  await editor(page).getByRole("button", { name: "Select all 3" }).click();
  await shot(page, "artworks");
  await editor(page).getByRole("button", { name: "Change 3 printings" }).click();
  await done(page, "3 printings changed");
  const images = async () => new Set((await stored(page, id)).card_sets.map((one: { card_image_id: number }) => one.card_image_id));
  const [changed] = await images();
  expect((await images()).size).toBe(1);
  await undo(page).click();
  await expect.poll(async () => (await images()).has(changed)).toBe(false);
  await expect(editor(page).getByRole("button", { name: /^Artwork / })).toHaveCount(2);
});

test("a whole set: new code, a rarity for every card, deleted, and all of it back", async ({ page }) => {
  const { id, code } = await ownCard(page);
  await open(page, { view: "sets", q: code });
  await expect(rows(page, "Sets")).toHaveCount(1);
  await rows(page, "Sets").getByRole("link").click();
  await editor(page).getByLabel("Set code").fill(`${code}N`);
  await expect(editor(page).getByText(new RegExp(`^${code}-(EN00[12]) becomes ${code}N-\\1, 2 printings in all\\. Copies of these printings show the new code\\.$`))).toBeVisible();
  await shot(page, "set");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await done(page, `${code} is now ${code}N`);
  const codes = async () => (await stored(page, id)).card_sets.map((one: { set_code: string }) => one.set_code).toSorted();
  expect(await codes()).toEqual([`${code}N-EN001`, `${code}N-EN002`]);
  await undo(page).click();
  await expect.poll(codes).toEqual([`${code}-EN001`, `${code}-EN002`]);
  await expect(rows(page, "Sets").getByText(new RegExp(`${code}(?!N)`))).toBeVisible(); // the list has followed

  await rows(page, "Sets").getByRole("link").click();
  await editor(page).getByText("Add a rarity to every card").click();
  await editor(page).getByLabel("Rarity").last().selectOption("Ultra Rare");
  await editor(page).getByRole("button", { name: "Add to 1 card" }).click();
  await done(page, /added/);
  expect((await codes()).length).toBeGreaterThan(2);
  await undo(page).click();
  await expect.poll(async () => (await codes()).length).toBe(2);

  for (let left = await page.locator(".toast-close").count(); left > 0; left--) await page.locator(".toast-close").first().click();
  await editor(page).getByRole("button", { name: "Delete set" }).click();
  await page.locator(".dialog").getByRole("button", { name: "Delete set" }).click();
  await done(page, / deleted$/);
  await undo(page).click();
  await expect.poll(async () => (await page.request.get(`/api/v1/db/cards/${id}`)).status()).toBe(200);
  expect(await codes()).toHaveLength(2);
});

test("a set does not take the code of another set", async ({ page }) => {
  const other = await ownCard(page, 1);
  const { id, code } = await ownCard(page, 1);
  await open(page, { view: "sets", q: code });
  await rows(page, "Sets").getByRole("link").click();
  await editor(page).getByLabel("Set code").fill(other.code);
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(editor(page).getByText(new RegExp(`^${other.code} is the code of Test Set `))).toBeVisible();
  await expect(editor(page).getByRole("button", { name: "Try again" })).toHaveCount(0);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  expect((await stored(page, id)).card_sets.map((one: { set_code: string }) => one.set_code)).toEqual([`${code}-EN001`]);
  await editor(page).getByLabel("Set code").fill(`${code}N`);
  await expect(editor(page).getByText(/ is the code of /)).toHaveCount(0);
  await editor(page).getByLabel("Set code").fill("a b/c");
  await editor(page).getByRole("button", { name: "Save", exact: true }).click();
  await expect(editor(page).getByText("Only letters, digits and hyphens, at most 20.")).toBeVisible();
});

test("a set that was renamed or deleted by hand is taken back under Changed", async ({ page }) => {
  const { id, code } = await ownCard(page, 1);
  const codes = async () => (await stored(page, id)).card_sets.map((one: { set_code: string }) => one.set_code);
  const row = (text: string) => rows(page, "Changed sets").filter({ hasText: text });
  await change(page, "POST", `/db/sets/${code}/rename`, { new_prefix: `${code}R` });
  await open(page, { view: "changed" });
  await shot(page, "changed-sets");
  await row(`Now ${code}R`).getByRole("button", { name: /^Undo/ }).click();
  await done(page, `${code} taken back`);
  await expect(row(`Now ${code}R`)).toHaveCount(0);
  expect(await codes()).toEqual([`${code}-EN001`]);

  await change(page, "DELETE", `/db/sets/${code}`, undefined);
  await page.reload();
  await expect(row(code).filter({ hasText: "Deleted" })).toBeVisible(); // the page is there, with its heading
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await row(code).filter({ hasText: "Deleted" }).getByRole("button", { name: /^Undo/ }).click();
  await expect.poll(async () => (await page.request.get(`/api/v1/db/cards/${id}`)).status()).toBe(200);
  await expect.poll(codes).toEqual([`${code}-EN001`]);
});

test("a deleted card is listed under Changed and comes back", async ({ page }) => {
  const id = LISTED[test.info().project.name]!;
  await open(page, { view: "cards", card: `${id}` });
  const name = await editor(page).getByRole("heading", { level: 2 }).innerText();
  await editor(page).getByRole("button", { name: "Delete card" }).click();
  await page.locator(".dialog").getByRole("button", { name: "Delete card" }).click();
  await done(page, `${name} deleted`);
  await open(page, { view: "changed" });
  // The name is gone with the card, or known from before.
  const row = rows(page, "Changed cards").filter({ hasText: new RegExp(`${name}|Card ${id}`) });
  await expect(row).toBeVisible();
  await shot(page, "changed");
  await expectNoSidewaysScroll(page);
  await row.getByRole("link").click();
  await editor(page).getByRole("button", { name: "Bring the card back" }).click();
  await done(page, "Card is back");
  await expect(editor(page).getByRole("heading", { level: 2, name })).toBeVisible();
});

test("a card comes by link, with only the chosen printings", async ({ page }) => {
  await open(page, {});
  let asked: unknown;
  await page.route("**/api/v1/db/import/card/preview", (route) => route.fulfill({ json: { name: "Harbor Owl", type: "Effect Monster", desc: "It watches the ships.", atk: 500, defense: 900, level: 2, linkval: null, attribute: "WIND", race: "Winged Beast", card_id: null, printings: [{ set_code: "HRB-EN001", set_name: "Harbor", set_rarity: "Common", is_known: false }, { set_code: "HRB-EN002", set_name: "Harbor", set_rarity: "Rare", is_known: false }] } }));
  await page.route("**/api/v1/db/import/card", (route) => {
    asked = route.request().postDataJSON();
    return route.fulfill({ json: { success: true, message: "", undo_id: null } });
  });
  await page.getByRole("button", { name: "Add by link" }).click();
  const window = page.locator(".dialog");
  await window.getByLabel("Yugipedia page").fill("https://example.com/wiki/Owl");
  await window.getByRole("button", { name: "Look" }).click();
  await expect(window.getByText(/Enter a link such as/)).toBeVisible();
  await window.getByLabel("Yugipedia page").fill("https://yugipedia.com/wiki/Harbor_Owl");
  await window.getByRole("button", { name: "Look" }).click();
  await expect(window.getByRole("heading", { name: "Harbor Owl" })).toBeVisible();
  await window.getByLabel("Select HRB-EN002, Rare").uncheck({ force: true });
  await shot(page, "link");
  await window.getByRole("button", { name: "Add card with 1 printing" }).click();
  await done(page, "Harbor Owl added");
  expect(asked).toEqual({ url: "https://yugipedia.com/wiki/Harbor_Owl", language: "en", printings: [{ set_code: "HRB-EN001", set_rarity: "Common" }] });
});

test("a set that is not released yet says so before it is added", async ({ page }) => {
  await open(page, { add: "set" });
  let released = "announced";
  await page.route("**/api/v1/db/import/set/preview", (route) => route.fulfill({ json: { name: "Harbor Lights", code: "HRB", date: "2099-01-01", released, cards: [{ set_code: "HRB-EN001", name: "Harbor Owl", set_rarity: "Common", is_new_card: true, is_known: false }] } }));
  const window = page.getByRole("dialog", { name: "Add by link" });
  const look = async () => {
    await window.getByLabel("Yugipedia page").fill("https://yugipedia.com/wiki/Harbor_Lights");
    await window.getByRole("button", { name: "Look" }).click();
    await expect(window.getByRole("button", { name: "Add 1 printing" })).toBeEnabled();
  };
  await look();
  await expect(window.getByText("This set is not released yet.")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  released = "yes";
  await window.getByLabel("Yugipedia page").fill("");
  await look();
  await expect(window.getByText("This set is not released yet.")).toHaveCount(0);
});

test("the address opens Add by link, for a card or a set, and closing takes it out", async ({ page }) => {
  for (const [add, kind] of [["link", "Card"], ["set", "Set"]] as const) {
    await open(page, { add, view: "sets" });
    const window = page.getByRole("dialog", { name: "Add by link" });
    await expect(window.getByRole("radio", { name: kind })).toBeChecked();
    await window.getByRole("button", { name: "Close" }).first().click();
    await expect(window).toBeHidden();
    await expect(page).toHaveURL(/\/catalog\?view=sets$/);
  }
});

test("a picture is pasted, and text on the clipboard is no picture", async ({ page }) => {
  const { id } = await ownCard(page);
  await open(page, { view: "cards", card: `${id}` });
  await editor(page).getByText("One artwork for many printings").click();
  await editor(page).getByRole("button", { name: "Add artwork" }).click();
  const window = page.locator(".dialog");
  await window.getByRole("radio", { name: "Paste" }).check();
  const paste = (address?: string) => window.getByLabel("Copy a picture, then paste it here").evaluate(async (field, from) => {
    const clipboardData = new DataTransfer();
    if (from) clipboardData.items.add(new File([await (await fetch(from)).blob()], "image.jpg", { type: "image/jpeg" }));
    else clipboardData.setData("text/plain", "no picture");
    const event = new Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(event, "clipboardData", { value: clipboardData }); // WebKit leaves out what the constructor gets
    field.dispatchEvent(event);
  }, address);
  await paste();
  await expect(window.getByText("There is no picture in what was pasted.", { exact: false })).toBeVisible();
  await paste("/media/cards/1001");
  await expect(window.getByText(/^\d+ × \d+ pixels$/)).toBeVisible();
  await window.getByRole("button", { name: "Add artwork" }).click();
  await expect(window).toBeHidden();
  await expect(editor(page).getByRole("button", { name: /^Artwork / })).toHaveCount(2);
});

test("order and look are remembered, and the address comes first", async ({ page }) => {
  await ownPreferences(page, { choices: {} });
  await open(page, { view: "cards" });
  const saved = (what: string) => page.waitForResponse((answer) => answer.request().method() === "PATCH" && (answer.request().postData() ?? "").includes(what));
  const looks = saved("catalog.look");
  await page.getByRole("radio", { name: "Pictures" }).click();
  await looks;
  await page.getByRole("button", { name: "Sort: Name" }).click();
  const orders = saved("catalog.order_cards");
  await page.getByRole("menuitemradio", { name: "ATK" }).or(page.getByRole("menuitemcheckbox", { name: "ATK" })).click();
  await orders;
  await open(page, { view: "cards" });
  await expect(page.getByRole("button", { name: "Sort: Attack (ATK)" })).toBeVisible();
  await expect(page.getByRole("radio", { name: "Pictures" })).toBeChecked();
  await open(page, { view: "cards", sort: "name", as: "list" });
  await expect(page.getByRole("button", { name: "Sort: Name" })).toBeVisible();
  await expect(page.getByRole("radio", { name: "List" })).toBeChecked();
  await open(page, {}); // printings have an order of their own
  await expect(page.getByRole("button", { name: "Sort: Name" })).toBeVisible();
});

test("a value taken over from the old version is given up for that of the source, and Undo brings it back", async ({ page }) => {
  await signIn(page);
  const id = LISTED[test.info().project.name]! + 20;
  const { name, desc } = await stored(page, id);
  await change(page, "PATCH", `/db/cards/${id}`, { desc: "An old text." });
  await page.route("**/api/v1/db/overlay/migration", (route) => route.fulfill({ json: { language: "en", status: "done", migrated_at: null, has_database: true, overlay_error: null, report_available: true, review: { field_edits: 1, possible_deletions: 0, total: 1 } } }));
  await page.route("**/api/v1/db/overlay/migration/kept", (route) => route.fulfill({ json: { language: "en", items: [
    { kind: "field_edits", card_id: id, name, fields: [{ field: "atk", mine: 1200, source: 1300 }], is_kept: true },
    { kind: "variant_adds", card_id: id, name, set_code: "DS10-EN777", set_rarity: "Rare", fields: [], is_kept: true }] } }));
  await open(page, { view: "changed" });
  await page.getByRole("button", { name: "Show", exact: true }).click();
  const window = page.locator(".dialog");
  await window.getByText("Added printings (1)").click();
  await expect(window).toContainText("DS10-EN777, Rare");
  await window.getByText("Your texts and values (1)").click();
  await expect(window).toContainText("ATK 1200, the source has 1300");
  await expect(window).toContainText("“Use the source” also gives up: Text"); // corrected later, by hand
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "taken-over");
  await window.getByRole("button", { name: new RegExp(`^Use the source ?, ${name}$`) }).click();
  await done(page, `${name} is as in the source`);
  expect((await stored(page, id)).desc).toBe(desc);
  await undo(page).click();
  await expect.poll(async () => (await stored(page, id)).desc).toBe("An old text.");
  await change(page, "DELETE", `/db/cards/${id}/edits?part=fields`, undefined);
});

test("printings that are not out are listed and removed, and a refusal says why", async ({ page }) => {
  const one = { card_id: 1, variant_id: "a", set_code: "HRB-EN001", set_name: "Harbor Lights", set_rarity: "Quarter Century Secret Rare", image_id: null, released: "2099-09-30" };
  let items = [{ ...one, name: "Harbor Owl", in_use: false }, { ...one, name: "Harbor Heron", variant_id: "b", set_code: "HRB-EN002", in_use: true }];
  let isRefused = true;
  await page.route(/\/api\/v1\/db\/unreleased(\?|$)/, (route) => route.fulfill({ json: { items } }));
  await page.route("**/api/v1/db/unreleased/remove**", (route) => {
    if (isRefused) return route.fulfill({ status: 503, headers: { "X-OpenYuGi-Nothing-Saved": "true" }, json: { detail: "A file could not be read: it is damaged", code: "http_503" } });
    expect(route.request().postDataJSON()).toEqual({ variant_ids: ["a"] });
    items = items.slice(1);
    return route.fulfill({ json: { removed: 1, undo_id: null } });
  });
  await open(page, { view: "changed" });
  await page.getByRole("button", { name: "Look" }).click();
  const window = page.getByRole("dialog", { name: "Not released yet" });
  const list = window.getByRole("list", { name: "Not released yet" }).getByRole("listitem");
  await expect(list).toHaveCount(2);
  // The reason why a row cannot be picked stands where a narrow screen shows it.
  await expect(list.nth(1)).toContainText(/in use · HRB-EN002/);
  await expect(window.getByRole("checkbox")).toHaveCount(1);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "unreleased");
  await list.first().locator(".check").click();
  await expect(window.getByRole("checkbox", { name: "Select Harbor Owl, HRB-EN001" })).toBeChecked();
  await window.getByRole("button", { name: "Remove", exact: true }).click();
  await expect(window.getByRole("alert")).toContainText("A file could not be read: it is damaged");
  isRefused = false;
  await window.getByRole("alert").getByRole("button", { name: "Try again" }).click();
  await done(page, "1 printing removed");
  await expect(list).toHaveCount(1);
});

test("a corrected code shows on open pages at once, and the old one again after Undo", async ({ page, context }) => {
  const { id, code } = await ownCard(page, 1);
  const [own] = (await stored(page, id)).card_sets as { variant_id: string }[];
  await ownCollection(page, "Corrected", [{ card_id: id, set_code: `${code}-EN001`, rarity: "Common", variant_id: own!.variant_id }]);
  await openSignedIn(page, "/cards");
  const tile = page.locator(".wall:not(.wall--measure) .tile");
  await expect(tile).toContainText(`${code}-EN001`);
  // The correction is made elsewhere; the page with the cards is not loaded again.
  const elsewhere = await context.newPage();
  await open(elsewhere, { view: "printings", card: `${id}`, printing: printing(`${code}-EN001`) });
  await editor(elsewhere).getByLabel("Set code").fill(`${code}-EN009`);
  await editor(elsewhere).getByRole("button", { name: "Save", exact: true }).click();
  await done(elsewhere, `${code}-EN009 saved`);
  await expect(tile).toContainText(`${code}-EN009`);
  await undo(elsewhere).click();
  await expect(tile).toContainText(`${code}-EN001`);
  await elsewhere.close();
});
