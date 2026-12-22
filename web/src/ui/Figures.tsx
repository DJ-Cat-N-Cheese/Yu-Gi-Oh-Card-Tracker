import "./Figures.css";

import type { Totals } from "../data/query/evaluate";
import { money, type TotalValue } from "../data/money";
import { IconButton } from "./Button";
import { Icon } from "./Icon";

const WORDS = { card: ["card", "cards"], deck: ["deck", "decks"], printing: ["printing", "printings"], copy: ["copy", "copies"], question: ["question", "questions"], entry: ["entry", "entries"], picture: ["picture", "pictures"] } as const;
type What = keyof typeof WORDS;

const wordFor = (number: number, what: What): string => WORDS[what][number === 1 ? 0 : 1];

/** `1 copy`, `1,250 cards` */
export const counted = (number: number, what: What): string => `${number.toLocaleString("en-US")} ${wordFor(number, what)}`;

/** Says what is not sure about a sum, or not in it. Empty if nothing is. */
export function valueNotes({ currency, uncertain, copiesWithoutPrice, general, copiesGeneral }: TotalValue): string[] {
  return [
    uncertain > 0 ? `${money(uncertain, currency)} of it uncertain` : "",
    copiesGeneral > 0 ? `Not in it: about ${money(general, currency)} for ${counted(copiesGeneral, "copy")} with only a price of the card, not of the printing` : "",
    copiesWithoutPrice > 0 ? `${counted(copiesWithoutPrice, "copy")} without a price` : "",
  ].filter(Boolean);
}

/** Copies, but not one with a price that counts: then nothing is known, which is not 0. */
export const isUnknown = ({ copies, value }: Sum): boolean => copies > 0 && value.copiesWithoutPrice + value.copiesGeneral === copies;
type Sum = Pick<Totals, "copies" | "value">;

/** What copies are worth, and marked beside it what is not in the sum, because only the price of the card is known. */
export function TotalMoney({ of: sum }: { of: Sum }) {
  const { amount, currency, uncertain, general, copiesGeneral } = sum.value;
  const unknown = isUnknown(sum);
  return (
    <>
      <b className="total">{unknown ? "No price" : <>{uncertain > 0 && <span aria-hidden="true">≈ </span>}{money(amount, currency)}</>}</b>
      {copiesGeneral > 0 && <span className="general" aria-hidden="true">{!unknown && "+ "}≈ {money(general, currency)} <i>card price</i></span>}
    </>
  );
}

/** Copies and, unless hidden, their value, above a list. `onOpen` leads to what they consist of. The only place that decides how they look. */
export function Figures({ totals: { copies, value }, showValue = true, onOpen }: { totals: Sum; showValue?: boolean; onOpen?: () => void }) {
  const notes = valueNotes(value);
  return (
    <ul className="figures" aria-label="Figures">
      {showValue && <li data-tip={["Value today", ...notes].join("\n")}>
        <Icon name="value" />
        <span className="sr">Value today: </span>
        <TotalMoney of={{ copies, value }} />
        {notes.length > 0 && <span className="sr">, {notes.join(", ")}</span>}
      </li>}
      <li>
        <Icon name="copies" />
        <b>{copies.toLocaleString("en-US")}</b> {wordFor(copies, "copy")}
      </li>
      {onOpen && <li className="figures-more"><IconButton icon="down" label="What this consists of" aria-haspopup="dialog" onClick={onOpen} /></li>}
    </ul>
  );
}

/** For a switch between what a list counts: `268 cards`. */
export function CountLabel({ number, what }: { number: number; what: "card" | "printing" }) {
  return (
    <>
      <Icon name={what === "card" ? "cards" : "printings"} />
      <b>{number.toLocaleString("en-US")}</b> {wordFor(number, what)}
    </>
  );
}
