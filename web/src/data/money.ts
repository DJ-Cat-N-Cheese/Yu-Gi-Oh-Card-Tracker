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
  /** What the copies would be worth for which only the price of the card is known, not of their printing. Not in `amount`. */
  general: number;
  copiesGeneral: number;
}

/** Adds up what copies are worth. The only place that decides which prices count. */
export class ValueSum {
  private cents = 0;
  private uncertain = 0;
  private general = 0;
  private copiesGeneral = 0;
  private copiesWithoutPrice = 0;

  /** `cents` is below 0 without a price. */
  add(cents: number, state: PriceState, copies: number): void {
    if (cents < 0) this.copiesWithoutPrice += copies;
    else if (state === "card") {
      // The price of the card belongs to its cheapest printing: shown, but never part of a sum.
      this.general += cents * copies;
      this.copiesGeneral += copies;
    } else {
      this.cents += cents * copies;
      if (isUncertain(state)) this.uncertain += cents * copies;
    }
  }

  get value(): TotalValue {
    const { cents, uncertain, general, copiesGeneral, copiesWithoutPrice } = this;
    return { amount: cents / 100, currency: "EUR", uncertain: uncertain / 100, copiesWithoutPrice, general: general / 100, copiesGeneral };
  }
}

/** So little is known about these prices that a sum says how much of it they are. */
export const isUncertain = (state: string): boolean => state === "low" || state === "offer_only";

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
/** From when the prices of a sum are: `Prices from 22 December 2026`, or from the oldest to the newest. */
export function pricesWords(oldest: string | null | undefined, newest: string | null | undefined): string | null {
  if (!oldest || !newest) return null;
  return oldest.slice(0, 10) === newest.slice(0, 10) ? `Prices from ${longDate(newest)}` : `Prices from ${longDate(oldest)} to ${longDate(newest)}`;
}
/** `22 Dec` */
export const shortDate = (day: string): string => shortDay.format(new Date(`${day.slice(0, 10)}T00:00:00Z`));
