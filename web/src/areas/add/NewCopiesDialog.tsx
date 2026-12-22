import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useEffectEvent, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { collectionQuery } from "../../data/catalog";
import { useChange } from "../../data/change";
import { nameProblem, setCollections } from "../../data/collectionNames";
import type { Library } from "../../data/library";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { say } from "../../ui/say";
import { fieldsReady, useField } from "../../ui/useField";
import type { NewCopies } from "./copies";

const FORM = "new-copies";
/** No file has this name. */
const NEW = "/new";

interface Props {
  library: Library;
  copies: NewCopies;
  onChoose: (copies: NewCopies) => void;
  onClose: () => void;
}

/** Where new copies go and what they are. */
export function NewCopiesDialog({ open, ...rest }: Props & { open: boolean }) {
  return (
    <Dialog open={open} onClose={rest.onClose} title="New copies" actions={<><Button onClick={rest.onClose}>Cancel</Button><Button look="main" type="submit" form={FORM}>Done</Button></>}>
      <CopiesForm {...rest} />
    </Dialog>
  );
}

function CopiesForm({ library: { vocabulary }, copies, onChoose, onClose }: Props) {
  const { file, files = [], choose } = useOpenCollection();
  const client = useQueryClient();
  const [into, setInto] = useState(file ?? NEW);
  const [language, setLanguage] = useState(copies.language);
  const [condition, setCondition] = useState(copies.condition);
  const [firstEdition, setFirstEdition] = useState(copies.firstEdition);
  const [place, setPlace] = useState(copies.storage ?? "");
  const [isDone, setIsDone] = useState(false);
  const isNew = into === NEW;
  const name = useField("", (text) => (isNew ? nameProblem(text, files) : undefined));
  const collection = useQuery({ ...collectionQuery(into), enabled: !isNew });
  const storages = isNew ? [] : (collection.data?.storages ?? []);
  const finish = (target: string) => {
    if (target !== file) {
      choose(target);
      say(`${collectionName(target)} is open now`);
    }
    onChoose({ language, condition, firstEdition, storage: storages.some((one) => one.name === place) ? place : null });
    onClose();
  };
  const create = useChange<{ name: string }, unknown>({
    send: (body, once) => take(api.POST("/api/v1/collections", { body, headers: once })),
    refreshes: ["collections"],
    onSaved: (_, { name: called }) => {
      const made = `${called}.json`;
      // It is only open once it is in the list; until then a tap would add to the one before.
      setCollections(client, (known) => (known.includes(made) ? known : [...known, made]));
      finish(made);
    },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [name])) return;
    if (isNew) create.run({ name: name.value.trim() });
    else if (place !== "" && collection.isPending) setIsDone(true);
    else finish(into);
  };
  // Whether this collection has the storage is only known when it is loaded.
  const isReady = isDone && !isNew && !collection.isPending;
  const goOn = useEffectEvent(() => finish(into));
  useEffect(() => {
    if (isReady) goOn();
  }, [isReady]);
  return (
    <form id={FORM} className="add-form" onSubmit={submit}>
      <Select label="Collection" hint={into === file ? undefined : "It is opened, on every page"} value={into} onChange={(event) => { setInto(event.target.value); setIsDone(false); }}>
        {files.map((one) => <option key={one} value={one}>{collectionName(one)}</option>)}
        <option value={NEW}>New collection</option>
      </Select>
      {isNew && <TextField label="Name of the collection" autoComplete="off" {...name.props} />}
      <Select label="Language" value={language} onChange={(event) => setLanguage(event.target.value)}>
        {vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Condition" value={condition} onChange={(event) => setCondition(event.target.value)}>
        {vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      {!isNew && (
        <Select label="Storage" hint={collection.isPending ? "Its storages are loading" : undefined} value={storages.some((one) => one.name === place) ? place : ""} error={collection.error ? `The storages could not be loaded. ${messageOf(collection.error)}` : undefined} onChange={(event) => setPlace(event.target.value)}>
          <option value="">No storage</option>
          {storages.map((one) => <option key={one.name} value={one.name}>{one.name}</option>)}
        </Select>
      )}
      <CheckBox label="1st edition" checked={firstEdition} onChange={(event) => setFirstEdition(event.target.checked)} />
      <NotSavedNote change={create} />
    </form>
  );
}
