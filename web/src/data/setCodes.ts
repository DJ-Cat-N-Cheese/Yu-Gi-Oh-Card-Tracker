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
