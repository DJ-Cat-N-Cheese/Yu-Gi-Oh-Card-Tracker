/*
 * What somebody typed, read the way people write it. An answer that is not certain is a question with its choices,
 * never a guess; see `ui/ReadField.tsx` for the fields.
 */

import { longDate, today } from "./money";

export interface Choice {
  /** Stands on the button. */
  label: string;
  /** Goes into the field, and is certain there. */
  text: string;
}

export type Reading<Value> =
  | { is: "empty" }
  /** Not finished: more letters can make it right. */
  | { is: "open" }
  | { is: "wrong"; why?: string }
  | { is: "ask"; question?: string; choices: Choice[] }
  /** `text` is how it stands in the field after it is left, `words` how it is repeated below. */
  | { is: "read"; value: Value; text: string; words: string };

const euro = (cents: number, currency: string) => `${currency}${(cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2 })}`;
const plain = (cents: number) => (cents / 100).toFixed(2);

/** An amount in cents. The last of two different signs is the decimal sign; `1.000` can be both and is asked. */
export function amountIn(typed: string, currency = "€"): Reading<number> {
  const text = typed.replaceAll(currency, "").replaceAll(/[\s\u00a0\u202f'’]/g, "");
  if (text === "") return { is: typed.trim() === "" ? "empty" : "open" };
  if (/[$£¥€]|[A-Za-z]{3}$/.test(text) && /\d/.test(text)) return { is: "wrong", why: `Enter the amount in ${currency}, for example 12.50` };
  const read = (cents: number): Reading<number> => ({ is: "read", value: cents, text: plain(cents), words: euro(cents, currency) });
  const parts = text.match(/^(\d{1,9})(?:[.,](\d{1,2}))?$/);
  if (parts) return read(Number(parts[1]) * 100 + Number((parts[2] ?? "").padEnd(2, "0")));
  const thousands = text.match(/^([1-9]\d{0,2}(?:([.,])\d{3})(?:\2\d{3})?)(?:(?!\2)[.,](\d{1,2}))?$/);
  if (thousands) {
    const [, whole = "", sign = "", decimals] = thousands;
    const cents = Number(whole.replaceAll(sign, "")) * 100 + Number((decimals ?? "").padEnd(2, "0"));
    if (decimals === undefined && /^\d+[.,]000$/.test(whole)) {
      return { is: "ask", choices: [cents / 1000, cents].map((one) => ({ label: euro(one, currency), text: plain(one) })) };
    }
    return read(cents);
  }
  return /^(\d{1,9}[.,]|[1-9]\d{0,2}([.,]\d{3}){1,2}[.,]\d{0,2})$/.test(text) ? { is: "open" } : { is: "wrong" };
}

/** The amount in cents, or null if it is missing, wrong or not certain. */
export function readAmount(text: string): number | null {
  const reading = amountIn(text);
  return reading.is === "read" ? reading.value : null;
}

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const two = (number: number) => String(number).padStart(2, "0");
const yearOf = (year: string) => Number(year.length === 2 ? `20${year}` : year);

/** The day as `2026-12-22`, or undefined if there is no such day. */
function dayOf(year: number, month: number, day: number): string | undefined {
  const date = new Date(Date.UTC(year, month - 1, day));
  const exists = year >= 1900 && year <= 2999 && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
  return exists ? `${year}-${two(month)}-${two(day)}` : undefined;
}

interface DateOptions {
  /** Purchases and sales: a day that has not come yet is refused. */
  past?: boolean;
  now?: string;
}

/** A day. `22.12.` is the last one that has passed, and `03/04/2026` is asked. */
export function dateIn(typed: string, { past = false, now = today() }: DateOptions = {}): Reading<string> {
  const text = typed.trim().toLowerCase().replaceAll(/\s+/g, " ");
  if (text === "") return { is: "empty" };
  const read = (iso: string | undefined): Reading<string> => {
    if (!iso) return { is: "wrong", why: "There is no such day" };
    if (past && iso > now) return { is: "wrong", why: "This day has not come yet" };
    return { is: "read", value: iso, text: longDate(iso), words: longDate(iso) };
  };

  const iso = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (iso) return read(dayOf(Number(iso[1]), Number(iso[2]), Number(iso[3])));

  const dots = text.match(/^(\d{1,2})\. ?(\d{1,2})\. ?(\d{4}|\d{2})?$/);
  if (dots) {
    const [, day, month, year] = dots;
    if (year) return read(dayOf(yearOf(year), Number(month), Number(day)));
    const here = Number(now.slice(0, 4));
    // 29 February is up to eight years ago.
    const days = Array.from({ length: 9 }, (_, ago) => dayOf(here - ago, Number(month), Number(day)));
    return read(days.find((one) => one !== undefined && one <= now));
  }

  const named = text.match(/^(\d{1,2})\.? ([a-z]{3,9})\.? (\d{4}|\d{2})$/) ?? text.match(/^([a-z]{3,9})\.? (\d{1,2}),? (\d{4})$/);
  if (named) {
    const [day, name] = /^\d/.test(named[1]!) ? [named[1]!, named[2]!] : [named[2]!, named[1]!];
    const month = MONTHS.indexOf(name.slice(0, 3)) + 1;
    return month > 0 ? read(dayOf(yearOf(named[3]!), month, Number(day))) : { is: "wrong" };
  }

  const slashes = text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4}|\d{2})$/);
  if (slashes) {
    const [first, second, year] = [Number(slashes[1]), Number(slashes[2]), yearOf(slashes[3]!)];
    if (first > 12 || first === second) return read(dayOf(year, second, first));
    if (second > 12) return read(dayOf(year, first, second));
    const days = [dayOf(year, second, first), dayOf(year, first, second)].filter((day) => day !== undefined && !(past && day > now)) as string[];
    if (days.length === 1) return read(days[0]);
    if (days.length === 0) return read(dayOf(year, second, first));
    return { is: "ask", question: "Which day?", choices: days.map((day) => ({ label: longDate(day), text: longDate(day) })) };
  }

  const canStillBecomeOne = [
    /^([0-2]?\d|3[01])$/, /^(19|2\d)\d{0,2}$/, /^\d{4}-(\d{1,2}(-\d?)?)?$/,
    /^([0-2]?\d|3[01])\.( ?(0?\d|1[0-2]))?$/, /^([0-2]?\d|3[01])\. ?(0?\d|1[0-2])\. ?\d{0,3}$/,
    /^\d{1,2}\/(\d{1,2}(\/\d{0,3})?)?$/, /^\d{1,2}\.? [a-z]{0,9}\.?( \d{0,3})?$/,
  ].some((shape) => shape.test(text)) || (/^[a-z]+( \d{0,2}(,? ?\d{0,3})?)?$/.test(text) && MONTHS.some((name) => name.startsWith(text.slice(0, 3).trim())));
  return { is: canStillBecomeOne ? "open" : "wrong" };
}

/** The day as `2026-12-22`, or null if it is missing, wrong or not certain. */
export function readDate(text: string, options?: DateOptions): string | null {
  const reading = dateIn(text, options);
  return reading.is === "read" ? reading.value : null;
}
