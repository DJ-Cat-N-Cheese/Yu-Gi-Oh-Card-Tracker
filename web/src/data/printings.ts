import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";

/** Every printing of a card, with rarities the catalog may lack (`variant_id` null). */
export const cardPrintingsQuery = (card: number) => queryOptions({
  queryKey: ["scan", "printings", card],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/scan/printings", { params: { query: { card_id: card } }, signal }))).printings,
});

/** One printing of the catalog. */
export interface CardPrinting {
  card_id: number;
  variant_id: string | null;
  name: string;
  set_code: string;
  set_name?: string;
  rarity: string;
  image_id?: number | null | undefined;
  /** Euros, where a question names what each choice is worth. */
  value?: string | null;
}

/** Of several that read the same only one: the chosen one, else the first. */
export function onePerLine<P>(printings: readonly P[], wordsOf: (one: P) => string, chosen: P | undefined): P[] {
  const lines = new Map<string, P>();
  for (const one of printings) if (one === chosen || !lines.has(wordsOf(one))) lines.set(wordsOf(one), one);
  return [...lines.values()];
}
