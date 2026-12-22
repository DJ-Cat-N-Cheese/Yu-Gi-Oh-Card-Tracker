import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { takeChange, useCollectionChange } from "../../data/collectionChange";
import { BEST_KNOWN } from "../../data/copies";
import { groupOf, type Library, printingName } from "../../data/library";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { codeForLanguage } from "../../data/setCodes";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { fieldsReady, useField } from "../../ui/useField";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";

interface AddCopyProps {
  library: Library;
  file: string;
  card: number;
  /** Only if somebody opened the page from exactly this printing or chose it there; otherwise the choice is open. */
  printing: number | undefined;
}

/** Adds copies of a card. The window stays open until they are saved. */
export function AddCopyDialog({ open, onClose, ...rest }: AddCopyProps & { open: boolean; onClose: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add copy"
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button look="main" type="submit" form={form} busy={busy}>Add</Button>
        </>
      }
    >
      <AddCopyForm {...rest} id={form} onBusy={setBusy} onDone={onClose} />
    </Dialog>
  );
}

function AddCopyForm({ library, file, card, printing, id, onBusy, onDone }: AddCopyProps & { id: string; onBusy: (busy: boolean) => void; onDone: () => void }) {
  const { vocabulary, cards, storages } = library;
  const client = useQueryClient();
  const last = usePreferences()?.new_copies;
  const remember = useRememberChoice();
  const chosen = useField(printing === undefined ? "" : `${printing}`, (value) => (value ? undefined : "Choose the printing you have"));
  const [language, setLanguage] = useState(last?.language ?? "EN");
  const [condition, setCondition] = useState(last?.condition ?? BEST_KNOWN);
  const [first, setFirst] = useState(false); // never preselected: it is worth money and easily overlooked
  const [storage, setStorage] = useState(storages.some(({ name }) => name === last?.storage) ? last!.storage! : "");
  const [quantity, setQuantity] = useState(1);
  const add = useCollectionChange<components["schemas"]["CardAddRequest"]>({
    send: (body, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/cards", { params: { path: { filename: file }, query: { response: "summary" } }, body, headers: once }))),
    onSaved: (saved, { quantity: added, storage_location: place }) => {
      onBusy(false);
      sayDone(client, `${counted(added, "copy")} added${place ? ` to ${place}` : ""}`, saved, { kind: "added", count: added, all: (count) => `${counted(count, "copy")} added` });
      onDone();
    },
    onNotSaved: () => onBusy(false),
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [chosen])) return;
    const { code, rarity, image } = printingName(library, Number(chosen.value));
    onBusy(true);
    remember({ new_copies: { language, condition, storage: storage || null } });
    add.run({
      card_id: cards.id[card]!, set_code: codeForLanguage(code, language, vocabulary.regions), rarity, image_id: image ?? cards.images[card]![0] ?? null,
      quantity, language, condition, first_edition: first, storage_location: storage || null,
    });
  };
  return (
    <form id={id} className="card-add" onSubmit={submit}>
      <Select label="Printing" value={chosen.value} error={chosen.props.error} onChange={(event) => chosen.set(event.target.value)}>
        {printing === undefined && <option value="" disabled>Choose a printing</option>}
        {[...groupOf(library.printingsOfCard, card)].map((one) => {
          const { code, rarity, image } = printingName(library, one);
          const art = cards.images[card]!.indexOf(image ?? -1);
          return <option key={one} value={one}>{`${code}, ${rarity}${art > 0 ? `, artwork ${art + 1}` : ""}`}</option>;
        })}
      </Select>
      <Select label="Language" value={language} onChange={(event) => setLanguage(event.target.value)}>
        {vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Condition" value={condition} onChange={(event) => setCondition(event.target.value)}>
        {vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Storage" value={storage} onChange={(event) => setStorage(event.target.value)}>
        <option value="">No storage</option>
        {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
      </Select>
      <CheckBox label="1st edition" checked={first} onChange={(event) => setFirst(event.target.checked)} />
      <div className="card-add-number"><span aria-hidden="true">Copies</span><Stepper label="Copies" value={quantity} min={1} onChange={setQuantity} /></div>
      <NotSavedNote change={add} />
    </form>
  );
}
