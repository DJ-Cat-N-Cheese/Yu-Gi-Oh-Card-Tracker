import { longDate } from "../../data/money";
import type { LeftOut } from "./data";
import { fieldName, fieldText } from "./words";

const SHORT = 60;

/** Which printing or value it is: `DS15-EN005 · Ultra Rare`, `ATK: 1200 → 1300`. */
export function leftOutWhat({ why, set_code, rarity, field, current, proposed }: LeftOut): string {
  if (why !== "own_change") return [set_code, why === "no_rarity" ? rarity && `“${rarity}”` : rarity].filter(Boolean).join(" · ");
  const [mine, theirs] = [fieldText(current), fieldText(proposed)];
  return mine.length + theirs.length > SHORT ? fieldName(field) : `${fieldName(field)}: ${mine}, the source has ${theirs}`;
}

export function leftOutWhy({ why, released, reason }: LeftOut): string {
  if (why === "announced") return released ? `Comes out on ${longDate(released)}` : "Release date unknown";
  if (why === "own_change") return "Your change stays";
  if (why === "no_rarity") return "YGOPRODeck has no real rarity yet";
  return `New card, not confirmed: ${reason ?? "the sources disagree"}`;
}
