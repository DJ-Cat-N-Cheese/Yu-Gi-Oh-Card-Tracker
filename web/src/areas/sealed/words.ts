import type { components } from "../../api/schema";
import { longDate, money, type PriceState, type PriceValue } from "../../data/money";
import { centsOf, type Opening, type OpeningDetail, type Pack, type Pull } from "../../data/openings";

type Schemas = components["schemas"];
export type Product = Schemas["ProductOut"];
export type ProductType = Product["product"]["type"];
export type Lot = Schemas["LotOut"];

export const TYPES: Record<ProductType, string> = {
  booster_box: "Display", booster_pack: "Booster pack", case: "Case", structure_deck: "Structure deck", starter_deck: "Starter deck", tin: "Tin",
  special_edition: "Special Edition", bundle: "Bundle", other: "Other",
};
/** Packs in one of them are usual, so they are asked for at once. Decks have none. */
export const hasPacks = (type: ProductType): boolean => type !== "structure_deck" && type !== "starter_deck" && type !== "case" && type !== "booster_pack";

export const countOf = (number: number, one: string, more = `${one}s`): string => `${number.toLocaleString("en-US")} ${number === 1 ? one : more}`;
export const euro = (cents: number): string => money(cents / 100);
export const euroOf = (amount: string): string => money(Number(amount));
/** `+€3.10`, `−€3.10`, `€0.00` */
export const signed = (cents: number): string => (cents > 0 ? `+${euro(cents)}` : euro(cents));

const STATES: Record<Schemas["PriceOut"]["confidence"], PriceState> = { high: "normal", medium: "medium", low: "low", none: "none" };
/** The price of a product, for `count` of them. `sure`: how sure it is, where the server says it. */
export function priceOf(price: Schemas["PriceOut"] | null, count = 1, sure?: PriceState | null): PriceValue {
  const cents = centsOf(price?.amount);
  if (!price || cents === null) return { amount: null, currency: "EUR", state: "none" };
  return { amount: (cents * count) / 100, currency: price.currency, state: sure ?? (price.confidence === "none" ? "low" : STATES[price.confidence]), date: price.price_date };
}

/** What the line of a product shows. A mere offer is shown as one, of one copy: nobody offers several for so much, and it
 * counts in no sum, as `worthOf` does not know it. */
export function shownPrice({ price, offer, price_state: sure, stock }: Pick<Product, "price" | "offer" | "price_state" | "stock">): PriceValue {
  const cents = centsOf(price?.amount) === null ? centsOf(offer?.amount) : null;
  return offer && cents !== null ? { amount: cents / 100, currency: offer.currency, state: "offer_only", date: offer.date } : priceOf(price, stock.sealed, sure);
}

/** What closed copies cost and are worth. Undefined parts are not known, never 0. */
export function worthOf({ stock, price }: Pick<Product, "stock" | "price">): { paid: number | undefined; today: number | undefined; difference: number | undefined } {
  const each = centsOf(price?.amount);
  const paid = centsOf(stock.known_cost) ?? undefined;
  const today = each === null || stock.sealed === 0 ? undefined : each * stock.sealed;
  return { paid: stock.sealed === 0 ? undefined : paid, today, difference: today === undefined || paid === undefined || stock.unknown_cost_copies > 0 ? undefined : today - paid };
}

/** Copies that are here and closed. Ordered ones are not here yet. */
export const closedLots = (lots: readonly Lot[]): Lot[] => lots.filter(({ remaining, expected }) => remaining - expected > 0);
export const languageOf = ({ item }: Pick<Lot, "item">): string | undefined => item.facets?.["language"];
export function lotText(lot: Lot): string {
  const cost = centsOf(lot.cost);
  return [longDate(lot.date), languageOf(lot), cost === null ? "price unknown" : `${euro(Math.round(cost / lot.quantity))}${lot.quantity > 1 ? " each" : ""}`].filter(Boolean).join(", ");
}

/** The label of a card in the books ends with its set code. */
export function pullName({ item }: Pick<Pull, "item">): string {
  const code = codeOf({ item });
  const label = item.label ?? "";
  return (code && label.endsWith(` ${code}`) ? label.slice(0, -code.length - 1) : label) || "Card";
}
const infoOf = ({ item }: Pick<Pull, "item">, name: string): string => {
  const value = (item.info as Record<string, unknown> | undefined)?.[name];
  return typeof value === "string" ? value : "";
};
export const codeOf = (pull: Pick<Pull, "item">): string => infoOf(pull, "set_code");
export const rarityNameOf = (pull: Pick<Pull, "item">): string => infoOf(pull, "rarity");

/** What the card was worth on the opening day; null if nobody knows. */
export const valueOf = (pull: Pull): number | null => (pull.estimated ? null : centsOf(pull.value?.amount));
export const bestFirst = (pulls: readonly Pull[]): Pull[] => pulls.toSorted((a, b) => (valueOf(b) ?? -1) - (valueOf(a) ?? -1));

/** Nothing is missing, so the figure is a result and not only a lower limit. */
export const isWhole = ({ status, packs, cards, cost, result }: Opening): boolean =>
  status === "finished" && !packs.unopened && cards.not_recorded === 0 && cards.undecided === 0 && cost.cards_without_price === 0 && centsOf(result.difference) !== null;

/** Packs that nobody scanned although they are open. Their cards are unknown. After finishing no pack is closed any more. */
export const notScanned = ({ status, packs }: Pick<Opening, "status" | "packs">): number => (status === "finished" ? (packs.unopened ?? 0) : 0);

/** The next step in one word: which pack, or nothing any more. */
export const packText = ({ packs, fixed }: Opening): string | undefined =>
  typeof packs.current === "number" ? `pack ${packs.current}` : fixed?.status === "in_progress" ? "fixed contents" : undefined;

/** What the closed packs would bring today. Undefined: nobody knows. */
export function closedWorth({ packs: { closed_worth: worth } }: Pick<Opening, "packs">): string | undefined {
  return worth?.amount ? `${worth.by_share ? "about " : ""}${euroOf(worth.amount)}` : undefined;
}

export function leftText({ packs, cards }: Opening): string {
  const worth = closedWorth({ packs });
  const parts = [
    typeof packs.unopened === "number" && packs.total ? `${packs.unopened.toLocaleString("en-US")} of ${countOf(packs.total, "pack")} closed${worth ? ` (${worth} today)` : ""}` : "",
    typeof cards.expected === "number" ? `${cards.recorded.toLocaleString("en-US")} of ${countOf(cards.expected, "card")} recorded` : `${countOf(cards.recorded, "card")} recorded`,
  ];
  return parts.filter(Boolean).join(", ");
}

/** A name that tells it apart from the others of the same product. */
export function freeName(product: string, openings: readonly Pick<Opening, "name">[]): string {
  const taken = new Set(openings.map(({ name }) => name));
  if (!taken.has(product)) return product;
  let number = 2;
  while (taken.has(`${product} ${number}`)) number++;
  return `${product} ${number}`;
}

export const packsOf = ({ packs, fixed }: OpeningDetail): Pack[] => [...(fixed && fixed.recorded > 0 ? [fixed] : []), ...packs.started];
export const packName = (pack: number): string => (pack === 0 ? "Fixed contents" : `Pack ${pack}`);

export function cardOf({ item }: Pick<Pull, "item">): number | null {
  const id = (item.info as Record<string, unknown> | undefined)?.["card_id"];
  return typeof id === "number" ? id : null;
}
/** A guessed value is only for sharing the cost, so it is not shown as a price. */
export const dayPrice = (pull: Pull): PriceValue => ({ ...priceOf(pull.estimated ? null : pull.value), date: null });
