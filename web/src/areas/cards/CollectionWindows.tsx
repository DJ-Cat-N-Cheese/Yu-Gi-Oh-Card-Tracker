import "./merge.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { collectionQuery, useLibrary } from "../../data/catalog";
import { type Once, useChange } from "../../data/change";
import { collectionRenamed, fileNow, nameProblem, setCollections } from "../../data/collectionNames";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { evaluate } from "../../data/query/evaluate";
import { EMPTY_FILTER } from "../../data/query/filter";
import { sayWithUndo } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { fieldsReady, useField } from "../../ui/useField";
import type { CollectionTask } from "./collectionTasks";
import { asCsv, exportLines, saveFile } from "./exportList";

/** What belongs to a collection and is loaded somewhere: it goes along with a new name, a deletion and its Undo. */
const AFTER = ["collections", "images", "purchases", "decks", "sealed", "imports"] as const;

const WINDOWS = { new: NewCollection, rename: Rename, export: Export, delete: Delete };

/** The windows of the menu of the collection. `file`: the one that is open; a new one needs none. */
export function CollectionWindow({ task, file, onClose }: { task: CollectionTask; file: string | null; onClose: () => void }) {
  const [about] = useState(file); // the window stays with it when another one is opened behind it
  const Window = WINDOWS[task];
  return <Window file={about ?? ""} onClose={onClose} />;
}

interface Props {
  file: string;
  onClose: () => void;
}

function NewCollection({ onClose }: Props) {
  const { files = [], choose } = useOpenCollection();
  const client = useQueryClient();
  const change = useChange({
    send: (body: { name: string }, once) => take(api.POST("/api/v1/collections", { body, headers: once })),
    refreshes: ["collections"],
    onSaved: (_, { name }) => {
      const file = `${name}.json`;
      setCollections(client, (known) => (known.includes(file) ? known : [...known, file]));
      choose(file);
      say(`${name} is made and open`);
      onClose();
    },
  });
  return <NameWindow title="New collection" save="Create" start="" files={files} change={change} onSave={(name) => change.run({ name })} onClose={onClose} />;
}

const rename = (from: string, to: string, headers: Once) =>
  take(api.POST("/api/v1/collections/{filename}/rename", { params: { path: { filename: from } }, body: { new_name: to }, headers }));

/** The ending stays: another one would write the file in another format. */
const endingOf = (file: string) => file.slice(collectionName(file).length);

function Rename({ file, onClose }: Props) {
  const { files = [] } = useOpenCollection();
  const client = useQueryClient();
  const change = useChange({
    send: ({ to }: { to: string }, once) => rename(file, to, once),
    refreshes: AFTER,
    onSaved: (_, { to }) => {
      collectionRenamed(client, file, to);
      sayWithUndo(client, `${collectionName(file)} is now called ${collectionName(to)}`, AFTER, async (once) => {
        const now = fileNow(to); // it may have been renamed again
        await rename(now, file, once);
        collectionRenamed(client, now, file);
      });
      onClose();
    },
  });
  const save = (name: string) => (name === collectionName(file) ? onClose() : change.run({ to: `${name}${endingOf(file)}` }));
  return <NameWindow title={`Rename ${collectionName(file)}`} save="Rename" start={collectionName(file)} files={files} self={file} change={change} onSave={save} onClose={onClose} />;
}

interface NameWindowProps {
  title: string;
  save: string;
  start: string;
  files: string[];
  self?: string;
  change: Parameters<typeof NotSavedNote>[0]["change"] & { busy: boolean };
  onSave: (name: string) => void;
  onClose: () => void;
}

function NameWindow({ title, save, start, files, self, change, onSave, onClose }: NameWindowProps) {
  const form = useId();
  const name = useField(start, (text) => nameProblem(text, files, self));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    // The first try may have arrived, and then the name would seem to be taken, by itself.
    if (change.problem?.saved === "unknown" || fieldsReady(event.currentTarget, [name])) onSave(name.value.trim());
  };
  return (
    <Dialog open onClose={onClose} title={title} actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={change.busy}>{save}</Button></>}>
      <form id={form} className="cards-merge" onSubmit={submit} noValidate>
        <TextField label="Name" autoComplete="off" {...name.props} />
        <NotSavedNote change={change} />
      </form>
    </Dialog>
  );
}

function Export({ file, onClose }: Props) {
  const { library, error, retry } = useLibrary(file);
  const [wanted, setWanted] = useState(false);
  const name = collectionName(file);
  const all = async () => {
    try {
      saveFile(`${name}.json`, JSON.stringify(await take(api.GET("/api/v1/collections/{filename}", { params: { path: { filename: file } } })), null, 2), "application/json");
    } catch (problem) {
      say(`${name} was not exported. ${messageOf(problem)}`, { bad: true, action: { label: "Try again", run: () => void all() } });
    }
  };
  const table = () => {
    if (!library) {
      setWanted(true);
      if (error) retry();
      return;
    }
    saveFile(`${name}.csv`, asCsv(exportLines(library, evaluate(library, { filter: { ...EMPTY_FILTER, owned: "owned" }, sort: { key: "name", descending: false }, view: "stacks" }))), "text/csv");
  };
  return (
    <Dialog open onClose={onClose} title={`Export ${name}`}>
      <List label="Formats">
        <Row title="Everything, JSON" detail="Cards, storages, positions and what you paid. Import can read it again." actions={<Button look="quiet" small aria-label="Save everything, JSON" onClick={() => void all()}>Save</Button>} />
        <Row title="Table, CSV" detail={error && wanted ? `Could not be loaded. ${messageOf(error)}` : "A line for each kind of copy, with today’s price. For a spreadsheet."} actions={<Button look="quiet" small aria-label="Save table, CSV" busy={wanted && !library && !error} onClick={table}>Save</Button>} />
      </List>
    </Dialog>
  );
}

function Delete({ file, onClose }: Props) {
  const client = useQueryClient();
  const { data, error } = useQuery(collectionQuery(file));
  const name = collectionName(file);
  const change = useChange({
    send: ({ filename }: { filename: string }, once) => take(api.DELETE("/api/v1/collections/{filename}", { params: { path: { filename } }, headers: once })),
    refreshes: AFTER,
    onSaved: (gone) => {
      setCollections(client, (files) => files.filter((other) => other !== file));
      if (!gone) say(`Deleted ${name}`);
      else {
        sayWithUndo(client, `Deleted ${name}, ${counted(gone.copies, "copy")}`, AFTER, (once) =>
          take(api.POST("/api/v1/collections/deleted/{deleted_id}/restore", { params: { path: { deleted_id: gone.deleted_id } }, headers: once })));
      }
      onClose();
    },
  });
  const copies = data?.entries.quantity.reduce((all, one) => all + one, 0);
  const what = [copies !== undefined && counted(copies, "copy"), data && data.storages.length > 0 && `${data.storages.length} ${data.storages.length === 1 ? "storage" : "storages"}`].filter(Boolean).join(" and ");
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Delete ${name}?`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="confirm" busy={change.busy} onClick={() => change.run({ filename: file })}>{copies ? `Delete ${counted(copies, "copy")}` : "Delete"}</Button></>}
    >
      <div className="cards-merge">
        <p>{data ? <>This takes <b>{what}</b> out of what you own.</> : error ? "How many copies it holds could not be loaded." : "Counting the copies …"}</p>
        <p>Your scans and purchases stay. Undo brings everything back.</p>
        <NotSavedNote change={change} />
      </div>
    </Dialog>
  );
}
