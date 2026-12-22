import type { Library } from "./library";

/** `Effect Monster, Dragon, Level 8`; `Trap Card, Counter`. */
export function factsOf({ cards }: Library, card: number): string {
  const { type, race, level, link } = cards;
  const strength = link[card] ? `Link ${link[card]}` : level[card] ? `${/xyz/i.test(type[card] ?? "") ? "Rank" : "Level"} ${level[card]}` : undefined;
  return [type[card], race[card], strength].filter(Boolean).join(", ");
}
