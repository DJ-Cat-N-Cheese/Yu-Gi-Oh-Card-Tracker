import "./StartNotes.css";

import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import type { components } from "../api/schema";
import { useChange } from "../data/change";
import { isRunning, jobsQuery } from "../data/jobs";
import { collectionName } from "../data/openCollection";
import { refresh } from "../data/refresh";
import { timeWords } from "../data/text";
import { sayDone } from "../data/undo";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { counted } from "../ui/Figures";
import { JobStatus } from "../ui/JobStatus";
import { Note } from "../ui/Note";
import { NotSavedNote } from "../ui/NotSavedNote";
import { List, Row } from "../ui/Row";
import { say } from "../ui/say";

type KeptEdits = components["schemas"]["KeptEdits"];
type KeptStack = components["schemas"]["KeptStack"];

const WAITING_POLL_MS = 3000;
const PUT_AWAY = "openyugi-unsaved-put-away"; // files that this browser does not mention while the disk refuses them
/** Nobody can say yet what these edits are, but soon: they are neither saved nor discarded before that. */
const isWaiting = ({ state }: KeptEdits) => state === "busy" || state === "not_opened";
/** The file has another name while its edits are being saved. */
const fileOf = (name: string) => name.replace(/(\.saving)?\.unsaved$/, "");

const keptEditsQuery = queryOptions({
  queryKey: ["collections", "recovery"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/recovery", { signal })),
  refetchInterval: ({ state }) => (state.data?.files.some(isWaiting) ? WAITING_POLL_MS : false),
});
const backupQuery = queryOptions({
  queryKey: ["jobs", "backup"], // loaded again when a job has ended
  queryFn: ({ signal }) => take(api.GET("/api/v1/backup/automatic", { signal })),
});

/** On Home and System: what is left from the last run or the last update and needs a decision. Usually nothing. */
export default function StartNotes() {
  const [opened, setOpened] = useState<string>();
  const { data: kept } = useQuery(keptEditsQuery);
  const one = kept?.files.find(({ name }) => fileOf(name) === opened);
  const [putAway, setPutAway] = useState(readPutAway);
  const putItAway = (name: string) => {
    const all = [...new Set([...putAway, fileOf(name)])];
    localStorage.setItem(PUT_AWAY, JSON.stringify(all));
    setPutAway(all);
  };
  return (
    <>
      <BackupNote />
      {kept?.files.filter((file) => file.state !== "not_opened" || !putAway.includes(fileOf(file.name))).map((file) => (
        <div key={fileOf(file.name)} className="shell-note" role="status">
          <Note
            kind="warn"
            action={isWaiting(file) ? (
              <>
                <LookAgain small />
                {file.state === "not_opened" && <Button small onClick={() => putItAway(file.name)}>Put away</Button>}
              </>
            ) : <Button small onClick={() => setOpened(fileOf(file.name))}>View</Button>}
          >
            {sentence(file)}
          </Note>
        </div>
      ))}
      {one && <KeptEditsDialog key={opened} edits={one} onClose={() => setOpened(undefined)} />}
    </>
  );
}

function readPutAway(): string[] {
  try {
    const names: unknown = JSON.parse(localStorage.getItem(PUT_AWAY) ?? "[]");
    return Array.isArray(names) ? names.filter((one) => typeof one === "string") : [];
  } catch {
    return [];
  }
}

function LookAgain({ small }: { small?: boolean }) {
  const { refetch } = useQuery(keptEditsQuery);
  const [busy, setBusy] = useState(false);
  const look = async () => {
    setBusy(true);
    await refetch();
    setBusy(false);
  };
  return <Button look={small ? undefined : "main"} small={small} busy={busy} onClick={() => void look()}>Try again</Button>;
}

function sentence({ name, collection, state, kept_at, why, file }: KeptEdits) {
  if (!collection) return <>The file {name} holds edits that were not saved, but it cannot be read.</>;
  const title = <b>{collectionName(collection)}</b>;
  if (state === "busy") return <>The collection {title} is in use, so its unsaved edits cannot be shown yet. OpenYuGi keeps trying.</>;
  if (state === "not_opened") return <>The unsaved edits of {title} cannot be opened right now ({why}). The file is {file}. OpenYuGi keeps trying.</>;
  const which = <>Edits of {title}{kept_at && ` made ${timeWords(kept_at)}`}</>;
  return state === "maybe_saved" ? <>{which} may already be saved: the last attempt did not finish.</> : <>{which} were not saved when OpenYuGi stopped.</>;
}

function BackupNote() {
  const { data: backup } = useQuery(backupQuery);
  const { data: running } = useQuery({ ...jobsQuery, enabled: Boolean(backup?.problem) });
  const job = running?.jobs.find((one) => one.kind === "backup" && isRunning(one));
  const isDone = useRef(false);
  useEffect(() => {
    if (job) isDone.current = true;
    else if (isDone.current && backup && !backup.problem) {
      isDone.current = false;
      say("The backup is made. The new version was running already, so it is from after the update.");
    }
  }, [job, backup]);
  const make = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/backup/automatic", { headers: once })),
    refreshes: ["jobs"],
  });
  if (!backup?.problem) return null;
  return (
    <div className="shell-note" role="status">
      {job ? <JobStatus job={job} /> : (
        <Note kind="warn" action={<Button small busy={make.busy} onClick={() => make.run(null)}>Make it now</Button>}>
          There is no backup from before the last update of OpenYuGi: {backup.problem}.
        </Note>
      )}
      <NotSavedNote change={make} />
    </div>
  );
}

/** What the window asks before it does something that cannot be taken back, or could count twice. */
type Question = { about: "maybe_saved" } | { about: "discard" } | { about: "save_conflict"; answer: string; conflicts: string[] };
interface Saving {
  maybe_saved: boolean;
  overwrite: string | null;
}

const UNANSWERED: Saving = { maybe_saved: false, overwrite: null };

function KeptEditsDialog({ edits, onClose }: { edits: KeptEdits; onClose: () => void }) {
  const client = useQueryClient();
  const path = { params: { path: { name: edits.name } } };
  const title = edits.collection ? `Edits of ${collectionName(edits.collection)}` : "Edits that cannot be read";
  const [question, setQuestion] = useState<Question>();
  const [answers, setAnswers] = useState(UNANSWERED);
  const save = useChange({
    send: (body: Saving, once) => take(api.POST("/api/v1/recovery/{name}/restore", { ...path, body, headers: once })),
    refreshes: ["collections"],
    onSaved: (saved) => {
      if (saved?.left_over) say("The edits are saved, but their file could not be removed. Do not save them again; discard them.", { bad: true });
      else sayDone(client, "The edits are saved", saved);
      onClose();
    },
    onNotSaved: ({ error, saved }, { maybe_saved }) => {
      const asked = error instanceof ApiError ? asks(error) : undefined;
      if (asked) return setQuestion(asked);
      void refresh(client, ["collections"]); // its name or state may be another one now
      if (maybe_saved && saved !== "unknown" && error instanceof ApiError && error.status === 503) askAnew();
    },
  });
  const discard = useChange({
    send: (_: null, once) => take(api.DELETE("/api/v1/recovery/{name}", { ...path, headers: once })),
    refreshes: ["collections"],
    onSaved: () => {
      say("The edits are discarded");
      onClose();
    },
    onNotSaved: () => void refresh(client, ["collections"]),
  });
  /** Another program had the collection: whether these edits are in it already is a new question. */
  function askAnew() {
    setAnswers(UNANSWERED);
    setQuestion({ about: "maybe_saved" });
    save.dismiss();
  }
  const busy = save.busy || discard.busy;
  const waits = isWaiting(edits) && !busy;
  const [waited, setWaited] = useState(waits);
  if (waited !== waits) {
    setWaited(waits);
    if (waits) { // "Try again" means to look again now, and what was asked before is asked anew
      setQuestion(undefined);
      setAnswers(UNANSWERED);
      save.dismiss();
      discard.dismiss();
    }
  }
  const run = (more: Partial<Saving>) => {
    const all = { ...answers, ...more };
    setAnswers(all);
    setQuestion(undefined);
    save.run(all);
  };
  const confirmed = () => {
    if (question?.about === "maybe_saved") run({ maybe_saved: true });
    else if (question?.about === "save_conflict") run({ overwrite: question.answer });
    else {
      setQuestion(undefined);
      discard.run(null);
    }
  };
  const startSaving = () => (edits.state === "maybe_saved" && !answers.maybe_saved ? setQuestion({ about: "maybe_saved" }) : run({}));
  return (
    <Dialog
      open
      onClose={onClose}
      title={title}
      actions={
        question ? (
          <>
            <Button look="confirm" onClick={confirmed}>{CONFIRM[question.about]}</Button>
            <Button look="main" onClick={() => setQuestion(undefined)}>Cancel</Button>
          </>
        ) : (
          <>
            {!waits && <Button look="danger" busy={discard.busy} disabled={save.busy} onClick={() => setQuestion({ about: "discard" })}>Discard</Button>}
            <a className="btn" href={`/api/v1/recovery/${encodeURIComponent(edits.name)}/file`} download>Download</a>
            {waits ? <LookAgain /> : edits.state !== "damaged" && <Button look="main" busy={save.busy} disabled={discard.busy} onClick={startSaving}>Save them</Button>}
          </>
        )
      }
    >
      {question ? <div role="alert"><Asked question={question} /></div> : <p>{sentence(edits)}</p>}
      {!question && !busy && !waits && <><NotSavedNote change={save} /><NotSavedNote change={discard} /></>}
      {edits.stacks.length > 0 && <List label="What the edits change">{edits.stacks.map((stack, index) => <StackRow key={index} stack={stack} />)}</List>}
      {edits.stack_count > edits.stacks.length && <p className="small">{(edits.stack_count - edits.stacks.length).toLocaleString("en-US")} more are in the download.</p>}
      {edits.other_changes && <p className="small">Storages or details of the collection were changed too.</p>}
    </Dialog>
  );
}

const CONFIRM: Record<Question["about"], string> = { maybe_saved: "Save again", save_conflict: "Save mine", discard: "Discard for good" };

function asks(error: ApiError): Question | undefined {
  if (error.code === "maybe_saved") return { about: "maybe_saved" };
  return error.code === "save_conflict" ? { about: "save_conflict", ...(error.current as { answer: string; conflicts: string[] }) } : undefined;
}

function Asked({ question }: { question: Question }) {
  if (question.about === "discard") return <Note kind="warn">Discard these edits? This cannot be undone.</Note>;
  if (question.about === "maybe_saved") {
    return <Note kind="warn">The collection may contain these edits already. Compare the numbers below with the collection first: saving again would count added copies twice.</Note>;
  }
  return (
    <Note kind="warn">
      The collection was changed in the same places since. &quot;Save mine&quot; keeps these as they are in the edits:
      <ul className="kept-conflicts">{question.conflicts.map((one) => <li key={one}>{one}</li>)}</ul>
    </Note>
  );
}

function StackRow({ stack }: { stack: KeptStack }) {
  const { name, set_code, rarity, condition, language, first_edition, storage_location, before, edited, now, after } = stack;
  const detail = [set_code, rarity, condition, language, first_edition && "1st edition", storage_location].filter(Boolean).join(" · ");
  const change = before === edited ? "Details changed" : `${before.toLocaleString("en-US")} to ${counted(edited, "copy")}`;
  const result = after === null || after === undefined ? "" : `, after saving: ${after.toLocaleString("en-US")}`;
  return <Row title={name ?? "Unknown card"} detail={<>{detail}<br />{change}. In the collection now: {now.toLocaleString("en-US")}{result}</>} />;
}
