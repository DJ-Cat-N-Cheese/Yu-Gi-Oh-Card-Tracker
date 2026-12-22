import type { components } from "../../api/schema";
import { money, shortDate } from "../../data/money";
import type { Library } from "../../data/library";
import type { BanListInfo, Summary } from "./data";

type Problem = components["schemas"]["DeckProblem"];
type Legality = Summary["legality"];

export const SECTION = { main: "Main Deck", extra: "Extra Deck", side: "Side Deck" } as const;
const some = (number: number, one: string, more = `${one}s`) => `${number} ${number === 1 ? one : more}`;

/** `TCG, 19 Oct 2026` */
export function listName({ family, date, name }: Pick<BanListInfo, "family" | "date" | "name">): string {
  return date ? `${family}, ${shortDate(date)} ${date.slice(0, 4)}` : name;
}

export function problemText({ code, name, card_id: id, section, found, allowed }: Problem): string {
  const card = name ?? (id === null || id === undefined ? "A card" : `Card ${id}`);
  const place = section ? SECTION[section] : "deck";
  switch (code) {
    case "too_many": return `${card}: ${some(found, "copy", "copies")}, ${allowed ?? 3} allowed`;
    case "not_allowed": return `${card} is forbidden`;
    case "not_in_format": return `${card}: this format is played without Link and Pendulum cards`;
    case "too_many_points": return `${found} points, ${allowed} allowed`;
    case "wrong_section": return `${card} does not belong in the ${place}`;
    case "too_few_cards": return `${some(found, "card")} in the ${place}, at least ${allowed}`;
    case "too_many_cards": return `${some(found, "card")} in the ${place}, at most ${allowed}`;
    case "unknown_card": return `${card} is not in the catalog`;
  }
}

type CardPrice = NonNullable<Summary["missing"][number]["price"]>;
/** `€2.10`, or `from €2.10` where only a price of the card is known, not of one of its printings. */
export const eachText = ({ amount, currency, exact }: CardPrice): string => `${exact ? "" : "from "}${money(Number(amount), currency)}`;

/** What the missing cards cost at least; undefined if no price is known. */
export function missingCost({ missing_cost: cost, missing }: Pick<Summary, "missing_cost" | "missing">): string | undefined {
  return sumText(cost, missing);
}

/** What the whole deck costs at least. */
export const worth = ({ value, cards }: Pick<Summary, "value" | "cards">): string | undefined => sumText(value, cards ?? []);

function sumText(sum: Summary["value"], cards: { price?: CardPrice | null }[]): string | undefined {
  if (!sum || sum.amount === null) return undefined;
  return `${cards.some(({ price }) => price && !price.exact) ? "from " : ""}${money(Number(sum.amount), sum.currency)}`;
}

export interface Verdict {
  list: string;
  kind: "good" | "warn" | "open";
  text: string;
  /** What was not checked. */
  why?: string | undefined;
}

/** "Allowed" only if everything was really checked. */
export function verdict({ banlist, family, date, state, problems, unavailable, reason }: Legality): Verdict {
  const list = banlist ? listName({ name: banlist, family: family ?? banlist, date }) : unavailable ? `${unavailable} is not there` : "No list";
  const short = problems.length === 0 ? "" : problems.length === 1 ? problemText(problems[0]!) : `${problems.length} problems`;
  if (state === "not_legal") return { list, kind: "warn", text: short || "Not allowed" };
  if (state === "legal") return { list, kind: "good", text: "Allowed" };
  if (state === "within_limits") return { list, kind: "open", text: "Within the limits", why: reason ?? undefined };
  return { list, kind: "open", text: short || "not checked", why: reason ?? undefined };
}

export interface Limits {
  /** Copies the list allows; 3 where it says nothing. */
  allowed: (passcode: number) => number;
  /** Points per copy; undefined for a list that has none. */
  points: ((passcode: number) => number) | undefined;
}
const ALLOWED: Record<string, number> = { forbidden: 0, limited: 1, "semi-limited": 2 };
export const NO_LIMITS: Limits = { allowed: () => 3, points: undefined };

/** Whichever artwork the list names, it means the card. */
export function limitsOf(library: Pick<Library, "cardOf">, list: components["schemas"]["BanListContent"]): Limits {
  const key = (passcode: number) => library.cardOf.get(passcode) ?? -passcode;
  const entries = new Map(Object.entries(list.cards).map(([id, value]) => [key(Number(id)), value]));
  if (list.type === "genesys") {
    return { allowed: () => 3, points: (passcode) => Number(entries.get(key(passcode)) ?? 0) || 0 };
  }
  return { allowed: (passcode) => ALLOWED[entries.get(key(passcode))?.toLowerCase() ?? ""] ?? 3, points: undefined };
}

export const limitWord = (allowed: number): string | undefined => ({ 0: "Forbidden", 1: "Limited to 1", 2: "Limited to 2" })[allowed];
