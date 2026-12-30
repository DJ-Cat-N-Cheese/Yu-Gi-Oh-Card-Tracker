import "./import.css";

import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { messageOf } from "../../api/errors";
import { useOpenCollection } from "../../data/openCollection";
import { timeWords } from "../../data/text";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select, TextArea } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Fold } from "../../ui/Fold";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Page } from "../../ui/Page";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { fieldsReady, useField } from "../../ui/useField";
import { type Head, type Kind, listQuery, useCreate, useDiscard, useUndoImport } from "./data";
import { KINDS, some, titleOf } from "./words";

const MOST_BYTES = 20 * 1024 * 1024;
const LATEST = 6;

/** A file or pasted text in. What it is, the server finds out. */
export function Component() {
  const navigate = useNavigate();
  const [pasting, setPasting] = useState(false);
  const [tooLarge, setTooLarge] = useState<string>();
  const { file: shown, asks, error: noCollections } = useOpenCollection();
  const open = asks ? null : shown; // the one it was meant for is gone, or nobody ever chose one, so it asks
  const create = useCreate(open, (id) => {
    setPasting(false);
    void navigate(`/import/${id}`);
  });
  const [reading, setReading] = useState("");
  const [kind, setKind] = useState<Kind | null>(null);
  // A file that is chosen before the open collection is known waits for it, so that the import does not ask.
  const [chosen, setChosen] = useState<{ file: File }>();
  const sent = useRef(chosen);
  const isKnown = open !== undefined || noCollections !== null;
  const { run } = create;
  useEffect(() => {
    if (!chosen || !isKnown || sent.current === chosen) return;
    sent.current = chosen;
    run({ file: chosen.file, kind });
  }, [chosen, isKnown, kind, run]);
  const isBusy = create.busy || (chosen !== undefined && !isKnown);
  return (
    <Page title="Import" intro="Nothing is saved before you have looked at it.">
      <div className="import-start">
        <FileDrop
          label={isBusy && !pasting ? `Reading ${reading}` : "Drop a file here, or choose one"}
          hint="Cardmarket order (PDF), table (CSV), backup or scan session"
          accept=".pdf,.csv,.tsv,.json,.yaml,.yml,.txt,.xlsx,.xls,.ods" // the answer to a spreadsheet says how to go on
          onFiles={([file]) => {
            if (!file || isBusy) return;
            setTooLarge(file.size > MOST_BYTES ? `${file.name} is larger than 20 MB. Split it into several files.` : undefined);
            if (file.size > MOST_BYTES) return;
            setReading(file.name);
            setChosen({ file });
          }}
        />
        <span className="sr" role="status">{isBusy && "Reading the file"}</span>
        {isBusy && <StillReading />}
        {tooLarge && <Note kind="bad">{tooLarge}</Note>}
        {!pasting && <NotSavedNote change={create} />}
        <div className="import-how import-pair">
          <Select label="Kind" value={kind ?? ""} onChange={({ target }) => setKind((target.value || null) as Kind | null)}>
            <option value="">Automatic</option>
            {Object.entries(KINDS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </Select>
          <Button onClick={() => setPasting(true)}>Paste text</Button>
        </div>
      </div>
      <Latest />
      <PasteDialog open={pasting} kind={kind} create={create} onClose={() => setPasting(false)} />
    </Page>
  );
}

/** A long order on a busy computer. Without a word it looks as if nothing happened. */
function StillReading() {
  const [isLong, setIsLong] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setIsLong(true), 4000);
    return () => clearTimeout(timer);
  }, []);
  return <div role="status">{isLong && <Note>Still reading. A long order can take a minute on a busy computer. Leave this page open.</Note>}</div>;
}

function PasteDialog({ open, kind, create, onClose }: { open: boolean; kind: Kind | null; create: ReturnType<typeof useCreate>; onClose: () => void }) {
  const form = useId();
  return (
    <Dialog
      open={open} onClose={onClose} title="Paste text" wide
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={create.busy}>Read it</Button></>}
    >
      <PasteForm id={form} kind={kind} create={create} />
    </Dialog>
  );
}

function PasteForm({ id, kind, create }: { id: string; kind: Kind | null; create: ReturnType<typeof useCreate> }) {
  const text = useField("", (value) => (value.trim() ? undefined : "Paste the text first"));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [text])) create.run({ text: text.value, kind });
  };
  return (
    <form id={id} className="import-form" onSubmit={submit} noValidate>
      <TextArea label="Order, table or list of cards" hint="A list has one card per line, for example: 3 Azure Dragon" rows={9} spellCheck={false} value={text.value} error={text.props.error} onChange={({ target }) => text.set(target.value)} />
      <NotSavedNote change={create} />
    </form>
  );
}

function Latest() {
  const { data, error, refetch } = useQuery(listQuery);
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The last imports could not be loaded. {messageOf(error)}</Note>;
  if (!data) return <LoadingRows label="Loading the last imports" count={3} />;
  const { imports, unreadable } = data;
  const open = imports.filter(({ state }) => state !== "committed");
  const done = imports.filter(({ state }) => state === "committed");
  return (
    <>
      {open.length > 0 && <section><h2>Not finished</h2><Heads label="Not finished" heads={open} /></section>}
      {done.length > 0 && <section><h2>Last imports</h2><Heads label="Last imports" heads={done} /></section>}
      {unreadable.length > 0 && <section><h2>Damaged</h2><List label="Damaged">{unreadable.map((id) => <DamagedRow key={id} id={id} />)}</List></section>}
    </>
  );
}

/** Its file cannot be read any more. What was saved from it stays in the collection. */
function DamagedRow({ id }: { id: string }) {
  const discard = useDiscard(() => say("Import discarded"));
  return (
    <>
      <Row title="This import cannot be opened" before={<Thumb icon="file" />} detail="Your collection is not affected." actions={<Button small busy={discard.busy} onClick={() => discard.run({ id })}>Discard</Button>} />
      {discard.problem && <li className="import-row-note"><NotSavedNote change={discard} /></li>}
    </>
  );
}

const rows = (heads: readonly Head[], label: string) => <List label={label}>{heads.map((head) => <HeadRow key={head.id} head={head} />)}</List>;

function Heads({ label, heads }: { label: string; heads: readonly Head[] }) {
  return (
    <>
      {rows(heads.slice(0, LATEST), label)}
      {heads.length > LATEST && <Fold title={`${heads.length - LATEST} older`}>{rows(heads.slice(LATEST), `${label}, older`)}</Fold>}
    </>
  );
}

function HeadRow({ head }: { head: Head }) {
  const undo = useUndoImport();
  const kind = KINDS[head.source.kind as Kind];
  const title = titleOf(head);
  return (
    <>
      <Row
        title={title} before={<Thumb icon="file" />} to={`/import/${head.id}`}
        detail={[kind !== title && kind, some(head.rows, "row"), timeWords(head.updated_at).replace(/^on /, "")].filter(Boolean).join(", ")}
        actions={head.state === "committed" && <Button small busy={undo.busy} aria-label={`Undo ${title}`} onClick={() => undo.run({ id: head.id, revision: head.revision })}>Undo</Button>}
      />
      {undo.problem && <li className="import-row-note"><NotSavedNote change={undo} /></li>}
    </>
  );
}
