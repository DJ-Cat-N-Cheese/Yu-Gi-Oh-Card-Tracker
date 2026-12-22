import type { Page } from "@playwright/test";

import { makeCollection, ownPreferences, type TestCopy } from "../app/helpers";

const HEADERS = { "X-OpenYuGi-Client": "web" };

/** An invented order. Two rarities of one card, a line nobody can match, a sealed product and sleeves. */
export const order = (reference: string) => `Order #${reference}
Seller: Fictional Cards
Paid on: 03.11.2026
Yugioh Singles:
2 Crimson Dragon 3 003 EN NM DS13 UR First Edition 3,00 EUR
1 Hollow Dragon 4 004 EN EX DS14 small dent 0,10 EUR
1 Unknown Thing 999 EN NM XYZ C 1,00 EUR
Yugioh Boosters:
3 Demo Set ${reference} Booster Box EN DS13 sealed 50,00 EUR
Sleeves:
1 50 Test Sleeves EN TSLV new 2,00 EUR
Article Value: 159,10 EUR
Shipping: 4,90 EUR
Total: 164,00 EUR
`;

/** A table with columns the server knows. The price of Emerald Dragon can be read in two ways. */
export const TABLE = `Name;Set code;Rarity;Quantity;Language;Condition;Price;Storage
Crimson Dragon 3;DS13-EN003;Ultra Rare;2;English;Near Mint;3,50;Blue Binder
Emerald Dragon 5;DS15-EN005;Starlight Rare;1;English;Near Mint;1.500;Blue Binder
Hollow Dragon 4;DS14-EN004;;1;English;Good;0,20;
Nobody Knows This 1;ZZ99-EN001;Common;1;English;Near Mint;;
`;

export async function ownFile(page: Page, name: string, copies: TestCopy[] = [], storages: string[] = []): Promise<string> {
  const file = await makeCollection(page, name, copies, storages);
  await ownPreferences(page, { collection: file });
  return file;
}

/** An import that was read already, for the collection. Returns its number. */
export async function makeImport(page: Page, file: string | null, text: string, options: Record<string, unknown> = {}, filename = ""): Promise<string> {
  const answer = await page.request.post("/api/v1/imports", { data: { text, filename }, headers: HEADERS });
  if (!answer.ok()) throw new Error(await answer.text());
  const { id } = (await answer.json()) as { id: string };
  const changed = await page.request.patch(`/api/v1/imports/${id}`, { data: { options: { collection: file, ...options } }, headers: HEADERS });
  if (!changed.ok()) throw new Error(await changed.text());
  return id;
}

export interface Seen {
  revision: number;
  state: string;
  block_reason: string | null;
  counts: Record<string, number>;
  saves: Record<string, number>;
  options: Record<string, unknown>;
  operation_id: string | null;
}
export const draftOf = async (page: Page, id: string): Promise<Seen> => (await (await page.request.get(`/api/v1/imports/${id}`)).json()) as Seen;
export const rowsOf = async (page: Page, id: string): Promise<Record<string, unknown>[]> => ((await (await page.request.get(`/api/v1/imports/${id}/rows`)).json()) as { rows: Record<string, unknown>[] }).rows;
