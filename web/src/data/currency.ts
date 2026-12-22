import { money } from "./money";

/** Currencies people pay in, the most usual first. The server takes any code of three letters. */
export const CURRENCIES: readonly string[] = ["EUR", "USD", "GBP", "CHF", "JPY", "PLN", "CZK", "SEK", "DKK", "NOK", "CAD", "AUD"];

const SIGNS: Record<string, string> = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };
/** `€` for EUR; the code itself where a sign could mean several currencies. */
export const signOf = (currency: string): string => SIGNS[currency] ?? currency;

const RATE = /^\d{1,6}([.,]\d{1,8})?$/;
/** What is wrong with an exchange rate as it is typed. */
export const checkRate = (text: string): string | undefined => (RATE.test(text.trim()) && !/^[0.,]*$/.test(text.trim()) ? undefined : "Enter a rate, for example 1.08");
/** People know what one euro was worth, the server keeps what the other currency was worth in euro. `$1.08` for one euro, from `0.9259259259`. */
export const rateText = (rate: string | null | undefined): string => (rate && Number(rate) > 0 ? `${Number((1 / Number(rate)).toPrecision(6))}` : "");
/** The rate as the server takes it; `null` if nothing is entered. One that nobody changed stays exactly as it was `before`. */
export const rateOf = (text: string, before?: string | null): string | null => {
  const typed = text.trim().replace(",", ".");
  if (!typed) return null;
  return before && typed === rateText(before) ? before : (1 / Number(typed)).toFixed(10).replace(/\.?0+$/, "");
};

/** A rate the server knows for a day. `per_eur` is what people read, `eur` what the server takes. */
export interface KnownRate {
  /** Before the day that was asked for, if there was none on it: a weekend, a holiday. */
  day: string;
  per_eur: string;
  eur: string;
  source: "ecb" | "hand";
}

const near = (a: number, b: number): number => Math.abs(Math.log(a / b));
/** Further from the rate of the day than this is no other bank and no fee, but a slip. */
const FAR = Math.log(1.25);

export interface RateReading {
  /** `$35.00 becomes €32.41` */
  result: string;
  /** Said at the field, never corrected: the typed rate can still be saved. */
  doubt?: string;
}
/**
 * What a rate makes of an amount (without one, of 100), so that a wrong one is seen before it is saved. `undefined`
 * while the text is no rate. `amount` in the main unit; `was`: euro until now.
 */
export function readRate(text: string, currency: string, amount: number | null, known?: KnownRate | null, was?: number): RateReading | undefined {
  if (text.trim() === "" || checkRate(text) !== undefined) return undefined;
  const typed = Number(text.trim().replace(",", "."));
  const paid = amount || 100;
  const euro = (rate: number) => money(paid / rate);
  const result = `${money(paid, currency)} becomes ${euro(typed)}${was === undefined || money(was) === euro(typed) ? "" : `, until now ${money(was)}`}`;
  const day = Number(known?.per_eur);
  if (!known || !(day > 0)) return { result };
  const away = near(typed, day);
  if (away > 0.02 && near(1 / typed, day) < away / 2) {
    return { result, doubt: `Is this the wrong way round? ${result}, the other way round ${euro(1 / typed)}.` };
  }
  return away > FAR ? { result, doubt: `Is this right? ${result}, with the rate of that day ${euro(day)}.` } : { result };
}
