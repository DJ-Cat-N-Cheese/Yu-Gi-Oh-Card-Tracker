import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import type { Library } from "../../data/library";
import { money } from "../../data/money";

export type Status = components["schemas"]["HomeStatus"];
type Added = components["schemas"]["AddedCopies"];

export const addedQuery = (file: string) =>
  queryOptions({
    queryKey: ["history", "added", file],
    queryFn: ({ signal }) => take(api.GET("/api/v1/collections/{filename}/added", { params: { path: { filename: file } }, signal })),
  });

export interface AddedHere {
  printing: number;
  copies: number;
  /** The copies of this printing. */
  stacks: number[];
}

/** What came in lately in these collections together, the latest first. A printing that is not there any more is left out. */
export function addedHere(library: Library, answers: readonly Added[]): AddedHere[] {
  const entries = library.collection?.entries;
  if (!entries) return [];
  const stacks = new Map<string, number[]>();
  entries.variant_id.forEach((variant, stack) => {
    if (library.stacks.quantity[stack]! <= 0) return;
    const key = `${entries.card_id[stack]} ${variant}`;
    stacks.set(key, [...(stacks.get(key) ?? []), stack]);
  });
  const found = new Map<number, AddedHere>();
  for (const { card_id, variant_id, copies } of answers.flatMap(({ added }) => added).toSorted((a, b) => b.at - a.at)) {
    const here = stacks.get(`${card_id} ${variant_id}`);
    if (!here) continue;
    const printing = library.stacks.printing[here[0]!]!;
    found.set(printing, { printing, copies: copies + (found.get(printing)?.copies ?? 0), stacks: here });
  }
  return [...found.values()];
}

export type Kind = "monster" | "spell" | "extra" | "trap" | "other";
export const KINDS: Record<Kind, string> = { monster: "Monsters", spell: "Spells", extra: "Extra Deck", trap: "Traps", other: "Other" };
const EXTRA = new Set(["Fusion", "Synchro", "XYZ", "Link"]);

export function kindsOf({ cards, printings, stacks }: Library): Record<Kind, number> {
  const sums: Record<Kind, number> = { monster: 0, spell: 0, extra: 0, trap: 0, other: 0 };
  stacks.quantity.forEach((quantity, stack) => {
    if (quantity <= 0) return;
    const card = printings.card[stacks.printing[stack]!]!;
    const kind = cards.kind[card]!;
    if (kind === "monster") sums[cards.categories[card]!.some((one) => EXTRA.has(one)) ? "extra" : "monster"] += quantity;
    else sums[kind === "spell" || kind === "trap" ? kind : "other"] += quantity;
  });
  return sums;
}

/** The oldest and the newest day of the prices that are in the value; a price of the card in general is not. */
export function priceDays({ printings }: Library, shown: ArrayLike<number>): [oldest: string, newest: string] | null {
  const days = Array.from(shown).filter((printing) => printings.cents[printing]! >= 0 && printings.priceState[printing] !== "card")
    .flatMap((printing) => printings.priceDate[printing] ?? []).toSorted();
  return days.length > 0 ? [days[0]!, days.at(-1)!] : null;
}

/** `0.7 %`; something that is there never becomes 0. */
export function percent(part: number, whole: number): string {
  if (whole <= 0) return "0 %";
  const share = (part / whole) * 100;
  return share > 0 && share < 0.1 ? "under 0.1 %" : `${share.toLocaleString("en-US", { maximumFractionDigits: 1 })} %`;
}

/** By currency: `€811.80 + $4.00`. */
export const sumsOf = (sums: Record<string, number>): string => Object.entries(sums).map(([currency, amount]) => money(amount, currency)).join(" + ") || money(0);
