import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useLayoutEffect, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { collectionQuery } from "../../data/catalog";
import { takeChange, useCollectionChange } from "../../data/collectionChange";
import { BEST_KNOWN } from "../../data/copies";
import { useChosenStorage } from "../../data/chosenStorage";
import { groupOf, idOfPrinting, isMissing, type Library, printingName, printingWithId } from "../../data/library";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { fileNow } from "../../data/renames";
import { codeForLanguage } from "../../data/setCodes";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { useCloseAfterSave, useTellBusy } from "../../ui/useTellBusy";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { fieldsReady, useField } from "../../ui/useField";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { OtherPrinting, useOtherPrinting } from "./OtherPrinting";

/** Stands for a printing that the catalog does not have. No printing has such an id. */
const OTHER = "other";

interface AddCopyProps {
  library: Library;
  /** The open collection. It is where the copies go, unless another one is chosen in the window. */
  file: string;
  card: number;
  /** Its id, only if somebody opened the page from exactly this printing or chose it there; otherwise the choice is open. */
  printing: string | undefined;
}

/** Adds copies of a card. The window stays open until they are saved. */
export function AddCopyDialog({ open, onClose, ...rest }: AddCopyProps & { open: boolean; onClose: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  // Until the storages of the collection are there nothing can be saved, and a press would be lost.
  const [isLoading, setLoading] = useState(true);
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add copy"
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button look="main" type="submit" form={form} busy={busy} disabled={isLoading}>Add</Button>
        </>
      }
    >
      <AddCopyForm {...rest} id={form} onBusy={setBusy} onLoading={setLoading} onDone={onClose} />
    </Dialog>
  );
}

interface Addition {
  file: string; // a part of the change: the same copies in another collection are another change
  body: components["schemas"]["CardAddRequest"];
}

function AddCopyForm({ library, file, card, printing, id, onBusy, onLoading, onDone }: AddCopyProps & { id: string; onBusy: (busy: boolean) => void; onLoading: (isLoading: boolean) => void; onDone: () => void }) {
  const { vocabulary, cards } = library;
  const client = useQueryClient();
  const last = usePreferences()?.new_copies;
  const remember = useRememberChoice();
  const { files = [file], replaced } = useOpenCollection();
  // It follows the page until somebody chooses here, or the copies are on their way.
  const [chosenFile, setFile] = useState<string>();
  const [opened, setOpened] = useState(file);
  if (opened !== file && (fileNow(opened) === file || (files.includes(opened) && replaced !== opened))) setOpened(file); // not when it is gone
  const target = chosenFile ?? opened;
  const into = { value: target, problem: files.includes(target) ? undefined : "This collection is gone. Choose another one", show: () => undefined };
  // The printing is kept by its name. Its position can belong to another printing after any change.
  const all = [...groupOf(library.printingsOfCard, card)];
  const chosen = useField(printing ?? (all.length === 0 ? OTHER : ""), (one) => (one === OTHER || (one && printingWithId(library, card, one) !== undefined) ? undefined : "Choose the printing you have"));
  const other = chosen.value === OTHER;
  const [language, setLanguage] = useState(last?.language ?? "EN");
  const byHand = useOtherPrinting(library, other, card, language);
  const [condition, setCondition] = useState(last?.condition ?? BEST_KNOWN);
  const [first, setFirst] = useState(false); // never preselected: it is worth money and easily overlooked
  const [place, setPlace] = useState(last?.storage ?? "");
  const [quantity, setQuantity] = useState(1);
  const collection = useQuery({ ...collectionQuery(into.value), enabled: !into.problem });
  const storages = collection.data?.storages ?? [];
  const { storage, gone } = useChosenStorage(into.value, collection.data?.storages, place || null);
  const close = useCloseAfterSave(onDone);
  const add = useCollectionChange<Addition>({
    send: ({ file: filename, body }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/cards", { params: { path: { filename }, query: { response: "summary" } }, body, headers: once }))),
    onSaved: (saved, { file: filename, body: { quantity: added, storage_location: stored } }) => {
      const where = [stored, filename !== file && collectionName(filename)].filter(Boolean).join(", ");
      sayDone(client, `${counted(added, "copy")} added${where ? ` to ${where}` : ""}`, saved, { kind: "added", count: added, all: (count) => `${counted(count, "copy")} added` });
      close();
    },
  });
  useTellBusy(add.busy, onBusy);
  const isLoading = !into.problem && collection.isPending; // failed, it says so below
  useLayoutEffect(() => onLoading(isLoading), [isLoading, onLoading]);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [into, chosen, ...byHand.fields]) || collection.isPending) return;
    // A typed code is taken as the form shows it; the one of the catalog may be of another language.
    const listed = other ? undefined : printingWithId(library, card, chosen.value)!;
    const known = listed === undefined ? undefined : printingName(library, listed);
    const { code, rarity, image } = known ? { ...known, code: codeForLanguage(known.code, language, vocabulary.regions) } : { ...byHand.typed!, image: null };
    setFile(into.value);
    remember({ new_copies: { language, condition, storage } });
    add.run({
      file: into.value,
      body: {
        card_id: cards.id[card]!, set_code: code, exact_code: true, not_in_catalog: listed === undefined || isMissing(library, listed), rarity, image_id: image ?? cards.images[card]![0] ?? null,
        quantity, language, condition, first_edition: first, storage_location: storage,
      },
    });
  };
  const options = new Map(all.map((one) => {
    const { code, rarity, image } = printingName(library, one);
    const art = cards.images[card]!.indexOf(image ?? -1);
    return [idOfPrinting(library, one), `${code}, ${rarity}${art > 0 ? `, artwork ${art + 1}` : ""}`];
  }));
  return (
    <form id={id} className="card-add" onSubmit={submit}>
      <Select label="Collection" value={into.problem ? "" : into.value} error={into.problem} onChange={(event) => setFile(event.target.value)}>
        {into.problem && <option value="" disabled>Choose a collection</option>}
        {files.map((name) => <option key={name} value={name}>{collectionName(name)}</option>)}
      </Select>
      <Select label="Printing" value={chosen.problem ? "" : chosen.value} error={chosen.props.error} onChange={(event) => chosen.set(event.target.value)}>
        {chosen.problem && <option value="" disabled>Choose a printing</option>}
        {[...options].map(([one, name]) => <option key={one} value={one}>{name}</option>)}
        <option value={OTHER}>Not in this list</option>
      </Select>
      {other && <OtherPrinting library={library} other={byHand} />}
      <Select label="Language" value={language} onChange={(event) => setLanguage(event.target.value)}>
        {vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Condition" value={condition} onChange={(event) => setCondition(event.target.value)}>
        {vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Storage" value={storage ?? ""} hint={gone && `'${gone}' was deleted`} error={collection.error ? `The storages could not be loaded. ${messageOf(collection.error)}` : undefined} onChange={(event) => setPlace(event.target.value)}>
        <option value="">No storage</option>
        {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
      </Select>
      <CheckBox label="1st edition" checked={first} onChange={(event) => setFirst(event.target.checked)} />
      <div className="card-add-number"><span aria-hidden="true">Copies</span><Stepper label="Copies" value={quantity} min={1} onChange={setQuantity} /></div>
      <NotSavedNote change={add} />
    </form>
  );
}
