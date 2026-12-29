import type { Reading } from "./reading";

export type Regions = Readonly<Record<string, string>>;

/** Before a letter, S and I belong to the number: IOC-SE1 (Special Edition) is not Spanish. As on the server. */
const isNumber = (region: string, rest: string) => /^[SI]$/.test(region) && /^.[A-Za-z]/.test(rest);

/** Prefix, region letters and number of a set code: `LOB-DE001` is `["LOB", "DE", "001"]`. */
export function splitSetCode(code: string, regions: Regions): [prefix: string, region: string, number: string] {
  const dash = code.indexOf("-");
  if (dash < 0) return [code, "", ""];
  const prefix = code.slice(0, dash);
  const rest = code.slice(dash + 1);
  const region = [rest.slice(0, 2), rest.slice(0, 1)].find((letters) => letters !== "" && Object.hasOwn(regions, letters) && !isNumber(letters, rest)) ?? "";
  return rest.length > region.length ? [prefix, region, rest.slice(region.length)] : [prefix, "", rest];
}

/**
 * The code on a card of this language: `LOB-EN001` in German is `LOB-DE001`, and `LOB-E001` is `LOB-G001`. A code
 * without a region is the same in every language. As `transform_set_code` on the server.
 */
export function codeForLanguage(code: string, language: string, regions: Regions): string {
  const [prefix, region, number] = splitSetCode(code, regions);
  if (!region) return code;
  const letter = region.length === 1 ? Object.keys(regions).find((key) => key.length === 1 && regions[key] === language) : undefined;
  return `${prefix}-${letter ?? language}${number}`;
}

/**
 * True if the right printing exists only in English, as its code has no letters for a language, but the copy is in
 * another one: then its owner has to say what it is. As `corrected_to` on the server.
 */
export function asksLanguage(code: string, before: { code: string; language: string | undefined }, regions: Regions): boolean {
  const named = (one: string) => splitSetCode(one, regions)[1] !== "";
  return before.language !== undefined && before.language !== "EN" && !named(code) && (before.code === "" || named(before.code));
}

/**
 * How a printing of the catalog is written on a card of this language. Asian English is English and stays as it is, like
 * every code that fits already. As on the server, when only the printing of a scanned card is chosen.
 */
export function codeOnCard(code: string, language: string | null | undefined, regions: Regions): string {
  const region = splitSetCode(code, regions)[1];
  return !language || !region || regions[region] === (regions[language] ?? language) ? code : codeForLanguage(code, language, regions);
}

/**
 * `DS11-012` means DS11-EN012 if the catalog has only that for the card: a code without letters is no printing of its own
 * unless `codes`, those of the card, list it. As `lettered` on the server.
 */
export function letteredCode(code: string, codes: readonly string[], regions: Regions): string {
  if (splitSetCode(code, regions)[1] || codes.includes(code)) return code;
  // English first, the EN code before an older form (LOB-E001) and an Asian print last. As on the server.
  const rank = (one: string) => {
    const region = splitSetCode(one, regions)[1];
    return regions[region] !== "EN" ? 3 : region === "EN" ? 0 : region === "A" || region === "AE" ? 2 : 1;
  };
  const sisters = codes.filter((one) => splitSetCode(one, regions)[1] && withoutRegion(one, regions) === code).toSorted((a, b) => rank(a) - rank(b) || a.localeCompare(b));
  return sisters[0] ?? code;
}

const keyOf = ({ code, rarity, image_id: image }: { code: string; rarity: string; image_id: number | null }) => `${code}|${rarity}|${image}`;

/**
 * The printings of the catalog as they are on a card of this language, each once: LOB-EN001 and LOB-DE001 are the same
 * one for a German card. `set_code` stays the one of the catalog, `code` is the one to show.
 */
export function onCard<One extends { set_code: string; rarity: string; image_id: number | null }>(printings: readonly One[], language: string | null | undefined, regions: Regions): (One & { code: string })[] {
  const shown = printings.map((one) => ({ ...one, code: codeOnCard(one.set_code, language, regions) }));
  const exact = new Set(shown.filter((one) => one.code === one.set_code).map(keyOf));
  const seen = new Set<string>();
  return shown.filter((one) => {
    const key = keyOf(one);
    if (seen.has(key) || (one.code !== one.set_code && exact.has(key))) return false;
    seen.add(key);
    return true;
  });
}

/** The code without its region, so that prints of all languages are equal: `LOB-DE001` becomes `LOB-001`. */
export function withoutRegion(code: string, regions: Regions): string {
  const [prefix, region, number] = splitSetCode(code, regions);
  return region ? `${prefix}-${number}` : code;
}

/** All set codes of a catalog, prepared for `setCodeIn`. */
export interface KnownCodes {
  all: ReadonlySet<string>;
  /** Without hyphens and with every O as 0, for each code. */
  alike: ReadonlyMap<string, readonly string[]>;
  withoutRegion: ReadonlyMap<string, readonly string[]>;
}

const joined = (code: string) => code.toUpperCase().replaceAll(/[^A-Z0-9]/g, "");
const zeros = (code: string) => joined(code).replaceAll("O", "0");
const put = (map: Map<string, string[]>, key: string, code: string) => void (map.get(key)?.push(code) ?? map.set(key, [code]));
const known = new WeakMap<readonly string[], KnownCodes>();

/** `codes` is `library.printings.code`. Kept as long as the catalog, because there are many. */
export function knownCodes(codes: readonly string[], regions: Regions): KnownCodes {
  const kept = known.get(codes);
  if (kept) return kept;
  const all = new Set(codes);
  all.delete("");
  const alike = new Map<string, string[]>();
  const bare = new Map<string, string[]>();
  for (const code of all) {
    put(alike, zeros(code), code);
    put(bare, joined(withoutRegion(code, regions)), code);
  }
  const made = { all, alike, withoutRegion: bare };
  known.set(codes, made);
  return made;
}

const read = (code: string): Reading<string> => ({ is: "read", value: code, text: code, words: code });
const MOST_CHOICES = 8;
const which = (codes: readonly string[]) => (codes.length > MOST_CHOICES ? `Which printing? These are ${MOST_CHOICES} of ${codes.length}; type more of the code` : "Which printing?");
const choicesOf = (codes: readonly string[]) => codes.toSorted().slice(0, MOST_CHOICES).map((code) => ({ label: code, text: code }));

/**
 * A set code as people type it: `lob en001`, `LOBEN001` and `lob–en001` are LOB-EN001. The catalog decides. Without
 * its language, or with O and 0 mixed up, it is asked and never changed silently.
 */
export function setCodeIn(typed: string, { all, alike, withoutRegion: bare }: KnownCodes): Reading<string> {
  const text = typed.trim();
  if (text === "") return { is: "empty" };
  if (all.has(text)) return read(text);
  const key = joined(text);
  const similar = alike.get(zeros(text)) ?? [];
  const same = similar.filter((code) => joined(code) === key);
  const languages = bare.get(key) ?? [];
  if (languages.length > 1 || (languages.length === 1 && same.length === 0)) {
    const codes = [...new Set([...languages, ...same])];
    return { is: "ask", question: which(codes), choices: choicesOf(codes) };
  }
  if (same.length === 1) return read(same[0]!);
  if (same.length > 1) return { is: "ask", question: which(same), choices: choicesOf(same) };
  if (similar.length > 0) return { is: "ask", question: "Did you mean", choices: choicesOf(similar) };
  let inSet = 0;
  const prefix = text.toUpperCase().split(/[^A-Z0-9]+/, 1)[0]!;
  for (const code of all) {
    if (joined(code).startsWith(key)) return { is: "open" };
    if (code.startsWith(`${prefix}-`)) inSet++;
  }
  return { is: "wrong", why: `No printing ${text.toUpperCase()}${inSet > 0 ? `. ${prefix} has ${inSet.toLocaleString("en-US")} ${inSet === 1 ? "printing" : "printings"}` : ""}` };
}

const PRINTED = /^[A-Z0-9]{2,6}-(?=[A-Z0-9]*\d)[A-Z]{0,4}\d{1,4}[A-Z]?$/;
const JOINED = /^(?:([A-Z0-9]*?[A-Z][A-Z0-9]*?)((?:AE|DE|EN|ES|FR|IT|JP|KR|PT|SC|SP|TC)\d{3,4}[A-Z]?)|([A-Z]{2,3})(\d{3}[A-Z]?))$/;

/** A code the catalog does not have, written as on a card: `ds99 en007` is DS99-EN007. As `printed_code` on the server. */
export function printedCode(typed: string): string | undefined {
  let code = typed.trim().toUpperCase().replaceAll(/[\s\u2010-\u2015\u2212_-]+/g, "-").replace(/^([A-Z0-9]+-[A-Z]{1,2})-(?=\d)/, "$1");
  const parts = code.includes("-") ? null : JOINED.exec(code);
  if (parts) code = `${parts[1] ?? parts[3]}-${parts[2] ?? parts[4]}`;
  return PRINTED.test(code) ? code : undefined;
}

// What stands after the hyphen on a card: LOB-EN001, LOB-001, LOB-E001, IOC-SE1, ABPF-ENSE1; and the tokens and the one
// unknown number that the catalog has (SR03-ENTKN, MF03-EN0??).
const NUMBER = /^(?:[A-Z]{0,4}\d{1,4}[A-Z]?|[A-Z]{0,2}TKN|[A-Z]{0,2}\d\?{2})$/;

/** Whether `number` can be the part after the hyphen of a set code. */
export const isCardNumber = (number: string): boolean => NUMBER.test(number);

/** The code with its zeros, if somebody wrote the letter O for one. No printed number has an O before a digit. As `meant` on the server. */
function meant(code: string, { all, alike }: KnownCodes): readonly string[] {
  if (all.has(code)) return [];
  const same = alike.get(zeros(code)) ?? [];
  if (same.length > 0) return same;
  const [prefix, rest] = [code.slice(0, code.indexOf("-")), code.slice(code.indexOf("-") + 1)];
  let set = prefix;
  for (const one of all) {
    const other = one.slice(0, Math.max(0, one.indexOf("-")));
    if (other === prefix) {
      set = prefix;
      break;
    }
    if (zeros(other) === zeros(prefix)) set = other;
  }
  const fixed = `${set}-${rest.replaceAll(/O+(?=\d)/g, (found) => "0".repeat(found.length))}`;
  return fixed === code ? [] : [fixed];
}

/** As `setCodeIn`, for a printing the catalog may lack. Somebody who writes the whole code is only asked about O and 0. */
export function anySetCodeIn(typed: string, codes: KnownCodes): Reading<string> {
  const code = printedCode(typed);
  const others = code === undefined ? [] : meant(code, codes);
  if (others.length > 0) return { is: "ask", question: "Did you mean", choices: choicesOf(others) };
  if (code !== undefined && code === typed.trim().toUpperCase()) return read(code);
  const found = setCodeIn(typed, codes);
  if (found.is === "read" || found.is === "empty" || found.is === "ask") return found;
  return code === undefined ? { is: "wrong", why: "Enter the set code as it is printed, for example LOB-EN001" } : read(code);
}
