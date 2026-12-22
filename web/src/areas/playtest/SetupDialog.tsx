import { useId, useState } from "react";

import type { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, RadioList, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Segmented } from "../../ui/Segmented";
import { VIEWS } from "./Controls";
import { type DeckName, deckId, deckRef } from "./data";
import type { Duel, Setup } from "./duel";

export type Start = ReturnType<typeof useChange<Setup, Duel>>;

export function SetupDialog({ decks, first, start, onClose }: { decks: readonly DeckName[]; first: Setup; start: Start; onClose: () => void }) {
  const form = useId();
  const [you, setYou] = useState<string | null>(deckId(first.you));
  const [other, setOther] = useState<string | null>(first.other ? deckId(first.other) : null);
  const [alone, setAlone] = useState(!first.other);
  const [starts, setStarts] = useState(first.first ?? "p1");
  const [view, setView] = useState(first.view ?? "both");
  const [seed, setSeed] = useState("");
  const [missing, setMissing] = useState(false);
  const options = decks.map(({ id, name, folder }) => ({ value: id, label: name, ...(folder && { detail: folder }) }));
  return (
    <Dialog
      open
      onClose={onClose}
      title="Set up the game"
      actions={
        <>
          <Button look="quiet" onClick={onClose}>Cancel</Button>
          <Button look="main" type="submit" form={form} busy={start.busy}>Start</Button>
        </>
      }
    >
      <form
        id={form}
        className="playtest-form"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (!you || (!alone && !other)) return setMissing(true);
          start.run({ you: deckRef(you), other: alone ? null : deckRef(other!), first: starts, view, ...(seed.trim() && { seed: seed.trim() }) });
        }}
      >
        <Combobox label="Your deck" placeholder="Choose a deck" options={options} value={you} onChange={setYou} />
        {missing && !you && <p className="field-error">Choose your deck.</p>}
        {!alone && <Combobox label="Other side" placeholder="Choose a deck" options={options} value={other} onChange={setOther} />}
        {missing && !alone && !other && <p className="field-error">Choose a deck, or play alone.</p>}
        <CheckBox label="Play alone, the other side is empty" checked={alone} onChange={(event) => setAlone(event.target.checked)} />
        <div className="playtest-field"><b aria-hidden="true">Who starts</b><Segmented label="Who starts" value={starts} options={[{ value: "p1", label: "Me" }, { value: "p2", label: "Other" }]} onChange={setStarts} /></div>
        <RadioList label="View" value={view} options={VIEWS.map(({ value, label, hint }) => ({ value, label: <>{label} <small>{hint}</small></> }))} onChange={setView} />
        <TextField label="Shuffle number, for the same order again" placeholder="A new order" autoComplete="off" maxLength={100} value={seed} onChange={(event) => setSeed(event.target.value)} />
        <NotSavedNote change={start} />
      </form>
    </Dialog>
  );
}
