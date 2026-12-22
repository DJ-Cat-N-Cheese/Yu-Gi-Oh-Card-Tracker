import "./Figures.css";

import type { Totals } from "../data/query/evaluate";
import { PriceTotal } from "./Price";

const WORDS = { card: ["card", "cards"], printing: ["printing", "printings"], copy: ["copy", "copies"] } as const;

/** `1 copy`, `1,250 cards` */
export const counted = (number: number, what: keyof typeof WORDS): string => `${number.toLocaleString("en-US")} ${WORDS[what][number === 1 ? 0 : 1]}`;

/** The figures above a list: what it contains, and what that is worth. The only place that decides how they look. */
export function Figures({ totals: { cards, printings, copies, value } }: { totals: Totals }) {
  return (
    <ul className="figures" aria-label="Figures">
      <li>{counted(cards, "card")}</li>
      <li>{counted(printings, "printing")}</li>
      <li>{counted(copies, "copy")}</li>
      <li><PriceTotal total={value} /></li>
    </ul>
  );
}
