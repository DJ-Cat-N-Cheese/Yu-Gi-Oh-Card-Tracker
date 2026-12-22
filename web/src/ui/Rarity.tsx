import "./Rarity.css";

import type { Rarity } from "../data/library";

/** Which of the four looks a rarity gets. Everything above ultra rare shimmers. */
const LOOKS: Record<string, string> = { Common: "", "Short Print": "", Rare: " stamp--R", "Super Rare": " stamp--SR", "Ultra Rare": " stamp--UR" };

/** The short form as a stamp. Its full name appears on hover and is what a screen reader says. */
export function RarityStamp({ rarity }: { rarity: Rarity }) {
  if (!rarity.known) return null;
  return (
    <span className={`stamp${LOOKS[rarity.label] ?? " stamp--foil"}`} data-tip={rarity.label}>
      <span aria-hidden="true">{rarity.short}</span>
      <span className="sr">{rarity.label}</span>
    </span>
  );
}

/** For filters and forms: always the full name, with the short form behind it. */
export const rarityName = ({ label, short, known }: Rarity): string => (known && short !== label ? `${label} (${short})` : label);
