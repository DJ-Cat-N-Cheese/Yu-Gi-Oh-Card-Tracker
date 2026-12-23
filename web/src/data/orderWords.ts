import type { components } from "../api/schema";

type ItemRef = components["schemas"]["ItemRef"];

/** What a line is or was, in so far as somebody can tell the difference. */
export interface Thing {
  name: string;
  code: string;
  rarity: string;
  language: string;
  condition: string;
  /** Undefined: nobody said it. */
  first: boolean | undefined;
}

const LANGUAGES: Record<string, string> = {
  EN: "English", DE: "German", FR: "French", IT: "Italian", ES: "Spanish", PT: "Portuguese", JP: "Japanese", KR: "Korean", AE: "Asian English", SC: "Simplified Chinese", TC: "Traditional Chinese",
};
export const languageWord = (code: string): string => LANGUAGES[code] ?? code;
const edition = (first: boolean): string => (first ? "1st Edition" : "Unlimited");

export function thingOf(item: ItemRef): Thing {
  const { set_code: code, rarity, name } = item.info ?? {};
  const facets = item.facets ?? {};
  const said = typeof code === "string" ? code : "";
  const label = (typeof name === "string" && name) || item.label;
  return {
    name: said && label.endsWith(` ${said}`) ? label.slice(0, -said.length - 1) : label, code: said, rarity: typeof rarity === "string" ? rarity : "",
    language: facets["language"] ?? "", condition: facets["condition"] ?? "", first: facets["edition"] ? facets["edition"] === "1st" : undefined,
  };
}

/** The letters of the language are no difference of their own where the language is one already. */
const bare = (code: string) => code.replace(/-[A-Z]{1,2}(?=\d)/, "-");

/** `German instead of English`: what came instead of what had been ordered. Empty if only the price is different. */
export function insteadWords(was: Thing, now: Thing, replaced = false): string {
  if (replaced || was.name !== now.name) return `Instead of ${was.name}`;
  const printing = ({ code }: Thing) => (was.language === now.language ? code : bare(code));
  const parts = [
    was.language !== now.language && now.language && `${languageWord(now.language)}${was.language ? ` instead of ${languageWord(was.language)}` : ""}`,
    was.condition !== now.condition && now.condition && `${now.condition}${was.condition ? ` instead of ${was.condition}` : ""}`,
    was.first !== now.first && now.first !== undefined && `${edition(now.first)}${was.first === undefined ? "" : ` instead of ${edition(was.first)}`}`,
    printing(was) !== printing(now) ? `${now.code} instead of ${was.code}` : was.rarity !== now.rarity && was.rarity && `${now.rarity} instead of ${was.rarity}`,
  ];
  return parts.filter(Boolean).join(", ");
}

/** What somebody wrote, behind what is said anyway. */
export const withNote = (words: string, note: string): string => (!note || note === words ? words : words ? `${words}. ${note}` : note);

/** One word for copies that did not come, whatever the reason: "Missing", or "1 of 2 missing". */
export const missingWords = (gone: number, all: number): string => (gone >= all ? "Missing" : `${gone.toLocaleString("en-US")} of ${all.toLocaleString("en-US")} missing`);
