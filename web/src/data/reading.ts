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
/** How an amount in cents stands in a field. */
export const plain = (cents: number) => (cents / 100).toFixed(2);

const NAMES: Record<string, string> = { "€": "EUR|EURO|EUROS", $: "USD", "£": "GBP" };
const cents = (whole: string, decimals = "") => Number(whole.replaceAll(/\D/g, "")) * 100 + Number(decimals.padEnd(2, "0"));

/**
 * An amount in cents. The currency stands at the start or the end. The last of two different signs is the decimal
 * sign; a space or an apostrophe only stands before three digits. What can be read in two ways, such as `1.000`,
 * and what is only likely, such as `12€50`, is asked. `strict`, for figures of another program: `1.500` is asked too,
 * because there it is as often one and a half.
 */
export function amountIn(typed: string, currency = "€", strict = false): Reading<number> {
  const all = typed.trim().replaceAll(/[\s\u00a0\u202f]+/g, " ").replaceAll("’", "'");
  if (all === "") return { is: "empty" };
  const sign = `(?:${currency.replaceAll("$", "\\$$")}|${NAMES[currency] ?? currency})`;
  const read = (value: number): Reading<number> => ({ is: "read", value, text: plain(value), words: euro(value, currency) });
  const ask = (...values: number[]): Reading<number> => ({ is: "ask", question: values.length > 1 ? "Which amount?" : "Did you mean", choices: values.map((value) => ({ label: euro(value, currency), text: plain(value) })) });

  const between = all.match(new RegExp(`^(\\d{1,9}) ?${sign} ?(\\d{2})$`, "i"));
  if (between) return ask(cents(between[1]!, between[2]));
  const text = all.replace(new RegExp(`^${sign} ?`, "i"), "");
  const number = text === all ? all.replace(new RegExp(` ?${sign}$`, "i"), "") : text;
  if (number === "") return { is: "open" };
  if (/^([$£¥€]|[a-z]{3}\b)|([$£¥€]|[a-z]{3})$/i.test(number) && /\d/.test(number)) return { is: "wrong", why: `Enter the amount in ${currency}, for example 12.50` };

  const simple = number.match(/^(\d{1,9})(?:[.,](\d{1,2}|-{1,2}))?$/) ?? number.match(/^()[.,](\d{1,2})$/);
  if (simple) return read(cents(simple[1]!, simple[2]?.replaceAll("-", "")));
  const spaced = number.match(/^([1-9]\d{0,2}([ '])\d{3}(?:\2\d{3})?)(?:[.,](\d{1,2}))?$/);
  if (spaced) return read(cents(spaced[1]!, spaced[3]));
  const thousands = number.match(/^([1-9]\d{0,2}([.,])\d{3}(?:\2\d{3})?)(?:(?!\2)[.,](\d{1,2}))?$/);
  if (thousands) {
    const [, whole = "", , decimals] = thousands;
    const value = cents(whole, decimals);
    if (decimals !== undefined || !(strict || /^\d+[.,]000$/.test(whole))) return read(value);
    const small = value / 1000;
    return /^\d+[.,]\d{3}$/.test(whole) && Number.isInteger(small) ? ask(small, value) : strict && /^\d+[.,]\d{3}$/.test(whole) ? ask(value) : read(value);
  }
  const likely = number.match(/^(\d{1,9})[ '](\d{2})$/);
  if (likely) return ask(cents(likely[1]!, likely[2]), cents(likely[1]! + likely[2]!));
  const unfinished = new RegExp(`^(\\d{1,9}([.,]| ?${sign} ?\\d?|[ ']\\d?)?|[1-9]\\d{0,2}([.,]\\d{3}){1,2}[.,]\\d{0,2}|[1-9]\\d{0,2}([ ']\\d{3}){1,2}([.,]|[ ']\\d{0,2})|[.,])$`, "i");
  const partOfName = (NAMES[currency] ?? "").split("|").some((name) => name && new RegExp(`\\d ?(${[...name].map((_, at) => name.slice(0, at + 1)).join("|")})$`, "i").test(number));
  return unfinished.test(number) || partOfName ? { is: "open" } : { is: "wrong" };
}

/** In English and German, both spellings of March included. At least three letters say which one is meant. */
const MONTHS = [
  "january januar", "february februar", "march märz maerz", "april", "may mai", "june juni", "july juli", "august", "september", "october oktober", "november", "december dezember",
].map((names) => names.split(" "));
const monthOf = (name: string) => (name.length < 3 ? 0 : MONTHS.findIndex((names) => names.some((one) => one.startsWith(name))) + 1);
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

/** A day. `22.12` is the last one that has passed, and `03/04/2026` is asked. */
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

  const dots = text.match(/^(\d{1,2})\. ?(\d{1,2})(?:\. ?(\d{4}|\d{2})?)?$/);
  if (dots) {
    const [, day, month, year] = dots;
    if (year) return read(dayOf(yearOf(year), Number(month), Number(day)));
    const here = Number(now.slice(0, 4));
    // 29 February is up to eight years ago.
    const days = Array.from({ length: 9 }, (_, ago) => dayOf(here - ago, Number(month), Number(day)));
    return read(days.find((one) => one !== undefined && one <= now));
  }

  const named = text.match(/^(\d{1,2})\.? ([a-zä]{3,9})\.? (\d{4}|\d{2})$/) ?? text.match(/^([a-zä]{3,9})\.? (\d{1,2}),? (\d{4})$/);
  if (named) {
    const [day, name] = /^\d/.test(named[1]!) ? [named[1]!, named[2]!] : [named[2]!, named[1]!];
    const month = monthOf(name);
    return month > 0 ? read(dayOf(yearOf(named[3]!), month, Number(day))) : { is: "wrong" };
  }

  const slashes = text.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})$/);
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
    /^\d{1,2}[/-](\d{1,2}([/-]\d{0,3})?)?$/, /^\d{1,2}\.? [a-zä]{0,9}\.?( \d{0,3})?$/,
  ].some((shape) => shape.test(text)) || (/^[a-zä]+( \d{0,2}(,? ?\d{0,3})?)?$/.test(text) && MONTHS.flat().some((name) => name.startsWith(text.split(" ")[0]!)));
  return { is: canStillBecomeOne ? "open" : "wrong" };
}
