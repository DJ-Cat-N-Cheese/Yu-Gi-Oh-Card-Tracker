import { expect, type Locator, type Page } from "@playwright/test";

import { test } from "../quiet";
import { change, expectAccessible, expectNoSidewaysScroll, later, openSignedIn } from "../app/helpers";
import { addScan } from "../card/helpers";
import { demoCopies, places, remembered, stored } from "../storage/helpers";

declare const process: { platform: string };

const main = (page: Page) => page.locator("main");
const button = (page: Page, name: string | RegExp) => main(page).getByRole("button", { name, exact: true });
const toast = (page: Page, text: string | RegExp) => page.locator(".toast").filter({ hasText: text });
const dialog = (page: Page, name: string | RegExp) => page.getByRole("dialog", { name });
const undo = (page: Page) => page.locator(".toast").getByRole("button", { name: "Undo" }).first().click();
const isWide = (page: Page) => page.viewportSize()!.width >= 1100;
/** The list of what was added stands beside the cards, or in a window where there is no room. */
async function added(page: Page) {
  if (isWide(page)) return page.getByRole("complementary", { name: "Changed now" });
  await button(page, /^Changed /).click();
  return dialog(page, "Changed now");
}
/** On a phone it is in the menu. */
const addAll = async (page: Page, name: string | RegExp) => {
  if (page.viewportSize()!.width >= 700) return button(page, name).click();
  await button(page, "More").click();
  await page.getByRole("menuitem", { name }).click();
};
const closeAdded = async (page: Page) => {
  if (!isWide(page)) await dialog(page, "Changed now").getByRole("button", { name: "Done" }).click();
};

test("a tap adds a copy, quick taps add several, and the numbers can be put right", async ({ page }) => {
  const file = await stored(page, "Tap", [{ name: "Blue" }]);
  await openSignedIn(page, "/add?q=azure%20wizard%2024&storage=Blue");
  await expect(main(page)).toContainText(/New in.*Tap/);
  await expect(main(page).locator(".add-new")).toContainText("Blue");
  const tile = page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" });
  await expect(tile).toHaveClass(/tile--missing/);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  const press = tile.getByRole("button", { name: /^Add Azure Wizard 24, DS18-EN024/ });
  for (let time = 0; time < 5; time++) await press.click();
  await expect(tile.locator(".count")).toContainText("5");
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: Blue - x5"]);
  await expect(toast(page, "5 copies added")).toBeVisible();
  let list = await added(page);
  await expect(list).toContainText("DS18-EN024");
  await expectAccessible(page);
  await list.getByRole("button", { name: "One less" }).click();
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: Blue - x4"]);
  await closeAdded(page);
  await expect(isWide(page) ? page.getByRole("heading", { name: "Added +4 cards" }) : button(page, "Changed +4")).toBeVisible();
  // The card itself is one button further, and the list is still there afterwards.
  await tile.getByRole("link", { name: "Open Azure Wizard 24" }).click();
  await expect(page.locator("h1")).toHaveText("Azure Wizard 24");
  await page.goBack();
  list = await added(page);
  await expect(list).toContainText("DS18-EN024");
});

test("Undo takes back what was added; a refused addition says so and does not stay", async ({ page }) => {
  const file = await stored(page, "Undo", []);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  const tile = page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" });
  const press = tile.getByRole("button", { name: /^Add / });
  await press.click();
  await undo(page);
  await expect(toast(page, "Undone")).toBeVisible();
  await expect.poll(() => places(page, file)).toEqual([]);
  await expect(tile).toHaveClass(/tile--missing/);

  await page.route("**/batch?*", (route) => route.fulfill({ status: 422, json: { detail: "Unknown storage", code: "invalid" } }));
  await press.click();
  await press.click();
  await expect(main(page).getByText("Not saved. Unknown storage")).toBeVisible();
  await page.unroute("**/batch?*");
  await main(page).getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: - - x2"]);
});

for (const action of ["Try again", "Dismiss"]) {
  test(`a saved press leaves the earlier refusal for ${action}`, async ({ page }) => {
    const file = await stored(page, "Earlier refusal", []);
    await openSignedIn(page, "/add?q=azure%20wizard%2024");
    const refused = main(page).getByText("Not saved. This press was refused");
    await page.route("**/batch?*", (route) => route.fulfill({ status: 409, json: { detail: "This press was refused", code: "conflict" } }), { times: 1 });
    await wizard(page).click();
    await expect(refused).toBeVisible();
    await wizard(page).click();
    await expect(toast(page, "1 copy added")).toBeVisible();
    await expect(refused).toBeVisible();
    await button(page, action).click();
    await expect(refused).toHaveCount(0);
    if (action === "Dismiss") await wizard(page).click();
    await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: - - x2"]);
  });
}

test("the storage chosen for new copies is deleted on another device: the page says so", async ({ page }) => {
  const file = await stored(page, "Gone box", [{ name: "Blue" }]);
  await openSignedIn(page, "/add?q=azure%20wizard%2024&storage=Blue");
  const place = main(page).locator(".add-new-place");
  await expect(place).toHaveText("Blue");
  await change(page, "DELETE", `/collections/${encodeURIComponent(file)}/storage/Blue`, undefined);
  await expect(toast(page, "'Blue' was deleted. New copies now go to no storage.")).toBeVisible();
  await expect(place).toHaveText("No storage");
});

for (const from of ["the address", "the last choice"]) {
  test(`the storage chosen for new copies, by ${from}, is renamed on another device: they go there`, async ({ page }) => {
    const file = await stored(page, `New name ${from}`, [{ name: "Red" }, { name: "Blue" }]);
    const storage = `/collections/${encodeURIComponent(file)}/storage`;
    await openSignedIn(page, `/add?q=azure%20wizard%2024${from === "the address" ? "&storage=Blue" : ""}`);
    const place = main(page).locator(".add-new-place");
    if (from === "the last choice") {
      await page.evaluate(() => fetch("/api/v1/preferences", { method: "PATCH", body: JSON.stringify({ new_copies: { storage: "Blue" } }) }));
      await page.reload();
    }
    await expect(place).toHaveText("Blue");
    await change(page, "PATCH", `${storage}/Blue`, { name: "Green" });
    await expect(place).toHaveText("Green");
    await page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" }).getByRole("button", { name: /^Add / }).click();
    await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: Green - x1"]);
    await expect(page.getByText(/was deleted/)).toHaveCount(0);
    if (from === "the address") await expect(page).toHaveURL(/storage=Green/);
  });
}

test("new copies: language, condition, 1st edition, storage and another collection", async ({ page }) => {
  const file = await stored(page, "New", [{ name: "Blue" }]);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  await button(page, "Change").click();
  const copyWindow = dialog(page, "New copies");
  await expect(copyWindow.getByLabel("Language")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await copyWindow.getByLabel("Language").selectOption("DE");
  await copyWindow.getByLabel("Condition").selectOption("Good");
  await copyWindow.getByLabel("Storage").selectOption("Blue");
  await copyWindow.getByText("1st edition").click();
  await copyWindow.getByRole("button", { name: "Done" }).click();
  await expect(main(page).locator(".add-new")).toContainText("1st edition");
  await page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" }).getByRole("button", { name: /^Add / }).click();
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: Blue - x1"]);
  const { entries, languages, conditions } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: Record<string, unknown[]>; languages: string[]; conditions: string[] };
  expect([entries["set_code"]![0], languages[entries["language"]![0] as number], conditions[entries["condition"]![0] as number], entries["first_edition"]![0]]).toEqual(["DS18-DE024", "DE", "Good", true]);

  await button(page, "Change").click();
  await copyWindow.getByLabel("Collection").selectOption({ label: "New collection" });
  await copyWindow.getByRole("button", { name: "Done" }).click();
  await expect(copyWindow.getByText("Enter a name")).toBeVisible();
  const other = `Other ${test.info().project.name} ${Date.now()}`;
  await copyWindow.getByLabel("Name of the collection").fill(other);
  await copyWindow.getByRole("button", { name: "Done" }).click();
  await expect(main(page).locator(".add-new")).toContainText(other);
  await expect(main(page).locator(".add-new")).toContainText("No storage");
});

test("a tap right after a new collection was made goes into it, also before the list is loaded again", async ({ page }) => {
  const file = await stored(page, "Before", []);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  await button(page, "Change").click();
  const window = dialog(page, "New copies");
  await window.getByLabel("Collection").selectOption({ label: "New collection" });
  const other = `After ${test.info().project.name} ${Date.now()}`;
  await window.getByLabel("Name of the collection").fill(other);
  let goOn!: () => void;
  const held = new Promise<void>((resolve) => (goOn = resolve));
  await page.route(/\/api\/v1\/collections$/, async (route) => {
    if (route.request().method() === "GET") await held;
    await route.fallback();
  });
  await window.getByRole("button", { name: "Done" }).click();
  await expect(toast(page, `${other} is open now`)).toBeVisible();
  await expect(main(page).locator(".add-new")).toContainText(other);
  await page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" }).getByRole("button", { name: /^Add / }).click();
  await expect.poll(() => places(page, `${other}.json`)).toEqual(["Azure Wizard 24: - - x1"]);
  expect(await places(page, file)).toEqual([]);
  goOn();
});

test("all that is found is added in one step; without a filter the number has to be typed", async ({ page }) => {
  const file = await stored(page, "All", []);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  await addAll(page, /^Add all \d+$/);
  // Only the message says how many: what the server finds as well comes after the page's own hits.
  const said = page.locator(".toast-text", { hasText: /^Added \d+ copies, one of each$/ });
  await expect(said).toBeVisible();
  const found = Number((await said.textContent())!.split(" ")[1]);
  expect(found).toBeGreaterThan(1);
  await expect.poll(async () => (await places(page, file)).length).toBe(found);
  await undo(page);
  await expect.poll(() => places(page, file)).toEqual([]);
  await page.goto("/add");
  await addAll(page, /^Add all /);
  const all = dialog(page, "Add every printing there is");
  await all.getByRole("button", { name: "Add all" }).click();
  await expect(all.getByText(/^Type [\d,]+, or set a filter first$/)).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  expect(await places(page, file)).toEqual([]);
});

/** Two invented decks on /add, and the window for them is open on the first one. The first answer about its cards can fail. */
async function structureDeck(page: Page, name: string, failsFirst: boolean) {
  const file = await stored(page, name, []);
  const [one, two] = await demoCopies(page, 2);
  await page.route("**/api/v1/add/decks", (route) => route.fulfill({ json: { decks: [{ title: "Lantern Strike", kind: "structure" }, { title: "First Steps", kind: "starter" }] } }));
  let fails = failsFirst;
  await page.route("**/api/v1/add/decks/cards?*", (route) => {
    if (fails) {
      fails = false;
      return route.fulfill({ status: 502, json: { detail: "Yugipedia gave none.", code: "upstream_failed" } });
    }
    return route.fulfill({ json: { title: "Lantern Strike", cards: [{ ...one, name: "First card", quantity: 3 }, { ...two, name: "Second card", quantity: 1 }, { set_code: "ZZ-EN009", name: "Lost card", rarity: "Common", quantity: 1 }] } });
  });
  await openSignedIn(page, "/add");
  await addAll(page, page.viewportSize()!.width < 700 ? "Add a structure deck" : "Structure deck");
  const window = dialog(page, "Add a structure deck");
  await window.getByRole("combobox", { name: "Deck" }).fill("lantern");
  // On a slow machine a press got lost once while the wall behind the window was still being drawn. Once the page is quiet, one press has to do it.
  const option = page.getByRole("option", { name: /Lantern Strike/ });
  await expect(option).toBeVisible();
  await page.evaluate(() => new Promise<void>((done) => {
    let last = performance.now();
    let calm = 0;
    const look = (now: number) => {
      calm = now - last < 50 ? calm + 1 : 0;
      last = now;
      if (calm >= 10) done();
      else requestAnimationFrame(look);
    };
    requestAnimationFrame(look);
  }));
  await option.click();
  return { file, window };
}

test("a structure deck: it is asked for again after an error, and what the card data lacks is named", async ({ page }) => {
  const { window } = await structureDeck(page, "Deck lacks", true);
  await window.getByRole("button", { name: "Try again" }).click();
  await expect(window.getByText(/Lost card \(ZZ-EN009\)/)).toBeVisible();
  await expect(window).toContainText("Promo and bonus cards are not in the list");
  await expectAccessible(page, "[role=dialog]");
});

test("a structure deck comes in with one step, also twice, and goes with one Undo", async ({ page }) => {
  const { file, window } = await structureDeck(page, "Deck", false);
  await window.getByRole("button", { name: "One more" }).click();
  await window.getByRole("button", { name: "Add 8 copies" }).click();
  await expect(toast(page, "Added 8 copies from Lantern Strike")).toBeVisible();
  expect((await places(page, file)).map((line) => line.slice(-2)).toSorted()).toEqual(["x2", "x6"]);
  await undo(page);
  await expect.poll(() => places(page, file)).toEqual([]);
});

test("the whole collection: find many, change them together, remove them, each with one Undo", async ({ page }) => {
  const copies = await demoCopies(page, 9);
  const file = await stored(page, "Whole", [{ name: "Blue" }, { name: "Red" }], copies.map((copy, index) => ({ copy: { ...copy, quantity: 2 }, storage: index < 7 ? "Blue" : null })));
  const inStorage = async (name: string) => (await places(page, file)).filter((line) => line.includes(`: ${name} `)).length;
  await openSignedIn(page, "/add");
  if (isWide(page)) await main(page).getByRole("link", { name: "Change or remove many" }).click();
  else await page.goto("/add/collection");
  await expect(main(page)).toContainText("18 copies in 9 lines");
  await expect(main(page)).toContainText("Whole");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  const form = page.getByRole("form", { name: "Change all 18" });
  await form.getByRole("button", { name: "Remove all 18" }).click();
  await expect(form.getByText("Type 18, or set a filter first")).toBeVisible();
  expect(await inStorage("Blue")).toBe(7);

  await page.goto("/add/collection?storages=Blue");
  await expect(main(page)).toContainText("14 copies in 7 lines match");
  if (!isWide(page)) {
    await button(page, "1 more line").click();
    await expect(main(page).getByRole("list", { name: "Copies" }).getByRole("listitem")).toHaveCount(7);
  }
  const some = page.getByRole("form", { name: "Change all 14" });
  await some.getByLabel("Storage").selectOption("Red");
  await some.getByRole("button", { name: "Move 14 copies" }).click();
  await expect(toast(page, "Moved 14 copies")).toBeVisible();
  expect(await inStorage("Red")).toBe(7);
  await expect(main(page)).toContainText("No card matches");
  await undo(page);
  await expect.poll(() => inStorage("Blue")).toBe(7);
  await some.getByLabel("Language").selectOption("DE");
  await some.getByLabel("Condition").selectOption("Good");
  await expect(some.getByRole("button", { name: "Change and move 14 copies" })).toBeVisible(); // Red is still chosen
  await some.getByLabel("Storage").selectOption("Leave as is");
  await some.getByRole("button", { name: "Change 14 copies" }).click();
  await expect(toast(page, "Changed 14 copies")).toBeVisible();
  await expect(main(page).getByText(/-DE001/).first()).toBeVisible();
  await some.getByRole("button", { name: "Remove all 14" }).click();
  await expect.poll(async () => (await places(page, file)).length).toBe(2);
  await toast(page, "Removed 14 copies").getByRole("button", { name: "Undo" }).click();
  await expect.poll(() => inStorage("Blue")).toBe(7);
  await main(page).getByRole("group", { name: /^Copies of/ }).first().getByRole("button", { name: "One less" }).click();
  await expect.poll(async () => (await places(page, file)).filter((line) => line.endsWith("x1")).length).toBe(1);
});

test("a card without a known printing is one tap from being added with its code", async ({ page }) => {
  const file = await stored(page, "Unlisted", []);
  await page.route("**/api/v1/app/catalog/*/cards", async (route) => {
    const answer = await route.fetch();
    const cards = (await answer.json()) as { id: number[]; name: string[] } & Record<string, unknown[]>;
    const count = cards.id.length;
    // The last card once more under another number, which no printing belongs to.
    for (const [name, column] of Object.entries(cards)) if (Array.isArray(column) && column.length === count) cards[name]!.push(name === "id" ? 999_001 : name === "name" ? "Quiet Visitor" : name === "images" ? [999_001] : column.at(-1));
    await route.fulfill({ response: answer, json: cards });
  });
  await openSignedIn(page, "/add?q=quiet%20visitor");
  await expect(main(page)).toContainText("No printing is known of Quiet Visitor");
  await main(page).getByRole("link", { name: "Quiet Visitor" }).click();
  const form = dialog(page, "Add copy");
  await expect(form.getByLabel("Set code")).toBeVisible();
  await form.getByRole("button", { name: "Cancel" }).click();
  await expect(page).toHaveURL(/\/cards\/999001$/);
  expect(await places(page, file)).toEqual([]);
});

const wizard = (page: Page) => page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" }).getByRole("button", { name: /^Add / });
/** A slow line: every answer waits. */
const slow = (page: Page, delay: number, address = "**/batch?*") => page.route(address, async (route) => {
  await new Promise((done) => setTimeout(done, delay));
  await route.continue();
});

test("on a slow line copies go into the collection that was open when they were tapped", async ({ page }) => {
  const second = await stored(page, "Second", []);
  const first = await stored(page, "First", []);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  await slow(page, 1200);
  for (let time = 0; time < 3; time++) await wizard(page).click();
  await button(page, "Change").click();
  const copyWindow = dialog(page, "New copies");
  await copyWindow.getByLabel("Collection").selectOption(second);
  await copyWindow.getByRole("button", { name: "Done" }).click();
  await expect(main(page).locator(".add-new")).toContainText(second.replace(".json", ""));
  await wizard(page).click();
  await expect.poll(() => places(page, second), { timeout: 10_000 }).toEqual(["Azure Wizard 24: - - x1"]);
  expect(await places(page, first)).toEqual(["Azure Wizard 24: - - x3"]);
});

test("Undo last takes back one tap at a time once the message is closed, and names it; before the answer it waits", async ({ page }) => {
  const file = await stored(page, "Steps", []);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  for (let time = 1; time <= 3; time++) {
    await wizard(page).click();
    await expect.poll(() => places(page, file)).toEqual([`Azure Wizard 24: - - x${time}`]);
  }
  await expect(toast(page, "3 copies added")).toBeVisible();
  await toast(page, "3 copies added").getByRole("button", { name: "Close" }).click();
  await main(page).locator("h1").evaluate((heading) => { heading.tabIndex = -1; heading.focus(); });
  await page.keyboard.press("ControlOrMeta+z");
  await expect(toast(page, "Undone: 1 copy added")).toBeVisible();
  expect(await places(page, file)).toEqual(["Azure Wizard 24: - - x2"]);
  await page.keyboard.press("ControlOrMeta+z");
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: - - x1"]);
  await page.mouse.move(2, 2); // over a message it would stay
  await expect(page.locator(".toast")).toHaveCount(0, { timeout: 15_000 });
  await slow(page, 700);
  await wizard(page).click();
  await main(page).locator("h1").focus();
  await page.keyboard.press("ControlOrMeta+z");
  await expect(toast(page, "Undone: 1 copy added")).toBeVisible();
  expect(await places(page, file)).toEqual(["Azure Wizard 24: - - x1"]);
});

test("One more in Changed now, saved but the answer was lost: Try again finds that out", async ({ page }) => {
  const file = await stored(page, "More lost", []);
  await openSignedIn(page, "/add?q=azure%20wizard%2024");
  await page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: "DS18-EN024" }).getByRole("button", { name: /^Add / }).click();
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: - - x1"]);
  let tries = 0;
  await page.route("**/entries?*", async (route) => {
    if (tries++ > 0) return route.fallback();
    await route.fetch();
    return route.abort("connectionreset");
  });
  const window = await added(page);
  await window.getByRole("button", { name: "One more" }).first().click();
  await expect.poll(() => places(page, file)).toEqual(["Azure Wizard 24: - - x2"]);
  await page.waitForTimeout(700); // the page loads what the server has
  await window.getByRole("button", { name: "Try again" }).click();
  await expect(window.getByRole("button", { name: "Try again" })).toHaveCount(0);
  expect(tries).toBe(2);
  expect(await places(page, file)).toEqual(["Azure Wizard 24: - - x2"]);
});

test("a lost answer: Try again saves once, and leaves no old note", async ({ page }) => {
  const copies = await demoCopies(page, 9);
  const file = await stored(page, "Many", [{ name: "Red" }], copies.map((copy) => ({ copy, storage: null })));
  await openSignedIn(page, "/add/collection");
  let sent = 0;
  await page.route("**/batch?*", async (route) => {
    if (sent++ > 0) return route.continue();
    await route.fetch(); // saved, but the answer is lost
    await route.abort();
  });
  const form = page.getByRole("form", { name: "Change all 9" });
  await form.getByLabel("Type 9 to go on").fill("9");
  await form.getByLabel("Storage").selectOption("Red");
  await form.getByRole("button", { name: "Move 9 copies" }).click();
  await form.getByRole("button", { name: "Try again" }).click();
  await expect(toast(page, "Moved 9 copies")).toBeVisible();
  await expect(page.getByText(/The connection broke off/)).toHaveCount(0);
  expect((await places(page, file)).filter((line) => line.includes(": Red "))).toHaveLength(9);
  await undo(page);
  await expect.poll(async () => (await places(page, file)).filter((line) => line.includes(": Red ")).length).toBe(0);
});

const middle = async (what: Locator) => {
  await what.scrollIntoViewIfNeeded();
  const box = (await what.boundingBox())!;
  return [box.x + box.width / 2, box.y + box.height / 2] as const;
};
async function drag(page: Page, from: Locator, to: Locator): Promise<void> {
  await page.mouse.move(...(await middle(from)));
  await page.mouse.down();
  await page.mouse.move(...(await middle(to)), { steps: 8 });
  await expect(to).toHaveAttribute("data-over", "true");
  await page.mouse.up();
}

const tileOf = (page: Page, code: string) => page.locator(".wall:not(.wall--measure) .tile").filter({ hasText: code });

test("with a mouse: a click adds one, the right button takes one out, and dragging does both", async ({ page }) => {
  test.skip(!isWide(page), "a mouse and room for both lists");
  const file = await stored(page, "Mouse", [{ name: "Blue" }]);
  await openSignedIn(page, "/add?q=azure%20wizard%2024&storage=Blue");
  const tile = tileOf(page, "DS18-EN024");
  const list = page.getByRole("complementary", { name: "Changed now" });
  const row = list.getByRole("listitem").filter({ hasText: "DS18-EN024" });
  // A press means the number that the page shows; from an older one the server refuses it, and the page says so.
  const has = async (copies: number) => {
    await expect.poll(() => places(page, file)).toEqual(copies === 0 ? [] : [`Azure Wizard 24: Blue - x${copies}`]);
    if (copies > 0) await expect(list.getByRole("heading", { name: `Added +${copies} card${copies === 1 ? "" : "s"}` })).toBeVisible();
    else await expect(list).toContainText("Nothing yet");
  };
  await tile.locator(".art").click({ button: "right" });
  await expect(toast(page, "None in this collection")).toBeVisible();
  await tile.locator(".art").click();
  await has(1);
  await drag(page, tile.locator(".art"), list);
  await has(2);
  await expect(page).toHaveURL(/\/add\?/);
  await drag(page, tile.locator(".art"), list);
  await has(3);
  await tile.locator(".art").click({ button: "right" });
  await has(2);
  await drag(page, row.locator(".add-line"), page.locator(".add-main"));
  await has(1);
  await expect(page).toHaveURL(/\/add\?/); // the row is a link, and dragging does not follow it
  // The last one out, and back with Undo.
  await row.click({ button: "right", position: { x: 80, y: 20 } });
  await has(0);
  await toast(page, "Azure Wizard 24 removed").getByRole("button", { name: "Undo" }).click();
  await has(1);

  await page.goto("/add/collection");
  await main(page).getByRole("list", { name: "Copies" }).getByRole("listitem").first().click({ button: "right", position: { x: 80, y: 20 } });
  await expect.poll(() => places(page, file)).toEqual([]);
});

test("the minus takes copies out, fast and never too many; the list shows them, and they can be put back", async ({ page }) => {
  const [first, second] = await demoCopies(page, 2);
  const file = await stored(page, "Out", [{ name: "Blue" }], [{ copy: { ...first!, quantity: 3 }, storage: "Blue" }, { copy: second!, storage: "Blue" }]);
  await openSignedIn(page, "/add");
  await main(page).getByRole("button", { name: "Owned", exact: true }).click();
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(2);
  await expect(page).toHaveURL(/owned=owned/);
  await expectAccessible(page);
  const tile = tileOf(page, first!.set_code);
  const minus = tile.getByRole("button", { name: /^Remove one / });
  // Five fast presses at one place: three copies go, and none of the card that would come there.
  const { x, y, width, height } = (await minus.boundingBox())!;
  // All five in one call: a call for each can take longer on a slow machine than an emptied place is kept.
  await page.mouse.click(x + width / 2, y + height / 2, { clickCount: 5 });
  const left = `${second!.set_code}`;
  await expect.poll(async () => (await places(page, file)).length).toBe(1);
  await expect(tileOf(page, left)).toHaveCount(1);
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(1);
  const list = await added(page);
  await expect(list.getByRole("heading", { name: "Removed −3 cards" })).toBeVisible();
  const line = list.getByRole("listitem").filter({ hasText: first!.set_code });
  await expect(line).toContainText("Blue");
  await expectAccessible(page);
  await line.getByRole("button", { name: "One more" }).click();
  await expect(list.getByRole("heading", { name: "Removed −2 cards" })).toBeVisible();
  await expect.poll(async () => (await places(page, file)).filter((one) => one.endsWith("Blue - x1")).length).toBe(2);
  await line.getByRole("button", { name: "One more" }).click();
  await expect(list.getByRole("heading", { name: "Removed −1 card" })).toBeVisible();
  await line.getByRole("button", { name: "One less" }).click();
  await expect(list.getByRole("heading", { name: "Removed −2 cards" })).toBeVisible();
  await expect.poll(async () => (await places(page, file)).filter((one) => one.endsWith("Blue - x1")).length).toBe(2);
});

test("in a small window a press on the summary never adds a copy or takes one out", async ({ page }) => {
  test.skip(page.viewportSize()!.width < 700, "a mouse");
  const file = await stored(page, "Covered", [{ name: "Blue" }]);
  await openSignedIn(page, "/add?q=wizard&storage=Blue");
  await page.setViewportSize({ width: 460, height: 360 });
  const tile = page.locator(".wall:not(.wall--measure) .tile").nth(1);
  for (let time = 0; time < 2; time++) await tile.locator(".tile-open").click();
  await expect.poll(async () => (await places(page, file)).map((one) => one.slice(-2))).toEqual(["x2"]);
  const before = await places(page, file);
  const summary = page.locator(".card-summary");
  for (const covered of [".tile-take", ".tile-look", ".tile-open"]) {
    let spot: number[] | null = null;
    await expect(async () => {
      await page.mouse.move(2, 2);
      await expect(summary).toHaveCount(0);
      await tile.evaluate((one) => one.scrollIntoView({ block: "center", behavior: "instant" }));
      const box = (await tile.boundingBox())!;
      await page.mouse.move(box.x + box.width / 2, box.y + box.height * 0.45);
      await expect(summary).toBeVisible({ timeout: 1500 });
      await page.waitForTimeout(400);
      // Where the summary lies over this part of the tile.
      spot = await tile.locator(covered).first().evaluate((part) => {
        const { left, right, top, bottom } = part.getBoundingClientRect();
        for (let y = bottom - 1; y > top; y -= 3) for (let x = right - 1; x > left; x -= 3) {
          const all = document.elementsFromPoint(x, y);
          if (all[0]?.closest(".card-summary") && part.contains(all.find((one) => !one.closest(".card-summary")) ?? null)) return [x, y];
        }
        return null;
      });
      expect(spot).not.toBeNull();
    }).toPass({ timeout: 15_000 });
    await page.mouse.move(spot![0]!, spot![1]!, { steps: 8 });
    await page.waitForTimeout(400);
    await expect(summary).toBeVisible();
    await page.mouse.down();
    await page.mouse.up();
    await page.waitForTimeout(1200); // a change would be saved by now
    expect(await places(page, file)).toEqual(before);
    await expect(page).toHaveURL(/\/add/);
  }
});

test("quick presses on the minus after the last copy do not add one", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Last", [], [{ copy: { ...copy!, quantity: 2 }, storage: null }]);
  await openSignedIn(page, `/add?q=${copy!.set_code}`);
  const tile = tileOf(page, copy!.set_code);
  const { x, y, width, height } = (await tile.getByRole("button", { name: /^Remove one / }).boundingBox())!;
  for (let time = 0; time < 7; time++) {
    await page.mouse.click(x + width / 2, y + height / 2);
    await page.waitForTimeout(60);
  }
  await expect(toast(page, "None in this collection")).toHaveCount(1);
  await expect.poll(() => places(page, file)).toEqual([]);
  await page.waitForTimeout(500);
  expect(await places(page, file)).toEqual([]);
  await expect(tile.locator(".count")).toContainText("0");
  await tile.locator(".tile-open").click();
  await expect.poll(async () => (await places(page, file)).length).toBe(1);
});

test("with a filter for copies the minus takes only those, and quick presses never reach the next card", async ({ page }) => {
  const [first, second] = await demoCopies(page, 2);
  const file = await stored(page, "Filtered", [{ name: "Blue" }], [
    { copy: { ...first!, quantity: 2 }, storage: "Blue" }, { copy: { ...first!, quantity: 4 }, storage: null }, { copy: { ...second!, quantity: 3 }, storage: "Blue" },
  ]);
  await openSignedIn(page, "/add?storages=Blue"); // the new copies go into no storage, so the four there are like them
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(2);
  const { x, y, width, height } = (await tileOf(page, first!.set_code).getByRole("button", { name: /^Remove one / }).boundingBox())!;
  // All five in one call: a call for each can take longer on a slow machine than an emptied place is kept.
  await page.mouse.click(x + width / 2, y + height / 2, { clickCount: 5 });
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(1);
  const left = await places(page, file);
  expect(left).toHaveLength(2);
  expect(left).toEqual(expect.arrayContaining([expect.stringMatching(/: - - x4$/), expect.stringMatching(/: Blue - x3$/)]));
});

test("a press counts once, also when the news of it comes before the answer", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "News first", [], [{ copy: { ...copy!, quantity: 3 }, storage: null }]);
  await openSignedIn(page, "/add?owned=owned");
  const tile = tileOf(page, copy!.set_code);
  const minus = tile.getByRole("button", { name: /^Remove one / });
  const held = later();
  await page.route(/\/batch\?/, async (route) => {
    const answer = await route.fetch();
    await held.promise;
    await route.fulfill({ response: answer });
  }, { times: 1 });
  await minus.click();
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x2$/)]);
  await page.waitForTimeout(500); // the news is here by now
  await expect(tile.getByRole("button", { name: /2 copies in the collection/ })).toBeVisible();
  for (let time = 0; time < 2; time++) await minus.click();
  held.resolve();
  await expect.poll(() => places(page, file)).toEqual([]);
});

for (const end of ["lost", "refused"] as const) {
  test(`what another device changes shows as soon as the answer to a press is ${end}`, async ({ page }) => {
    const [first, second] = await demoCopies(page, 2);
    const file = await stored(page, `Answer ${end}`, [], [{ copy: { ...first!, quantity: 3 }, storage: null }, { copy: second!, storage: null }]);
    await openSignedIn(page, "/add?owned=owned");
    const other = tileOf(page, second!.set_code).getByRole("button", { name: /^Add / });
    await expect(other).toHaveAccessibleName(/1 copy in the collection/);
    await page.route("**/batch?*", async (route) => {
      if (end === "lost") await route.fetch();
      await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", quantity: 4, ...second!, storage_location: null }] });
      await page.waitForTimeout(500); // the news is here by now
      await (end === "lost" ? route.abort("connectionreset") : route.fulfill({ status: 409, json: { detail: "Somebody else has this card", code: "conflict" } }));
    }, { times: 1 });
    await tileOf(page, first!.set_code).getByRole("button", { name: /^Remove one / }).click();
    await expect(other).toHaveAccessibleName(/5 copies in the collection/);
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(tileOf(page, first!.set_code).getByRole("button", { name: /^Add / })).toHaveAccessibleName(/2 copies in the collection/);
    await expect.poll(async () => (await places(page, file)).map((one) => one.split(" ").at(-1)).toSorted()).toEqual(["x2", "x5"]);
  });
}

for (const editing of ["typing", "pressing"]) {
  test(`Changed now keeps the same controls when the last copy goes during ${editing}`, async ({ page }) => {
    const [copy] = await demoCopies(page, 1);
    const file = await stored(page, `Last while ${editing}`, [], [{ copy: { ...copy!, quantity: 12 }, storage: null }]);
    await openSignedIn(page, "/add?owned=owned");
    await tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / }).click();
    await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x11$/)]);
    const line = (await added(page)).getByRole("listitem").filter({ hasText: copy!.set_code });
    const field = line.getByRole("textbox");
    const more = line.getByRole("button", { name: "One more" });
    const [sent, release] = [later(), later()];
    await page.route("**/entries?*", async (route) => {
      sent.resolve();
      await release.promise;
      await route.continue();
    }, { times: 1 });
    await field.fill("12");
    await field.press("Enter");
    await sent.promise;
    if (editing === "typing") await field.fill("1");
    else {
      await more.hover();
      await page.mouse.down();
    }
    release.resolve();
    await expect(line.locator("[data-line]")).toHaveCount(0);
    if (editing === "typing") {
      await expect(field).toBeFocused();
      await page.keyboard.type("0");
      await page.keyboard.press("Enter");
    } else await page.mouse.up();
    await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(editing === "typing" ? /x2$/ : /x1$/)]);
  });
}

test("a copy that was taken out comes back once, also with two quick presses; a typed number counts", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Back", [], [{ copy: { ...copy!, quantity: 3 }, storage: null }]);
  await openSignedIn(page, "/add?owned=owned");
  const minus = tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / });
  for (let time = 0; time < 3; time++) await minus.click();
  await expect.poll(() => places(page, file)).toEqual([]);
  const list = await added(page);
  const line = list.getByRole("listitem").filter({ hasText: copy!.set_code });
  await expect(line).toHaveCount(1);
  await line.getByRole("textbox").fill("1"); // one is still out
  await line.getByRole("textbox").press("Enter");
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x2$/)]);
  for (let time = 0; time < 2; time++) await line.getByRole("button", { name: "One less" }).click();
  await expect.poll(() => places(page, file)).toEqual([]);
  // A line that comes to 0 goes once it is saved, so the answers wait until the 0 has been read.
  let arrive!: () => void;
  const read = new Promise<void>((done) => { arrive = done; });
  await page.route("**/batch?*", async (route) => {
    await read;
    await route.continue();
  });
  await line.getByRole("textbox").fill("1");
  await line.getByRole("textbox").press("Enter");
  await expect(line.getByRole("textbox")).toHaveValue("−1"); // at once
  const more = line.getByRole("button", { name: "One more" });
  await more.click();
  await expect(more).toBeDisabled(); // nothing is out any more
  await expect(line.getByRole("textbox")).toHaveValue("0");
  arrive();
  await expect.poll(() => places(page, file), { timeout: 10_000 }).toEqual([expect.stringMatching(/x3$/)]);
  await page.waitForTimeout(1500);
  expect(await places(page, file)).toEqual([expect.stringMatching(/x3$/)]);
});

for (const way of ["undone", "added"] as const) test(`while a copy is on its way back (${way}), its line counts it: a further press adds none too many`, async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, `On its way ${way}`, []);
  // Three from the page itself, so that a fourth press on the tile means the same kind.
  await openSignedIn(page, `/add?q=${copy!.set_code}`);
  const plus = tileOf(page, copy!.set_code).getByRole("button", { name: /^Add / });
  for (let time = 0; time < 3; time++) await plus.click();
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x3$/)]);
  await page.goto("/add?owned=owned");
  await tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / }).click();
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x2$/)]);
  if (way === "undone") await slow(page, 2500, "**/api/v1/undo"); // the tap brings back the copy that went
  else { // the server refuses that, so it is added
    await page.route("**/api/v1/undo", (route) => route.fulfill({ status: 409, json: { detail: "Changed since", code: "conflict" } }));
    await slow(page, 2500);
  }
  await tileOf(page, copy!.set_code).getByRole("button", { name: /^Add / }).click();
  const line = (await added(page)).getByRole("listitem").filter({ hasText: copy!.set_code });
  await expect(line).toHaveCount(1);
  const more = line.getByRole("button", { name: "One more" });
  if (await more.isEnabled()) await more.click(); // as somebody does who sees that one is still out
  await page.waitForTimeout(4000);
  expect(await places(page, file)).toEqual([expect.stringMatching(/x3$/)]);
});

test("a card that was taken out and is put back has its scan again", async ({ page }) => {
  const [first] = await demoCopies(page, 1);
  const file = await stored(page, "Scan back", [], [{ copy: { ...first!, quantity: 2 }, storage: null }]);
  await openSignedIn(page, "/add?owned=owned");
  const scan = await addScan(page, { ...first!, colour: "#a33" });
  const { entries } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { variant_id: string[] } };
  await change(page, "PUT", `/card-scans/${scan}/link`, { file, key: `${first!.card_id}|${entries.variant_id[0]}|Near Mint|EN|unl||` });
  type Scan = { scan_id: string; link: { gone_at: string | null } | null };
  const isGone = async () => {
    const { items } = (await (await page.request.get(`/api/v1/card-scans?card_id=${first!.card_id}`)).json()) as { items: Scan[] };
    const link = items.find((one) => one.scan_id === scan)!.link;
    return link ? link.gone_at !== null : "no link";
  };
  // One goes with the minus on the card, the last one in the list.
  await tileOf(page, first!.set_code).getByRole("button", { name: /^Remove one / }).click();
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x1$/)]);
  const list = await added(page);
  const line = list.getByRole("listitem").filter({ hasText: first!.set_code });
  await line.getByRole("button", { name: "One less" }).click();
  await expect.poll(() => places(page, file)).toEqual([]);
  await expect.poll(isGone).toBe(true);
  await expect(line.locator("[data-line]")).toHaveCount(0);
  await expect(line.getByRole("textbox")).toHaveValue("−2");
  await line.getByRole("button", { name: "One more" }).click();
  await expect(line.getByRole("textbox")).toHaveValue("−1");
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x1$/)]);
  await expect.poll(isGone).toBe(false);
  // Ctrl+Z goes on with the copy that is still out.
  await expect(toast(page, "1 copy put back")).toBeVisible();
  await closeAdded(page);
  await expect(dialog(page, "Changed now")).toHaveCount(0);
  await page.keyboard.press("ControlOrMeta+z");
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x2$/)]);
  expect(await isGone()).toBe(false);
});

test("a copy that is taken out and tapped in again is the same one, with its price and scan", async ({ page }) => {
  const [first] = await demoCopies(page, 1);
  const file = await stored(page, "Same copy", []);
  const path = `/collections/${encodeURIComponent(file)}`;
  await change(page, "POST", `${path}/batch`, { operations: [{ op: "add", not_in_catalog: true, ...first!, quantity: 2, purchase_price: 3.5, purchase_date: "2026-01-02" }] });
  const state = async () => {
    const { entries } = (await (await page.request.get(`/api/v1${path}/compact`)).json()) as { entries: { variant_id: string[]; quantity: number[]; paid_cents: (number | null)[]; bought: (string | null)[] } };
    return entries;
  };
  await openSignedIn(page, `/add?q=${first!.set_code}`);
  const scan = await addScan(page, { ...first!, colour: "#a33" });
  await change(page, "PUT", `/card-scans/${scan}/link`, { file, key: `${first!.card_id}|${(await state()).variant_id[0]}|Near Mint|EN|unl||` });
  const link = async () => {
    const { items } = (await (await page.request.get(`/api/v1/card-scans?card_id=${first!.card_id}`)).json()) as { items: { scan_id: string; link: { gone_at: string | null } | null }[] };
    return items.find((one) => one.scan_id === scan)!.link;
  };
  const tile = tileOf(page, first!.set_code);
  const minus = tile.getByRole("button", { name: /^Remove one / });
  const plus = tile.getByRole("button", { name: /^Add / });
  const same = { quantity: [2], paid_cents: [350], bought: ["2026-01-02"] };
  // One of two: right after the minus, while that is still being saved.
  await slow(page, 700);
  await minus.click();
  await plus.click();
  await expect(toast(page, "1 copy put back")).toBeVisible();
  await expect.poll(state).toMatchObject(same);
  await expect(tile.locator(".count")).toContainText("2");
  await page.unroute("**/batch?*");
  // Both, one by one, and back.
  for (const left of [1, 0]) {
    await minus.click();
    await expect.poll(async () => (await state()).quantity).toEqual(left > 0 ? [left] : []);
  }
  await expect.poll(async () => (await link())?.gone_at ?? null).not.toBeNull();
  for (const back of [1, 2]) {
    await plus.click();
    await expect.poll(async () => (await state()).quantity).toEqual([back]);
  }
  await expect.poll(state).toMatchObject(same);
  expect(await link()).toMatchObject({ gone_at: null });
  // Everything is back, so the next one is new.
  await plus.click();
  await expect.poll(async () => (await state()).quantity).toEqual([3]);
});

test("a copy whose removal was undone, and that went another way since, is put back all the same", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Went twice", [], [{ copy: copy!, storage: null }]);
  await openSignedIn(page, "/add?owned=owned");
  await tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / }).click();
  await expect.poll(() => places(page, file)).toEqual([]);
  await expect(toast(page, "1 copy removed")).toBeVisible();
  await page.keyboard.press("ControlOrMeta+z");
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x1$/)]);
  await expect(toast(page, "Undone")).toBeVisible();
  const { card_id, set_code, rarity } = copy!;
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "remove", entry: { card_id, set_code, rarity } }] });
  const list = await added(page);
  const line = list.getByRole("listitem").filter({ hasText: set_code });
  await expect(line.locator("[data-line]")).toHaveCount(0);
  await expect(line.getByRole("textbox")).toHaveValue("−1");
  await line.getByRole("button", { name: "One more" }).click();
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x1$/)]);
});

test("Ctrl+Z and One more at nearly the same moment bring the copy back once", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Same moment", [], [{ copy: copy!, storage: null }]);
  await page.routeWebSocket("**/api/v1/live", () => undefined); // the news comes late
  await openSignedIn(page, "/add?owned=owned");
  await tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / }).click();
  await expect.poll(() => places(page, file)).toEqual([]);
  const list = await added(page);
  const line = list.getByRole("listitem").filter({ hasText: copy!.set_code });
  await expect(line.locator("[data-line]")).toHaveCount(0);
  await expect(line.getByRole("textbox")).toHaveValue("−1");
  let answered = 0;
  await page.route("**/api/v1/undo", async (route) => {
    const answer = await route.fetch();
    await new Promise((done) => setTimeout(done, 800));
    await route.fulfill({ response: answer });
    answered++;
  });
  await toast(page, "1 copy removed").getByRole("button", { name: "Undo" }).click(); // the same as Ctrl+Z, which is not heard in a window
  await expect.poll(() => places(page, file)).toEqual([expect.stringMatching(/x1$/)]);
  await line.getByRole("button", { name: "One more" }).click();
  await expect.poll(() => answered).toBe(2);
  await page.waitForTimeout(1000);
  expect(await places(page, file)).toEqual([expect.stringMatching(/x1$/)]);
  await expect(page.getByText(/Not saved|Cannot be undone|Not undone/)).toHaveCount(0);
});

test("with a finger no hint lies over the cards, and the list opens without a keyboard", async ({ page }) => {
  test.skip(page.viewportSize()!.width >= 700, "a phone");
  const [copy, other] = await demoCopies(page, 2);
  const file = await stored(page, "Finger", [], [{ copy: { ...copy!, quantity: 3 }, storage: null }, { copy: other!, storage: null }]);
  await openSignedIn(page, "/add?owned=owned");
  const tile = tileOf(page, copy!.set_code);
  const hint = page.locator(".tip");
  await tile.getByRole("button", { name: /^Remove one / }).tap();
  await expect.poll(async () => (await places(page, file)).filter((one) => one.endsWith("x2")).length).toBe(1);
  await page.waitForTimeout(700); // longer than a hint waits
  await expect(hint).toHaveCount(0);
  await tile.locator(".tile-open").tap();
  await expect(tile.locator(".count")).toContainText("3");
  await expect(button(page, /^Changed /)).toHaveCount(0); // the copy is back in the stack it came from
  await page.waitForTimeout(700);
  await expect(hint).toHaveCount(0);
  await tile.getByRole("button", { name: /^Remove one / }).tap();
  await button(page, /^Changed /).tap();
  await expect(dialog(page, "Changed now")).toBeVisible();
  await page.waitForTimeout(700);
  await expect(dialog(page, "Changed now")).toBeFocused(); // the window itself, for screen readers and the keys
  await expect(hint).toHaveCount(0);
  await dialog(page, "Changed now").getByRole("button", { name: "Done" }).tap();
  await expect(dialog(page, "Changed now")).toBeHidden();
  await page.waitForTimeout(700);
  await expect(hint).toHaveCount(0);
  // The keys work from there too.
  await button(page, /^Changed /).tap();
  await expect(dialog(page, "Changed now")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(dialog(page, "Changed now").locator(":focus")).toHaveCount(1);
  await page.keyboard.press("Escape");
  await expect(dialog(page, "Changed now")).toBeHidden();
});

test("opened with the mouse or a key, a window goes to its first field", async ({ page }) => {
  await stored(page, "Field", []);
  await openSignedIn(page, "/add");
  const first = dialog(page, "New copies").locator("input, select").first();
  await button(page, "Change").click();
  await expect(first).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog(page, "New copies")).toBeHidden();
  await button(page, "Change").focus();
  await page.keyboard.press("Enter");
  await expect(first).toBeFocused();
});

test("several kinds of a card, none like the new copies: the app asks which one goes, once", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Which", [{ name: "Blue" }], [
    { copy: { ...copy!, condition: "Played", quantity: 3 }, storage: "Blue" },
    { copy: { ...copy!, condition: "Good" }, storage: null },
  ]);
  await openSignedIn(page, "/add?owned=owned");
  const minus = tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / });
  await minus.click();
  const ask = dialog(page, "Take out which copy?");
  await expect(ask.getByRole("listitem")).toHaveCount(2);
  await expectAccessible(page);
  expect(await places(page, file)).toHaveLength(2);
  await ask.getByRole("button", { name: /Blue/ }).click();
  await expect(ask).toBeHidden();
  await minus.click();
  await expect.poll(async () => (await places(page, file)).filter((one) => one.includes("Blue"))).toEqual([expect.stringContaining("x1")]);
  await expect(ask).toBeHidden();
  // One like the new copies goes without a question.
  await tileOf(page, copy!.set_code).locator(".tile-open").click();
  await expect.poll(async () => (await places(page, file)).length).toBe(3);
  await minus.click();
  await expect.poll(async () => (await places(page, file)).length).toBe(2);
  await expect(ask).toBeHidden();
});

test("a copy that another device has taken meanwhile is not taken twice", async ({ page }) => {
  const [copy] = await demoCopies(page, 1);
  const file = await stored(page, "Both", [], [{ copy: copy!, storage: null }]);
  await page.routeWebSocket("**/api/v1/live", () => undefined); // the news comes late
  await openSignedIn(page, "/add?owned=owned");
  const minus = tileOf(page, copy!.set_code).getByRole("button", { name: /^Remove one / });
  await expect(minus).toBeVisible();
  const { card_id, set_code, rarity } = copy!;
  await change(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "remove", entry: { card_id, set_code, rarity } }] });
  await minus.click();
  await expect(main(page).getByRole("alert").filter({ hasText: "Not saved" })).toBeVisible();
  expect(await places(page, file)).toEqual([]);
  await expect(page.locator(".wall:not(.wall--measure) .tile")).toHaveCount(0);
});

test("1st edition and the order of the cards are remembered", async ({ page }) => {
  if (process.platform === "linux") test.setTimeout(240_000); // WebKit there needs over a second to draw this page once, and this test has many steps
  await stored(page, "Kept", []);
  await openSignedIn(page, "/add");
  await button(page, "Change").click();
  await dialog(page, "New copies").getByText("1st edition").click();
  await dialog(page, "New copies").getByRole("button", { name: "Done" }).click();
  await button(page, "Sort: Name").click();
  await page.getByRole("menu").getByText("Price", { exact: true }).click();
  await remembered(page, '"add.sort":"-price"');
  await page.goto("/add");
  await expect(main(page).locator(".add-new")).toContainText("1st edition");
  await expect(button(page, "Sort: Price")).toBeVisible();
  // A search begins with the best match all the same, and an order chosen there ends with it.
  const search = main(page).getByRole("searchbox");
  await search.fill("azure");
  await button(page, "Sort: Best match").click();
  await page.getByRole("menu").getByText("Set code", { exact: true }).click();
  await expect(button(page, "Sort: Set code")).toBeVisible();
  await page.reload();
  await expect(button(page, "Sort: Set code")).toBeVisible();
  await search.fill("");
  await expect(button(page, "Sort: Price")).toBeVisible({ timeout: 60_000 }); // all cards are drawn again, see above
  await expect(page).toHaveURL(/\/add$/);
  await search.fill("crimson");
  await expect(button(page, "Sort: Best match")).toBeVisible();
});

test("the order of the added copies and what is changed together are remembered", async ({ page }) => {
  const copies = await demoCopies(page, 3);
  await stored(page, "Order", [{ name: "Blue" }], copies.map((copy) => ({ copy, storage: "Blue" })));
  await openSignedIn(page, "/add/collection");
  await expect(button(page, "Sort: Name")).toBeVisible(); // an order of its own
  await button(page, "Sort: Name").click();
  await page.getByRole("menu").getByText("Price", { exact: true }).click();
  await expect(button(page, "Sort: Price")).toBeVisible(); // the choice counts when the menu has closed
  const form = page.getByRole("form", { name: /^Change all/ });
  await form.getByLabel("Language").selectOption("DE");
  await form.getByLabel("Storage").selectOption("Blue");
  await remembered(page, '"add_change.storage":"=Blue"');
  await page.goto("/add/collection");
  await expect(button(page, "Sort: Price")).toBeVisible();
  await expect(form.getByLabel("Language")).toHaveValue("DE");
  await expect(form.getByLabel("Condition").locator("option:checked")).toHaveText("Leave as is");
  await expect(form.getByLabel("Storage").locator("option:checked")).toHaveText("Blue");
});

test("the whole catalog is sorted once for a new order, and not at all for a window that opens", async ({ page }) => {
  await page.addInitScript(() => {
    const count = window as unknown as { sorted: number };
    count.sorted = 0;
    // oxlint-disable-next-line typescript/unbound-method -- called with its own array below
    const { toSorted } = Array.prototype;
    // oxlint-disable-next-line no-extend-native -- only in this page: long lists that are sorted are counted
    Array.prototype.toSorted = function <T>(this: T[], ...order: [((a: T, b: T) => number)?]) {
      if (this.length > 200) count.sorted += 1;
      return toSorted.apply(this, order as never) as T[];
    };
  });
  // Other tests change prices and collections meanwhile. News of that would rightly sort everything again.
  await page.routeWebSocket("**/api/v1/live", () => undefined);
  const sorted = () => page.evaluate(() => (window as unknown as { sorted: number }).sorted);
  await stored(page, "Once", []);
  await openSignedIn(page, "/add");
  await expect(main(page).getByRole("status").first()).toContainText("printings");
  await page.waitForLoadState("networkidle");
  const before = await sorted();
  expect(before).toBeGreaterThan(0);
  await button(page, "Change").click();
  await dialog(page, "New copies").getByRole("button", { name: "Done" }).click();
  await expect(dialog(page, "New copies")).toBeHidden();
  expect(await sorted()).toBe(before);
  await button(page, "Sort: Name").click();
  await page.getByRole("menu").getByText("Price", { exact: true }).click();
  await expect(button(page, "Sort: Price")).toBeVisible();
  await remembered(page, '"add.sort":"-price"');
  expect(await sorted()).toBe(before + 2); // by price, and once more to put equal printings together
});
