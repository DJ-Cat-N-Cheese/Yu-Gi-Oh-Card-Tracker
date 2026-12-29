import { expect as plain, type Locator, type Page } from "@playwright/test";

import type { components } from "../../src/api/schema";
import { animationsDone, expectAccessible, expectNoSidewaysScroll, isPhone, later, makeCollection, openSignedIn, ownPreferences, signIn } from "../app/helpers";
import { test } from "../quiet";
import { line, message, ownName, record, send } from "./helpers";

type Schemas = components["schemas"];
const expect = plain.configure({ timeout: 15_000 });
const button = (page: Page | Locator, name: string | RegExp) => page.getByRole("button", { name, exact: typeof name === "string" }).filter({ visible: true }).first();
const results = (page: Page, query: string) => send<Schemas["ResultsOut"]>(page, "GET", `/ledger/results?${query}`);

/** The figures of the approved design, with a name and an amount that are as long as they get. */
async function withFigures(page: Page, putIn?: string): Promise<void> {
  const empty = await results(page, "group_by=area&from=1990-01-01&to=1990-01-02");
  const of = (key: string, more: Partial<Schemas["ResultLineOut"]>): Schemas["ResultLineOut"] => ({ ...empty.totals, key, label: key, item: null, copies_held: 1, unknown: { ...empty.totals.unknown, copies_held: 0, value_held: 0, money_out: 0, money_in: 0 }, ...more });
  const totals = of("total", {
    money_in: "243.20", money_out: "811.80", sale_fees: "21.70", held_value: "128106.06", cost: "833.50", result: "712.46", provisional: true, of_which_shipping_fees: "42.30", held_value_unknown_cost: "186.30", copies_held: 128_406,
    unknown: { ...empty.totals.unknown, copies_held: 38, value_held: 0, money_out: 0, money_in: 0 },
  });
  const lines = [
    of("expense", { cost: "38.50", result: "-38.50", held_value: null, money_in: null, copies_held: 0 }),
    of("single", { cost: "452.70", held_value: "890.50", money_in: "243.20", result: "681.00" }),
    of("opened", { cost: "211.93", held_value: "229.50", money_in: null, result: "17.57", provisional: true }),
    of("sealed", { cost: "108.67", held_value: null, money_in: null, result: null }),
  ];
  const timeline = Array.from({ length: 11 }, (_, at) => ({ month: `2026-${`${at + 2}`.padStart(2, "0")}`, money_in: "0.00", money_out: "50.00", realized: "0.00", net_so_far: putIn ?? `${(at + 1) * 50}.00` }));
  await page.route("**/api/v1/ledger/results?*", (route) => route.fulfill({ json: { ...empty, totals, lines, total: 4, timeline, notes: [] } }));
  await page.route("**/value-history", (route) => route.fulfill({ json: { collection: "Demo.json", currency: "EUR", open_versions: Array.from({ length: 25 }, (_, at) => ({ card_id: 89631139, name: "Azure Dragon", set_code: `DS12-EN${`${at + 1}`.padStart(3, "0")}`, rarity: "Ultra Rare", copies: at ? 1 : 2 })), points: Array.from({ length: 300 }, (_, at) => ({ date: new Date(Date.UTC(2026, 1, 20 + at)).toISOString().slice(0, 10), value: (300 + at * 3).toFixed(2) })) } }));
}

/** Two card numbers of this run alone: what two collections share counts for both, and all runs share one server. */
function ownPair(first: number): number {
  const { config, project, repeatEachIndex } = test.info();
  return first + 2 * ((repeatEachIndex * config.projects.length + config.projects.findIndex((one) => one.name === project.name)) % 34);
}

test("profit and loss: what is known, what is not, and a table that adds up", async ({ page }) => {
  await signIn(page);
  await ownPreferences(page, { collection: "Demo.json" });
  await withFigures(page);
  await openSignedIn(page, "/money");
  await expect(page.getByText("−€568.60")).toBeVisible();
  await expect(page.getByText("€128,106.06")).toBeVisible();
  await expect(page.getByText(/you would be ahead by €712.46 so far/)).toBeVisible();
  await expect(page.getByText(/38 copies worth €186.30 are not counted/)).toBeVisible();
  // Which cards have no proven version is said, not a range that covers the dearest of each.
  const unproven = page.getByText(/\d+ cards have no confirmed version/);
  await unproven.click();
  const named = page.getByRole("link", { name: "Azure Dragon" });
  // Each leads to that printing; a large collection does not fill the page with them.
  await expect(named.first()).toHaveAttribute("href", /\/cards\/89631139\?code=DS12-EN001&rarity=Ultra\+Rare$/);
  await expect(named).toHaveCount(20);
  await page.getByRole("button", { name: "Show all 25" }).click();
  await expect(named).toHaveCount(25);
  await unproven.click();
  const rows = page.getByRole("table", { name: "Where the money went" }).getByRole("row");
  await expect(rows.nth(1)).toContainText("Single cards");
  await expect(rows.nth(1)).toContainText("€1,133.70"); // what is held and what was sold
  await expect(rows.nth(3)).toContainText("not known");
  await expect(rows.nth(3)).not.toContainText("€0.00");
  const day = page.getByRole("slider", { name: "Day in the chart" });
  await day.focus();
  await page.keyboard.press("ArrowLeft");
  await expect(day).toHaveAttribute("aria-valuetext", /Value €.+, Put in €/);
  await day.blur();
  // What was put in holds until it changes: the line runs level, as the pointer reads it.
  await expect(page.locator(".money-line--second path")).toHaveAttribute("d", /^M[\d.]+ [\d.]+(H[\d.]+(V[\d.]+)?)+$/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("Home and Profit and loss say the same value for the same cards, and from which day the prices are", async ({ page }) => {
  const file = await makeCollection(page, "Old prices", [{ card_id: 1002, set_code: "DS12-EN002", rarity: "Super Rare", quantity: 2 }]);
  await ownPreferences(page, { collection: file });
  await openSignedIn(page, "/");
  const value = page.locator(".home-value");
  await expect(value).toContainText("€");
  await expect(page.locator(".home-facts")).toContainText("Prices from 2 January 2026");
  const amount = (await value.innerText()).match(/€[\d.,]+/)![0];
  await page.goto(`/money?collection=${encodeURIComponent(file)}`);
  await expect(page.getByText(/\. Prices from 2 January 2026\.$/)).toBeVisible();
  await expect(page.getByRole("region", { name: "Value of these cards" })).toContainText(amount);
  await expectNoSidewaysScroll(page);
});

test("a year counts only its own money, and the grouping stands in the address", async ({ page }) => {
  const file = await makeCollection(page, "Year");
  await ownPreferences(page, { collection: file });
  const name = ownName("Club fee");
  await record(page, { type: "expense", date: "2019-05-01", lines: [{ label: name, quantity: 1, amount: "12.34" }] });
  await openSignedIn(page, "/money?from=2019-01-01&to=2019-12-31");
  await expect(page.getByText(/^2019\. Prices from|^2019\. No prices/)).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Profit from sales" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Where the money went" })).toContainText("Other expenses");
  await button(page, /^Group: By kind/).click();
  await page.getByText("By month", { exact: true }).click();
  await expect(page).toHaveURL(/by=month/);
  await expect(page.getByRole("table", { name: "Where the money went" })).toContainText("May 2019");
  await page.reload();
  await expect(page.getByRole("table", { name: "Where the money went" })).toContainText("May 2019");
});

test("copies without a cost get one amount together, and Undo takes it back", async ({ page }) => {
  const file = await makeCollection(page, "Opening");
  // Nobody else owns these: what two collections share counts for both. The ones from 150 on belong to money.spec.ts.
  const number = ownPair(160);
  const owned = [number, number + 1].map((one, at) => ({ op: "add", not_in_catalog: true, card_id: 1000 + one, variant_id: `v${one}-0`, set_code: `DS${10 + (one % 16)}-EN${`${one % 1000}`.padStart(3, "0")}`, rarity: "Rare", quantity: 2 - at }));
  await send(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: owned });
  await ownPreferences(page, { collection: file });
  const query = `group_by=total&held_only=true&collection=${encodeURIComponent(file)}`;
  const without = async () => (await results(page, query)).totals.unknown.copies_held;
  expect(await without()).toBe(3);
  await openSignedIn(page, `/money?collection=${encodeURIComponent(file)}`);
  await button(page, "Add opening amount").click();
  const window = page.getByRole("dialog", { name: "Opening amount" });
  await window.getByLabel("Paid for all of them, about").fill("10");
  await expect(window.getByText("What each copy gets (3)")).toBeVisible();
  await expectAccessible(page, "[role=dialog]");
  await window.getByRole("button", { name: "Save" }).click();
  await expect(message(page).getByText("Opening amount shared over 3 copies")).toBeVisible();
  expect((await results(page, query)).totals.estimated).toBe(true);
  expect(await without()).toBe(0);
  await message(page).getByRole("button", { name: "Undo", exact: true }).click();
  await expect.poll(without).toBe(3);
});

test("one collection shows its own cards only, and never money of all beside them", async ({ page }) => {
  const file = await makeCollection(page, "Own", [], ["Box"]);
  await send(page, "POST", `/collections/${encodeURIComponent(file)}/batch`, { operations: [{ op: "add", not_in_catalog: true, card_id: 1005, variant_id: "v5-0", set_code: "DS15-EN005", rarity: "Rare", quantity: 2, storage_location: "Box" }] });
  await makeCollection(page, "Empty"); // so that there is something to choose
  await record(page, { type: "expense", date: "2019-05-01", lines: [{ label: ownName("Club fee"), quantity: 1, amount: "12.34" }] });
  await openSignedIn(page, `/money?from=2019-01-01&to=2019-12-31&collection=${encodeURIComponent(file)}`);
  await expect(page.getByRole("heading", { name: "Value of these cards" })).toBeVisible();
  await expect(page.getByText(/belong to no collection\. They stand under All collections\./)).toBeVisible();
  for (const other of [/^Money in and out/, "Was it worth opening?", /money put in/]) await expect(page.getByRole("heading", { name: other })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /^Time:/ })).toHaveCount(0);
  const table = page.getByRole("table", { name: "What lies in it" });
  await expect(table).not.toContainText("Other expenses");
  await expect(table.getByRole("columnheader")).toHaveText(["Cards", "Cost", "Worth today", "Difference"]);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await page.getByRole("main").getByRole("button", { name: "All collections", exact: true }).click();
  await expect(page.getByRole("heading", { name: /^Money in and out/ })).toBeVisible();
  await expect(page.getByRole("table", { name: "Where the money went" })).toContainText("Other expenses");
});

test("a time in which nothing earned money says so instead of 0", async ({ page }) => {
  await record(page, { type: "sell", date: "2017-05-01", counterparty: ownName("Buyer"), lines: [line(140, 1, "7.00", { unknown_quantity: 1 })] });
  await openSignedIn(page, "/money?from=2017-01-01&to=2017-12-31");
  await expect(page.getByText(/What the sales of this time earned is not known/)).toBeVisible();
  await expect(page.getByRole("table", { name: "Where the money went" })).toContainText("not known");
  await expect(page.getByText("No value was recorded in this time.")).toBeVisible();
  await page.goto("/money?from=1995-01-01&to=1995-12-31");
  await expect(page.getByText(/Nothing was sold in this time/)).toBeVisible();
});

test("the check: everything adds up, and a damaged file is repaired only after a look", async ({ page }) => {
  await openSignedIn(page, "/money/check");
  await expect(page.getByText("Everything adds up.")).toBeVisible();
  await expectAccessible(page);
  const lost = { seq: 7, status: "lost", summary: "Sale of a card", at: "2026-12-01T10:00:00+00:00", note: "", operation_id: "", candidates: [] };
  await page.route("**/api/v1/ledger/status", (route) => route.fulfill({ json: { state: "damaged", entries: 6, line: 7, reason: "It is not complete.", missing: [], missing_token: null } }));
  let saved: unknown;
  await page.route("**/api/v1/ledger/repair*", (route) => {
    if (route.request().method() === "POST") {
      saved = route.request().postDataJSON();
      return route.fulfill({ json: { state: "ok", entries: 6, line: null, reason: "", missing: [], missing_token: null } });
    }
    return route.fulfill({ json: { state: "damaged", mode: "restore", line: 7, reason: "It is not complete.", token: "seen", can_save: true, needs_acceptance: true, entries_kept: 6, changed: [lost], missing: [], problems: [], balance: {} } });
  });
  await page.goto("/money/purchases");
  await page.getByRole("link", { name: "Look at it" }).click();
  await expect(page.getByText(/Line 7 of the file cannot be read/)).toBeVisible();
  await button(page, "Repair").click();
  await expect(page.getByText("Tick that you accept what is given up.")).toBeVisible();
  expect(saved).toBeUndefined();
  await page.getByRole("checkbox", { name: /I accept/ }).check({ force: true });
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await button(page, "Repair").click();
  await expect(message(page).getByText("Purchases and sales repaired")).toBeVisible();
  expect(saved).toMatchObject({ token: "seen", accept_lost: true, mode: "restore" });
});

test("older orders show what moving them does before anything happens", async ({ page }) => {
  await signIn(page);
  const first = await send<Schemas["EntriesOut"]>(page, "GET", "/money/entries");
  const one = { order_id: "a", platform: "cardmarket", number: "1", seller: "Example Card Shop", date: "2024-02-03", action: "move", copies: 3, copies_without_price: 1, currency: "EUR", old_total: "12.00", new_currency: "EUR", new_total: "11.50", difference: "-0.50", reasons: ["One card has no price."] };
  await page.route("**/api/v1/money/entries?*", (route) => route.fulfill({ json: { ...first, counts: { ...first.counts, not_moved: 2 } } }));
  await page.route("**/api/v1/ledger/old-orders", (route) => route.fulfill({ json: { token: "seen", already_moved: 0, orders: [one, { ...one, order_id: "b", reasons: [], seller: "Demo Duelist" }], unclear: [one], totals: [{ currency: "EUR", old_total: "24.00", new_total: "23.50", difference: "-0.50" }], new_products: ["Demo Tin"], not_in_collection: [] } }));
  let sent: unknown;
  await page.route("**/api/v1/ledger/old-orders/move", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ status: 201, json: { operation_id: "op-1", replayed: false, warnings: [], orders: 2, notes: 0, copies: 6 } });
  });
  await page.goto("/money/purchases");
  await expect(page.getByText("2 older orders are not in Profit and loss yet.")).toBeVisible();
  await button(page, "See what happens").click();
  const window = page.getByRole("dialog", { name: "Take over older orders" });
  await expect(window.getByText("One card has no price.")).toBeVisible();
  await expect(window).toContainText("−€0.50");
  await expectAccessible(page, "[role=dialog]");
  if (isPhone(page)) await expectNoSidewaysScroll(page);
  expect(sent).toBeUndefined();
  await window.getByRole("button", { name: "Take over 2 orders" }).click();
  await expect(message(page).getByText("Older orders taken over")).toBeVisible();
  expect(sent).toEqual({ token: "seen" });
});

test("an opening amount for one collection is never shared over all of them when that one is deleted", async ({ page }) => {
  const [file, other] = [await makeCollection(page, "Own"), await makeCollection(page, "Other")];
  const number = ownPair(228);
  for (const [one, id] of [[file, number], [other, number + 1]] as const) {
    const set = `DS${10 + (id % 16)}-EN${`${id % 1000}`.padStart(3, "0")}`;
    await send(page, "POST", `/collections/${encodeURIComponent(one)}/batch`, { operations: [{ op: "add", not_in_catalog: true, card_id: 1000 + id, variant_id: `v${id}-0`, set_code: set, rarity: "Rare", quantity: 2 }] });
  }
  await openSignedIn(page, `/money?collection=${encodeURIComponent(file)}`);
  await button(page, "Add opening amount").click();
  const window = page.getByRole("dialog", { name: "Opening amount" });
  await window.getByLabel("Paid for all of them, about").fill("10");
  await expect(window.getByText("What each copy gets (2)")).toBeVisible();
  // The figures come before the list of the collections, and already know no copies in this one.
  const figures = await results(page, `group_by=area&limit=25&held_only=true&collection=${encodeURIComponent(file)}`);
  figures.totals.unknown.copies_held = 0;
  const isTold = later();
  await page.route("**/api/v1/ledger/results?*collection=*", async (route) => {
    await route.fulfill({ json: figures });
    setTimeout(isTold.resolve, 300);
  });
  await page.route("**/api/v1/collections", async (route) => {
    await isTold.promise;
    return route.continue();
  });
  await send(page, "DELETE", `/collections/${encodeURIComponent(file)}`);
  await expect(window.getByText(`'${file.replace(".json", "")}' was deleted`)).toBeVisible();
  let saved = 0;
  page.on("request", (request) => (saved += request.url().endsWith("/ledger/opening-amount") && (request.postDataJSON() as { preview: boolean }).preview === false ? 1 : 0));
  await window.getByRole("button", { name: "Save" }).click();
  await expect(window.getByLabel("Paid for all of them, about")).toHaveValue("10");
  expect(saved).toBe(0);
});

test("the reply to a closed opening amount leaves the reopened form alone", async ({ page }) => {
  // The ledger is shared. Card 120 has a purchase in money.spec.ts. Reserve 121–125 for these openings.
  const { config, project } = test.info();
  const number = 121 + config.projects.findIndex((one) => one.name === project.name);
  const rarity = ["Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare", "Starlight Rare"][number % 6]!;
  const file = await makeCollection(page, "Opening again", [{ card_id: 1000 + number, set_code: `DS${10 + number % 16}-EN${number}`, variant_id: `v${number}-0`, rarity }]);
  expect((await results(page, `group_by=total&held_only=true&collection=${encodeURIComponent(file)}`)).totals.unknown.copies_held).toBe(1);
  await openSignedIn(page, `/money?collection=${encodeURIComponent(file)}`);
  const window = page.getByRole("dialog", { name: "Opening amount", exact: true });
  const amount = window.getByLabel("Paid for all of them, about");
  await button(page, "Add opening amount").click();
  await amount.fill("10");
  await expect(window.getByText("What each copy gets (1)")).toBeVisible();
  const [asked, release] = [later(), later()];
  await page.route("**/ledger/opening-amount", async (route) => {
    if (route.request().postDataJSON().preview) return route.continue();
    asked.resolve();
    await release.promise;
    await route.continue();
  });
  await button(window, "Save").click();
  await asked.promise;
  await button(window, "Leave unknown").click();
  await expect(window).toHaveCount(0);
  await button(page, "Add opening amount").click();
  await amount.fill("25");
  release.resolve();
  await expect(page.locator(".toast", { hasText: "Opening amount shared" })).toBeVisible();
  await animationsDone(page);
  expect(await window.isVisible()).toBe(true);
  await expect(amount).toHaveValue("25");
});

test("the line about the Result column stands only under a table that has one", async ({ page }) => {
  await openSignedIn(page, "/");
  const empty = await results(page, "group_by=area&from=1990-01-01&to=1990-01-02");
  const none = Object.fromEntries(["money_in", "of_which_refunds", "lost_result", "lost_cost", "sold_cost", "realized", "held_cost_unpriced", "held_value_unknown_cost", "unassigned_cost"].map((name) => [name, "0.00"]));
  const totals = { ...empty.totals, ...none, cost: "100.00", held_value: "50.00", on_the_way_cost: "10.00", result: "-40.00" };
  const of = (key: string) => ({ ...totals, key, label: key });
  await page.route("**/api/v1/ledger/results?*", (route) => route.fulfill({ json: { ...empty, totals, lines: [of(route.request().url().includes("group_by=month") ? "2026-11" : "single")], total: 1 } }));
  const note = page.getByText("Result: now or sold, less paid.");
  await page.goto("/money");
  await expect(note).toBeVisible();
  await page.goto("/money?by=month");
  await expect(page.getByRole("columnheader", { name: "Profit from sales" })).toBeVisible();
  await expect(note).toHaveCount(0);
});

test("the note about shares being worked out goes when the amount is no longer one", async ({ page }) => {
  // Nothing is saved here, so the card of the test above can be used.
  const { config, project } = test.info();
  const number = 121 + config.projects.findIndex((one) => one.name === project.name);
  const rarity = ["Common", "Rare", "Super Rare", "Ultra Rare", "Secret Rare", "Starlight Rare"][number % 6]!;
  const file = await makeCollection(page, "Waiting", [{ card_id: 1000 + number, set_code: `DS${10 + number % 16}-EN${number}`, variant_id: `v${number}-0`, rarity }]);
  await openSignedIn(page, `/money?collection=${encodeURIComponent(file)}`);
  const release = later();
  await page.route("**/ledger/opening-amount", async (route) => {
    await release.promise;
    await route.abort();
  });
  await button(page, "Add opening amount").click();
  const window = page.getByRole("dialog", { name: "Opening amount", exact: true });
  const amount = window.getByLabel("Paid for all of them, about");
  const waiting = window.getByText("The shares are still being worked out.");
  await amount.fill("10");
  await button(window, "Save").click();
  await expect(waiting).toBeVisible();
  await amount.fill("-5");
  await button(window, "Save").click();
  await expect(amount).toHaveAttribute("aria-invalid", "true");
  await expect(waiting).toHaveCount(0);
  release.resolve();
});

test("the amounts at the end of the chart's lines are whole, however large", async ({ page }) => {
  test.skip(isPhone(page), "a phone has the amounts under the chart");
  await signIn(page);
  await ownPreferences(page, { collection: "Demo.json" });
  await withFigures(page, "-998643.25");
  await openSignedIn(page, "/money");
  const end = page.locator(".money-end").filter({ hasText: "Put in" });
  await expect(end).toBeVisible();
  await expect.poll(() => end.evaluate((text: SVGTextElement) => text.ownerSVGElement!.getBoundingClientRect().right - text.getBoundingClientRect().right)).toBeGreaterThanOrEqual(0);
});
