import "./merge.css";

import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, type ReactNode, useId, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { collectionQuery, useLibrary } from "../../data/catalog";
import { type Once, useChange } from "../../data/change";
import { collectionDeleted, collectionRenamed, deletingHere, deletionFailed, freeName, goneText, nameProblem, setCollections } from "../../data/collectionNames";
import { collectionName, lastShown, useOpenCollection } from "../../data/openCollection";
import { preferencesQuery, rememberChoice } from "../../data/preferences";
import { evaluate } from "../../data/query/evaluate";
import { EMPTY_FILTER } from "../../data/query/filter";
import { fileNow } from "../../data/renames";
import { timeWords } from "../../data/text";
import { sayWithUndo } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { fieldsReady, useField } from "../../ui/useField";
import type { CollectionTask } from "./collectionTasks";
import { asCsv, exportLines, saveFile } from "./exportList";

/** What belongs to a collection and is loaded somewhere: it goes along with a new name, a deletion and its Undo. */
const AFTER = ["collections", "images", "purchases", "decks", "sealed", "imports"] as const;

const WINDOWS = { new: NewCollection, rename: Rename, export: Export, delete: Delete, deleted: DeletedCollections };

/** The windows of the menu of the collection. `file`: the one that is open; a new one needs none. */
export function CollectionWindow({ task, file, onClose }: { task: CollectionTask; file: string | null; onClose: () => void }) {
  const [about] = useState(file); // the window stays with it when another one is opened behind it
  const Window = WINDOWS[task];
  const now = about ? fileNow(about) : ""; // another device may have renamed it since
  return <Window file={now} was={about ?? ""} onClose={onClose} />;
}

interface Props {
  file: string;
  /** Its name when the window opened. */
  was: string;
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

/** Said while the window is open; what it does then is about the collection under its new name. */
const NowCalled = ({ file, was }: Pick<Props, "file" | "was">) => (file === was ? null : <Note>{collectionName(was)} is now called {collectionName(file)}.</Note>);

function Rename({ file, was, onClose }: Props) {
  const { files = [] } = useOpenCollection();
  const client = useQueryClient();
  const change = useChange({
    send: ({ from, to }: { from: string; to: string }, once) => rename(from, to, once),
    refreshes: AFTER,
    onSaved: (_, { from, to }) => {
      collectionRenamed(client, from, to);
      sayWithUndo(client, `${collectionName(from)} is now called ${collectionName(to)}`, AFTER, async (once) => {
        const now = fileNow(to); // it may have been renamed again
        await rename(now, from, once);
        collectionRenamed(client, now, from);
      });
      onClose();
    },
  });
  const save = (name: string) => {
    if (change.problem?.saved === "unknown") change.again();
    else if (name === collectionName(file)) onClose();
    else change.run({ from: file, to: `${name}${endingOf(file)}` });
  };
  return <NameWindow note={!change.busy && !change.problem && <NowCalled file={file} was={was} />} title={`Rename ${collectionName(file)}`} save="Rename" start={collectionName(file)} files={files} self={file} change={change} onSave={save} onClose={onClose} />;
}

interface NameWindowProps {
  note?: ReactNode;
  title: string;
  save: string;
  start: string;
  files: string[];
  self?: string;
  change: Parameters<typeof NotSavedNote>[0]["change"] & { busy: boolean };
  onSave: (name: string) => void;
  onClose: () => void;
}

function NameWindow({ note, title, save, start, files, self, change, onSave, onClose }: NameWindowProps) {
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
        {note}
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

function Delete({ file, was, onClose }: Props) {
  const client = useQueryClient();
  const { data, error } = useQuery(collectionQuery(file));
  const name = collectionName(file);
  const change = useChange({
    // Only the copies that were counted here: if there are others by now, the server refuses, and the window counts again.
    send: ({ filename, revision, wasOpen }: { filename: string; revision: string | undefined; wasOpen: boolean }, once) => {
      if (wasOpen) deletingHere(filename); // with every try
      return take(api.DELETE("/api/v1/collections/{filename}", { params: { path: { filename } }, headers: { ...once, ...(revision && { "If-Match": `"${revision}"` }) } }));
    },
    refreshes: AFTER,
    onNotSaved: (_, { filename, wasOpen }) => deletionFailed(client, filename, wasOpen),
    onSaved: (gone, { filename, wasOpen }) => {
      const next = collectionDeleted(client, filename, wasOpen);
      const said = next === undefined ? `Deleted ${collectionName(filename)}${gone ? `, ${counted(gone.copies, "copy")}` : ""}` : goneText(filename, next);
      if (!gone) say(said);
      else {
        let isOpen = false;
        const restore = async (once: Once) => {
          await take(api.POST("/api/v1/collections/deleted/{deleted_id}/restore", { params: { path: { deleted_id: gone.deleted_id } }, headers: once }));
          setCollections(client, (files) => (files.includes(filename) ? files : [...files, filename]));
          // Open again, unless somebody has chosen another one since.
          isOpen = next !== undefined && client.getQueryData(preferencesQuery.queryKey)?.replaced_collection === filename;
          if (isOpen) rememberChoice(client, { collection: filename });
        };
        sayWithUndo(client, said, AFTER, restore, undefined, () => `'${collectionName(filename)}' is back.${isOpen ? ` You are now in '${collectionName(filename)}'.` : ""}`);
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
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="confirm" busy={change.busy} onClick={() => change.run({ filename: file, revision: data?.revision, wasOpen: lastShown() === file })}>{copies ? `Delete ${counted(copies, "copy")}` : "Delete"}</Button></>}
    >
      <div className="cards-merge">
        <p>{data ? <>This takes <b>{what}</b> out of what you own.</> : error ? "How many copies it holds could not be loaded." : "Counting the copies …"}</p>
        <p>Your scans and purchases stay. Undo brings everything back, and later “Deleted collections” in the same menu.</p>
        {!change.busy && !change.problem && <NowCalled file={file} was={was} />}
        {change.problem?.conflict ? <div role="alert"><Note kind="warn">It was changed just now on another device. Look at the number again.</Note></div> : <NotSavedNote change={change} />}
      </div>
    </Dialog>
  );
}

type Kept = components["schemas"]["KeptCollection"];
const deletedQuery = queryOptions({
  queryKey: ["collections", "deleted"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/collections/deleted", { signal }))).collections,
});

/** For when the message with Undo is gone. One whose name is taken by now comes back under another. */
function DeletedCollections({ onClose }: Props) {
  const client = useQueryClient();
  const { files = [], choose } = useOpenCollection();
  const { data, error, refetch } = useQuery({ ...deletedQuery, refetchOnMount: "always" });
  const [naming, setNaming] = useState<Kept>();
  const change = useChange({
    send: ({ id, name }: { id: string; name?: string }, once) =>
      take(api.POST("/api/v1/collections/deleted/{deleted_id}/restore", { params: { path: { deleted_id: id } }, ...(name && { body: { name } }), headers: once })),
    refreshes: AFTER,
    onSaved: (back) => {
      const file = back?.files[0];
      if (file) {
        setCollections(client, (known) => (known.includes(file) ? known : [...known, file]));
        say(`${collectionName(file)} is back`, { action: { label: "Open", run: () => choose(file) } });
      }
      onClose();
    },
    onNotSaved: ({ error: problem }, { id, name }) => {
      if (!name && problem instanceof ApiError && problem.code === "conflict") setNaming(data?.find((one) => one.deleted_id === id)); // taken a moment ago
    },
  });
  if (naming) {
    const old = collectionName(naming.file);
    return (
      <NameWindow
        title={`Bring back ${old}`}
        save="Bring back"
        start={freeName(old, files)}
        note={<p>There is another {old} now, so this one needs a new name.</p>}
        files={files}
        change={change}
        onSave={(name) => change.run({ id: naming.deleted_id, name: `${name}${endingOf(naming.file)}` })}
        onClose={onClose}
      />
    );
  }
  return (
    <Dialog open onClose={onClose} title="Deleted collections">
      <div className="cards-merge">
        {!data && !error && <Loading lines={3} label="Loading the deleted collections" />}
        {!data && error && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>They could not be loaded. {messageOf(error)}</Note>}
        {data?.length === 0 && <Empty icon="cards" title="Nothing was deleted" />}
        {data && data.length > 0 && (
          <>
            <List label="Deleted collections">
              {data.map((one) => (
                <Row
                  key={one.deleted_id}
                  title={collectionName(one.file)}
                  detail={`${one.copies === null ? "" : `${counted(one.copies, "copy")}, `}${timeWords(one.at)}`}
                  actions={
                    <Button look="quiet" small busy={change.busy} aria-label={`Bring back ${collectionName(one.file)}, deleted ${timeWords(one.at)}`} onClick={() => (one.taken ? setNaming(one) : change.run({ id: one.deleted_id }))}>
                      Bring back
                    </Button>
                  }
                />
              ))}
            </List>
            <p className="small">With scans and purchases. The last 20 are kept.</p>
          </>
        )}
        <NotSavedNote change={change} />
      </div>
    </Dialog>
  );
}
