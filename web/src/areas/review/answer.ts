import type { components } from "../../api/schema";

type Schemas = components["schemas"];
export type Question = Schemas["ReviewItem"];
export type Details = Schemas["ReviewDetails"];
export type Printing = Schemas["PossiblePrinting"];
export type Asked = Question["asks"]["field"];
export type Answer = Partial<Schemas["ReviewAnswer"]> & { quantity?: number };

/** What a person said beside the printing. Nothing here is ever filled in by the page. */
export type Said = Pick<Answer, "language" | "first_edition" | "condition" | "storage" | "quantity">;
export type Field = "language" | "edition" | "artwork";

/** Short, for the list. */
export const ASKS: Record<Asked, string> = {
  card: "Not recognized", printing: "Which printing?", rarity: "Which rarity?", artwork: "Which artwork?", language: "Which language?", edition: "1st Edition?",
  possible_copy: "Same card again?",
};
/** For the filters. */
export const KINDS: Record<Asked, string> = {
  rarity: "Rarity", artwork: "Artwork", printing: "Printing", edition: "Edition", language: "Language", possible_copy: "Same card again", card: "Not recognized",
};

/** Only language or edition is open: a word is enough, no printing has to be chosen. */
export const isOnly = ({ open }: Pick<Question, "open">, part: "language" | "edition"): boolean => open.length === 1 && open[0] === part;
/** Everything is clear except whether it is one more copy. */
export const isOnlyCopy = ({ question, open }: Pick<Question, "question" | "open">): boolean => question === "possible_copy" && open.length === 0;

/**
 * What still has to be said beside the printing. Of a printing with another set code the server takes the language
 * from the code, or asks for it.
 */
export function missing({ open, set_code: code }: Pick<Question, "open" | "set_code">, said: Said, printing?: Pick<Printing, "set_code">): Field[] {
  const otherCode = printing !== undefined && printing.set_code !== code;
  return [
    ...(open.includes("language") && !said.language && !otherCode ? ["language" as const] : []),
    ...(open.includes("edition") && typeof said.first_edition !== "boolean" ? ["edition" as const] : []),
  ];
}

const FIELD_OF: Record<string, Field> = { language_needed: "language", edition_needed: "edition", artwork_needed: "artwork" };
/** What the server asks for on top. */
export const neededBy = (code: string | undefined): Field | undefined => (code === undefined ? undefined : FIELD_OF[code]);

/** One of the choices of the question, or another printing of the catalog. */
export function printingAnswer(printing: Printing, choices: readonly Printing[], image?: number): Answer {
  const image_id = printing.image_id ?? image;
  if (choices.some(({ id }) => id === printing.id)) return { choice_id: printing.id, ...(printing.image_id === null && image !== undefined && { image_id: image }) };
  const { card_id, set_code, rarity, variant_id } = printing;
  return { card_id, set_code, rarity, ...(variant_id && { variant_id }), ...(image_id !== undefined && { image_id }) };
}

/** What the choices differ in is what their names have to say. */
export function nameOf(printing: Printing, choices: readonly Printing[]): string {
  const images = [...new Set(choices.map(({ image_id }) => image_id))].filter((image) => image !== null);
  const differ = (key: "set_code" | "rarity") => new Set(choices.map((choice) => choice[key])).size > 1;
  const names = [
    ...(images.length > 1 && printing.image_id !== null ? [`Artwork ${images.indexOf(printing.image_id) + 1}`] : []),
    ...(differ("rarity") ? [printing.rarity] : []),
    ...(differ("set_code") ? [printing.set_code] : []),
  ];
  return names.join(", ") || printing.rarity;
}

/** The card after this one, or the one before if it is the last. */
export function nextOf(ids: readonly string[], current: string): string | undefined {
  const at = ids.indexOf(current);
  return at < 0 ? ids[0] : (ids[at + 1] ?? ids[at - 1]);
}
