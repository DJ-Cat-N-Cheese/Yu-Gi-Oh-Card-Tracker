import { expect } from "@playwright/test";

import { ownDecks } from "../decks/decks";
import { makeImport, order, TABLE } from "../import/draft";
import { ownName } from "../money/helpers";
import { test } from "../quiet";
import { change, makeCollection, ownPreferences } from "./helpers";
import { whatMoves } from "./standsStill";

const late = (kind: string) => /^\/collections($|\/merges|\/.*\/compact)|^\/imports\/|^\/decks\/|\/printings$/.test(kind);
/** On a slow line no button moves once it can be pressed. The pages of the scanner are in scan/standsStill.spec.ts. */
test("what comes late moves no button of a card, a deck, an import or two collections to merge", async ({ page }) => {
  test.setTimeout(240_000);
  const folder = await ownDecks(page, ["First", "Second"]);
  const copies = [1002, 1003, 1004].flatMap((card_id) => [
    { card_id, set_code: `DS${card_id - 990}-EN${card_id - 1000 < 10 ? "00" : "0"}${card_id - 1000}`, rarity: "Common", quantity: 3, storage_location: "Blue" },
    { card_id, set_code: `DS${card_id - 990}-EN${card_id - 1000 < 10 ? "00" : "0"}${card_id - 1000}`, rarity: "Common", quantity: 2, condition: "Good" },
  ]);
  const file = await makeCollection(page, "Main", copies, ["Blue"]);
  const others = [await makeCollection(page, "Other", copies.slice(1, 2)), await makeCollection(page, "Third", copies.slice(1, 2))];
  await ownPreferences(page, { collection: file });
  await page.route("**/api/v1/collections", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { collections: [file, ...others] } }) : route.fallback()));
  // All tests share one server: a folder that another one makes meanwhile would move the buttons beside it.
  await page.route("**/api/v1/decks/tree", async (route) => {
    const answer = await route.fetch();
    const folders = (await answer.json()) as { path: string }[];
    return route.fulfill({ response: answer, json: folders.filter(({ path }) => ["main", folder].includes(path)) }).catch(() => undefined); // the page may have gone on
  });
  const imports = [await makeImport(page, file, TABLE), await makeImport(page, file, order(ownName("Shop")))];
  for (const address of [
    "/cards/1002", "/collections/merge", ...imports.map((id) => `/import/${id}`),
    `/decks?in=${encodeURIComponent(folder)}`, `/decks/${encodeURIComponent(folder)}/First`,
  ]) {
    const { found, seen } = await whatMoves(page, address, undefined, late);
    expect(seen, address).toBeGreaterThan(5);
    expect.soft(found, address).toEqual([]);
  }
  for (const id of imports) await change(page, "DELETE", `/imports/${id}`, undefined); // Home would name them in other tests
});
