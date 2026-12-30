import { useQuery } from "@tanstack/react-query";
import { useLayoutEffect, useState } from "react";

import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { collectionQuery } from "../../data/catalog";
import { BEST_KNOWN } from "../../data/copies";
import { useChosenStorage } from "../../data/chosenStorage";
import { useOpenLibrary } from "../../data/openLibrary";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import type { OpeningDetail } from "../../data/openings";
import { usePreferences } from "../../data/preferences";
import { sessionQuery } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select } from "../../ui/Field";

const FORM = "sealed-tick";
export type Into = components["schemas"]["NewCopiesInput"];
export const intoText = ({ collection, storage, language, condition, first_edition: first }: Into): string =>
  [storage ? `${collectionName(collection)}, ${storage}` : collectionName(collection), language, condition, first && "1st edition"].filter(Boolean).join(", ");

interface TickProps { opening: OpeningDetail; start: Into | undefined; onChoose: (into: Into) => void }
/** Where ticked cards go and what they are. Asked with the first one, and kept for the others. */
export function TickDialog({ open, onClose, isFirst, ...rest }: TickProps & { open: boolean; isFirst: boolean; onClose: () => void }) {
  // Until the storages of the collection are there nothing can be saved, and a press would be lost.
  const [isLoading, setLoading] = useState(true);
  return (
    <Dialog
      open={open} onClose={onClose} title="Where do these cards go?"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={FORM} disabled={isLoading}>{isFirst ? "Add to the collection" : "Save"}</Button></>}
    >
      <Fields {...rest} onLoading={setLoading} />
    </Dialog>
  );
}

function Fields({ opening, start, onChoose, onLoading }: TickProps & { onLoading: (isLoading: boolean) => void }) {
  const { library } = useOpenLibrary();
  const last = usePreferences()?.new_copies;
  const session = useQuery(sessionQuery).data;
  const { file, files = [], asks } = useOpenCollection();
  // The scanned cards of it are in the collection of the scan session, so the others belong there too.
  const isScanned = session?.products.scanning_into === opening.id || opening.pulls.some(({ source_ref: ref }) => ref && !ref.startsWith("tick:"));
  const [chosen, setFile] = useState(start?.collection);
  const wanted = chosen ?? (isScanned ? session?.target.collection : asks ? undefined : file);
  const collection = wanted && files.includes(wanted) ? wanted : ""; // if it is gone, no other one is taken for it
  const [language, setLanguage] = useState(start?.language ?? opening.language ?? last?.language ?? "EN");
  const [condition, setCondition] = useState<string>(start?.condition ?? last?.condition ?? BEST_KNOWN);
  const [first, setFirst] = useState(start?.first_edition ?? false); // never preselected: it is worth money and easily overlooked
  const [place, setPlace] = useState((start ? start.storage : last?.storage) ?? "");
  const { data, error, isPending } = useQuery({ ...collectionQuery(collection), enabled: collection !== "" });
  const storages = data?.storages ?? [];
  const { storage, gone } = useChosenStorage(collection, data?.storages, place || null);
  const isLoading = collection !== "" && isPending;
  useLayoutEffect(() => onLoading(isLoading), [isLoading, onLoading]);
  const submit = () => {
    if (collection === "" || isPending) return;
    onChoose({ collection, storage, language, condition: condition as Into["condition"], first_edition: first });
  };
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); submit(); }}>
      <p className="small">Asked once. Cards you scanned already are not added again.</p>
      <Select label="Collection" value={collection} error={collection !== "" ? undefined : files.length === 0 ? "There is no collection yet. Make one first" : "Choose a collection"} onChange={({ target }) => setFile(target.value)}>
        {collection === "" && <option value="" disabled>Choose</option>}
        {files.map((name) => <option key={name} value={name}>{collectionName(name)}</option>)}
      </Select>
      <Select label="Storage" value={storage ?? ""} hint={gone && `'${gone}' was deleted`} error={error ? `The storages could not be loaded. ${messageOf(error)}` : undefined} onChange={({ target }) => setPlace(target.value)}>
        <option value="">No storage</option>
        {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
      </Select>
      <div className="sealed-pair">
        <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>
          {library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
        </Select>
        <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}>
          {library?.vocabulary.conditions.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
        </Select>
      </div>
      <CheckBox label="1st edition" checked={first} onChange={({ target }) => setFirst(target.checked)} />
    </form>
  );
}
