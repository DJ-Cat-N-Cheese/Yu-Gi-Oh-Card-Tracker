import type { ReactNode } from "react";

import type { Library } from "../../data/library";
import { CardSummaries } from "../../ui/summary/CardSummaries";
import { CopiesAndPrices, useCardFacts } from "./cardFacts";

const COPIES = 5;

interface HintProps {
  library: Library;
  counting: boolean;
  /** How many copies of a card the deck has, in all its parts. */
  needed: (passcode: number) => number;
}

/** The summary of a card as a player asks: what it does, then where the copies are and what they cost. */
export function CardHint({ children, ...rest }: HintProps & { children: ReactNode }) {
  return <CardSummaries library={rest.library} renderWords={(card) => <Words passcode={Number(card)} {...rest} />}>{children}</CardSummaries>;
}

function Words({ passcode, library, counting, needed }: HintProps & { passcode: number }) {
  const { card, line, text } = useCardFacts(library, passcode);
  return (
    <>
      <b>{(card === undefined ? undefined : library.cards.name[card]) ?? `Card ${passcode}`}</b>
      <p>{card === undefined ? "Not in the catalog" : line}</p>
      {text && <p className="card-summary-text">{text}</p>}
      <CopiesAndPrices library={library} card={card} counting={counting} needed={needed(passcode)} most={COPIES} />
    </>
  );
}
