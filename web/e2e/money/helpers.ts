import { expect, type Locator, type Page } from "@playwright/test";

import type { components } from "../../src/api/schema";
import { signIn } from "../app/helpers";

declare const process: { pid: number }; // no Node types are installed

type Schemas = components["schemas"];
type Record = Partial<Omit<Schemas["RecordInput"], "lines">> & { type: Schemas["RecordInput"]["type"]; lines: Partial<Schemas["LineInput"]>[] };

let made = 0;
/** All tests share one server and one ledger, so every test names its own seller. */
export const ownName = (name: string): string => `${name} ${process.pid}-${made++}-${Date.now() % 100_000}`;

export async function send<T>(page: Page, method: string, path: string, data?: unknown): Promise<T> {
  // Signing in again ends the session of an open page, and what it is just asking for is then refused.
  const { signed_in: isSignedIn } = await (await page.request.get("/api/v1/session")).json() as Schemas["SessionState"];
  if (!isSignedIn) await signIn(page);
  const answer = await page.request.fetch(`/api/v1${path}`, { method, ...(data !== undefined && { data }), headers: { "X-OpenYuGi-Client": "web" } });
  expect(answer.ok(), `${method} ${path}: ${answer.ok() ? "" : await answer.text()}`).toBe(true);
  return (answer.status() === 204 ? undefined : await answer.json()) as T;
}

/** Card `number` of the demo catalog. */
export const card = (number: number): Schemas["ItemRef"] => ({ kind: "card", key: `${1000 + number}/v${number}-0`, game: "yugioh", label: "" });
export const line = (number: number, quantity: number, amount: string | null, more: Partial<Schemas["LineInput"]> = {}) => ({ item: card(number), quantity, amount, ...more });

export async function record(page: Page, entry: Record): Promise<string> {
  const { transaction } = await send<Schemas["TransactionChange"]>(page, "POST", "/ledger/transactions", { date: "2026-11-01", platform: "Cardmarket", ...entry });
  return transaction.id;
}
export const entryOf = (page: Page, id: string) => send<Schemas["EntryDetail"]>(page, "GET", `/money/entries/${id}`);
export const entriesOf = (page: Page, q: string) => send<Schemas["EntriesOut"]>(page, "GET", `/money/entries?q=${encodeURIComponent(q)}`);

export async function product(page: Page, name: string): Promise<string> {
  const answer = await send<Schemas["ProductChange"]>(page, "POST", "/sealed/products", { name, type: "booster_box", set_codes: ["DS10"], packs_per_box: 2, cards_per_pack: 1, fixed_count: 0 });
  return answer.product.product.id;
}

export const message = (page: Page) => page.getByRole("region", { name: "Messages" });
export const list = (page: Page) => page.getByRole("list", { name: "Purchases and sales" });
/** The row of an entry opens it in its place. */
export const row = (page: Page, name: string | RegExp) => list(page).getByRole("button", { name });

/** The kind of an entry, with a forced click: that goes where the radio is at that moment, and in WebKit the window may
 *  still be opening, so the finite animations are waited for first (as in sealed.spec.ts). */
export async function chooseKind(window: Locator, name: string): Promise<void> {
  await window.page().evaluate(() => Promise.all(document.getAnimations().filter((one) => one.effect?.getComputedTiming().endTime !== Infinity).map((one) => one.finished.catch(() => undefined))));
  await window.getByRole("radio", { name, exact: true }).check({ force: true });
}
