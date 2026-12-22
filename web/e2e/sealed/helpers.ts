import type { Page } from "@playwright/test";

import { change } from "../app/helpers";
import { expect } from "../scan/session";

/** The open window. The messages at the edge have the role "dialog" too, from the library. */
export const dialog = (page: Page) => page.locator("[role=dialog]:not([role=region] [role=dialog])");

const WEB = { "X-OpenYuGi-Client": "web" };
async function ask<Answer>(page: Page, path: string, method = "GET", data?: unknown): Promise<Answer> {
  const answer = await page.request.fetch(`/api/v1${path}`, { method, headers: WEB, ...(data !== undefined && { data }) });
  expect(answer.ok(), await answer.text()).toBe(true);
  return (await answer.json()) as Answer;
}

interface Lots { products: { product: { id: string }; stock: { sealed: number; sold: number; gone: number; lots: { transaction_id: string; origin: string }[] } }[] }
export interface OpeningNow { id: string; name: string; status: string; packs: { done: number; current: number | null; unopened: number }; cards: { recorded: number; not_recorded: number }; cost: { total: string | null } }

export const openingsNow = async (page: Page): Promise<OpeningNow[]> => (await ask<{ openings: OpeningNow[] }>(page, "/openings?status=all")).openings;
export const productsNow = async (page: Page): Promise<Lots["products"]> => (await ask<Lots>(page, "/sealed/products")).products;

/** There is one list of sealed products in an installation. The lock of the scan tests keeps it to one test at a time. */
export async function noSealed(page: Page): Promise<void> {
  type Entry = { id: string; lines: { id: string }[] };
  const entries = async (type: string) => (await ask<{ transactions: Entry[] }>(page, `/ledger/transactions?type=${type}&limit=500`)).transactions;
  // Packs that left at the end stand in the way of the opening they are from; so does what did not arrive of an imported order with sealed products.
  const ordered = (await entries("buy")).filter((one) => JSON.stringify(one).includes('"sealed"')).flatMap(({ lines }) => lines.map(({ id }) => id));
  for (const type of ["sell", "adjust"]) {
    const left = (await entries(type)).map((one) => ({ id: one.id, text: JSON.stringify(one) }))
      .filter(({ text }) => (text.includes('"sealed"') && (type === "sell" || /"(given_away|lost)"/.test(text))) || ordered.some((lot) => text.includes(lot)));
    for (const { id } of left) await change(page, "DELETE", `/ledger/transactions/${id}`, undefined);
  }
  for (const { id } of await openingsNow(page)) await change(page, "DELETE", `/openings/${id}`, undefined);
  const products = await productsNow(page);
  const bought = products.flatMap(({ stock }) => stock.lots.filter(({ origin }) => origin === "buy" || origin === "adjust").map((lot) => lot.transaction_id));
  for (const id of new Set(bought)) await change(page, "DELETE", `/ledger/transactions/${id}`, undefined);
  for (const { product: { id } } of products) await change(page, "DELETE", `/sealed/products/${id}`, undefined);
}

type More = Record<string, unknown> & { copies?: number; total?: string | null };
/** Cards 12, 28, 44 and 60 of `demo.py` are from DS22, so they can come out of it. 2 packs of 2 cards. */
export async function product(page: Page, name: string, { copies = 1, total = "10.00", ...more }: More = {}): Promise<string> {
  const { product: { product: { id } } } = await ask<{ product: { product: { id: string } } }>(page, "/sealed/products", "POST", {
    name, type: "booster_box", set_codes: ["DS22"], packs_per_box: 2, cards_per_pack: 2, fixed_count: 0, ...more,
  });
  if (copies > 0) await change(page, "POST", `/sealed/products/${id}/stock`, { quantity: copies, date: "2026-12-01", total, language: "EN" });
  return id;
}

/** One copy is open, and cards are scanned into it. */
export async function opened(page: Page, name: string, more: More = {}): Promise<string> {
  const id = await product(page, name, more);
  const { opening } = await ask<{ opening: { id: string } }>(page, "/openings", "POST", { product_id: id });
  await change(page, "PUT", "/openings/scan-target", { opening_id: opening.id });
  return opening.id;
}
