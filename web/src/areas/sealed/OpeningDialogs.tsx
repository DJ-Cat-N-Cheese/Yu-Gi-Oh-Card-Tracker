import { useState } from "react";

import { useOpenLibrary } from "../../data/openLibrary";
import { onceKnown, type OpeningDetail, useAsOpened, useHeld } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, DateField, RadioList, Select, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import { useFresh } from "./data";
import { numberOf, wholeNumber } from "./ProductDialog";
import { type Act, useOpeningAct } from "./useOpening";
import { countOf } from "./words";

interface Common { open: boolean; opening: OpeningDetail; onClose: () => void }

const CHANGE = "sealed-change";
export function ChangeOpeningDialog({ open, opening, onClose }: Common) {
  const act = useOpeningAct(opening, onClose);
  return (
    <Dialog open={open} onClose={onClose} title="Change the opening" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={CHANGE} busy={act.busy}>Save</Button></>}>
      <NotSavedNote change={act} />
      <ChangeForm opening={opening} onSave={(body) => (Object.keys(body).length === 0 ? onClose() : onceKnown(act)({ do: "change", body, say: `Changed ${body.name ?? opening.name}` }))} />
    </Dialog>
  );
}

/** Sends only what was changed, so that what another device changed meanwhile stays. */
function ChangeForm({ opening, onSave }: { opening: OpeningDetail; onSave: (body: Extract<Act, { do: "change" }>["body"]) => void }) {
  const { library } = useOpenLibrary();
  const { packs, cost, cards } = opening;
  const [seen] = useState({ name: opening.name, packs: `${packs.total ?? ""}`, cards: `${packs.cards_per_pack ?? ""}`, date: opening.opened_on, language: opening.language ?? "", method: cost.method });
  const hasPacks = packs.total !== 0;
  const name = useField(seen.name, (text) => (text.trim() ? undefined : "Enter a name"));
  const total = useField(seen.packs, wholeNumber(0, seen.packs === ""));
  const each = useField(seen.cards, wholeNumber(1, seen.cards === ""));
  const date = useDay({ past: true, start: seen.date });
  const [language, setLanguage] = useState(seen.language);
  const [method, setMethod] = useState(seen.method);
  const asksMissing = cards.not_recorded === null || cards.not_recorded > 0;
  const missing = useAmount({ optional: true });
  const save = () => onSave({
    ...(name.value.trim() !== seen.name && { name: name.value.trim() }), ...(hasPacks && total.value !== seen.packs && { packs: numberOf(total.value) }),
    ...(hasPacks && each.value !== seen.cards && { cards_per_pack: numberOf(each.value) }), ...(date.value && date.value !== seen.date && { date: date.value }),
    ...(language !== seen.language && { language }), ...(method !== seen.method && { method }), ...(missing.value !== null && { unrecorded_value: (missing.value / 100).toFixed(2) }),
  });
  return (
    <form id={CHANGE} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (fieldsReady(event.currentTarget, [name, ...(hasPacks ? [total, each] : []), date, missing])) save(); }}>
      <TextField label="Name" autoComplete="off" maxLength={200} {...name.props} />
      {hasPacks && <div className="sealed-pair"><TextField label="Packs" inputMode="numeric" {...total.props} /><TextField label="Cards per pack" inputMode="numeric" {...each.props} /></div>}
      <div className="sealed-pair">
        <DateField label="Opened on" {...date.props} />
        <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>
          {seen.language === "" && <option value="">Not said</option>}
          {library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
        </Select>
      </div>
      <RadioList label="Share the cost" value={method} onChange={setMethod} options={[{ value: "value", label: "By market value" }, { value: "equal", label: "The same for every card" }]} />
      {asksMissing && <AmountField label="Value of one missing card" hint="Empty: not said" {...missing.props} />}
    </form>
  );
}

export function PacksDialog({ open, opening, back, onClose }: Common & { back: boolean }) {
  const act = useOpeningAct(opening, onClose);
  const isLocked = act.problem?.saved === "unknown";
  const isBack = useHeld(useAsOpened(open, back) ?? false, act);
  const { taken_out: out, unopened } = useHeld(useAsOpened(open, opening.packs) ?? opening.packs, act);
  const most = Math.max(1, isBack ? out : (unopened ?? 0));
  const [typed, setTyped] = useState(1);
  useFresh(open, () => { if (!isLocked) setTyped(1); });
  const packs = Math.min(typed, most);
  const text = countOf(packs, "pack");
  return (
    <Dialog
      open={open} onClose={onClose} title={isBack ? "Put packs back" : "Take packs out"}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" busy={act.busy} onClick={() => onceKnown(act)(isBack ? { do: "back", packs, say: `Put ${text} back into ${opening.name}` } : { do: "take", packs, say: `Took ${text} out of ${opening.name}` })}>{isBack ? "Put back" : "Take out"} {text}</Button></>}
    >
      <NotSavedNote change={act} />
      <div className="sealed-line"><span>Packs <small>of {most}</small></span><Stepper label="Packs" disabled={isLocked} min={1} max={most} value={packs} onChange={setTyped} /></div>
      <p className="small">{isBack ? "Only packs that are still closed can go back." : "They become closed packs of their own, with their share of the price."}</p>
    </Dialog>
  );
}
