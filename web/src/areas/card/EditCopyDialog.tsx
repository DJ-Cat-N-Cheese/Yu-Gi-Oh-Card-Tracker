import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import { takeChange, useCollectionChange } from "../../data/collectionChange";
import { stacksOfCard } from "../../data/copies";
import { entryOf, groupOf, type Library } from "../../data/library";
import { useFormCollection } from "../../data/openCollection";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { useCloseAfterSave, useTellBusy } from "../../ui/useTellBusy";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Note } from "../../ui/Note";
import { fieldsReady } from "../../ui/useField";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { codeOf, type CopyForm, equalStack, formOf, operationOf } from "./editCopy";
import { OtherPrinting, useOtherPrinting } from "./OtherPrinting";
import { stackWithKey } from "./pictures";
import { printingWords } from "./queries";

/** Stands for a printing that the catalog does not have. */
const OTHER = -1;

interface EditProps {
  library: Library;
  file: string;
  card: number;
  stack: number;
}

/** Changes copies: another storage, condition, language, or the printing if it was entered wrong. */
export function EditCopyDialog({ copy, onClose, ...rest }: Omit<EditProps, "stack"> & { copy: string | undefined; onClose: () => void }) {
  const [last, setLast] = useState(copy); // stays while the window closes
  if (copy !== undefined && copy !== last) setLast(copy);
  const form = useId();
  const [busy, setBusy] = useState(false);
  const [merges, setMerges] = useState(false);
  const close = () => {
    setMerges(false);
    onClose();
  };
  return (
    <Dialog
      open={copy !== undefined}
      onClose={close}
      title={merges ? "You already have this copy" : "Edit copy"}
      actions={
        <>
          <Button onClick={() => (merges ? setMerges(false) : close())}>{merges ? "Go back" : "Cancel"}</Button>
          <Button look="main" type="submit" form={form} busy={busy}>{merges ? "Count together" : "Save copy"}</Button>
        </>
      }
    >
      {last !== undefined && <Edited key={last} {...rest} copy={last} id={form} merges={merges} onMerges={setMerges} onBusy={setBusy} onDone={close} />}
    </Dialog>
  );
}

interface EditFormProps extends EditProps {
  id: string;
  merges: boolean;
  onMerges: (merges: boolean) => void;
  onBusy: (busy: boolean) => void;
  onDone: () => void;
}

/** Works with the library and the collection as they were when the window opened: positions in a newer one can be other copies. */
function Edited({ library, copy, ...rest }: Omit<EditFormProps, "stack"> & { copy: string }) {
  const [start] = useState(() => ({ library, stack: stackWithKey(library, rest.card, copy) }));
  const { file } = useFormCollection(rest.file);
  if (start.stack === undefined) return <p>These copies are not in the collection any more.</p>;
  return <EditForm {...rest} file={file!} library={start.library} stack={start.stack} />;
}

function EditForm({ library, file, card, stack, id, merges, onMerges, onBusy, onDone }: EditFormProps) {
  const { vocabulary, storages, stacks, cards } = library;
  const client = useQueryClient();
  // As it was when the window opened: the server refuses if somebody else changed it since.
  const [start] = useState(() => ({ library, stack, form: formOf(library, stack), entry: entryOf(library, stack) }));
  const [chosen, setForm] = useState<CopyForm>(start.form);
  const [other, setOther] = useState(false);
  // What the copy has now, so that a wrong letter is quickly put right.
  const byHand = useOtherPrinting(library, other, card, chosen.language, { code: stacks.code[stack]!, rarity: library.rarities[library.printings.rarity[start.form.printing]!]!.label });
  const form: CopyForm = byHand.typed ? { ...chosen, printing: start.form.printing, typed: byHand.typed } : chosen;
  const set = (changes: Partial<CopyForm>) => setForm({ ...chosen, ...changes });
  const all = start.form.quantity;
  const storageKept = form.storage === "" || storages.some(({ name }) => name === form.storage);
  const close = useCloseAfterSave(onDone);
  const change = useCollectionChange<{ form: CopyForm }>({
    send: ({ form: wanted }, once) => {
      return takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file }, query: { response: "summary" } },
        body: { operations: [operationOf(start.library, start.stack, wanted, start.entry)], description: `Edit ${cards.name[card]}` }, headers: once,
      })));
    },
    onSaved: (saved, { form: wanted }) => {
      sayDone(client, wanted.storage !== start.form.storage && wanted.storage ? `Moved ${counted(wanted.quantity, "copy")} to ${wanted.storage}` : `${counted(wanted.quantity, "copy")} changed`, saved);
      close();
    },
  });
  useTellBusy(change.busy, onBusy);
  const twin = equalStack(library, stack, form, stacksOfCard(library, card));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!merges && !fieldsReady(event.currentTarget, byHand.fields)) return;
    if (JSON.stringify(form) === JSON.stringify(start.form)) return onDone();
    if (twin !== undefined && !merges) return onMerges(true);
    change.run({ form });
  };
  if (merges && twin !== undefined) {
    const there = stacks.quantity[twin]!;
    return (
      <form id={id} onSubmit={submit}>
        <p>
          <b>{[codeOf(library, stack, form), vocabulary.languages.find((one) => one.id === form.language)?.label, form.condition].join(", ")}</b> in {form.storage || "no storage"} is already there {there === 1 ? "once" : `${there} times`}.
        </p>
        <Note>{there + form.quantity} copies in one line. Each purchase keeps its own cost.</Note>
        <NotSavedNote change={change} />
      </form>
    );
  }
  return (
    <form id={id} className="card-form" onSubmit={submit}>
      <Select label="Printing" value={other ? OTHER : form.printing} onChange={(event) => {
        const printing = Number(event.target.value);
        setOther(printing === OTHER);
        if (printing !== OTHER) set({ printing });
      }}>
        {[...groupOf(library.printingsOfCard, card)].map((one) => <option key={one} value={one}>{printingWords(library, one)}</option>)}
        <option value={OTHER}>Not in this list</option>
      </Select>
      {other && <OtherPrinting library={library} other={byHand} />}
      <Select label="Language" value={form.language} onChange={(event) => set({ language: event.target.value })}>
        {!vocabulary.languages.some((one) => one.id === form.language) && <option>{form.language}</option>}
        {vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Condition" value={form.condition} onChange={(event) => set({ condition: event.target.value })}>
        {vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Storage" value={form.storage} onChange={(event) => set({ storage: event.target.value, position: "" })}>
        <option value="">No storage</option>
        {!storageKept && <option>{form.storage}</option>}
        {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
      </Select>
      {form.storage && <TextField label="Slot or section" hint="For example P1-S1. May stay empty." value={form.position} onChange={(event) => set({ position: event.target.value })} />}
      <CheckBox label="1st edition" checked={form.firstEdition} onChange={(event) => set({ firstEdition: event.target.checked })} />
      {all > 1 && (
        <div className="card-form-number">
          <span aria-hidden="true">Change how many of {all}</span>
          <Stepper label={`Change how many of ${all}`} value={form.quantity} min={1} max={all} onChange={(quantity) => set({ quantity })} />
        </div>
      )}
      <NotSavedNote change={change} />
    </form>
  );
}
