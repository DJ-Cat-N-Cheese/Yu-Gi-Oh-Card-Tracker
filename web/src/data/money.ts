import type { components } from "../api/schema";

export type PriceState = components["schemas"]["CatalogPrices"]["states"][number];

/** A price as the whole app shows it. `amount` is in the main unit (euro, not cent); null means there is none. */
export interface PriceValue {
  amount: number | null;
  currency: string;
  state: PriceState;
  /** Day of the price, `2026-12-22`. */
  date?: string | null;
  /** The lowest of several different prices. */
  from?: boolean;
}

/** What copies are worth together. Both limits belong to the number, so they travel with it. */
export interface TotalValue {
  /** In the main unit, over the copies with a price. */
  amount: number;
  currency: string;
  /** The part of `amount` that comes from uncertain prices and from single offers. */
  uncertain: number;
  /** Copies without any price. They are not in `amount`. */
  copiesWithoutPrice: number;
}

export const NO_PRICE: PriceValue = { amount: null, currency: "EUR", state: "none" };

const formats = new Map<string, Intl.NumberFormat>();

/** `€12,345.00`; a loss as `−€3.10`. */
export function money(amount: number, currency = "EUR"): string {
  let format = formats.get(currency);
  if (!format) {
    format = new Intl.NumberFormat("en-US", { style: "currency", currency });
    formats.set(currency, format);
  }
  const text = format.format(Math.abs(amount));
  return amount < 0 && /[1-9]/.test(text) ? `−${text}` : text;
}

/** `+4.2 %` */
export function percent(value: number): string {
  const text = Math.abs(value).toFixed(1);
  return `${Number(text) === 0 ? "" : value < 0 ? "−" : "+"}${text} %`;
}

const DAY_MS = 86_400_000;

/** The number of a day, for counting. */
export function dayNumber(day: string): number {
  return Math.round(Date.parse(`${day.slice(0, 10)}T00:00:00Z`) / DAY_MS);
}

export function dayOf(number: number): string {
  return new Date(number * DAY_MS).toISOString().slice(0, 10);
}

export function today(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

const longDay = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const shortDay = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

/** `22 December 2026` */
export const longDate = (day: string): string => longDay.format(new Date(`${day.slice(0, 10)}T00:00:00Z`));
/** `22 Dec` */
export const shortDate = (day: string): string => shortDay.format(new Date(`${day.slice(0, 10)}T00:00:00Z`));
