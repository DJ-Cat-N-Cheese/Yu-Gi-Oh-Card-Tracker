import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, isPhone, later, makeCollection, openSignedIn, ownCollection, ownPreferences } from "../app/helpers";
import { CARD, printingsOf, type TestPrinting } from "../card/helpers";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed
declare const Buffer: { from: (text: string, kind?: string) => never };

/** Without the sets that the tests of the questions add to the catalog of this server. */
const tiles = (page: Page) => page.getByRole("list", { name: "Sets" }).getByRole("listitem").filter({ hasText: /Demo Set \d|Harbor Lights/ });
const tile = (page: Page, set: string) => tiles(page).filter({ has: page.getByText(set, { exact: true }) });
const chip = (page: Page, name: string | RegExp) => page.getByRole("group", { name: "Filters" }).getByRole("button", { name });
const wall = (page: Page) => page.getByRole("list", { name: /^(Cards|Printings)$/ }).getByRole("listitem");
const menu = async (page: Page, button: string | RegExp, entry: string) => {
  await page.getByRole("main").getByRole("button", { name: button }).click();
  await page.getByRole("menuitemcheckbox", { name: entry }).click();
};

/** The first printing of a card in two copies. Its set is `DSxx`. */
async function start(page: Page): Promise<{ first: TestPrinting; second: TestPrinting; code: string; other: string; file: string }> {
  await openSignedIn(page, "/");
  const [first, second] = (await printingsOf(page, CARD)) as [TestPrinting, TestPrinting];
  const file = await ownCollection(page, "Sets", [{ card_id: CARD, ...first, quantity: 2 }]);
  return { first, second, code: first.set_code.split("-")[0]!, other: second.set_code.split("-")[0]!, file };
}
const nameOf = (code: string) => `Demo Set ${code.slice(2)}`;

test("the newest set is first, and each says how much of it is owned", async ({ page }) => {
  const { code } = await start(page);
  await page.goto("/sets");
  await expect(tiles(page)).toHaveCount(16);
  await expect(tiles(page).first()).toContainText("Demo Set 25");
  await expect(tile(page, nameOf(code)).getByRole("progressbar")).toHaveAccessibleName(/^1 of \d+ printings owned$/);
  await expect(chip(page, "Started 1")).toBeVisible();
  await expect(chip(page, "Complete 0")).toBeVisible();
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
});

test("search, order and limits stand in the address", async ({ page }) => {
  const { code } = await start(page);
  await page.goto("/sets");
  await page.getByRole("searchbox", { name: "Search sets or codes" }).fill(code.toLowerCase());
  await expect(tiles(page)).toHaveCount(1);
  await expect(page).toHaveURL(new RegExp(`q=${code}`, "i"));
  await page.getByRole("searchbox", { name: "Search sets or codes" }).fill("");
  await expect(tiles(page)).toHaveCount(16);
  await menu(page, "Sort: Release date", "Name");
  await expect(tiles(page).first()).toContainText("Demo Set 10");
  await chip(page, "Release date").click();
  const form = page.getByRole("dialog", { name: "Filters" });
  await form.getByLabel("Released from").fill("1.1.2020");
  await form.getByLabel("Released until").fill("1.1.2019");
  await form.getByRole("button", { name: "Show sets" }).click();
  await expect(form).toContainText("This is before the first day");
  await form.getByLabel("Released until").fill("31.12.2021");
  await expect(page.locator(".toast")).toHaveCount(0, { timeout: 2000 }); // the day is right now
  await expectAccessible(page, "[role=dialog]");
  await form.getByRole("button", { name: "Show sets" }).click();
  await expect(tiles(page)).toHaveCount(2);
  await page.reload();
  await expect(tiles(page)).toHaveCount(2);
  await expect(tiles(page).first()).toContainText("Demo Set 20");
  await chip(page, "Clear release date").click();
  await expect(tiles(page)).toHaveCount(16);
  await chip(page, "Started 1").click();
  await expect(tiles(page)).toHaveCount(1);
  await expect(tiles(page).first()).toContainText(nameOf(code));
  await chip(page, "Complete 0").click();
  await page.getByRole("button", { name: "Show all sets" }).click();
  await expect(tiles(page)).toHaveCount(16);
});

test("what comes out next stands above the list, once", async ({ page }) => {
  await start(page);
  await page.route("**/api/v1/app/catalog/*/printings", async (route) => {
    const answer = await route.fetch();
    const body = (await answer.json()) as { sets: { name: string; released: string | null }[] };
    body.sets.find((one) => one.name === "Demo Set 12")!.released = "2997-02-01";
    body.sets.find((one) => one.name === "Demo Set 13")!.released = "2998-02-01";
    await route.fulfill({ response: answer, json: body });
  });
  await page.goto("/sets");
  const soon = page.getByRole("region", { name: "Coming soon" });
  await expect(soon).toContainText("Demo Set 12");
  await expect(soon).toContainText("1 February 2997");
  await expect(tiles(page)).toHaveCount(14);
  await expectAccessible(page);
  await soon.getByRole("button", { name: "1 more coming" }).click();
  await expect(tiles(page)).toHaveCount(2);
  await expect(soon).toHaveCount(0);
});

test("without a collection nothing counts as owned", async ({ page }) => {
  const { code } = await start(page);
  await ownPreferences(page, { owned_from: "none" });
  await page.goto("/sets");
  await expect(tiles(page)).toHaveCount(16);
  await expect(page.getByRole("progressbar")).toHaveCount(0);
  await expect(page.getByText("%")).toHaveCount(0);
  await expect(chip(page, /^Complete/)).toHaveCount(0);
  await page.goto(`/sets/${code}`);
  await expect(wall(page).first()).toBeVisible();
  await expect(page.getByRole("progressbar")).toHaveCount(0);
  await expect(chip(page, /^Owned/)).toHaveCount(0);
  await expect(page.getByText("Not owned")).toHaveCount(0);
});

test("a set shows what is there and what is missing", async ({ page }) => {
  const { code } = await start(page);
  await page.goto("/sets");
  await tile(page, nameOf(code)).getByRole("link").click();
  await expect(page).toHaveURL(new RegExp(`/sets/${code}$`));
  await expect(page.getByRole("heading", { level: 1, name: nameOf(code) })).toBeAttached();
  await expect(page.locator(".sets-hero").getByRole("progressbar")).toHaveAccessibleName(/^1 of \d+ printings owned$/);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  if (isPhone(page)) {
    // At most three rows of controls stand above the first card.
    const tops = await page.locator(".sets-bar > *").evaluateAll((parts) => parts.map((part) => Math.round((part.getBoundingClientRect().top + part.getBoundingClientRect().bottom) / 2)));
    expect(new Set(tops).size).toBeLessThanOrEqual(3);
  }
});

test("a set by what is owned and missing, searched and sorted", async ({ page }) => {
  const { first, code } = await start(page);
  await page.goto(`/sets/${code}`);
  await chip(page, "Owned 1").click();
  await expect(wall(page)).toHaveCount(1);
  await expect(wall(page).first()).toContainText(first.set_code);
  await expect(wall(page).first()).toContainText("2 copies");
  await chip(page, /^Missing/).click();
  await expect(wall(page).filter({ hasText: first.set_code })).toHaveCount(0);
  await expect(wall(page).first()).toContainText("Not owned");
  await page.getByRole("searchbox", { name: "Search this set" }).fill("no such card");
  await page.getByRole("button", { name: "Show the whole set" }).click();
  await expect(page.getByRole("searchbox", { name: "Search this set" })).toHaveValue("");
  await expect(chip(page, /^All/)).toHaveAttribute("aria-pressed", "true");
  await menu(page, "Sort: Set code", "Copies");
  await expect(wall(page).first()).toContainText(first.set_code);
});

const task = async (page: Page, entry: string) => {
  await page.getByRole("button", { name: "More for this set" }).click();
  await page.getByRole("menuitem", { name: entry }).click();
  return page.locator(".dialog");
};
const undoOf = (page: Page, text: string) => page.locator(".toast").filter({ hasText: text }).getByRole("button", { name: "Undo" }).click();

test("name, day and picture of a set are corrected on its page, and each step goes back", async ({ page }) => {
  const { other } = await start(page);
  await page.goto(`/sets/${other}?q=none`); // without its cards: drawing them can take WebKit longer than a message stays
  const cover = page.locator(".sets-hero .sets-cover");
  const heading = (name: string) => page.locator("main").getByRole("heading", { level: 1, name, exact: true });
  await expect(heading(nameOf(other))).toBeAttached();
  const day = (await page.locator(".sets-line > span").last().textContent())!;

  let window = await task(page, "Correct set data");
  await expect(window.getByLabel("Name")).toHaveValue(nameOf(other));
  await window.getByLabel("Name").fill("");
  await window.getByRole("button", { name: "Save" }).click();
  await expect(window).toContainText("Enter a name.");
  await expectAccessible(page, "[role=dialog]");
  await window.getByLabel("Name").fill("Harbor Lights");
  await window.getByLabel("Release date").fill("9.3.2002");
  await window.getByRole("button", { name: "Save" }).click();
  await expect(heading("Harbor Lights")).toBeAttached();
  await expect(page.locator(".sets-line")).toContainText("9 March 2002");
  await undoOf(page, "Harbor Lights saved");
  await expect(heading(nameOf(other))).toBeAttached();
  await expect(page.locator(".sets-line > span").last()).toHaveText(day);

  window = await task(page, "Change set picture");
  await window.getByRole("button", { name: "Save" }).click();
  await expect(window).toContainText("Choose a picture first.");
  const picture = await page.evaluate(async () => {
    const canvas = Object.assign(document.createElement("canvas"), { width: 300, height: 400 });
    canvas.getContext("2d")!.fillRect(0, 0, 300, 200);
    return canvas.toDataURL("image/png").split(",")[1]!;
  });
  await window.locator("input[type=file]").setInputFiles({ name: "set.png", mimeType: "image/png", buffer: Buffer.from(picture, "base64") });
  await window.getByRole("button", { name: "Save" }).click();
  const shown = cover.locator("img").first(); // without a picture there are several, of its cards
  await expect(shown).toHaveAttribute("src", /^\/media\/own-sets\/[0-9a-f]{24}\.jpg$/);
  // The height of the file: what the picture itself says is smaller on a sharp screen, where it is not blown up.
  await expect.poll(() => shown.evaluate(async (image: HTMLImageElement) => {
    if (!image.complete) return "still loading"; // Chromium has no currentSrc until then
    const file = Object.assign(new Image(), { src: image.currentSrc });
    await file.decode();
    return image.naturalHeight && [file.naturalHeight, Math.round(400 / image.naturalHeight * 10) / 10];
  })).toEqual([400, await page.evaluate(() => devicePixelRatio > 1) ? 1.6 : 1]);
  await expectNoSidewaysScroll(page);
  await undoOf(page, `${nameOf(other)} has a new picture`);
  await expect(page.locator(`.sets-hero img[src*="own-sets"]`)).toHaveCount(0);
});

test("a set is checked for updates: what is new is shown first, then added", async ({ page }) => {
  const { code } = await start(page); // the other set has another name for a moment, in the test above
  const cards = [{ set_code: `${code}-EN998`, name: "Harbor Owl", set_rarity: "Common", is_new_card: true, is_known: false }, { set_code: `${code}-EN001`, name: "Known", set_rarity: "Common", is_new_card: false, is_known: true }];
  let asked: unknown;
  let sent: unknown;
  await page.route("**/api/v1/db/import/set/preview", (route) => {
    asked = route.request().postDataJSON();
    return route.fulfill({ json: { name: "Another Name", code, date: null, cards } });
  });
  await page.route("**/api/v1/db/import/set", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ json: { success: true, message: "", undo_id: null } });
  });
  await page.goto(`/sets/${code}?q=none`);
  const window = await task(page, "Check this set for updates");
  await expect(window).toContainText("1 printing to add");
  await expect(window.getByRole("list", { name: "New printings" }).getByRole("listitem")).toHaveCount(1);
  await expectAccessible(page, "[role=dialog]");
  await window.getByRole("button", { name: "Add 1 printing" }).click();
  await expect(page.locator(".toast").filter({ hasText: `1 printing added to ${nameOf(code)}` })).toBeVisible();
  const url = `https://yugipedia.com/wiki/${nameOf(code).replaceAll(" ", "_")}`;
  expect([asked, sent]).toEqual([{ url }, { url, set_name: nameOf(code) }]);
  await page.getByRole("button", { name: "More for this set" }).click();
  await page.getByRole("menuitem", { name: "Add a printing" }).click();
  await expect(page.getByRole("region", { name: "Edit" })).toContainText("Add a printing");
});

test("by card, only copies from this set count, and the others are named", async ({ page }) => {
  const { other } = await start(page);
  await page.goto(`/sets/${other}`);
  await page.getByRole("radio", { name: "By card" }).click({ force: true });
  await expect(page).toHaveURL(/by=card/);
  await expect(page.locator(".sets-hero")).toContainText("1 more owned from other sets");
  await expect(chip(page, "Owned 0")).toBeVisible();
});

test("prices whose version just ended are loaded again without a word, and nothing moves", async ({ page }) => {
  const { other } = await start(page);
  const [asked, answer] = [later(), later()];
  let manifests = 0;
  await page.goto("about:blank"); // or the page before asks once more, and that would be counted
  await page.route("**/api/v1/app/manifest", async (route) => {
    if (++manifests > 1) {
      asked.resolve();
      await answer.promise;
      return route.continue();
    }
    const now = await route.fetch();
    const manifest = (await now.json()) as { prices: object };
    // The first one names prices that the server no longer has.
    return route.fulfill({ response: now, json: { ...manifest, prices: { ...manifest.prices, version: "0".repeat(16) } } });
  });
  // Another test may change the catalog just now. Then its version has ended too, and the page would need the answer that is held back.
  await page.route("**/api/v1/app/catalog/*/*", async (route) => {
    const response = await route.fetch();
    if (response.status() !== 404) return route.fulfill({ response });
    const { catalog } = (await (await page.request.get("/api/v1/app/manifest")).json()) as { catalog: { version: string } };
    return route.fulfill({ response: await route.fetch({ url: route.request().url().replace(/catalog\/[^/]+/, `catalog/${catalog.version}`) }) });
  });
  await page.goto(`/sets/${other}`);
  await asked.promise;
  const choice = page.getByRole("group", { name: "Show" });
  await expect(choice).toBeVisible();
  const before = await choice.boundingBox();
  await expect(page.getByText("The prices could not be loaded")).toHaveCount(0);
  answer.resolve();
  await expect(wall(page).filter({ hasText: "€" }).first()).toBeVisible();
  expect(await choice.boundingBox()).toEqual(before);
});

test("the plus on a missing card leads to adding exactly this printing", async ({ page }) => {
  const { second, other } = await start(page);
  await page.goto(`/sets/${other}`);
  await wall(page).filter({ hasText: second.set_code }).getByRole("link", { name: /^Add / }).click();
  const form = page.getByRole("dialog", { name: "Add copy" });
  // GitHub's WebKit stands still for many seconds while it draws a whole set, also before it goes to the next page.
  await expect(form).toBeVisible({ timeout: 45_000 });
  await expect(form.getByLabel("Printing").locator("option:checked")).toContainText(`${second.set_code}, ${second.rarity}`);
  await expect(form.getByLabel("Collection")).toBeVisible();
  await form.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByText(/^1 copy added/).first()).toBeVisible();
  await page.goBack();
  await expect(chip(page, "Owned 1")).toBeVisible();
});

test("all collections count together, and all cards of a set can be added by hand", async ({ page }) => {
  const { second, other, file } = await start(page);
  await makeCollection(page, "More", [{ card_id: CARD, ...second }]);
  await ownPreferences(page, { collection: file, owned_from: "all" });
  await page.goto(`/sets/${other}`);
  await expect(wall(page).filter({ hasText: second.set_code })).toContainText(/cop(y|ies)/);
  await page.getByRole("link", { name: "Add cards" }).click();
  await expect(page).toHaveURL(new RegExp(`/add\\?sets=${other}`));
});

test("an unknown set says so", async ({ page }) => {
  await openSignedIn(page, "/sets/NONE");
  await expect(page.getByRole("heading", { name: "This set is not in the catalog" })).toBeVisible();
});

test("a failed load can be tried again", async ({ page }) => {
  await start(page);
  await page.route("**/api/v1/app/catalog/*/printings", (route) => route.fulfill({ status: 500, json: { detail: "x", code: "internal_error" } }));
  await page.goto("/sets");
  await expect(page.getByRole("heading", { name: "The sets could not be loaded" })).toBeVisible({ timeout: 20_000 });
  await page.unroute("**/api/v1/app/catalog/*/printings");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(tiles(page)).toHaveCount(16);
});

test("the mouse resting on a card of a set shows it large, with what the owner has of it", async ({ page }) => {
  test.skip(isPhone(page), "a mouse");
  const { code } = await start(page);
  await page.goto(`/sets/${code}`);
  await wall(page).first().hover();
  await expect(page.locator(".card-summary-picture img")).toHaveAttribute("src", /\/media\/cards\/\d+\?size=large/);
  await expect(page.locator(".card-summary")).toContainText(/You (own|have no copy)/);
  await page.mouse.move(2, 2);
  await expect(page.locator(".card-summary")).toHaveCount(0);
});

test("a set without a picture shows its rarest cards, and the import by link is one press away", async ({ page }) => {
  await start(page);
  await page.route("**/media/sets/**", (route) => route.fulfill({ status: 404 }));
  await page.goto("/sets");
  const fan = tiles(page).first().locator(".sets-fan img");
  await expect.poll(() => fan.count()).toBeGreaterThan(1);
  await expect(tiles(page).first().locator(".sets-plain")).toContainText("DS");
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/sets-fan-${test.info().project.name}.png` });
  await page.getByRole("link", { name: "Import from a link" }).click();
  const byLink = page.getByRole("dialog", { name: "Add by link" });
  await expect(byLink.getByRole("radio", { name: "Set", exact: true })).toBeChecked();
  await byLink.getByRole("button", { name: "Cancel" }).click();
  await expect(byLink).toBeHidden();
});

for (const place of ["wall", "page"] as const) {
  test(`a picture that came too late shows without a reload: ${place}`, async ({ page }) => {
    const { code } = await start(page);
    // The clock stands still and only moves by `later`, so a slow computer does not bring the next question forward.
    await page.clock.install({ time: new Date("2026-01-01T10:00:00") });
    await page.clock.pauseAt(new Date("2026-01-01T10:01:00"));
    let here = false, asked = 0;
    await page.route(`**/media/sets/${code}*`, (route) => {
      asked += 1;
      return here
        ? route.fulfill({ contentType: "image/svg+xml", body: "<svg xmlns='http://www.w3.org/2000/svg' width='300' height='400'/>" })
        : route.fulfill({ status: 404, body: "" });
    });
    await page.goto(place === "wall" ? "/sets" : `/sets/${code}`);
    const cover = place === "wall" ? tile(page, nameOf(code)) : page.getByRole("main");
    await expect(async () => {
      await page.clock.runFor(20); // what the page does with a short delay
      await expect(cover.locator(".sets-plain")).toBeVisible({ timeout: 500 });
    }).toPass();
    // Two pictures of the page can be this one. With the clock standing still no other question can come.
    const settled = async () => {
      for (let last = -1; last !== asked;) {
        last = asked;
        await page.waitForTimeout(500);
      }
      return asked;
    };
    const before = await settled();
    await page.clock.runFor(1500);
    expect(asked).toBe(before);
    here = place === "wall"; // there after 2 seconds, or only at the next question
    await page.clock.runFor(1000);
    await expect.poll(() => asked).toBeGreaterThan(before);
    if (place === "page") {
      const second = await settled();
      await page.clock.runFor(4000);
      expect(asked).toBe(second);
      await expect(cover.locator(".sets-plain")).toBeVisible();
      here = true;
      await page.clock.runFor(2000);
    }
    await expect(cover.locator(".sets-cover > img")).toBeVisible();
  });
}

/** The names stand in the catalog, the prices come with an answer of their own. */
async function withSealed(page: Page, code: string, products: { id: string; name: string; type: string }[]): Promise<void> {
  await page.route("**/api/v1/app/catalog/*/printings", async (route) => {
    const response = await route.fetch();
    if (!response.ok()) return route.fulfill({ response });
    const catalog = (await response.json()) as { sets: { code: string }[] };
    const listed = products.map(({ id, name, type }) => ({ id, name, type }));
    return route.fulfill({ response, json: { ...catalog, sets: catalog.sets.map((one) => (one.code === code ? { ...one, products: listed } : one)) } });
  });
}

/** What the server says about the sealed products of a set. All invented. */
const TODAY = new Date().toISOString().slice(0, 10);
const sealedOf = (more: number) => [
  { id: "cm-901", name: "Demo Set Booster Box", type: "booster_box", price: { amount: "74.50", currency: "EUR", state: "normal", date: TODAY }, url: "https://example.test/901", own: [{ id: "sp-901", name: "My English box", copies: 2, picture: null }, { id: "sp-903", name: "My German box", copies: 1, picture: null }, { id: "sp-904", name: "Long gone", copies: 0, picture: null }] },
  { id: "cm-902", name: "Demo Set Booster Box (18 Booster, another edition with a long name)", type: "booster_box", price: { amount: null, currency: "EUR", state: "none", date: null }, url: "https://example.test/902", own: [] },
  { id: "cm-903", name: "Demo Set Booster", type: "booster_pack", price: { amount: "3.10", currency: "EUR", state: "offer_only", date: "2026-12-03" }, url: "https://example.test/903", own: [] },
  ...Array.from({ length: more }, (_, i) => ({ id: `cm-91${i}`, name: `Demo Set Tin ${i + 1}`, type: "tin", price: { amount: "20.00", currency: "EUR", state: "normal", date: "2026-12-03" }, url: `https://example.test/91${i}`, own: [] })),
];

test("the sealed products of a set stand above its cards, and a press shows how a price went", async ({ page }) => {
  const { code } = await start(page);
  const asked: string[] = [];
  let names: string | null = null;
  await withSealed(page, code, sealedOf(2));
  await page.route(`**/api/v1/db/sets/${code}/products?**`, (route) => {
    names = new URL(route.request().url()).searchParams.get("name");
    return route.fulfill({ json: { ready: true, products: sealedOf(2) } });
  });
  await page.route("**/api/v1/prices/history?**", (route) => {
    asked.push(new URL(route.request().url()).searchParams.get("item")!);
    const points = [70, 72, 74.5].map((value, i) => ({ date: `2026-12-0${i + 1}`, value, low: null, high: null, confidence: "high" }));
    return route.fulfill({ json: { series: [{ id: "combined", item_ref: "sealed:cm-902", source: "combined", currency: "EUR", kind: "combined", starts_on: null, link_confirmed: true, points }], events: [], revision: "1", rule_version: "1" } });
  });
  await page.goto(`/sets/${code}`);
  const list = page.getByRole("list", { name: "Sealed products" });
  const rows = list.locator(".row");
  await expect(rows).toHaveCount(3);
  expect(names).toBe(nameOf(code)); // several sets can share a code
  await expect(rows.nth(0)).toContainText("€74.50");
  await expect(rows.first().locator("small")).toHaveCount(0); // the price is of today
  await expect(rows.nth(2).locator("small")).toHaveText(/\b3\b/); // 3 December: an old price says so
  await expect(rows.nth(1)).toContainText("No price");
  await expect(rows.nth(1)).not.toContainText("€");
  await page.getByRole("button", { name: "All 5 products" }).click();
  await expect(rows).toHaveCount(5);
  await expect(wall(page).first()).toBeVisible();
  expect(asked).toEqual([]); // no price history before somebody wants to see it

  const second = list.getByRole("button", { name: /another edition/ });
  await second.focus();
  await page.keyboard.press("Enter");
  await expect(second).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("heading", { name: "Price history" })).toBeVisible();
  expect(asked).toEqual(["sealed:cm-902"]);
  await expect(list.getByRole("link", { name: "Cardmarket" })).toHaveAttribute("href", "https://example.test/902");
  await expect(list.getByRole("link", { name: "Your copies" })).toHaveCount(0);
  await expectNoSidewaysScroll(page);
  await expectAccessible(page);
  await list.getByRole("button", { name: /^Demo Set Booster Box/ }).first().click();
  await expect(list.getByRole("link", { name: "My English box" })).toHaveAttribute("href", "/sealed?product=sp-901");
  await expect(list.getByRole("link", { name: "My German box" })).toHaveAttribute("href", "/sealed?product=sp-903");
  await expect(list.getByRole("link", { name: "Long gone" })).toHaveCount(0);
  await expect(second).toHaveAttribute("aria-expanded", "false");
});

test("the cards of a set do not wait for the prices of its sealed products, and nothing jumps when they come", async ({ page }) => {
  const { code } = await start(page);
  const answer = later();
  await withSealed(page, code, sealedOf(2));
  await page.route(`**/api/v1/db/sets/${code}/products?**`, async (route) => {
    await answer.promise;
    return route.fulfill({ json: { ready: true, products: sealedOf(2) } });
  });
  await page.goto(`/sets/${code}`);
  const rows = page.getByRole("list", { name: "Sealed products" }).locator(".row");
  await expect(wall(page).first()).toBeVisible();
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText("Loading price");
  const places = async () => Promise.all([page.getByRole("group", { name: "Show" }), wall(page).first(), rows.nth(1), rows.nth(2)].map((one) => one.boundingBox()));
  const before = await places();
  answer.resolve();
  await expect(rows.first()).toContainText("€74.50");
  await expect(rows.nth(2)).toContainText("€3.10");
  expect(await places()).toEqual(before);
});

test("a set without known sealed products asks for none, and a failed answer says so in its place", async ({ page }) => {
  const { code } = await start(page);
  let [asked, fails] = [0, true];
  await page.route(`**/api/v1/db/sets/${code}/products?**`, (route) => {
    asked++;
    return fails ? route.fulfill({ status: 500, json: { detail: "x", code: "internal_error" } }) : route.fulfill({ json: { ready: true, products: sealedOf(0) } });
  });
  await page.goto(`/sets/${code}`); // the server of the tests knows no products
  await expect(wall(page).first()).toBeVisible();
  await expect(page.getByRole("list", { name: "Sealed products" })).toHaveCount(0);
  expect(asked).toBe(0);
  await withSealed(page, code, sealedOf(0));
  await page.reload();
  const list = page.getByRole("list", { name: "Sealed products" });
  await expect(list.locator(".row").first()).toContainText("Not loaded");
  await expect(wall(page).first()).toBeVisible();
  await list.getByRole("button", { name: /^Demo Set Booster Box/ }).first().click();
  fails = false;
  await list.getByRole("button", { name: "Try again" }).click();
  await expect(list.locator(".row").first()).toContainText("€74.50");
  await expect(list).not.toContainText("could not be loaded.");
});

const spread = (one: number[]) => Math.max(...one) - Math.min(...one);
const light = ([red, green, blue]: number[]) => red! * .3 + green! * .59 + blue! * .11;

test("a card that is not owned is grey and half as bright, without a filter that makes every frame slow", async ({ page }) => {
  const { code } = await start(page);
  await page.goto(`/sets/${code}`);
  await page.locator(".tile--missing .art:has(img)").first().evaluate((element) => element.setAttribute("data-looked-at", ""));
  const art = page.locator("[data-looked-at]");
  await art.scrollIntoViewIfNeeded();
  await expect.poll(() => art.locator("img").evaluate((image: HTMLImageElement) => image.complete && image.naturalWidth > 0)).toBe(true);
  await page.mouse.move(2, 2);
  /** The mean colour of the middle of the picture, as the screen shows it. */
  const colour = async () => {
    const box = (await art.boundingBox())!;
    const shot = (await page.screenshot({ clip: { x: box.x + box.width * .3, y: box.y + box.height * .3, width: box.width * .4, height: box.height * .3 }, animations: "disabled" })).toString("base64");
    return page.evaluate(async (data) => {
      const image = new Image();
      image.src = `data:image/png;base64,${data}`;
      await image.decode();
      const canvas = Object.assign(document.createElement("canvas"), { width: image.width, height: image.height }).getContext("2d")!;
      canvas.drawImage(image, 0, 0);
      const all = canvas.getImageData(0, 0, image.width, image.height).data;
      return [0, 1, 2].map((part) => all.reduce((sum, value, at) => (at % 4 === part ? sum + value : sum), 0) / (all.length / 4));
    }, shot);
  };
  const grey = await colour();
  await art.evaluate((element) => element.closest(".tile")!.classList.remove("tile--missing"));
  const owned = await colour();
  expect(spread(owned)).toBeGreaterThan(8); // it has a colour to lose
  expect(spread(grey)).toBeLessThan(3);
  expect(light(grey) / light(owned)).toBeCloseTo(.5, 1);
  await art.evaluate((element) => element.closest(".tile")!.classList.add("tile--missing"));
  expect(await art.evaluate((element) => [element, ...element.querySelectorAll("*")].map((one) => getComputedStyle(one).filter))).not.toContainEqual(expect.stringContaining("("));
});
