import { useState } from "react";

import type { OpeningDetail } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, RadioList, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount } from "../../ui/useReadField";
import { numberOf, wholeNumber } from "./ProductDialog";
import { type Act, useOpeningAct } from "./useOpening";
import { countOf } from "./words";

const FORM = "sealed-finish";
type Finish = Extract<Act, { do: "finish" }>["body"];
type Left = NonNullable<Finish["packs_left"]>;

/** Settles the cost. Asks only for what is not known: closed packs, and cards that nobody recorded. */
export function FinishDialog({ open, opening, onClose }: { open: boolean; opening: OpeningDetail; onClose: () => void }) {
  const act = useOpeningAct(opening, onClose);
  return (
    <Dialog
      open={open} onClose={onClose} title={`Finish ${opening.name}?`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={FORM} busy={act.busy}>Finish</Button></>}
    >
      <NotSavedNote change={act} />
      <Settle opening={opening} onSave={(body) => act.run({ do: "finish", body, say: `Finished ${opening.name}` })} />
    </Dialog>
  );
}

function Settle({ opening, onSave }: { opening: OpeningDetail; onSave: (body: Finish) => void }) {
  const [{ packs, cards, cost }] = useState(opening); // see `useAsOpened`
  const closed = packs.unopened;
  const [left, setLeft] = useState<Left>("keep_sealed");
  const sold = useAmount({});
  const each = useField("", wholeNumber(1, true));
  const number = useField("", wholeNumber(0, true));
  const missing = cards.not_recorded;
  const isShort = missing === null || missing > 0 || cards.undecided > 0;
  const asksPacks = closed !== 0;
  const asksSplit = cost.split_rule === "unknown";
  // Without the number of packs nothing can be kept or sold.
  const choices: { value: Left; label: string }[] = [
    ...(closed === null ? [] : [{ value: "keep_sealed", label: "I keep them closed" } as const]),
    { value: "not_scanned", label: "Opened, but not scanned" },
    ...(closed === null ? [] : [{ value: "sold", label: "Sold" }, { value: "given_away", label: "Given away" }] as const),
  ];
  const answer = choices.some(({ value }) => value === left) ? left : "not_scanned";
  const isSold = asksPacks && answer === "sold";
  const save = () => onSave({
    ...(asksPacks && { packs_left: answer }), ...(isSold && { sold_for: (sold.value! / 100).toFixed(2) }), accept_missing_cards: isShort || (asksPacks && answer === "not_scanned"),
    ...(missing === null && number.value !== "" && { missing_cards: numberOf(number.value) }), ...(asksSplit && (each.value === "" ? { accept_unknown_split: true } : { cards_per_pack: numberOf(each.value) })),
  });
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (fieldsReady(event.currentTarget, [...(isSold ? [sold] : []), ...(missing === null ? [number] : []), ...(asksSplit ? [each] : [])])) save(); }}>
      {asksPacks && <RadioList label={closed === null ? "The other packs" : closed === 1 ? "The closed pack" : `The ${closed} closed packs`} value={answer} onChange={setLeft} options={choices} />}
      {isSold && <AmountField label="Sold for, all together" {...sold.props} />}
      {missing !== null && missing > 0 && <p>{countOf(missing, "card")} of the opened packs not recorded. {missing === 1 ? "It keeps its" : "They keep their"} share of the cost, and there is no verdict.</p>}
      {cards.undecided > 0 && <p>{countOf(cards.undecided, "card")} {cards.undecided === 1 ? "waits" : "wait"} in Review. The cost is shared again when you decide.</p>}
      {missing === null && <TextField label="Cards that were not recorded" hint="Empty if you do not know" inputMode="numeric" {...number.props} />}
      {asksSplit && <TextField label="Cards per pack" hint="Empty: the cost of each card stays unknown" inputMode="numeric" {...each.props} />}
      {!asksPacks && !isShort && <p>All cards are recorded. The result becomes final; you can open it again.</p>}
    </form>
  );
}
