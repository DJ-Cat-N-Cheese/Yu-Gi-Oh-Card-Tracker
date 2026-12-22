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
