import "./Rarity.css";

import type { Rarity } from "../data/library";

/** Which of the four looks a rarity gets. Everything above ultra rare shimmers. */
const LOOKS: Record<string, string> = { Common: "", "Short Print": "", Rare: " stamp--R", "Super Rare": " stamp--SR", "Ultra Rare": " stamp--UR" };

/**
 * The rarity as a stamp: `Platinum Secret`. Its full name appears on hover and is what a screen reader says.
 * `room`: "wraps" in a narrow column, where the longest one takes two lines; "tiny" on small card pictures, `PlScR`; "fits" takes the words if they fit into the line, otherwise the tiny form.
 */
export function RarityStamp({ rarity, room = "words" }: { rarity: Rarity; room?: "words" | "wraps" | "tiny" | "fits" }) {
  const { label, badge, tiny, known } = rarity;
  if (!known) return null;
  const look = `stamp${LOOKS[label] ?? " stamp--foil"}`;
  if (room !== "fits" || badge === tiny) {
    return (
      <span className={room === "wraps" ? `${look} stamp--wraps` : look} data-tip={label}>
        <span aria-hidden="true">{room === "tiny" ? tiny : badge}</span>
        <span className="sr">{label}</span>
      </span>
    );
  }
  return (
    <span className="stamp-fits" data-tip={label}>
      <span className={look} aria-hidden="true">{tiny}</span>
      <span className="stamp-words" aria-hidden="true"><span className={look}>{badge}</span></span>
      <span className="sr">{label}</span>
    </span>
  );
}
