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

/** Beside a value: what is not in it, because only the price of the card is known. */
export const GeneralValue = ({ value: { general, currency } }: { value: TotalValue }) => <span className="general" aria-hidden="true"> + ≈ {money(general, currency)}<i>card price</i></span>;

/** Copies and, unless hidden, their value, above a list. `onOpen` leads to what they consist of. The only place that decides how they look. */
export function Figures({ totals: { copies, value }, showValue = true, onOpen }: { totals: Pick<Totals, "copies" | "value">; showValue?: boolean; onOpen?: () => void }) {
  const notes = valueNotes(value);
  return (
    <ul className="figures" aria-label="Figures">
      {showValue && <li data-tip={["Value today", ...notes].join("\n")}>
        <Icon name="value" />
        <span className="sr">Value today: </span>
        <b>{value.uncertain > 0 && <span aria-hidden="true">≈ </span>}{money(value.amount, value.currency)}</b>
        {value.copiesGeneral > 0 && <GeneralValue value={value} />}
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
