import { useQuery } from "@tanstack/react-query";

import { textsQuery } from "./catalog";
import type { Library } from "./library";

/** `Effect Monster, DARK, Dragon, Level 4, ATK 1800, DEF 1000` */
export function cardLine({ cards }: Library, card: number): string {
  const [attack, defense] = [cards.attack[card], cards.defense[card]];
  return [
    cards.type[card], cards.attribute[card], cards.race[card], cards.level[card] ? `Level ${cards.level[card]}` : "", cards.link[card] ? `Link ${cards.link[card]}` : "",
    attack === null ? "" : `ATK ${strength(attack)}`, defense === null ? "" : `DEF ${strength(defense)}`,
  ].filter(Boolean).join(", ");
}

const strength = (value: number | undefined) => (value === -1 ? "?" : value);

/** What is printed on the card. The texts of all cards come together, once. */
export function useCardText(library: Library, card: number | undefined): { text: string | undefined; isLoading: boolean } {
  const { data, isLoading } = useQuery({ ...textsQuery(library.version), enabled: card !== undefined });
  return { text: (card === undefined ? undefined : data?.text[card]) ?? undefined, isLoading };
}
