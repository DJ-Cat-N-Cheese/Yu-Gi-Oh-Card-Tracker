import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { setSession, useSession } from "../../data/session";
import { Button } from "../../ui/Button";
import { PasswordField, TextField } from "../../ui/Field";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { dayWords, devicesQuery } from "./data";
import { PersonalBackup, Profile } from "./Personal";

const SHORTEST = 8;
type Name = "username" | "current_password" | "new_password" | "repeat";

export function Account() {
  const username = useSession().data?.username;
  return (
    <>
      {username && <AccountForm key={username} username={username} />}
      <Profile />
      <Devices />
      <PersonalBackup />
    </>
  );
}

function AccountForm({ username }: { username: string }) {
  const form = useRef<HTMLFormElement>(null);
  const [typed, setTyped] = useState({ username, new_password: "" });
  const [wrong, setWrong] = useState<Partial<Record<Name, string>>>({});
  const save = useChange({
    send: (body: { username: string; current_password: string; new_password: string | null }) => take(api.PUT("/api/v1/session/account", { body })),
    refreshes: ["settings"],
    apply: (cache, session) => {
      setSession(cache, session);
      void cache.invalidateQueries({ queryKey: devicesQuery.queryKey });
    },
    onSaved: (session, { new_password }) => {
      form.current?.reset();
      setTyped({ username: session?.username ?? username, new_password: "" });
      say(`${new_password ? "Password" : "User name"} changed. Other devices have to sign in again.`);
    },
    onNotSaved: () => requestAnimationFrame(() => form.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus()),
  });
  const refused = save.problem?.error instanceof ApiError ? save.problem.error : undefined;
  const isOfField = refused?.field !== undefined && ["username", "current_password", "new_password"].includes(refused.field);
  const errorOf = (name: Name) => wrong[name] ?? (refused?.field === name ? refused.message : undefined);
  const isChanged = typed.username.trim() !== username || typed.new_password !== "";

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const [current, fresh, repeat] = ["current_password", "new_password", "repeat"].map((name) => String(values.get(name) ?? "")); // "repeat" is only there with a new password
    const found: typeof wrong = {
      ...(!typed.username.trim() && { username: "Enter a user name." }),
      ...(!current && { current_password: "Enter your current password." }),
      ...(fresh && fresh.length < SHORTEST && { new_password: `Use at least ${SHORTEST} characters.` }),
      ...(fresh !== repeat && { repeat: "The two passwords differ." }),
    };
    setWrong(found);
    save.dismiss();
    if (Object.keys(found).length === 0) save.run({ username: typed.username.trim(), current_password: current!, new_password: fresh || null });
    else requestAnimationFrame(() => form.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus());
  };
  return (
    <form ref={form} className="settings-form" onSubmit={submit}>
      <TextField label="User name" name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} maxLength={64} value={typed.username} error={errorOf("username")} onChange={({ target }) => setTyped({ ...typed, username: target.value })} />
      <PasswordField label="New password" name="new_password" autoComplete="new-password" hint="Empty: stays as it is" error={errorOf("new_password")} onChange={({ target }) => setTyped({ ...typed, new_password: target.value })} />
      {typed.new_password !== "" && <PasswordField label="New password again" name="repeat" autoComplete="new-password" error={errorOf("repeat")} />}
      {isChanged && <PasswordField label="Current password" name="current_password" autoComplete="current-password" error={errorOf("current_password")} />}
      {!isOfField && <NotSavedNote change={save} />}
      <div><Button look="main" type="submit" busy={save.busy} disabled={!isChanged}>Save</Button></div>
    </form>
  );
}

function Devices() {
  const { data, error, refetch } = useQuery(devicesQuery);
  const end = useChange({
    send: ({ id }: { id: string | null }, once) => take(id === null
      ? api.DELETE("/api/v1/session/devices", { headers: once })
      : api.DELETE("/api/v1/session/devices/{session_id}", { params: { path: { session_id: id } }, headers: once })),
    refreshes: ["settings"],
    onSaved: (saved, { id }) => say(id !== null || !saved ? "Signed out" : `${saved.ended} signed out`),
  });
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <LoadingRows label="Loading the devices" />;
  const devices = data.toSorted((a, b) => Number(b.current) - Number(a.current) || b.last_used_at.localeCompare(a.last_used_at));
  return (
    <section aria-labelledby="settings-devices">
      <h3 id="settings-devices">Signed in</h3>
      <NotSavedNote change={end} />
      <List label="Signed in">
        {devices.map(({ id, device, current, created_at, last_used_at }) => (
          <Row
            key={id}
            title={device}
            detail={current ? "This device" : `Used ${dayWords(last_used_at)}, signed in ${dayWords(created_at)}`}
            actions={!current && <Button small disabled={end.busy} aria-label={`Sign out ${device}, used ${dayWords(last_used_at)}`} onClick={() => end.run({ id })}>Sign out</Button>}
          />
        ))}
      </List>
      {devices.length > 2 && <Button small disabled={end.busy} onClick={() => end.run({ id: null })}>Sign out all others</Button>}
    </section>
  );
}
