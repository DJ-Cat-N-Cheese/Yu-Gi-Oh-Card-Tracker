import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { RadioList, Select, TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { useArrived } from "../../ui/useArrived";
import { type Key, keysQuery, keyWords, type Scope, SCOPES } from "./data";
import { GUIDES } from "./links";

type Created = components["schemas"]["ApiKeyCreatedResponse"];
const DAYS = [["", "No end"], ["30", "30 days"], ["90", "90 days"], ["365", "1 year"]] as const;

export function Keys() {
  const { data, error, refetch } = useQuery(keysQuery);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<Key>();
  const [created, setCreated] = useState<Created>();
  const keys = data?.toSorted((a, b) => b.created_at.localeCompare(a.created_at));
  const active = keys?.filter(({ status }) => status === "active") ?? [];
  const ended = keys?.filter(({ status }) => status !== "active") ?? [];
  const arrived = useArrived(!data && !error); // the list stands above the button
  const row = (key: Key) => (
    <Row
      key={key.id}
      title={key.name}
      detail={<><code>{key.prefix}_…</code> {keyWords(key)}</>}
      actions={key.status !== "revoked" && <Button small look="danger" aria-label={`Revoke ${key.name}`} onClick={() => setRevoking(key)}>Revoke</Button>}
    />
  );
  return (
    <>
      <p className="small">Let Claude or a script use your collection. <a href={GUIDES.mcp} target="_blank" rel="noreferrer">Guide for Claude</a> · <a href="/api/docs" target="_blank" rel="noreferrer">API</a></p>
      {!keys ? (error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <LoadingRows label="Loading the keys" />) : active.length > 0 ? <List label="Keys">{active.map(row)}</List> : <p>No keys yet.</p>}
      {arrived && <div><Button look="main" onClick={() => setCreating(true)}><Icon name="plus" />New key</Button></div>}
      {ended.length > 0 && <Fold title={`Ended (${ended.length})`}><List label="Ended keys">{ended.map(row)}</List></Fold>}
      <Dialog open={creating} onClose={() => setCreating(false)} title="New key">
        <CreateKey
          onClose={() => setCreating(false)}
          onCreated={(key) => {
            setCreating(false);
            setCreated(key);
          }}
        />
      </Dialog>
      {created && <NewKey created={created} onClose={() => setCreated(undefined)} />}
      {revoking && <RevokeKey key={revoking.id} revoked={revoking} onClose={() => setRevoking(undefined)} />}
    </>
  );
}

function CreateKey({ onClose, onCreated }: { onClose: () => void; onCreated: (key: Created) => void }) {
  const [name, setName] = useState("");
  const [scope, setScope] = useState<Scope>("read");
  const [days, setDays] = useState("90");
  const [checked, setChecked] = useState(false);
  const create = useChange({
    // Without a key for repeating: the answer has the secret, so the server does not keep it.
    send: (body: { name: string; scope: Scope; expires_in_days: number | null }) => take(api.POST("/api/v1/keys", { body })),
    refreshes: ["keys"],
    onSaved: (saved) => (saved ? onCreated(saved) : onClose()),
  });
  const isLost = create.problem?.saved === "unknown";
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (name.trim()) create.run({ name: name.trim(), scope, expires_in_days: days ? Number(days) : null });
  };
  return (
    <form className="settings-form" onSubmit={submit}>
      <TextField label="Name" placeholder="Claude" autoComplete="off" maxLength={64} value={name} error={checked && !name.trim() ? "Enter a name." : undefined} onChange={({ target }) => setName(target.value)} />
      <RadioList label="May" value={scope} onChange={setScope} options={(Object.keys(SCOPES) as Scope[]).map((value) => ({ value, label: <><b>{SCOPES[value].label}</b><small>{SCOPES[value].detail}</small></> }))} />
      {scope === "admin" && <Note kind="bad"><b>An admin key can delete everything.</b> Give it only to programs you trust completely.</Note>}
      <Select label="Valid for" value={days} onChange={({ target }) => setDays(target.value)}>{DAYS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</Select>
      {isLost
        ? <Note kind="bad">The answer was lost. If the key is in the list now, revoke it and create another one: it cannot be shown again.</Note>
        : <NotSavedNote change={create} />}
      <div className="actions">
        <Button onClick={() => {
          if (isLost) create.settle(); // the list tells
          onClose();
        }}>{isLost ? "Close" : "Cancel"}</Button>
        {!isLost && <Button look="main" type="submit" busy={create.busy}>Create key</Button>}
      </div>
    </form>
  );
}

/** The key cannot be shown again, so closing it in another way than with the button asks first. */
function NewKey({ created, onClose }: { created: Created; onClose: () => void }) {
  const field = useRef<HTMLDivElement>(null);
  const [warned, setWarned] = useState(false);
  const copy = async () => {
    const input = field.current?.querySelector("input");
    input?.select();
    try {
      // Browsers have the clipboard only with https or on this computer; the old way works everywhere.
      if (navigator.clipboard) await navigator.clipboard.writeText(created.key);
      else if (!document.execCommand("copy")) throw new Error("refused");
      say("Copied", { brief: true });
    } catch {
      say("Copy the marked text yourself", { bad: true });
    }
  };
  return (
    <Dialog open onClose={() => (warned ? onClose() : setWarned(true))} title="Your new key" actions={<><Button onClick={() => void copy()}><Icon name="copies" />Copy</Button><Button look="main" onClick={onClose}>I have copied it</Button></>}>
      <div ref={field} className="settings-key"><TextField label={created.name} readOnly value={created.key} onFocus={({ target }) => target.select()} /></div>
      <div role="alert">{warned && <Note kind="warn">Copy the key first. Closing again loses it.</Note>}</div>
      <p>It is shown only this once.</p>
    </Dialog>
  );
}

function RevokeKey({ revoked, onClose }: { revoked: Key; onClose: () => void }) {
  const revoke = useChange({
    send: (id: string, once) => take(api.DELETE("/api/v1/keys/{key_id}", { params: { path: { key_id: id } }, headers: once })),
    refreshes: ["keys"],
    onSaved: () => {
      say(`${revoked.name} revoked`);
      onClose();
    },
  });
  return (
    <Dialog open onClose={onClose} title={`Revoke ${revoked.name}?`} actions={<><Button onClick={onClose}>Cancel</Button><Button look="confirm" busy={revoke.busy} onClick={() => revoke.run(revoked.id)}>Revoke</Button></>}>
      <NotSavedNote change={revoke} />
      <p>What uses this key stops working at once. This cannot be undone.</p>
    </Dialog>
  );
}
