import { expect, type Locator, type Page, type Request } from "@playwright/test";

import { openDeck, ownDecks } from "../decks/decks";
import { draftOf, makeImport, order, ownFile, rowsOf, TABLE } from "../import/draft";
import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, later, openSignedIn, signIn } from "./helpers";

declare const process: { pid: number }; // no Node types are installed

/*
 * A window is open, something is typed, and another device changes the same thing. Each window is tried twice:
 * once after the page has loaded the change, and once "at once", before it has heard of it.
 */

const WEB = { "X-OpenYuGi-Client": "web" };
let made = 0;

/** Another device changes something, and the page has loaded and shown it: `path` is what it loads, `seen` a text in the answer. */
async function changedElsewhere(page: Page, path: RegExp, seen: string, act: () => Promise<void>): Promise<void> {
  const loaded = page.waitForResponse(async (answer) => answer.request().method() === "GET" && path.test(decodeURIComponent(answer.url())) && (await answer.text()).includes(seen));
  await act();
  await loaded;
  await page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => setTimeout(() => requestAnimationFrame(() => setTimeout(done))))));
}

// A GET already on the way may carry a later change, even after a long quiet spell.
const reading = new WeakMap<Page, Map<Request, ReturnType<typeof later>>>();
test.beforeEach(({ page }) => {
  const active = new Map<Request, ReturnType<typeof later>>();
  reading.set(page, active);
  page.on("request", (request) => {
    if (request.method() === "GET") active.set(request, later());
  });
  const end = (request: Request) => {
    active.get(request)?.resolve();
    active.delete(request);
  };
  page.on("requestfinished", end);
  page.on("requestfailed", end);
});

/** Another device changes something, and the page does not get to know it before `heard()`. */
async function changedUnheard(page: Page, path: RegExp, act: () => Promise<void>): Promise<() => void> {
  const active = reading.get(page)!;
  const heard = later();
  await page.route((url) => path.test(decodeURIComponent(url.href)), async (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      // A request caught while the route was being installed is safe to leave waiting too.
      active.get(request)?.resolve();
      await heard.promise;
    }
    await route.continue();
  });
  await Promise.all([...active].filter(([request]) => path.test(decodeURIComponent(request.url()))).map(([, done]) => done.promise));
  await act();
  return heard.resolve;
}

const choice = (window: Locator, how: "Keep mine" | "Take the other", field: string) => window.getByRole("button", { name: `${how}: ${field}`, exact: true });
const CHANGED = "This was changed meanwhile.";

// ------------------------------------------------------------------------------------------------ O-01: correct card

const CARD = /\/db\/cards\/\d+$/;
async function ownCard(page: Page): Promise<number> {
  await signIn(page);
  const card = { name: `Open Form ${process.pid} ${made++}`, type: "Effect Monster", frameType: "effect", desc: "Lights the way.", atk: 1200, def: 800, level: 4, race: "Warrior", attribute: "LIGHT" };
  return ((await (await page.request.post("/api/v1/db/cards", { data: card, headers: WEB })).json()) as { id: number }).id;
}
const cardOf = async (page: Page, id: number) => (await (await page.request.get(`/api/v1/db/cards/${id}`)).json()) as Record<string, unknown>;

async function correctCard(page: Page): Promise<{ id: number; form: Locator }> {
  const id = await ownCard(page);
  await openSignedIn(page, `/cards/${id}`);
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Correct card" }).click();
  const form = page.getByRole("dialog", { name: "Correct card" });
  await expect(form.getByLabel("Card text", { exact: true })).toHaveValue("Lights the way.");
  return { id, form };
}

test("correct card: what another device corrected stays", async ({ page }) => {
  const { id, form } = await correctCard(page);
  await form.getByLabel("Archetype", { exact: true }).fill("Mine");
  await changedElsewhere(page, CARD, "Other device.", () => change(page, "PATCH", `/db/cards/${id}`, { desc: "Other device.", atk: 1500 }));
  await form.getByRole("button", { name: "Save", exact: true }).click();
  await expect(form).toBeHidden();
  expect(await cardOf(page, id)).toMatchObject({ desc: "Other device.", atk: 1500, archetype: "Mine" });
});

test("correct card, at once and in the same field: both texts are shown, and only a choice replaces one", async ({ page }) => {
  const { id, form } = await correctCard(page);
  await form.getByLabel("Card text", { exact: true }).fill("My text.");
  const heard = await changedUnheard(page, CARD, () => change(page, "PATCH", `/db/cards/${id}`, { desc: "Other device.", def: 900 }));
  const save = form.getByRole("button", { name: "Save", exact: true });
  await save.click();
  await expect(form.getByText(CHANGED)).toBeVisible();
  await save.click(); // still without knowing what is there
  await expect(form.getByText(CHANGED)).toBeVisible();
  heard();
  await expect(form.getByText("Other device.")).toBeVisible();
  await expect(form.getByLabel("Card text", { exact: true })).toHaveValue("My text.");
  await expect(form.getByLabel("DEF", { exact: true })).toHaveValue("900");
  await expectAccessible(page, "[role=dialog]");
  await expectNoSidewaysScroll(page);
  await save.click();
  await expect(choice(form, "Keep mine", "Card text")).toBeFocused();
  expect((await cardOf(page, id)).desc).toBe("Other device.");
  await choice(form, "Keep mine", "Card text").click();
  await save.click();
  await expect(form).toBeHidden();
  expect(await cardOf(page, id)).toMatchObject({ desc: "My text.", def: 900 });
});

// ------------------------------------------------------------------------------------------------ O-02: a row of an import

const ROW = /\/imports\/[^/]+\/rows(\/\d+|\?.*)?$/;
async function importRow(page: Page, more = ""): Promise<{ path: string; id: string; form: Locator; now: () => Promise<Record<string, unknown>> }> {
  const file = await ownFile(page, "Rows", [], ["Blue Binder", "Red Binder"]);
  const id = await makeImport(page, file, TABLE, {}, "cards.csv");
  const row = (await rowsOf(page, id)).find((one) => JSON.stringify(one).includes("Crimson"))!.id as number;
  await openSignedIn(page, `/import/${id}/rows${more}`);
  await page.getByRole("list", { name: "Rows" }).getByText("Crimson Dragon 3", { exact: true }).click();
  const form = page.getByRole("dialog", { name: "Crimson Dragon 3" });
  await expect(form.getByLabel("Copies", { exact: true })).toHaveValue("2");
  return { path: `/imports/${id}/rows/${row}`, id, form, now: async () => (await rowsOf(page, id)).find((one) => one.id === row)! };
}

test("import row: what another device put right stays, and the window shows it", async ({ page }) => {
  const { path, form, now } = await importRow(page);
  await form.getByLabel("Condition", { exact: true }).selectOption("Good");
  await changedElsewhere(page, ROW, '"quantity":7', () => change(page, "PATCH", path, { quantity: 7, storage: "Red Binder" }));
  await form.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(form).toBeHidden();
  expect(await now()).toMatchObject({ quantity: 7, storage: "Red Binder", condition: "Good" });
});

test("import row, at once: refused, then both states are there and the second press takes nothing back", async ({ page }) => {
  const { path, form, now } = await importRow(page);
  await form.getByLabel("Condition", { exact: true }).selectOption("Good");
  await form.getByLabel("Price per copy", { exact: true }).fill("9,99");
  const heard = await changedUnheard(page, /\/imports\//, () => change(page, "PATCH", path, { quantity: 7, storage: "Red Binder", unit_amount: "5.00" }));
  const keep = form.getByRole("button", { name: "Keep", exact: true });
  await keep.click();
  await expect(form.getByText("changed somewhere else")).toBeVisible();
  heard();
  await expect(form.getByLabel("Copies", { exact: true })).toHaveValue("7");
  await expect(form.getByText("before: 2", { exact: true })).toBeVisible();
  await expect(form.getByLabel("Price per copy", { exact: true })).toHaveValue("9,99");
  await keep.click();
  await expect(choice(form, "Keep mine", "Price per copy")).toBeFocused();
  expect(await now()).toMatchObject({ quantity: 7, condition: "Near Mint", unit_amount: "5.00" });
  await choice(form, "Take the other", "Price per copy").click();
  await expect(form.getByLabel("Price per copy", { exact: true })).toHaveValue("5.00");
  await keep.click();
  await expect(form).toBeHidden();
  expect(await now()).toMatchObject({ quantity: 7, storage: "Red Binder", condition: "Good", unit_amount: "5.00" });
});

test("import row: the window stays with what was typed when the row leaves the list behind it", async ({ page }) => {
  const { path, form, now } = await importRow(page, "?part=new");
  await form.getByLabel("Condition", { exact: true }).selectOption("Good");
  await changedElsewhere(page, ROW, '"status":"skipped"', () => change(page, "PATCH", path, { exclude: true }));
  await expect(page.getByRole("list", { name: "Rows", includeHidden: true }).getByText("Crimson Dragon 3", { exact: true })).toHaveCount(0);
  await expect(form.getByLabel("Condition", { exact: true })).toHaveValue("Good");
  await form.getByRole("button", { name: "Keep", exact: true }).click();
  await expect(form).toBeHidden();
  expect((await now()).condition).toBe("Good");
});

// ------------------------------------------------------------------------------------------------ O-03: details of a deck

const detailsPath = (folder: string) => `/decks/Lantern.ydk/metadata?folder=${encodeURIComponent(folder)}`;
async function detailsOf(page: Page, folder: string): Promise<Record<string, unknown>> {
  return ((await (await page.request.get(`/api/v1/decks/Lantern.ydk?folder=${encodeURIComponent(folder)}`)).json()) as { metadata: Record<string, unknown> }).metadata;
}
async function deckDetails(page: Page): Promise<{ folder: string; form: Locator }> {
  const folder = await ownDecks(page, ["Lantern"]);
  await change(page, "PATCH", detailsPath(folder), { notes: "Old note", tags: ["Old"] });
  await openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}`);
  await page.getByRole("button", { name: "More for Lantern" }).click();
  await page.getByRole("menuitem", { name: "Tags, cover, notes" }).click();
  const form = page.getByRole("dialog", { name: "Tags, cover, notes" });
  await expect(form.getByLabel("Notes", { exact: true })).toHaveValue("Old note");
  return { folder, form };
}

test("deck details: note, format and tags of another device stay", async ({ page }) => {
  const { folder, form } = await deckDetails(page);
  await form.getByLabel("New tag").fill("Mine");
  await changedElsewhere(page, /\/decks\?/, "Edison", () => change(page, "PATCH", detailsPath(folder), { notes: "A long note", format_label: "Edison" }));
  await form.getByRole("button", { name: "Save" }).click();
  await expect(form).toBeHidden();
  expect(await detailsOf(page, folder)).toMatchObject({ notes: "A long note", format_label: "Edison", tags: ["Old", "Mine"] });
});

test("deck details, at once: another field is no conflict; the same one is asked, and tags are joined", async ({ page }) => {
  const { folder, form } = await deckDetails(page);
  await form.getByLabel("Notes", { exact: true }).fill("My note");
  await form.getByLabel("New tag").fill("Mine");
  await form.getByRole("button", { name: "Add", exact: true }).click();
  const heard = await changedUnheard(page, /\/decks\?/, () => change(page, "PATCH", detailsPath(folder), { notes: "Their note", tags: ["Old", "Theirs"] }));
  const save = form.getByRole("button", { name: "Save" });
  await save.click();
  await expect(form.getByText(CHANGED)).toBeVisible();
  heard();
  await expect(form.getByText("Their note")).toBeVisible();
  await save.click();
  expect((await detailsOf(page, folder)).notes).toBe("Their note");
  await expect(form.getByLabel("Notes", { exact: true })).toHaveValue("My note");
  await choice(form, "Keep mine", "Notes").click();
  await save.click();
  await expect(form).toBeHidden();
  expect(await detailsOf(page, folder)).toMatchObject({ notes: "My note", tags: ["Old", "Theirs", "Mine"] });
});

test("deck details on the page of the deck, at once: the other field stays", async ({ page }) => {
  const folder = await openDeck(page, "Lantern");
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Tags, cover, notes" }).click();
  const form = page.getByRole("dialog", { name: "Tags, cover, notes" });
  await form.getByLabel("Format, your own label").fill("Goat");
  const heard = await changedUnheard(page, /\/decks[/?]/, () => change(page, "PATCH", detailsPath(folder), { notes: "Their note" }));
  await form.getByRole("button", { name: "Save" }).click();
  await expect(form).toBeHidden();
  heard();
  expect(await detailsOf(page, folder)).toMatchObject({ notes: "Their note", format_label: "Goat" });
});

// ------------------------------------------------------------------------------------------------ O-04: storages of an import

const DRAFT = /\/imports\/[^/]+$/;
async function importStorages(page: Page): Promise<{ id: string; form: Locator }> {
  const file = await ownFile(page, "Stores", [], ["Own Box"]);
  const id = await makeImport(page, file, "Name;Set code;Rarity;Quantity;Storage\nCrimson Dragon 3;DS13-EN003;Ultra Rare;1;Alpha\nEmerald Dragon 5;DS15-EN005;Starlight Rare;1;Beta\n", {}, "cards.csv");
  await openSignedIn(page, `/import/${id}`);
  await page.locator(".import-line", { hasText: "from the file" }).getByRole("button").click();
  const form = page.getByRole("dialog", { name: "Storages of the file" });
  await form.getByLabel("Beta", { exact: true }).selectOption({ label: "No storage" });
  return { id, form };
}
const alphaElsewhere = (page: Page, id: string, map: Record<string, string | null>) => () => change(page, "PATCH", `/imports/${id}`, { options: { missing_storages: "map", storage_map: map } });

test("storages of an import: the choice of another device stays", async ({ page }) => {
  const { id, form } = await importStorages(page);
  await changedElsewhere(page, DRAFT, '"Alpha":"Own Box"', alphaElsewhere(page, id, { Alpha: "Own Box" }));
  await form.getByRole("button", { name: "Use these" }).click();
  await expect(form).toBeHidden();
  expect((await draftOf(page, id)).options.storage_map).toEqual({ Alpha: "Own Box", Beta: null });
});

test("storages of an import, at once: the second press keeps both, and the same storage is asked", async ({ page }) => {
  const { id, form } = await importStorages(page);
  const heard = await changedUnheard(page, /\/imports\//, alphaElsewhere(page, id, { Alpha: "Own Box", Beta: "Own Box" }));
  const use = form.getByRole("button", { name: "Use these" });
  await use.click();
  await expect(form.getByText("changed somewhere else")).toBeVisible();
  heard();
  await expect(form.getByLabel("Alpha", { exact: true })).toHaveValue("Own Box");
  await use.click();
  await expect(choice(form, "Keep mine", "Beta")).toBeFocused();
  await choice(form, "Keep mine", "Beta").click();
  await use.click();
  await expect(form).toBeHidden();
  expect((await draftOf(page, id)).options.storage_map).toEqual({ Alpha: "Own Box", Beta: null });
});

// ------------------------------------------------------------------------------------------------ O-05: a folder of decks

const FOLDERS = /\/decks\/tree$/;
async function deckFolder(page: Page): Promise<{ folder: string; form: Locator; now: () => Promise<Record<string, unknown>> }> {
  const folder = await ownDecks(page, []);
  await openSignedIn(page, `/decks?in=${encodeURIComponent(folder)}`);
  await page.getByRole("button", { name: `Folder ${folder}` }).click();
  await page.getByRole("menuitem", { name: "Change folder" }).click();
  const form = page.getByRole("dialog", { name: "Change folder" });
  const all = async () => (await (await page.request.get("/api/v1/deck-folders")).json()) as Record<string, unknown>[];
  return { folder, form, now: async () => (await all()).find(({ path }) => path === folder)! };
}

test("deck folder: the description of another device stays", async ({ page }) => {
  const { folder, form, now } = await deckFolder(page);
  await form.getByRole("button", { name: "Green" }).click();
  await changedElsewhere(page, FOLDERS, "Of the other device", () => change(page, "PATCH", "/deck-folders", { path: folder, description: "Of the other device" }));
  await form.getByRole("button", { name: "Save" }).click();
  await expect(form).toBeHidden();
  expect(await now()).toMatchObject({ color: "#1a9478", description: "Of the other device" });
});

test("deck folder, at once: the same field is asked", async ({ page }) => {
  const { folder, form, now } = await deckFolder(page);
  await form.getByLabel("Description", { exact: true }).fill("Mine");
  const heard = await changedUnheard(page, FOLDERS, () => change(page, "PATCH", "/deck-folders", { path: folder, description: "Theirs", color: "#db6ba3" }));
  const save = form.getByRole("button", { name: "Save" });
  await save.click();
  await expect(form.getByText(CHANGED)).toBeVisible();
  heard();
  await choice(form, "Keep mine", "Description").click();
  await save.click();
  await expect(form).toBeHidden();
  expect(await now()).toMatchObject({ color: "#db6ba3", description: "Mine" });
});

// ------------------------------------------------------------------------------------------------ O-06: order details and columns

const orderOf = async (page: Page, id: string) => ((await draftOf(page, id)) as unknown as { order: Record<string, unknown> }).order;
async function orderDetails(page: Page): Promise<{ id: string; seller: Locator; postage: Locator }> {
  const id = await makeImport(page, await ownFile(page, "Order"), order(`OF${process.pid}${made++}`));
  await openSignedIn(page, `/import/${id}`);
  const seller = page.getByLabel("Seller", { exact: true });
  if (!(await seller.isVisible())) await page.getByText("Order details").click();
  await seller.fill("My seller");
  return { id, seller, postage: page.getByLabel("Postage", { exact: true }) };
}

test("order details: typed text stays, and the postage of another device comes in", async ({ page }) => {
  const { id, seller, postage } = await orderDetails(page);
  await changedElsewhere(page, DRAFT, "9.99", () => change(page, "PATCH", `/imports/${id}`, { order: { shipping: "9.99" } }));
  await expect(postage).toHaveValue("9.99");
  await expect(seller).toHaveValue("My seller");
  await page.getByRole("button", { name: "Keep these details" }).click();
  await expect.poll(() => orderOf(page, id)).toMatchObject({ seller: "My seller", shipping: "9.99" });
});

test("order details, at once: refused, typed text stays, the second press keeps both", async ({ page }) => {
  const { id, seller, postage } = await orderDetails(page);
  const heard = await changedUnheard(page, /\/imports\//, () => change(page, "PATCH", `/imports/${id}`, { order: { shipping: "9.99" } }));
  await page.getByRole("button", { name: "Keep these details" }).click();
  await expect(page.getByText("changed somewhere else")).toBeVisible();
  heard();
  await expect(postage).toHaveValue("9.99");
  await expect(seller).toHaveValue("My seller");
  await page.getByRole("button", { name: "Keep these details" }).click();
  await expect.poll(() => orderOf(page, id)).toMatchObject({ seller: "My seller", shipping: "9.99" });
});

test("columns: a chosen column stays when another device reads the file with others", async ({ page }) => {
  const id = await makeImport(page, await ownFile(page, "Columns"), "Card;Code;Many;Note\nCrimson Dragon 3;DS13-EN003;2;x\n", {}, "cards.csv");
  const read = (map: Record<string, string>) => change(page, "PATCH", `/imports/${id}`, { csv: { preset: "custom", separator: ";", column_map: map } });
  await read({ name: "Card", set_code: "", quantity: "" });
  await openSignedIn(page, `/import/${id}/columns`);
  await page.getByLabel("Set code", { exact: true }).selectOption("Code");
  await changedElsewhere(page, DRAFT, '"quantity":"Many"', () => read({ name: "Card", set_code: "", quantity: "Many" }));
  await expect(page.getByLabel("Set code", { exact: true })).toHaveValue("Code");
  await expect(page.getByLabel("Copies", { exact: true })).toHaveValue("Many");
  await page.getByRole("button", { name: "Read the row" }).click();
  await expect(page).toHaveURL(new RegExp(`/import/${id}$`));
  expect(((await draftOf(page, id)) as unknown as { csv: { column_map: Record<string, string> } }).csv.column_map).toMatchObject({ name: "Card", set_code: "Code", quantity: "Many" });
});

// ------------------------------------------------------------------------------------------------ O-07 and O-08

test("card editor: a value that changed under the typed one is shown, and nothing is replaced without a choice", async ({ page }) => {
  const id = await ownCard(page);
  await openSignedIn(page, `/catalog?view=cards&card=${id}`);
  const editor = page.getByRole("region", { name: "Edit" });
  await editor.getByLabel("ATK", { exact: true }).fill("1300");
  await changedElsewhere(page, /\/db\/cards\/\d+\/entry/, "2500", () => change(page, "PATCH", `/db/cards/${id}`, { atk: 2500, def: 900 }));
  const save = editor.getByRole("button", { name: "Save card" });
  await expect(choice(editor, "Keep mine", "ATK")).toBeVisible();
  await save.click();
  expect(await cardOf(page, id)).toMatchObject({ atk: 2500, def: 900 });
  await choice(editor, "Keep mine", "ATK").click();
  await save.click();
  await expect.poll(() => cardOf(page, id)).toMatchObject({ atk: 1300, def: 900 });
});

test("card editor, at once: the server notices", async ({ page }) => {
  const id = await ownCard(page);
  await openSignedIn(page, `/catalog?view=cards&card=${id}`);
  const editor = page.getByRole("region", { name: "Edit" });
  await editor.getByLabel("ATK", { exact: true }).fill("1300");
  const heard = await changedUnheard(page, /\/db\/cards\/\d+\/entry/, () => change(page, "PATCH", `/db/cards/${id}`, { atk: 2500 }));
  await editor.getByRole("button", { name: "Save card" }).click();
  await expect(editor.getByText(CHANGED)).toBeVisible();
  expect((await cardOf(page, id)).atk).toBe(2500);
  heard();
  await choice(editor, "Take the other", "ATK").click();
  await expect(editor.getByLabel("ATK", { exact: true })).toHaveValue("2500");
});

test("Save list pressed while the list to copy is still on its way is not lost", async ({ page }) => {
  const own = `Held ${process.pid} ${made++}`;
  const copy = `${own} copy`;
  const folder = await ownDecks(page, ["Lantern"]);
  await change(page, "PUT", `/banlists/${encodeURIComponent(own)}`, { cards: { 1001: "Limited" }, type: "classical" });
  await change(page, "PATCH", detailsPath(folder), { banlist: own });
  let arrive!: () => void;
  const answered = new Promise<void>((resolve) => { arrive = resolve; });
  await page.route(`**/api/v1/banlists/${encodeURIComponent(own)}`, async (route) => {
    await answered;
    await route.fallback();
  });
  await openSignedIn(page, `/decks/${encodeURIComponent(folder)}/Lantern`);
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Save ban list as" }).click();
  const form = page.getByRole("dialog", { name: "Save ban list as" });
  await form.getByLabel("Name", { exact: true }).fill(copy);
  const pressed = form.getByRole("button", { name: "Save list" }).click();
  await page.waitForTimeout(500);
  arrive();
  await pressed;
  await expect(form).toHaveCount(0);
  expect((await page.request.get(`/api/v1/banlists/${encodeURIComponent(copy)}`)).ok()).toBe(true);
});

test("an own ban list is replaced only while it is the one that was read", async ({ page }) => {
  const own = `House ${process.pid} ${made++}`;
  const list = (cards: Record<string, string>) => change(page, "PUT", `/banlists/${encodeURIComponent(own)}`, { cards, type: "classical" });
  const now = async () => ((await (await page.request.get(`/api/v1/banlists/${encodeURIComponent(own)}`)).json()) as { cards: Record<string, string> }).cards;
  const folder = await ownDecks(page, ["Lantern"]);
  await list({ 1001: "Limited" });
  await change(page, "PATCH", detailsPath(folder), { banlist: own });
  await page.route("**/api/v1/banlists?*", async (route) => {
    await new Promise((done) => { setTimeout(done, 1500); });
    await route.fallback();
  }, { times: 1 });
  await openSignedIn(page, `/decks/${encodeURIComponent(folder)}/Lantern`);
  await page.locator("main").getByRole("button", { name: "More", exact: true }).click();
  await page.getByRole("menuitem", { name: "Save ban list as" }).click();
  const form = page.getByRole("dialog", { name: "Save ban list as" });
  await form.getByLabel("Name", { exact: true }).fill(own);
  await form.locator("select").nth(1).selectOption({ label: "1 copy" });
  const save = form.getByRole("button", { name: "Save list" });
  await save.click(); // pressed before the names of the lists are here
  await expect(form.getByText("Save again to replace it")).toBeVisible();
  const heard = await changedUnheard(page, /\/banlists/, () => list({ 1001: "Limited", 1005: "Forbidden" }));
  await save.click();
  await expect(form.getByText(CHANGED)).toBeVisible();
  expect(await now()).toEqual({ 1001: "Limited", 1005: "Forbidden" });
  heard();
  await expect(form.locator("select").nth(4)).toHaveValue("Forbidden");
  let written = 0;
  page.on("request", (request) => { if (request.method() === "PUT") written++; });
  await save.click();
  await page.waitForTimeout(500);
  expect(written).toBe(0); // it asks first
  await expect(form.getByText("Save again to replace it")).toBeVisible();
  // These words stood there from the first time already. A press before the list has been read again only asks once more.
  await expect(async () => {
    await save.click();
    await expect(form).toBeHidden({ timeout: 2_000 });
  }).toPass();
  expect(written).toBe(1);
  expect(await now()).toEqual({ 1001: "Limited", 1002: "Limited", 1005: "Forbidden" });
});
