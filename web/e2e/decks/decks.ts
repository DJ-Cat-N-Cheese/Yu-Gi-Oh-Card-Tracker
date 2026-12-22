import { expect, type Locator, type Page } from "@playwright/test";

import { change, openSignedIn, ownCollection, type TestCopy } from "../app/helpers";
import { test } from "../quiet";

declare const process: { pid: number; env: Record<string, string | undefined> }; // no Node types are installed

let made = 0;
/** 40 cards: 20 different ones, twice each. */
export const MAIN = Array.from({ length: 40 }, (_, at) => 1001 + (at % 20));
export const OWNED: TestCopy & { storage_position: string } = { card_id: 1002, set_code: "DS12-EN002", rarity: "Super Rare", quantity: 2, storage_location: "Oak Box", storage_position: "P2-S7" };

/** A folder with decks for this test alone; all tests share one server. */
export async function ownDecks(page: Page, decks: readonly string[], main: readonly number[] = MAIN): Promise<string> {
  const file = await ownCollection(page, "Decks");
  const path = `/collections/${encodeURIComponent(file)}`;
  await change(page, "POST", `${path}/storage`, { name: "Oak Box", type: "Binder", layout_type: "binder", pages: 6, rows: 3, cols: 3 });
  await change(page, "POST", `${path}/batch`, { operations: [{ op: "add", ...OWNED }] });
  const folder = `T${process.pid} ${test.info().project.name} ${made++}`;
  await change(page, "POST", "/deck-folders", { path: folder, color: "#5e86dc", description: "For the store" });
  for (const name of decks) await change(page, "POST", "/decks", { name, folder, main, extra: [], side: [1005] });
  return folder;
}

export async function openDeck(page: Page, name: string, main?: readonly number[], more = ""): Promise<string> {
  const folder = await ownDecks(page, [name], main);
  await openSignedIn(page, `/decks/${encodeURIComponent(folder)}/${encodeURIComponent(name)}${more}`);
  return folder;
}

export async function savedDeck(page: Page, folder: string, name: string): Promise<{ main: number[]; extra: number[]; side: number[] }> {
  const answer = await page.request.get(`/api/v1/decks/${encodeURIComponent(name)}.ydk?folder=${encodeURIComponent(folder)}`);
  const { main, extra, side } = (await answer.json()) as { main: number[]; extra: number[]; side: number[] };
  return { main, extra, side };
}

/** The label lies over the radio button, so the click is forced; then it does not wait until the page stands still. */
export async function choose(radio: Locator): Promise<void> {
  await expect(async () => {
    await radio.click({ force: true });
    await expect(radio).toBeChecked({ timeout: 500 });
  }).toPass();
}

/** For looking at the pages: SHOTS=folder npm run e2e */
export async function shot(page: Page, name: string, fullPage = false): Promise<void> {
  if (fullPage) await page.evaluate(() => window.scrollTo(0, 0));
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${test.info().project.name}.png`, fullPage });
}
