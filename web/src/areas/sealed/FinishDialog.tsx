import { useState } from "react";

import { onceKnown, type OpeningDetail } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount } from "../../ui/useReadField";
import { numberOf, wholeNumber } from "./ProductDialog";
import { type Act, useOpeningAct } from "./useOpening";
import { countOf } from "./words";

const FORM = "sealed-finish";
type Finish = Extract<Act, { do: "finish" }>["body"];

/** Settles the cost. Asks only for what is not known: closed packs, and cards that nobody recorded. */
export function FinishDialog({ open, opening, onClose }: { open: boolean; opening: OpeningDetail; onClose: () => void }) {
  const act = useOpeningAct(opening, onClose);
  // The window keeps what it showed. Only when that was refused it asks about what is there now.
  const [shown, setShown] = useState({ open, opening });
  const isRefused = act.problem?.saved === "no" && !act.busy;
  if (open !== shown.open || (isRefused && opening !== shown.opening)) setShown({ open, opening });
  const { packs: { unopened }, cards: { not_recorded: missing } } = shown.opening;
  return (
    <Dialog
      open={open} onClose={onClose} title={`Finish ${opening.name}?`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={FORM} busy={act.busy}>Finish</Button></>}
    >
      <NotSavedNote change={act} />
      <Settle key={`${unopened} ${missing}`} opening={shown.opening} isLocked={act.problem?.saved === "unknown"} onSave={(body) => onceKnown(act)({ do: "finish", body, say: `Finished ${opening.name}` })} />
    </Dialog>
  );
}

const REASONS = [["not_scanned", "Opened, not scanned"], ["sold", "Sold"], ["given_away", "Given away"], ["lost", "Lost"]] as const;
type Reason = (typeof REASONS)[number][0];

function Settle({ opening, isLocked, onSave }: { opening: OpeningDetail; isLocked: boolean; onSave: (body: Finish) => void }) {
  const { packs, cards, cost } = opening;
  const closed = packs.unopened;
  const [gone, setGone] = useState<Record<Reason, number>>({ not_scanned: 0, sold: 0, given_away: 0, lost: 0 });
  const kept = (closed ?? 0) - Object.values(gone).reduce((sum, count) => sum + count, 0);
  const sold = useAmount({});
  const each = useField("", wholeNumber(1, true));
  const number = useField("", wholeNumber(0, true));
  const missing = cards.not_recorded;
  const isShort = missing === null || missing > 0 || cards.undecided > 0;
  const asksSplit = cost.split_rule === "unknown";
  const isSold = gone.sold > 0;
  const save = () => onSave({
    // Without the number of packs nothing can be kept or sold.
    ...(closed === null ? { packs_left: "not_scanned" } : closed > 0 && { packs: { kept, ...gone } }), ...(isSold && { sold_for: (sold.value! / 100).toFixed(2) }), accept_missing_cards: isShort,
    ...(missing === null && number.value !== "" && { missing_cards: numberOf(number.value) }), ...(asksSplit && (each.value === "" ? { accept_unknown_split: true } : { cards_per_pack: numberOf(each.value) })),
  });
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (fieldsReady(event.currentTarget, [...(isSold ? [sold] : []), ...(missing === null ? [number] : []), ...(asksSplit ? [each] : [])])) save(); }}>
      {closed === null && <p>Nobody knows how many packs are left. They count as opened, but not scanned.</p>}
      {closed !== null && closed > 0 && (
        // oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- Enter takes over a typed number; it must not finish while the others are still to be said
        <fieldset className="sealed-left" disabled={isLocked} onKeyDown={(event) => { if (event.key === "Enter" && event.target instanceof HTMLInputElement) event.preventDefault(); }}>
          <legend>{closed === 1 ? "The closed pack" : `The ${closed.toLocaleString("en-US")} closed packs`}</legend>
          <div className="sealed-line"><span>Kept closed</span><output>{kept.toLocaleString("en-US")}</output></div>
          {REASONS.map(([reason, label]) => (
            <div key={reason} className="sealed-line"><span>{label}</span><Stepper label={label} max={gone[reason] + kept} value={gone[reason]} onChange={(count) => setGone((before) => ({ ...before, [reason]: count }))} /></div>
          ))}
        </fieldset>
      )}
      {isSold && <AmountField label={gone.sold === 1 ? "Sold for" : `Sold for, all ${gone.sold.toLocaleString("en-US")} together`} {...sold.props} />}
      {missing !== null && missing > 0 && <p>{countOf(missing, "card")} of the opened packs not recorded. {missing === 1 ? "It keeps its" : "They keep their"} share of the cost, and there is no verdict.</p>}
      {cards.undecided > 0 && <p>{countOf(cards.undecided, "card")} {cards.undecided === 1 ? "waits" : "wait"} in Review. The cost is shared again when you decide.</p>}
      {missing === null && <TextField label="Cards that were not recorded" hint="Empty if you do not know" inputMode="numeric" {...number.props} />}
      {asksSplit && <TextField label="Cards per pack" hint="Empty: the cost of each card stays unknown" inputMode="numeric" {...each.props} />}
      {closed === 0 && !isShort && <p>All cards are recorded. The result becomes final; you can open it again.</p>}
    </form>
  );
}
