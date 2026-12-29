import { expect, type Page } from "@playwright/test";

import type { components } from "../../src/api/schema";
import { change, expectAccessible, expectNoSidewaysScroll, isPhone, later, openSignedIn, ownCollection, signIn } from "../app/helpers";
import { test } from "../quiet";

declare const process: { pid: number; env: Record<string, string | undefined> }; // no Node types are installed

type Duel = components["schemas"]["Duel"];
type Setup = components["schemas"]["DuelSetup"];

let made = 0;
async function twoDecks(page: Page): Promise<{ folder: string; you: Setup["you"]; other: Setup["you"] }> {
  await ownCollection(page, "Play");
  const folder = `P${process.pid} ${test.info().project.name} ${made++}`;
  await change(page, "POST", "/deck-folders", { path: folder });
  await change(page, "POST", "/decks", { name: "Azure Tide", folder, main: Array.from({ length: 40 }, (_, at) => 1001 + (at % 20)), extra: [], side: [] });
  await change(page, "POST", "/decks", { name: "Lantern", folder, main: Array.from({ length: 40 }, (_, at) => 1021 + (at % 10)), extra: [], side: [] });
  return { folder, you: { filename: "Azure Tide.ydk", folder }, other: { filename: "Lantern.ydk", folder } };
}

/** A game with a known order: the own hand has two monsters, a spell and a trap at least. */
async function openGame(page: Page, setup: Partial<Setup> = {}): Promise<Duel> {
  const { you, other } = await twoDecks(page);
  const answer = await page.request.post("/api/v1/playtest/duels", { data: { you, other, seed: "4711", ...setup }, headers: { "X-OpenYuGi-Client": "web" } });
  expect(answer.status(), await answer.text()).toBe(201);
  const duel = (await answer.json()) as Duel;
  await openSignedIn(page, `/playtest?duel=${duel.id}`);
  await expect(page.getByRole("group", { name: "Board" })).toBeVisible();
  return duel;
}
const now = async (page: Page, duel: Duel): Promise<Duel> => (await (await page.request.get(`/api/v1/playtest/duels/${duel.id}`)).json()) as Duel;
const hand = (page: Page) => page.getByRole("group", { name: "Your hand" });
const place = (page: Page, name: string) => page.getByRole("group", { name, exact: true });
const monsterIn = (duel: Duel) => duel.p1.hand.find(({ kind }) => kind === "monster")!;
/** What can be done stands in a window, or beside the board with the rest in a menu. */
async function choose(page: Page, action: string): Promise<void> {
  const button = page.getByRole("button", { name: action, exact: true }).filter({ visible: true });
  if ((page.viewportSize()?.width ?? 0) >= 1100 && (await button.count()) === 0) {
    await page.getByRole("button", { name: /^More for / }).click();
    return page.getByRole("menuitem", { name: action, exact: true }).click();
  }
  return button.first().click();
}
async function shot(page: Page, name: string, fullPage = false): Promise<void> {
  if (fullPage) await page.evaluate(() => window.scrollTo(0, 0));
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${test.info().project.name}.png`, fullPage });
}

async function showOtherHand(page: Page): Promise<void> {
  if (isPhone(page)) await page.getByRole("button", { name: "5 cards in hand" }).click();
}

test("the own hand is in sight without scrolling, also with the hand of the other side", async ({ page }) => {
  test.skip(isPhone(page) || (page.viewportSize()?.width ?? 0) < 1100, "the board of a wide window");
  await page.setViewportSize({ width: 1440, height: 900 });
  await openGame(page);
  await expect(page.getByRole("group", { name: "Hand of the other side" }).getByRole("button")).toHaveCount(5);
  await expect(hand(page).getByRole("button")).toHaveCount(5);
  await page.evaluate(() => window.scrollTo(0, 0));
  for (const card of await hand(page).getByRole("button").all()) await expect(card).toBeInViewport({ ratio: 1 });
  await shot(page, "play-1440x900");
});

test("shows both sides and passes the checks", async ({ page }) => {
  const duel = await openGame(page);
  await expect(hand(page).getByRole("button")).toHaveCount(5);
  await showOtherHand(page);
  await expect(page.getByRole("group", { name: "Hand of the other side" }).getByRole("button")).toHaveCount(5);
  await expect(page.getByRole("button", { name: "Deck 35, your Deck" })).toBeVisible();
  const monster = monsterIn(duel);
  await hand(page).getByRole("button", { name: monster.name! }).first().click();
  await shot(page, "play-card", !isPhone(page));
  await choose(page, "Normal summon");
  await shot(page, "play-place");
  await page.getByRole("button", { name: "Put it in your monster zone 3" }).click();
  await expect(place(page, "Your monster zone 3").getByRole("button", { name: monster.name! })).toBeVisible();
  await expect(hand(page).getByRole("button")).toHaveCount(4);
  await change(page, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "play", card: duel.p2.hand.find(({ kind }) => kind === "monster")!.id, verb: "special_summon_def" } });
  await page.reload();
  await expect(place(page, "Other monster zone 1").getByRole("button")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "play", true);
});

test("an attack, a card to the graveyard, and back again", async ({ page }) => {
  const duel = await openGame(page);
  const card = monsterIn(duel);
  await change(page, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "play", card: card.id, verb: "normal_summon" } });
  await change(page, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "play", card: duel.p2.hand.find(({ kind }) => kind === "monster")!.id, verb: "normal_summon" } });
  await page.reload();
  const own = place(page, "Your monster zone 1").getByRole("button");
  await own.click();
  await choose(page, "Attack");
  await expect(page.getByRole("button", { name: "Attack directly" })).toBeVisible();
  await place(page, "Other monster zone 1").getByRole("button", { name: /^Choose / }).click();
  await expect.poll(async () => (await now(page, duel)).log[0]!.text).toContain("attacks");
  await own.click();
  if ((await page.getByRole("button", { name: "To the graveyard" }).filter({ visible: true }).count()) === 0) await own.click();
  await choose(page, "To the graveyard");
  await expect(page.getByRole("button", { name: "Grave 1, your Graveyard" })).toBeVisible();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(own).toBeVisible();
  await page.getByRole("button", { name: "Banished 0, your Banished cards" }).click();
  await expect(page.getByRole("dialog", { name: "Banished cards, 0 cards" })).toContainText("No cards here");
});

test("looking through the deck ends with shuffling it", async ({ page }) => {
  const duel = await openGame(page);
  await page.getByRole("button", { name: "Deck 35, your Deck" }).click();
  await shot(page, "play-deck-menu");
  await page.getByRole("menuitem", { name: "Look through it" }).click();
  const pile = page.getByRole("dialog", { name: /^Deck, / });
  const wanted = duel.p1.deck.find(({ kind }) => kind === "spell")!.name!;
  await pile.getByRole("searchbox").fill(wanted);
  await shot(page, "play-pile");
  await pile.getByRole("button", { name: wanted, exact: true }).first().click();
  await page.getByRole("menuitem", { name: "To the hand" }).click();
  await expect(page.getByRole("dialog", { name: "Deck, 34 cards" })).toBeVisible();
  await shot(page, "play-pile-after");
  await pile.getByRole("button", { name: "Done" }).click();
  await page.getByRole("dialog", { name: "You looked through the deck" }).getByRole("button", { name: "Shuffle" }).click();
  await expect(hand(page).getByRole("button")).toHaveCount(6);
  await expect.poll(async () => (await now(page, duel)).log[0]!.text).toContain("Shuffled");
  await page.getByRole("button", { name: "Deck 34, your Deck" }).click();
  await page.getByRole("menuitem", { name: "Reveal top 3" }).click();
  await expect(page.getByRole("dialog", { name: "Top of the deck" }).getByRole("listitem")).toHaveCount(3);
});

test("a deck starts a game, and coming back finds it again", async ({ page }) => {
  const { folder } = await twoDecks(page);
  await openSignedIn(page, `/playtest?deck=${encodeURIComponent(`${folder}/Azure Tide.ydk`)}`);
  await expect(page).toHaveURL(/\/playtest\?duel=/);
  await expect(page.getByRole("heading", { name: /^Azure Tide/ })).toBeVisible();
  const address = page.url();
  await page.reload();
  await expect(hand(page).getByRole("button")).toHaveCount(5);
  expect(page.url()).toBe(address);

  if (isPhone(page)) {
    await page.getByRole("button", { name: "More actions" }).click();
    await shot(page, "play-more");
    await page.getByRole("dialog").getByText("Setup and keys").click();
    await page.getByRole("button", { name: "New game" }).click();
  } else await page.getByRole("button", { name: "Change", exact: true }).click();
  const setup = page.getByRole("dialog", { name: "Set up the game" });
  await setup.getByText("Play alone, the other side is empty").click();
  await setup.getByText("Play as player 1").click();
  await setup.getByLabel(/Shuffle number/).fill("4711");
  await shot(page, "play-setup");
  await expectAccessible(page);
  await setup.getByRole("button", { name: "Start" }).click();
  await expect(page.getByRole("heading", { name: "Empty side" })).toBeVisible();
  expect(page.url()).not.toBe(address);
});

test("an address names both decks, also as it did before the web app", async ({ page }) => {
  const { folder } = await twoDecks(page);
  const name = (deck: string) => encodeURIComponent(`${folder}/${deck}.ydk`);
  for (const query of [`deck=${name("Azure Tide")}&against=${name("Lantern")}`, `p1=Azure+Tide&p1_group=${encodeURIComponent(folder)}&p2=Lantern.ydk&p2_group=${encodeURIComponent(folder)}`]) {
    await openSignedIn(page, `/playtest?${query}`);
    await expect(page).toHaveURL(/\/playtest\?duel=/);
    await expect(page.getByRole("heading", { name: /^Azure Tide/ })).toBeVisible();
    await expect(page.getByRole("heading", { name: /^Lantern/ })).toBeVisible();
  }
});

test("an address with a deck that is gone says who plays instead, and asks if none is there", async ({ page }) => {
  const { folder } = await twoDecks(page);
  const name = (deck: string) => encodeURIComponent(`${folder}/${deck}`);
  await openSignedIn(page, `/playtest?deck=${name("Azure Tide")}&against=Gone`); // also without .ydk
  await expect(page.getByText(/^Not found: Gone\. The game is (against .+|without an opponent)\.$/).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: /^Azure Tide/ })).toBeVisible();
  await page.goto("/playtest?deck=Gone&against=Lost.ydk");
  await expect(page.getByText("Not found: Gone, Lost.", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("dialog", { name: "Set up the game" })).toBeVisible();
  await expect(page).toHaveURL(/deck=Gone/);
});

test("a game that has ended says so", async ({ page }) => {
  await twoDecks(page);
  await openSignedIn(page, "/playtest?duel=gone");
  await expect(page.getByText("This game has ended")).toBeVisible();
  await page.getByRole("button", { name: "New game" }).click();
  await expect(page.getByRole("dialog", { name: "Set up the game" })).toBeVisible();
});

test("shows a certain result before the answer, and draws once when the answer is lost", async ({ page }) => {
  const duel = await openGame(page);
  const gate = later();
  let calls = 0;
  await page.route("**/actions", async (route) => {
    calls += 1;
    await gate.promise;
    if (calls > 1) return route.fallback();
    await route.fetch(); // the server draws, the answer never comes
    return route.abort("connectionreset");
  });
  await page.getByRole("button", { name: "Draw", exact: true }).click();
  await expect(hand(page).getByRole("button")).toHaveCount(6);
  gate.resolve();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
  await expect(hand(page).getByRole("button")).toHaveCount(6);
  expect((await now(page, duel)).p1.hand).toHaveLength(6);
});

test("what the board refuses goes back, with the reason", async ({ page }) => {
  const news = later();
  let isHeld = false;
  let underWay = 0;
  await page.route("**/playtest/duels/*", async (route) => {
    if (isHeld) {
      await news.promise;
      return route.fallback();
    }
    underWay += 1;
    await route.fulfill({ response: await route.fetch() });
    underWay -= 1;
  });
  const duel = await openGame(page);
  const card = monsterIn(duel);
  await hand(page).getByRole("button", { name: card.name! }).first().click();
  await choose(page, "Normal summon");
  // Another device was faster, and this page has not heard of it yet, not even by a question it asked just before.
  isHeld = true;
  await expect.poll(() => underWay).toBe(0);
  await change(page, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "spawn_token", player: "p1", slot: 1 } });
  await page.getByRole("button", { name: "Put it in your monster zone 2" }).click();
  news.resolve();
  await expect(page.getByText(/is already occupied/).first()).toBeVisible();
  await expect(hand(page).getByRole("button")).toHaveCount(5);
});

test("a view hides the other side", async ({ page }) => {
  await openGame(page, { view: "p1" });
  await showOtherHand(page);
  const other = page.getByRole("group", { name: "Hand of the other side" });
  await expect(other.getByRole("button", { name: "Hidden card" })).toHaveCount(5);
  await shot(page, "play-hidden", true);
});

test("a hand of 20 cards fits", async ({ page }) => {
  const duel = await openGame(page);
  await change(page, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "draw", player: "p1", count: 15 } });
  await page.reload();
  await expect(hand(page).getByRole("button")).toHaveCount(20);
  await expectNoSidewaysScroll(page);
  await shot(page, "play-many", true);
});

test("life points, phases and a coin", async ({ page }) => {
  await openGame(page);
  await page.getByRole("button", { name: "Life points 8000, change" }).last().click();
  const life = page.getByRole("dialog", { name: "Your life points" });
  await life.getByRole("button", { name: "Take away" }).click();
  await expect(life.getByText("Enter a number, for example 1500.")).toBeVisible();
  await life.getByLabel(/Life points/).fill("1500");
  await life.getByLabel(/Life points/).press("Enter");
  await expect(page.getByRole("button", { name: "Life points 6500, change" })).toBeVisible();
  await page.getByRole("button", { name: /^Next phase/ }).click();
  await expect(page.getByText("Standby phase", { exact: true })).toBeVisible();
  if (isPhone(page)) await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("button", { name: "Coin" }).click();
  await expect(page.getByText(/^(Heads|Tails)$/)).toBeVisible();
  await page.getByRole("button", { name: "End turn" }).click();
  await expect(page.getByText("their turn 2")).toBeVisible();
});

test("keys do the frequent things", async ({ page }) => {
  test.skip(isPhone(page), "no keyboard");
  const duel = await openGame(page);
  await page.keyboard.press("Space");
  await expect(page.getByText("Standby phase", { exact: true })).toBeVisible();
  await page.keyboard.press("d");
  await expect(hand(page).getByRole("button")).toHaveCount(6);
  await page.keyboard.press("z");
  await expect(hand(page).getByRole("button")).toHaveCount(5);
  await page.keyboard.press("y");
  await expect(hand(page).getByRole("button")).toHaveCount(6);
  await page.keyboard.press("ControlOrMeta+z");
  await expect(hand(page).getByRole("button")).toHaveCount(5);
  if (test.info().project.name.startsWith("webkit")) return; // Tab passes over buttons in Safari
  // From button to button with the keyboard, Space presses the button.
  await page.getByRole("button", { name: "Life points 8000, change" }).first().focus();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Space");
  await expect(page.getByRole("dialog", { name: "Life points of the other side" })).toBeVisible();
  await page.keyboard.press("d");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(hand(page).getByRole("button")).toHaveCount(5);
  if ((page.viewportSize()?.width ?? 0) < 1100) return;
  await hand(page).getByRole("button", { name: monsterIn(duel).name! }).first().click();
  await page.keyboard.press("Space"); // the mouse pressed the card, so this is the next phase
  await expect(page.getByText("Main phase 1", { exact: true })).toBeVisible();
  await page.keyboard.press("g");
  await expect(page.getByRole("button", { name: "Grave 1, your Graveyard" })).toBeVisible();
});

test("a card is dragged to its place", async ({ page }) => {
  test.skip(isPhone(page), "with the mouse");
  const duel = await openGame(page);
  const card = hand(page).getByRole("button", { name: monsterIn(duel).name! }).first();
  await card.scrollIntoViewIfNeeded();
  const from = (await card.boundingBox())!;
  const to = (await place(page, "Your monster zone 4").boundingBox())!;
  await page.mouse.move(from.x + 20, from.y + 30);
  await page.mouse.down();
  await page.mouse.move(from.x + 40, from.y, { steps: 4 });
  await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 8 });
  await page.mouse.up();
  await expect(place(page, "Your monster zone 4").getByRole("button", { name: monsterIn(duel).name! })).toBeVisible();
  await expect.poll(async () => (await now(page, duel)).p1.monsters[3]?.id).toBe(monsterIn(duel).id); // shown before it is saved
});

test("without a deck there is a way to one", async ({ page }) => {
  await signIn(page);
  await page.route("**/api/v1/decks", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/v1/playtest/duels", (route) => route.fulfill({ json: [] }));
  await openSignedIn(page, "/playtest");
  await expect(page.getByRole("link", { name: "Go to the decks" })).toBeVisible();
});

test("two devices on one board: each sees the other, and Undo takes back only the own steps", async ({ page, browser }) => {
  const duel = await openGame(page);
  const other = await browser.newContext({ viewport: page.viewportSize()! });
  const second = await other.newPage();
  await openSignedIn(second, `/playtest?duel=${duel.id}`);
  await expect(hand(second).getByRole("button")).toHaveCount(5);
  await page.keyboard.press("d");
  await expect(hand(page).getByRole("button")).toHaveCount(6);
  await expect(hand(second).getByRole("button")).toHaveCount(6);
  await change(second, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "next_phase" }, page: "second" });
  const { phase } = await now(page, duel);
  await page.keyboard.press("z");
  await expect(page.getByText("The last step came from another device").last()).toBeVisible();
  expect(await now(page, duel)).toMatchObject({ phase });
  await page.getByRole("button", { name: "Undo it" }).click();
  await expect.poll(async () => (await now(page, duel)).phase).toBe(duel.phase);
  await page.keyboard.press("z");
  await expect.poll(async () => (await now(page, duel)).p1.hand.length).toBe(5);
  await expect(hand(second).getByRole("button")).toHaveCount(5);
  await other.close();
});

test("materials and counters on a card, by its buttons", async ({ page }) => {
  const duel = await openGame(page);
  const [first, second] = duel.p1.hand.filter(({ kind }) => kind === "monster");
  for (const [one, slot] of [[first!, 0], [second!, 1]] as const) await change(page, "POST", `/playtest/duels/${duel.id}/actions`, { do: { action: "play", card: one.id, verb: "special_summon_atk", slot } });
  const under = (await now(page, duel)).p1.monsters;
  await page.reload();
  await place(page, "Your monster zone 1").getByRole("button").click();
  await choose(page, "Attach as Xyz material");
  await place(page, "Your monster zone 2").getByRole("button", { name: /^Choose / }).click();
  await expect.poll(async () => (await now(page, duel)).p1.monsters[1]!.materials.map(({ id }) => id)).toEqual([under[0]!.id]);
  await place(page, "Your monster zone 2").getByRole("button").first().click();
  await choose(page, "Add counter");
  await expect.poll(async () => (await now(page, duel)).p1.monsters[1]!.counters).toEqual({ generic: 1 });
  if ((await page.getByRole("button", { name: "Detach 1 material" }).filter({ visible: true }).count()) === 0 && page.viewportSize()!.width < 1100) await place(page, "Your monster zone 2").getByRole("button").first().click();
  await choose(page, "Detach 1 material");
  await expect.poll(async () => (await now(page, duel)).p1.grave.map(({ id }) => id)).toEqual([under[0]!.id]);
});

test("a game that has ended is not asked for again, so New game stays where it is", async ({ page }) => {
  await twoDecks(page);
  await openSignedIn(page, "/playtest?duel=gone");
  const button = page.getByRole("button", { name: "New game" });
  await expect(button).toBeVisible();
  const asked = later();
  await page.route("**/playtest/duels/gone", () => asked.resolve()); // never answered
  const other = page.waitForResponse("**/api/v1/playtest/duels");
  await change(page, "POST", "/decks", { name: `Elsewhere ${Date.now()}`, main: [], extra: [], side: [] });
  await other;
  await page.waitForTimeout(500);
  await expect(page.getByText("This game has ended")).toBeVisible();
  await expect(button).toBeVisible();
});
