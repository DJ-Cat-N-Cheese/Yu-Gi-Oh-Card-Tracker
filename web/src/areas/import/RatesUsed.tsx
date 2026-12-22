import { useState } from "react";

import { rateText } from "../../data/currency";
import { Button } from "../../ui/Button";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { type Draft, useDraftChange } from "./data";
import { Rates } from "./Options";
import { ratesUsed } from "./words";

/** With which rate foreign prices become euro, before anything is saved. Without a day it is today's, which may be wrong. */
export function RatesUsed({ draft }: { draft: Draft }) {
  const change = useDraftChange(draft.id);
  const { rates } = draft.saves;
  const typed = rates.filter(({ basis }) => basis === "typed").map(({ currency }) => currency);
  // Entered only for prices without a known rate: without it there is none of the day either, so it is asked for again.
  const [forMissing, forAll] = [true, false].map((wanted) => typed.filter((currency) => currency in draft.order.missing_rates === wanted)) as [string[], string[]];
  const takeAway = (currencies: string[]) => change.run({ draft: { order: { rates: Object.fromEntries(currencies.map((currency) => [currency, null])) } } });
  const others = [...new Set(rates.filter(({ basis, currency }) => basis !== "typed" && !(currency in draft.saves.lost_prices)).map(({ currency }) => currency))];
  // With the rate they are typed ones, and the form closes. If another device enters one of them, the others stay.
  const [isOpen, setIsOpen] = useState(false);
  if (isOpen && others.length === 0) setIsOpen(false);
  if (draft.state !== "ready" || rates.length === 0) return null;
  return (
    <Note kind={rates.some(({ basis }) => basis === "today") ? "warn" : undefined}>
      {rates.map((use) => <span key={`${use.currency} ${use.basis}`} className="import-rate">{ratesUsed(use, rateText(use.eur))}</span>)}
      {others.length > 0 && isOpen ? <Rates draft={draft} currencies={others} /> : (
        <div className="import-buttons">
          {others.length > 0 && <Button small onClick={() => setIsOpen(true)}>Enter a rate</Button>}
          {forAll.length > 0 && <Button small busy={change.busy} onClick={() => takeAway(forAll)}>Use the rate of the day</Button>}
          {forMissing.length > 0 && <Button small busy={change.busy} onClick={() => takeAway(forMissing)}>Change the entered rate</Button>}
        </div>
      )}
      <NotSavedNote change={change} />
    </Note>
  );
}
