import { ApiError } from "../../api/errors";
import type { components } from "../../api/schema";

type Schemas = components["schemas"];
export type Question = Schemas["ReviewItem"];
export type Details = Schemas["ReviewDetails"];
export type Group = Schemas["ReviewGroup"];
export type Printing = Schemas["PossiblePrinting"];
/** `code`: the set code as it is on a card in the language of this one, see `onCard`. */
export type Shown = Printing & { code?: string };
export type Asked = Question["asks"]["field"];
export type Answer = Partial<Schemas["ReviewAnswer"]> & { quantity?: number };

/** What a person said beside the printing. Nothing here is ever filled in by the page. */
export type Said = Pick<Answer, "language" | "first_edition" | "condition" | "storage" | "quantity">;
export type Field = "language" | "edition" | "artwork";

/** Short, for the list. */
export const ASKS: Record<Asked, string> = {
  card: "Not recognized", printing: "Which printing?", rarity: "Which rarity?", artwork: "Which artwork?", language: "Which language?", edition: "1st Edition?",
  possible_copy: "Same card again?", product: "Which product?",
};
/** For the filters. */
export const KINDS: Record<Asked, string> = {
  rarity: "Rarity", artwork: "Artwork", printing: "Printing", edition: "Edition", language: "Language", possible_copy: "Same card again", product: "Product", card: "Not recognized",
};

/** Only language or edition is open: a word is enough, no printing has to be chosen. */
export const isOnly = ({ open }: Pick<Question, "open">, part: "language" | "edition"): boolean => open.length === 1 && open[0] === part;
/** After "Yes, one more copy" no printing has to be chosen: at most a word is still open. */
export const isPrintingClear = ({ open }: Pick<Question, "open">): boolean => open.every((part) => part === "language" || part === "edition");

const FIELD_OF: Record<string, Field> = { language_needed: "language", edition_needed: "edition", artwork_needed: "artwork", contradiction: "language" };
/**
 * What the server asks for on top of the printing. Whether the language has to be said it knows best, because the set
 * code may say it. `first`: the language that fits the code. `why`: what the answer contradicts.
 */
export function neededBy(error: unknown): { part: Field; first?: string | undefined; why?: string | undefined } | undefined {
  const part = error instanceof ApiError ? FIELD_OF[error.code] : undefined;
  if (!(error instanceof ApiError) || part === undefined) return undefined;
  const { code_language: first } = (error.current ?? {}) as { code_language?: string | null };
  return { part, first: first ?? undefined, why: error.code === "contradiction" ? error.message : undefined };
}

/** The edition is the only thing the page itself asks for: nothing but a person can say it. */
export const asksEdition = ({ open }: Pick<Question, "open">, said: Said): boolean => open.includes("edition") && typeof said.first_edition !== "boolean";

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
    ...(differ("set_code") && !differ("rarity") ? [printing.set_code] : []), // it stands below the name too
  ];
  return names.join(", ") || printing.rarity;
}

/** The card after this one, or the one before if it is the last. */
export function nextOf(ids: readonly string[], current: string): string | undefined {
  const at = ids.indexOf(current);
  return at < 0 ? ids[0] : (ids[at + 1] ?? ids[at - 1]);
}
