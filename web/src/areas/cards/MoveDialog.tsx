import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { takeChange, useCollectionChange } from "../../data/collectionChange";
import type { Library } from "../../data/library";
import { usePreferences, useRememberChoice, withStorage } from "../../data/preferences";
import { fold } from "../../data/text";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { SearchInput, TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { Segmented } from "../../ui/Segmented";
import { fieldsReady, useField } from "../../ui/useField";
import { copiesIn, MOST_AT_ONCE, moveOperations, toMove } from "./selection";

const SEARCH_FROM = 8;

interface MoveProps {
  library: Library;
  file: string;
  /** The copies to move. */
  stacks: number[];
  onDone: () => void;
}

/** Where to: the three storages used last, then all of them, then a new one. Nothing is chosen in advance. */
export function MoveDialog({ open, onClose, ...rest }: MoveProps & { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} title={`Move ${counted(copiesIn(rest.library, rest.stacks), "copy")} to`} actions={<Button onClick={onClose}>Cancel</Button>}>
      <Places {...rest} />
    </Dialog>
  );
}

function Places({ library, file, stacks, onDone }: MoveProps) {
  const { storages } = library;
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const [text, setText] = useState("");
  const [creating, setCreating] = useState(storages.length === 0);
  const name = useField("", (value) => (value.trim() === "" ? "Enter a name" : storages.some((one) => fold(one.name) === fold(value)) ? "There is a storage with this name" : undefined));
  const [type, setType] = useState<"Binder" | "Box">("Box");
  const move = useCollectionChange<{ library: Library; stacks: number[]; to: string | null }>({
    send: ({ library: seen, stacks: chosen, to }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file }, query: { response: "summary" } },
        body: { operations: moveOperations(seen, chosen, to), description: `Move ${counted(copiesIn(seen, chosen), "copy")} to ${to ?? "no storage"}` },
        headers: once,
      }))),
    onSaved: (saved, { library: seen, stacks: chosen, to }) => {
      const count = copiesIn(seen, chosen);
      if (to) remember({ recent_storages: withStorage(preferences, to) });
      sayDone(client, to ? `Moved ${counted(count, "copy")} to ${to}` : `Took ${counted(count, "copy")} out of storage`, saved, { kind: "moved", count, all: (all) => `Moved ${counted(all, "copy")}` });
      onDone();
    },
  });
  const create = useCollectionChange<{ name: string; type: string }>({
    send: (body, once) => takeChange(take(api.POST("/api/v1/collections/{filename}/storage", { params: { path: { filename: file }, query: { response: "summary" } }, body: { ...body, description: "", layout_type: "none" }, headers: once }))),
    onSaved: (_, { name: made }) => go(made),
  });
  const go = (to: string | null) => {
    const left = toMove(library, stacks, to);
    if (left.length === 0) return onDone(); // all of them are there already
    move.run({ library, stacks: left, to });
  };
  if (stacks.length > MOST_AT_ONCE) return <p>These are {stacks.length.toLocaleString("en-US")} kinds of copies. At most {MOST_AT_ONCE.toLocaleString("en-US")} can be moved in one step, so that Undo can bring back all of them. Filter the list, then move the rest.</p>;

  const recent = (preferences?.recent_storages ?? []).filter((one) => storages.some((storage) => storage.name === one));
  const words = fold(text).split(" ").filter(Boolean);
  const found = storages.filter((storage) => words.every((word) => fold(storage.name).includes(word)));
  const busy = move.busy || create.busy;
  const place = (storage: string) => (
    <Row key={storage} title={storage} before={<span className="thumb"><Icon name="storage" /></span>} {...(!busy && { onOpen: () => go(storage) })} />
  );
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [name])) create.run({ name: name.value.trim(), type });
  };
  return (
    <div className="cards-move" aria-busy={busy}>
      <NotSavedNote change={move} />
      <NotSavedNote change={create} />
      {recent.length > 0 && storages.length > recent.length && !text && <section aria-label="Used last"><h3>Used last</h3><List label="Used last">{recent.map(place)}</List></section>}
      {storages.length > 0 && (
        <section aria-label="All storages">
          <h3>All storages</h3>
          {storages.length >= SEARCH_FROM && <SearchInput label="Search storages" value={text} onChange={setText} />}
          <List label="All storages">
            {found.map((storage) => place(storage.name))}
            {!text && <Row title="No storage" before={<span className="thumb"><Icon name="close" /></span>} {...(!busy && { onOpen: () => go(null) })} />}
          </List>
          {found.length === 0 && <p className="small">No storage matches.</p>}
        </section>
      )}
      {creating ? (
        <form className="cards-move-new" onSubmit={submit}>
          <h3>New storage</h3>
          <TextField label="Name" {...name.props} />
          <Segmented label="Kind" value={type} onChange={setType} options={[{ value: "Box", label: "Box" }, { value: "Binder", label: "Binder" }]} />
          <Button look="main" type="submit" busy={busy}>Create and move here</Button>
        </form>
      ) : <Button onClick={() => setCreating(true)}><Icon name="plus" />New storage</Button>}
    </div>
  );
}
