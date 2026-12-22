/** Currencies people pay in, the most usual first. The server takes any code of three letters. */
export const CURRENCIES: readonly string[] = ["EUR", "USD", "GBP", "CHF", "JPY", "PLN", "CZK", "SEK", "DKK", "NOK", "CAD", "AUD"];

const SIGNS: Record<string, string> = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };
/** `€` for EUR; the code itself where a sign could mean several currencies. */
export const signOf = (currency: string): string => SIGNS[currency] ?? currency;

const RATE = /^\d{1,6}([.,]\d{1,8})?$/;
/** What is wrong with an exchange rate as it is typed. */
export const checkRate = (text: string): string | undefined => (RATE.test(text.trim()) && !/^[0.,]*$/.test(text.trim()) ? undefined : "Enter a rate, for example 0.92");
/** The rate as the server takes it; `null` if nothing is entered. */
export const rateOf = (text: string): string | null => text.trim().replace(",", ".") || null;
