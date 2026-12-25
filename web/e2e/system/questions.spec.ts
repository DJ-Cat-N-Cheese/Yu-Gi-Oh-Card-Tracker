import { expect, type Page } from "@playwright/test";

import { alone, WAITS } from "../lock";
import { test as base } from "../quiet";
import { addScan } from "../card/helpers";
import { expectAccessible, expectNoSidewaysScroll, later, openSignedIn, signIn } from "../app/helpers";

declare const process: { pid: number; env: Record<string, string | undefined> }; // no Node types are installed

/** One at a time: a question of another test that comes in during a press moves the rows, and the press is lost. */
const test = base.extend<{ questions: void }>({ questions: [({ page }, use) => alone(page, "Tests of the questions", use), WAITS] });

let made = 0;
const CARDS: Record<string, number> = { "chromium-390": 1160, "chromium-820": 1180, "chromium-1440": 1200, "webkit-390": 1220, "webkit-1440": 1240 };

/** Questions for this test alone; all tests share one server. Returns the name that stands in front of their numbers. */
async function ask(page: Page, kinds: string): Promise<string> {
  await signIn(page);
  const name = `Q${process.pid} ${test.info().project.name} ${made++}`;
  const card = CARDS[test.info().project.name]! + made * 2;
  expect((await page.request.post(`/e2e/ask?${new URLSearchParams({ name, kinds, card: `${card}` })}`)).ok()).toBe(true);
  return name;
}
const row = (page: Page, name: string) => page.getByRole("listitem").filter({ hasText: name });
const press = (page: Page, button: string, name: string) => row(page, name).getByRole("button", { name: button }).click();
const undo = (page: Page) => page.getByRole("button", { name: "Undo", exact: true });
/** All rows are only there after "Show more", because other tests ask too. */
async function open(page: Page): Promise<void> {
  await openSignedIn(page, "/updates/questions");
  await expect(page.getByRole("listitem").first()).toBeVisible();
  while (await page.getByRole("button", { name: /^Show \d+ more$/ }).count()) await page.getByRole("button", { name: /^Show \d+ more$/ }).first().click();
}
const shot = async (page: Page, name: string) => {
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${test.info().project.name}.png`, fullPage: true });
};

test("an answer is saved, and Undo asks the question again", async ({ page }) => {
  const name = await ask(page, "printing,printing");
  await open(page);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions");
  await press(page, "Add", `${name} 1`);
  await expect(row(page, `${name} 1`)).toHaveCount(0);
  await expect(page.getByText(`Added: ${name} 1`, { exact: true })).toBeVisible();
  await press(page, "Leave out", `${name} 2`);
  await expect(page.getByText(`Left out: ${name} 2`, { exact: true })).toBeVisible();
  await undo(page).first().click();
  await expect(row(page, `${name} 2`)).toBeVisible();
  await expect(row(page, `${name} 1`)).toHaveCount(0); // only the last one
  await expect(page.locator(".toast-text", { hasText: /^Undone: / })).toBeVisible();
});

test("artworks are chosen by their pictures, long texts are compared", async ({ page }) => {
  const name = await ask(page, "artwork,field");
  await open(page);
  await expect(row(page, `${name} 1`).getByRole("button", { name: "Add" })).toBeDisabled();
  await row(page, `${name} 1`).getByRole("button", { name: "Artwork 2" }).click();
  await expect(row(page, `${name} 1`).locator(".now-after")).toContainText("from 1 artwork → to 1 artwork and 1 more");
  await press(page, "Add", `${name} 1`);
  await expect(page.getByText(`Added: ${name} 1`, { exact: true })).toBeVisible();
  await press(page, "Compare", `${name} 2`);
  const window = page.getByRole("dialog", { name: `${name} 2` });
  await expect(window).toContainText("Fictional text");
  await expect(window).toContainText("A corrected text.");
  await shot(page, "questions-compare");
  await page.keyboard.press("Escape");
  await expect(window).toBeHidden();
});

test("on a slow line the question is gone at once, and the next answers wait for their turn", async ({ page }) => {
  const name = await ask(page, "printing,printing,printing");
  await open(page);
  const gate = later();
  const sent: string[] = [];
  await page.route("**/api/v1/updates/catalog/questions", async (route) => {
    if (route.request().method() === "POST") {
      sent.push(route.request().postDataJSON().answers[0].id);
      await gate.promise;
    }
    await route.continue();
  });
  for (const at of [1, 2, 3]) {
    await press(page, "Leave out", `${name} ${at}`);
    await expect(row(page, `${name} ${at}`)).toHaveCount(0);
  }
  expect(sent).toEqual([`${name}-0`]);
  gate.resolve();
  await expect(page.getByText(`Left out: ${name} 3`, { exact: true })).toBeVisible();
  expect(sent).toEqual([`${name}-0`, `${name}-1`, `${name}-2`]);
  await undo(page).first().click();
  await expect(row(page, `${name} 3`)).toBeVisible();
  await expect(row(page, `${name} 2`)).toHaveCount(0);
});

test("without a connection the questions come back, and trying again saves the answer once", async ({ page }) => {
  const name = await ask(page, "printing");
  await open(page);
  let lost = 0;
  await page.route("**/api/v1/updates/catalog/questions", async (route) => {
    if (route.request().method() !== "POST" || lost++ > 0) return route.fallback();
    await route.fetch(); // it arrives, but the answer is lost
    return route.abort();
  });
  await press(page, "Leave out", name);
  await expect(page.getByRole("alert").getByText(/Trying again is safe/)).toBeVisible();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.locator(".toast-text").getByText(/^Left out: /)).toBeVisible();
  await expect(row(page, name)).toHaveCount(0);
  await undo(page).first().click();
  await expect(row(page, name)).toBeVisible();
});

test("a second device sees the answer, and one that comes late is told so", async ({ page, browser }) => {
  const name = await ask(page, "printing,printing");
  await open(page);
  const other = await (await browser.newContext()).newPage();
  await open(other);
  await press(other, "Leave out", `${name} 1`);
  await expect(row(page, `${name} 1`)).toHaveCount(0);
  await expect(row(page, `${name} 2`)).toBeVisible();
  // The news does not reach this page in time.
  await page.route("**/api/v1/updates/catalog/questions?*", (route) => route.abort());
  await press(other, "Leave out", `${name} 2`);
  await expect(other.getByText(`Left out: ${name} 2`, { exact: true })).toBeVisible();
  await press(page, "Add", `${name} 2`);
  await expect(page.getByText("Already answered", { exact: true })).toBeVisible();
  await other.context().close();
});

test("one answer for a whole group, and its Undo", async ({ page }) => {
  // Each project has a kind of its own, so that no other test's questions are answered.
  const [kind, title, none, said] = { "chromium-390": ["many_changes", "Unusual download", "Leave out all", "Left out 3"], "chromium-1440": ["unlisted", "Printings in doubt", "Keep all", "Kept 3"], "webkit-1440": ["renumbered", "New card number", "All are other cards", "Other cards 3"] }[test.info().project.name] ?? [];
  test.skip(!kind, "one kind for each");
  const name = await ask(page, `${kind},${kind},${kind}`);
  await open(page);
  const group = page.getByRole("region", { name: title! });
  await expect(group.getByRole("listitem")).toHaveCount(3);
  await group.getByRole("button", { name: none! }).click();
  await expect(group).toHaveCount(0);
  await expect(page.getByText(said!, { exact: true })).toBeVisible();
  await undo(page).first().click();
  await expect(group.getByRole("listitem").filter({ hasText: name })).toHaveCount(3);
});

test("an answer that has to wait for a check says so, and its question is gone", async ({ page }) => {
  let answered = false;
  const entry = { id: "own", card_id: 1002, name: "Lantern Oracle", copies: 2, reason: "the list of this set has another rarity", language: null, field: null, current: { set_code: "DS12-EN002", rarity: "Super Rare" }, proposed: null, options: [{ set_code: "DS12-EN002", rarity: "Short Print" }] };
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: answered ? [] : [{ topic: "stock", title: "Common or Short Print", copies: 2, entries: [entry] }] } }));
  await page.route("**/api/v1/updates/catalog/repair/answers", (route) => {
    answered = true;
    return route.fulfill({ json: { answered: 1, corrected: 0, waiting: true, soon: true, undo_id: "ca-1", skipped: [] } });
  });
  await open(page);
  await page.getByRole("region", { name: "Common or Short Print" }).getByRole("button", { name: /^Short Print/ }).click();
  await expect(page.getByText("Saved. Corrected right after this check", { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Common or Short Print" })).toHaveCount(0);
});

test("a question about an owned printing shows the own photo beside the catalog picture", async ({ page }) => {
  await signIn(page);
  await page.goto("/updates/questions");
  await addScan(page, { card_id: 1002, colour: "#386", set_code: "DS12-EN002", rarity: "Super Rare" });
  const entry = { id: "own", card_id: 1002, name: "Lantern Oracle", copies: 2, reason: "the list of this set has another rarity", language: null, field: null, current: { set_code: "DS12-EN002", rarity: "Super Rare" }, proposed: null, options: [{ set_code: "DS12-EN002", rarity: "Short Print" }] };
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: [{ topic: "stock", title: "Common or Short Print", copies: 2, entries: [entry, { ...entry, id: "two", card_id: 1003, name: "Iron Golem", current: { set_code: "DS12-EN003", rarity: "Common" } }] }] } }));
  await open(page);
  const region = page.getByRole("region", { name: "Common or Short Print" });
  await expect(region.getByRole("button", { name: /^Your card/ })).toHaveCount(1);
  await region.getByRole("button", { name: /^Your card ?, Lantern Oracle$/ }).click();
  const window = page.getByRole("dialog", { name: "Lantern Oracle" });
  await expect(window.getByRole("img", { name: "Your card, DS12-EN002" })).toBeVisible();
  await expect(window.getByRole("img", { name: "From the catalog" })).toBeVisible();
  // The large picture is not there yet: the small one stands in.
  await expect.poll(() => window.getByRole("img", { name: "From the catalog" }).evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page, "[role=dialog]");
  await shot(page, "questions-scan");
});

test("ticked questions are answered together, and one Undo asks them again", async ({ page }) => {
  const name = await ask(page, "printing,printing,printing");
  await open(page);
  for (const at of [1, 3]) await row(page, `${name} ${at}`).getByRole("checkbox").check();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions-ticked");
  await expect(page.getByRole("button", { name: "Add 2", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Leave out 2", exact: true }).click();
  await expect(row(page, `${name} 1`)).toHaveCount(0);
  await expect(row(page, `${name} 3`)).toHaveCount(0);
  await expect(row(page, `${name} 2`)).toBeVisible();
  await expect(page.getByText("Left out 2", { exact: true })).toBeVisible();
  await undo(page).first().click();
  await expect(row(page, `${name} 1`)).toBeVisible();
  await expect(row(page, `${name} 3`)).toBeVisible();
});

test("ticked questions that somebody else answers do not turn the button into one for all", async ({ page, browser }) => {
  const name = await ask(page, "printing,printing,printing,printing");
  await open(page);
  const other = await (await browser.newContext()).newPage();
  await open(other);
  const group = page.getByRole("region").filter({ has: row(page, `${name} 1`) });
  const all = group.getByRole("button", { name: /^(Add|Leave out) all$/ });
  await expect(all).toHaveCount(2);
  for (const at of [1, 2]) await row(page, `${name} ${at}`).getByRole("checkbox").check();
  await press(other, "Leave out", `${name} 1`);
  await expect(row(page, `${name} 1`)).toHaveCount(0);
  const rest = page.getByRole("region").filter({ has: row(page, `${name} 3`) });
  await expect(rest.getByRole("button", { name: "Add 1", exact: true })).toBeVisible();
  await expect(rest.getByRole("status")).toHaveText("1 that you ticked was answered elsewhere.");
  await press(other, "Leave out", `${name} 2`);
  await expect(row(page, `${name} 2`)).toHaveCount(0);
  await expect(rest.getByText("2 that you ticked were answered elsewhere.")).toBeVisible();
  await expect(rest.getByRole("button", { name: /^(Add|Leave out) (all|\d+)$/ })).toHaveCount(0);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions-gone");
  await rest.getByRole("button", { name: "OK", exact: true }).click();
  await expect(rest.getByRole("button", { name: /^(Add|Leave out) all$/ })).toHaveCount(2);
  for (const at of [3, 4]) await expect(row(page, `${name} ${at}`)).toBeVisible();
  await other.context().close();
});

test("a card that could not be corrected says why, opens, and can be left as it is", async ({ page }) => {
  let sent: unknown;
  const entry = { id: "left", card_id: 1002, name: "Lantern Oracle", copies: 2, reason: "the correction would also change other printings", language: null, field: null, current: { set_code: "DS12-EN002", rarity: "Common" }, proposed: null, options: [] };
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: sent ? [] : [{ topic: "left", title: "Could not be corrected automatically", copies: 2, entries: [entry] }] } }));
  await page.route("**/api/v1/updates/catalog/repair/answers", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ json: { answered: 1, corrected: 0, waiting: false, undo_id: "ca-2", skipped: [] } });
  });
  await open(page);
  const group = page.getByRole("region", { name: "Could not be corrected automatically" });
  await expect(group).toContainText("The correction would also change other printings");
  await expect(group.locator(".now-after")).toHaveText(/Printing from DS12-EN002, Common → to stays as it is/);
  await expect(group).toContainText("2 copies in your collection stay as they are");
  await group.scrollIntoViewIfNeeded();
  await shot(page, "questions-left");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  await group.getByRole("link", { name: /^Open card.*Lantern Oracle/ }).click();
  await expect(page).toHaveURL(/1002/);
  await page.goBack();
  await group.getByRole("button", { name: /^Leave as it is.*Lantern Oracle/ }).click();
  await expect(page.getByText("Left as it is: Lantern Oracle", { exact: true })).toBeVisible();
  await expect(group).toHaveCount(0);
  expect(sent).toMatchObject({ answers: [{ topic: "left", decision: "keep", ids: ["left"] }] });
});

const asked = (id: string, kind: string) => ({ id, kind, card_id: 1002, name: `Card ${id}`, reason: "only one source says so", set_code: "NEW-EN001", rarity: "Rare" });
test("a question that comes while the page is open moves none of the others, and waits behind a button", async ({ page }) => {
  let questions = [asked("b", "printing"), asked("c", "printing")];
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: [] } }));
  const answers: { id: string }[] = [];
  await page.route("**/api/v1/updates/catalog/questions*", (route) => {
    if (route.request().method() === "POST") {
      answers.push(...route.request().postDataJSON().answers);
      questions = questions.filter(({ id }) => !answers.some((answer) => answer.id === id));
      return route.fulfill({ json: { answered: 2, skipped: [], undo_id: null } });
    }
    return route.fulfill({ json: { total: questions.length, items: questions } });
  });
  await open(page);
  const places = () => page.locator("#content").getByRole("button", { name: /^(Add|Leave out|More)/ }).evaluateAll((all) => all.map((one) => [one.textContent, Math.round(one.getBoundingClientRect().x), Math.round(one.getBoundingClientRect().y)]));
  const before = await places();
  expect(before).toHaveLength(7);
  questions = [asked("a", "printing"), ...questions, asked("d", "many_changes")]; // one before the others, and a group above theirs
  await ask(page, "printing"); // the server tells all pages
  const waiting = page.getByRole("button", { name: "2 new questions", exact: true });
  await expect(waiting).toBeVisible();
  expect(await places()).toEqual(before);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions-new");
  await page.getByRole("button", { name: "Add all", exact: true }).click(); // only what stood there
  await expect.poll(() => answers.map(({ id }) => id)).toEqual(["b", "c"]);
  for (const id of ["a", "d"]) await expect(row(page, `Card ${id}`)).toBeVisible(); // nothing is left that could move
  await expect(waiting).toHaveCount(0);
});

const printing = (set_code: string, rarity: string) => ({ set_code, rarity });
const entry = (id: number, card: string, current: unknown, options: object[], more = {}) => ({ id: `r${id}`, card_id: 1002 + id, name: card, copies: 2, reason: "the list of this set has another rarity", language: null, field: null, current, proposed: null, options, ...more });
const topic = (id: string, title: string, ...entries: object[]) => ({ topic: id, title, copies: 2, entries });

test("every kind of question says what is there now and what is there after", async ({ page }) => {
  // Not from the shared server: other tests count the questions of one kind there.
  const name = "Q news";
  const facts = [
    { kind: "printing", reason: "release date unknown", set_code: "DS12-EN901", set_name: "New Set", rarity: "Rare" },
    { kind: "artwork", reason: "this code has 3 artworks", set_code: "DS12-EN900", rarities: ["Rare"], artworks: 3, current_images: [1001], image_ids: [1002, 1003] },
    { kind: "field", reason: "only YGOPRODeck says so", field: "desc", current: "Fictional text of a card.", proposed: "A corrected text. ".repeat(12) },
    { kind: "unlisted", reason: "YGOPRODeck does not list it any more", set_code: "DS10-EN902", set_name: "Demo Set", rarity: "Rare", copies: 0 },
    { kind: "renumbered", reason: "YGOPRODeck now has this card as 9999, with the same name and set code (DS12-EN905)", field: "id", current: 1204, proposed: 9999 },
    { kind: "many_changes", reason: "1240 of 14178 cards have another name, text, value or rarity than in the last download, or are gone. Usually it is a handful. Nothing of this was taken over.", card_id: 0, field: "cards", current: 14178, proposed: 13002, examples: [{ card_id: 1002, name: "Example Owl", field: "level", current: 4, proposed: 7 }, { card_id: 1003, name: "Example Bear", field: "card_sets", current: "DS12-EN003, Rare", proposed: null }] },
  ];
  const items = facts.map((more, at) => ({ id: `news-${at}`, card_id: 1200 + at, name: `${name} ${at + 1}`, languages: ["en"], seen: "2026-12-22", examples: [], copies: 0, ...more }));
  await page.route("**/api/v1/updates/catalog/questions?*", (route) => route.fulfill({ json: { total: items.length, kinds: {}, items } }));
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: [
    topic("code", "Set code is not on the list of this set", entry(0, "Lantern Oracle", printing("DS12-E002", "Rare"), [printing("DS12-EN002", "Rare")], { reason: "the language is not known" }), entry(1, "Iron Golem", printing("DS12-E003", "Rare"), [printing("DS12-EN003", "Rare")], { reason: "the language is not known" })),
    topic("stock", "Common or Short Print", entry(2, "Paper Dragon", printing("DS12-EN004", "Common"), [printing("DS12-EN004", "Short Print"), printing("DS12-EN004", "Super Short Print")])),
    topic("stacks", "Correcting would join two stacks with different details", entry(3, "Glass Knight", printing("DS12-E005", "Rare"), [printing("DS12-EN005", "Rare")], { copies: 1, reason: "the right printing is in the same place, with another price or date" })),
    topic("left", "Could not be corrected automatically", entry(4, "Clay Wizard", printing("DS12-E006", "Rare"), [], { reason: "the correction would also change other printings", wanted: printing("DS12-EN006", "Rare") })),
    topic("name", "Card names", entry(5, "Silver Owll", "Silver Owll", [], { field: "name", language: "en", copies: 0, proposed: "Silver Owl", reason: "both sources agree on another value" })),
  ] } }));
  await open(page);
  await expect(row(page, "Lantern Oracle").locator(".now-after")).toContainText("Set code");
  await expect(row(page, "Lantern Oracle").locator("mark")).toHaveText(["N"]);
  await expect(row(page, "Lantern Oracle")).toContainText("2 copies in your collection move along");
  await expect(row(page, "Paper Dragon").locator(".before-after")).toHaveText([/from Common → to Short Print/, /from Common → to Super Short Print/]);
  await expect(row(page, "Glass Knight")).toContainText("from DS12-E005 and DS12-EN005 → to DS12-EN005");
  await expect(row(page, "Clay Wizard")).toContainText("Would be corrected like this");
  await expect(row(page, `${name} 1`).locator(".before-after")).toHaveText([/from not there → to DS12-EN901/, /to Rare/, /to New Set/]);
  await expect(row(page, `${name} 4`).locator(".before-after")).toHaveText([/from DS10-EN902 → to removed/, /from Rare/, /from Demo Set/]);
  await expect(row(page, `${name} 5`)).toContainText("Another card");
  await expect(row(page, `${name} 6`)).toContainText("from 14,178 → to 13,002");
  await expect(row(page, `${name} 6`)).toContainText("Printing from DS12-EN003, Rare → to removed");
  await expect(row(page, `${name} 3`).locator("mark")).toHaveCount(0); // all of it differs
  for (const at of [1, 2, 3, 4, 5, 6]) await expect(row(page, `${name} ${at}`).locator(".before-after").first()).toBeVisible();
  // No code is cut or broken, also on a phone.
  const cut = await page.locator(".before-after").evaluateAll((all) => all.filter((one) => one.scrollWidth > one.clientWidth + 1).length);
  expect(cut).toBe(0);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions-now-after");
});

test("choosing artworks does not move the buttons under the finger", async ({ page }) => {
  const images = [1002, 1003, 1004, 1005, 1006, 1007];
  const question = { kind: "artwork", card_id: 1002, languages: ["en"], reason: "this code has 7 artworks", seen: "2026-12-22", set_code: "DS12-EN900", rarities: ["Rare"], artworks: 7, copies: 0, examples: [], image_ids: images };
  const items = [{ ...question, id: "one", name: "Card one", current_images: [1001] }, { ...question, id: "old", name: "Card old" }]; // from before the present ones were sent
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: [] } }));
  await page.route("**/api/v1/updates/catalog/questions?*", (route) => route.fulfill({ json: { total: items.length, kinds: {}, items } }));
  await open(page);
  await expect(row(page, "Card old").locator(".now-after")).toContainText(/from those it has now → to the same/);
  for (const name of ["Card one", "Card old"]) {
    const buttons = row(page, name).getByRole("button", { name: /^Artwork|^Add/ });
    const places = () => buttons.evaluateAll((all) => all.map((one) => [one.getBoundingClientRect().left, one.getBoundingClientRect().top + scrollY].map(Math.round).join()));
    await expect(buttons).toHaveCount(7);
    const before = await places();
    for (let at = 1; at <= images.length; at++) {
      await row(page, name).getByRole("button", { name: `Artwork ${at}` }).click();
      expect(await places()).toEqual(before);
    }
  }
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions-artworks");
});

test("one press answers a whole pattern, and single cards can be taken out of it", async ({ page }) => {
  await signIn(page);
  const names = ["Lantern Oracle", "Iron Golem", "Paper Dragon"];
  const entries = names.map((name, at) => {
    const now = { set_code: `DS12-00${at + 1}`, rarity: "Rare", language: "DE" };
    return { id: `p${at}`, card_id: 1002 + at, name, copies: 1, reason: "German cards have a code of their own in these sets", language: null, field: null, current: now, proposed: null, suggested: true,
      options: [{ ...now, set_code: `DS12-DE00${at + 1}` }, { ...now, language: "EN" }] };
  });
  let left = entries;
  const sent: { ids: string[]; choice?: number }[][] = [];
  await page.route("**/api/v1/updates/catalog/questions?*", (route) => route.fulfill({ json: { total: 0, kinds: {}, items: [] } }));
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups: left.length ? [{ topic: "other_code:DE", title: "German copies with an English code", copies: left.length, entries: left }] : [] } }));
  await page.route("**/api/v1/updates/catalog/repair/answers", (route) => {
    const { answers } = route.request().postDataJSON();
    sent.push(answers);
    const ids = answers.flatMap((one: { ids: string[] }) => one.ids);
    left = left.filter(({ id }) => !ids.includes(id));
    return route.fulfill({ json: { answered: ids.length, corrected: ids.length, waiting: false, soon: false, skipped: [], undo_id: null } });
  });
  await openSignedIn(page, "/updates/questions");
  await expect(page.getByRole("button", { name: "Use the German code for all" })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Iron Golem" })).toBeHidden();
  await shot(page, "questions-pattern");
  await page.getByText("Show the 3 cards").click();
  await page.getByRole("checkbox", { name: /^Select Iron Golem/ }).uncheck();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "questions-pattern-open");
  await page.getByRole("button", { name: "Use the German code for 2" }).click();
  await expect(page.getByText("Corrected 2", { exact: true })).toBeVisible();
  expect(sent).toEqual([[0, 2].map((at) => ({ topic: "other_code:DE", decision: "fix", ids: [`p${at}`], choice: 0 }))]);
  await row(page, "Iron Golem").getByRole("button", { name: "Copy is English" }).click();
  await expect(page.getByText("No open questions")).toBeVisible();
  expect(sent[1]).toEqual([{ topic: "other_code:DE", decision: "fix", ids: ["p1"], choice: 1 }]);
});

test("what is quiet stands in the card catalog, and nothing on Updates or Home reminds of it", async ({ page }) => {
  const now = { set_code: "DS12-001", rarity: "Rare", language: "DE" };
  const entries = ["Lantern Oracle", "Iron Golem"].map((name, at) => ({ id: `q${at}`, card_id: 1002 + at, name, copies: 1, reason: "German cards have a code of their own in these sets", language: null, field: null,
    current: now, proposed: null, suggested: true, options: [{ ...now, set_code: "DS12-DE001" }, { ...now, language: "EN" }] }));
  const group = { topic: "other_code:DE", title: "German copies with an English code", quiet: true, copies: 2, entries };
  const loud = { topic: "version:DS12", title: "Old or new code in DS12", quiet: false, copies: 1, entries: [{ ...entries[0], id: "v", name: "Paper Dragon", suggested: false, reason: "old sets can have a second code for one language, and the lists here may lack it",
    current: { ...now, set_code: "DS12-G001" }, options: [{ ...now, set_code: "DS12-DE001" }] }] };
  let groups: object[] = [group];
  await page.route("**/api/v1/updates/catalog/questions?*", (route) => route.fulfill({ json: { total: 0, kinds: {}, items: [] } }));
  await page.route("**/api/v1/updates/catalog/repair", (route) => route.fulfill({ json: { last: null, groups } }));
  await openSignedIn(page, "/updates");
  await expect(page.getByRole("heading", { name: "Kept current" })).toBeVisible();
  await expect(page.getByText("about the card database")).toHaveCount(0);
  await shot(page, "quiet-updates");
  groups = [loud, group];
  await page.reload();
  await expect(page.getByText("1 question about the card database")).toBeVisible();
  await page.goto("/catalog");
  const link = page.getByRole("link", { name: "Code and language do not match: 2 cards" });
  await expect(link).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await shot(page, "quiet-catalog");
  await link.click();
  await expect(page.getByRole("heading", { level: 2 })).toHaveText([/^Old or new code in DS12/, /^German copies with an English code/]);
  await expectNoSidewaysScroll(page);
  await shot(page, "quiet-questions");
});
