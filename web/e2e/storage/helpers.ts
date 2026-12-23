import { expect, type Page } from "@playwright/test";

import { change, ownCollection, signIn, type TestCopy } from "../app/helpers";

/** The first `count` cards of the demo catalog in their first printing; number 24 is "Azure Wizard 24". */
export async function demoCopies(page: Page, count: number): Promise<TestCopy[]> {
  await signIn(page);
  const { entries, rarities } = (await (await page.request.get("/api/v1/collections/Demo.json/compact")).json()) as { entries: { card_id: number[]; set_code: string[]; rarity: number[] }; rarities: string[] };
  return Array.from({ length: count }, (_, index) => {
    const at = entries.card_id.indexOf(1001 + index);
    return { card_id: 1001 + index, set_code: entries.set_code[at]!, rarity: rarities[entries.rarity[at]!]!, language: "EN", condition: "Near Mint", first_edition: false };
  });
}

export interface Placed {
  copy: TestCopy;
  storage: string | null;
  position?: string;
}

/** A collection with these storages, and copies that already have their place. */
export async function stored(page: Page, name: string, storages: Record<string, unknown>[], placed: Placed[] = []): Promise<string> {
  const file = await ownCollection(page, name);
  const path = `/collections/${encodeURIComponent(file)}`;
  for (const storage of storages) await change(page, "POST", `${path}/storage`, storage);
  if (placed.length > 0) await change(page, "POST", `${path}/batch`, { operations: placed.map(({ copy, storage }) => ({ op: "add", quantity: 1, not_in_catalog: true, ...copy, storage_location: storage })) });
  const compact = (await (await page.request.get(`/api/v1${path}/compact`)).json()) as { entries: { card_id: number[]; variant_id: string[]; set_code: string[] } };
  const moves = placed.filter(({ position }) => position).map(({ copy, storage, position }) => {
    const at = compact.entries.card_id.findIndex((id, stack) => id === copy.card_id && compact.entries.set_code[stack] === copy.set_code);
    const { language, condition, first_edition, quantity = 1 } = copy;
    return { op: "move", entry: { card_id: copy.card_id, variant_id: compact.entries.variant_id[at], language, condition, first_edition, storage_location: storage, storage_position: null }, to_storage: storage, to_position: position, quantity };
  });
  if (moves.length > 0) await change(page, "POST", `${path}/batch`, { operations: moves });
  return file;
}

/** Where every copy is now, as saved: `Azure Wizard 24: Blue P1-S2 x1`. */
export async function places(page: Page, file: string): Promise<string[]> {
  const { entries, names, storages } = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as {
    entries: { card_id: number[]; storage: (number | null)[]; position: (string | null)[]; quantity: number[] };
    names: Record<string, string>;
    storages: { name: string }[];
  };
  return entries.card_id.map((id, stack) => `${names[id]}: ${entries.storage[stack] === null ? "-" : storages[entries.storage[stack]!]!.name} ${entries.position[stack] ?? "-"} x${entries.quantity[stack]}`).toSorted();
}

/** Waits until a choice is saved; leaving the page before that would lose it. `choice`: as it is stored, `"storages.sort":"-name"`. */
export async function remembered(page: Page, choice: string): Promise<void> {
  await expect.poll(() => page.evaluate(() => fetch("/api/v1/preferences").then((answer) => answer.text())), choice).toContain(choice);
}
