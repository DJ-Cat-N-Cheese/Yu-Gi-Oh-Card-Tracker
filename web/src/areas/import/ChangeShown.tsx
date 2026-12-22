import { type FormEvent, useId, useState } from "react";

import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { type Draft, type RowChange, type RowFilter, useDraftChange } from "./data";
import { storageNames } from "./Options";
import { some } from "./words";

const KEEP = "\nkeep";
interface Props { draft: Draft; library: Library | undefined; filter: RowFilter }

/** The same change for every row the list shows, also for those further down that are not loaded yet. */
export function ChangeShown({ open, count, onClose, ...rest }: Props & { open: boolean; count: number; onClose: () => void }) {
  const form = useId();
  const change = useDraftChange(rest.draft.id, onClose);
  return (
    <Dialog open={open} onClose={onClose} title={`Change ${some(count, "row")}`} actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>Change</Button></>}>
      <Form id={form} change={change} onNothing={onClose} {...rest} />
    </Dialog>
  );
}

function Form({ id, draft, library, filter, change, onNothing }: Props & { id: string; change: ReturnType<typeof useDraftChange>; onNothing: () => void }) {
  const [take, setTake] = useState(KEEP);
  const [storage, setStorage] = useState(KEEP);
  const [condition, setCondition] = useState(KEEP);
  const [language, setLanguage] = useState(KEEP);
  const [edition, setEdition] = useState(KEEP);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const what: RowChange = {
      ...(take !== KEEP && { exclude: take === "out" }), ...(storage !== KEEP && { storage: storage || null }), ...(condition !== KEEP && { condition }),
      ...(language !== KEEP && { language }), ...(edition !== KEEP && { first_edition: edition === "first" }),
    };
    if (Object.keys(what).length === 0) return onNothing();
    // Only cards have these; a storage or a sleeve among the rows stays what it is.
    const ofCards = storage !== KEEP || condition !== KEEP || edition !== KEEP || language !== KEEP;
    change.run({ filter: { ...filter, ...(ofCards && { kind: ["card"] }) }, change: what });
  };
  const keep = <option value={KEEP}>Leave as it is</option>;
  return (
    <form id={id} className="import-form" onSubmit={submit}>
      <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}>{keep}<option value="">{draft.options.default_storage ? `The usual one, ${draft.options.default_storage}` : "No storage"}</option>{storageNames(draft, library).map((name) => <option key={name} value={name}>{name}</option>)}</Select>
      <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}>{keep}{library?.vocabulary.conditions.map(({ id: value, label }) => <option key={value} value={value}>{label}</option>)}</Select>
      <div className="import-pair">
        <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>{keep}{library?.vocabulary.languages.map(({ id: value, label }) => <option key={value} value={value}>{label}</option>)}</Select>
        <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>{keep}<option value="unlimited">Unlimited</option><option value="first">1st Edition</option></Select>
      </div>
      <Select label="Import" value={take} onChange={({ target }) => setTake(target.value)}>{keep}<option value="in">Take them in</option><option value="out">Leave them out</option></Select>
      <NotSavedNote change={change} />
    </form>
  );
}
