import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { messageOf } from "../../api/errors";
import { useSession } from "../../data/session";
import { Button } from "../../ui/Button";
import { PasswordField, Select, Switch, TextField } from "../../ui/Field";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { dayWords } from "./data";

type Account = components["schemas"]["Account"];
type Invitation = components["schemas"]["InvitationOut"];
const usersQuery = { queryKey: ["settings", "users"] as const, queryFn: ({ signal }: { signal: AbortSignal }) => take(api.GET("/api/v1/users", { signal })) };
const invitationsQuery = { queryKey: ["settings", "invitations"] as const, queryFn: ({ signal }: { signal: AbortSignal }) => take(api.GET("/api/v1/invitations", { signal })) };
const registrationQuery = { queryKey: ["settings", "registration"] as const, queryFn: ({ signal }: { signal: AbortSignal }) => take(api.GET("/api/v1/registration", { signal })) };

/** Accounts of this server (administrators). Each account has its own collections, decks and storages; nobody sees another's. */
export function Users() {
  const client = useQueryClient();
  const me = useSession().data?.user_id;
  const { data: accounts, error } = useQuery(usersQuery);
  const [busy, setBusy] = useState<string>();
  const run = async (key: string, work: () => Promise<unknown>, done: string) => {
    setBusy(key);
    try {
      await work();
      say(done);
      await client.invalidateQueries({ queryKey: ["settings"] });
    } catch (failed) {
      say(messageOf(failed), { bad: true });
    } finally {
      setBusy(undefined);
    }
  };
  if (!accounts) return error ? <Note kind="bad">{messageOf(error)}</Note> : <LoadingRows label="Loading the accounts" count={3} />;
  const change = (account: Account, body: components["schemas"]["AccountChange"], done: string) =>
    run(`${account.id}-change`, () => take(api.PATCH("/api/v1/users/{user_id}", { params: { path: { user_id: account.id } }, body })), done);
  return (
    <>
      <p className="settings-text">Every account has its own collections, decks, storages and purchases; card data, pictures and prices are shared. The last active administrator stays one.</p>
      <List label="Accounts">
        {accounts.map((account) => (
          <Row key={account.id}
            title={<>{account.display_name || account.username}{account.id === me ? " (you)" : ""}</>}
            detail={[account.display_name ? account.username : "", account.role === "admin" ? "Administrator" : "User", account.active ? "" : "Deactivated",
              account.last_login_at ? `last signed in ${dayWords(account.last_login_at)}` : "never signed in", `${account.sessions} signed-in device${account.sessions === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}
            actions={
              <span className="settings-actions">
                <Button small disabled={busy !== undefined} onClick={() => void change(account, { role: account.role === "admin" ? "user" : "admin" }, `${account.username} is ${account.role === "admin" ? "a user" : "an administrator"} now`)}>
                  {account.role === "admin" ? "Make user" : "Make administrator"}
                </Button>
                <Button small look={account.active ? "danger" : undefined} disabled={busy !== undefined || account.id === me}
                  onClick={() => void change(account, { active: !account.active }, `${account.username} ${account.active ? "deactivated" : "activated"}`)}>
                  {account.active ? "Deactivate" : "Activate"}
                </Button>
                <ResetPassword account={account} busy={busy !== undefined} onReset={(password) => run(`${account.id}-password`,
                  () => take(api.POST("/api/v1/users/{user_id}/password", { params: { path: { user_id: account.id } }, body: { password } })), `New password set for ${account.username}`)} />
                <a className="btn btn--small" href={`/api/v1/users/${account.id}/backup`} download>Back up</a>
                <RestoreAccount account={account} busy={busy !== undefined} />
                {account.id !== me && <DeleteAccount account={account} busy={busy !== undefined}
                  onDelete={(exportFirst) => run(`${account.id}-delete`, () => take(api.DELETE("/api/v1/users/{user_id}", {
                    params: { path: { user_id: account.id }, query: { confirm: account.username, export: exportFirst } } })), `${account.username} is deleted; the data waits under Deleted accounts`)} />}
                {account.sessions > 0 && account.id !== me && (
                  <Button small disabled={busy !== undefined} onClick={() => void run(`${account.id}-out`,
                    () => take(api.DELETE("/api/v1/users/{user_id}/sessions", { params: { path: { user_id: account.id } } })), `${account.username} is signed out`)}>Sign out everywhere</Button>
                )}
              </span>
            }
          />
        ))}
      </List>
      <NewAccount busy={busy !== undefined} onCreate={(body) => run("create", () => take(api.POST("/api/v1/users", { body })), `Account ${body.username} made`)} />
      <Invitations />
      <Registration />
      <section aria-label="Backups of the accounts" className="settings-users-new">
        <h3>Backups of the accounts</h3>
        <p className="settings-text">Every account's own data, one backup each, in one file. Card data, pictures, prices and scanner models are never in it.</p>
        <div className="settings-actions">
          <a className="btn btn--small" href="/api/v1/users/backup?parts=routine" download>Collections and decks of every account</a>
          <a className="btn btn--small" href="/api/v1/users/backup" download>All personal data of every account</a>
        </div>
      </section>
      <DeletedAccounts />
    </>
  );
}

/** Deleting asks for the user name: a slip of the finger must not delete an account. The data waits in the quarantine. */
function DeleteAccount({ account, busy, onDelete }: { account: Account; busy: boolean; onDelete: (exportFirst: boolean) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [exportFirst, setExportFirst] = useState(true);
  if (!open) return <Button small look="danger" disabled={busy} onClick={() => setOpen(true)}>Delete…</Button>;
  return (
    <span className="settings-actions">
      <TextField label={`Type ${account.username} to delete this account`} autoComplete="off" value={typed} onChange={({ target }) => setTyped(target.value)} />
      <Switch label="Keep a backup of its data first" checked={exportFirst} onChange={({ target }) => setExportFirst(target.checked)} />
      <Button small look="danger" disabled={busy || typed !== account.username} onClick={() => void onDelete(exportFirst).then(() => setOpen(false))}>Delete the account</Button>
      <Button small look="quiet" onClick={() => setOpen(false)}>Cancel</Button>
    </span>
  );
}

/** An administrator's recovery: check a backup of this account, then bring back all of it or one collection. */
function RestoreAccount({ account, busy }: { account: Account; busy: boolean }) {
  const client = useQueryClient();
  const [file, setFile] = useState<File>();
  const [plan, setPlan] = useState<components["schemas"]["BackupPlan"]>();
  const [only, setOnly] = useState("");
  const [typed, setTyped] = useState("");
  const [working, setWorking] = useState(false);
  const [open, setOpen] = useState(false);
  if (!open) return <Button small disabled={busy} onClick={() => setOpen(true)}>Restore…</Button>;
  const send = async (path: "check" | "restore") => {
    if (!file) return;
    setWorking(true);
    try {
      const query = path === "restore" ? `?confirm=${encodeURIComponent(typed)}${only ? `&only=${encodeURIComponent(`collections/${only}`)}` : ""}` : "";
      const answer = await fetch(`/api/v1/users/${account.id}/backup/${path}${query}`, {
        method: "POST", body: file, headers: { "Content-Type": "application/zip", "X-OpenYuGi-Client": "web" } });
      const body = await answer.json();
      if (!answer.ok) throw new Error(body.detail ?? `Not done (${answer.status})`);
      if (path === "check") setPlan(body);
      else {
        say(`Restored for ${account.username}: ${body.replaced.join(", ") || "nothing"}`);
        setOpen(false);
        await client.invalidateQueries({ queryKey: ["settings"] });
      }
    } catch (failed) {
      say(messageOf(failed), { bad: true });
    } finally {
      setWorking(false);
    }
  };
  return (
    <span className="settings-actions">
      <label className="btn btn--small">
        {file ? file.name : "Choose a backup"}
        <input type="file" accept=".zip,application/zip" className="sr" onChange={({ target }) => { setFile(target.files?.[0]); setPlan(undefined); }} />
      </label>
      {!plan && <Button small disabled={!file || working} busy={working} onClick={() => void send("check")}>Check it</Button>}
      {plan && (
        <>
          <Select label="What to bring back" value={only} onChange={({ target }) => setOnly(target.value)}>
            <option value="">{plan.kind === "routine" ? "Its collections and decks" : "All of its data"}</option>
            {plan.collections.map((name) => <option key={name} value={name}>Only the collection {name.replace(/\.json$/, "")}</option>)}
          </Select>
          <TextField label={`Type ${account.username} to restore`} autoComplete="off" value={typed} onChange={({ target }) => setTyped(target.value)} />
          <Button small look="danger" disabled={working || typed !== account.username} busy={working} onClick={() => void send("restore")}>Restore</Button>
        </>
      )}
      <Button small look="quiet" onClick={() => setOpen(false)}>Cancel</Button>
    </span>
  );
}

const deletedQuery = { queryKey: ["settings", "deleted-accounts"] as const, queryFn: ({ signal }: { signal: AbortSignal }) => take(api.GET("/api/v1/users/deleted", { signal })) };

function DeletedAccounts() {
  const client = useQueryClient();
  const { data } = useQuery(deletedQuery);
  const [purging, setPurging] = useState<string>();
  const [typed, setTyped] = useState("");
  if (!data || data.length === 0) return null;
  const act = async (work: () => Promise<unknown>, done: string) => {
    try {
      await work();
      say(done);
      setPurging(undefined);
      await client.invalidateQueries({ queryKey: ["settings"] });
    } catch (failed) {
      say(messageOf(failed), { bad: true });
    }
  };
  return (
    <section aria-label="Deleted accounts" className="settings-users-new">
      <h3>Deleted accounts</h3>
      <p className="settings-text">Their data waits here until it is brought back (the account comes back deactivated) or removed for good.</p>
      <List label="Deleted accounts">
        {data.map((one) => (
          <Row key={one.id} title={one.username ?? one.id} detail={[one.role === "admin" ? "Administrator" : "User", one.deleted && `deleted ${one.deleted}`].filter(Boolean).join(" · ")}
            actions={
              <span className="settings-actions">
                <Button small onClick={() => void act(() => take(api.POST("/api/v1/users/deleted/{entry}/restore", { params: { path: { entry: one.id } } })), `${one.username} is back, deactivated`)}>Bring back</Button>
                {purging === one.id ? (
                  <>
                    <TextField label={`Type ${one.username} to remove its data for good`} autoComplete="off" value={typed} onChange={({ target }) => setTyped(target.value)} />
                    <Button small look="danger" disabled={typed !== one.username} onClick={() => void act(() => take(api.DELETE("/api/v1/users/deleted/{entry}", {
                      params: { path: { entry: one.id }, query: { confirm: typed } } })), `The data of ${one.username} is removed`)}>Remove for good</Button>
                  </>
                ) : <Button small look="danger" onClick={() => { setPurging(one.id); setTyped(""); }}>Remove for good…</Button>}
              </span>
            }
          />
        ))}
      </List>
    </section>
  );
}

function ResetPassword({ account, busy, onReset }: { account: Account; busy: boolean; onReset: (password: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  if (!open) return <Button small disabled={busy} onClick={() => setOpen(true)}>Reset password</Button>;
  return (
    <span className="settings-actions">
      <PasswordField label={`New password for ${account.username}`} autoComplete="new-password" value={password} onChange={({ target }) => setPassword(target.value)} />
      <Button small look="main" disabled={busy || password.length < 8} onClick={() => void onReset(password).then(() => { setOpen(false); setPassword(""); })}>Set</Button>
      <Button small look="quiet" onClick={() => setOpen(false)}>Cancel</Button>
    </span>
  );
}

function NewAccount({ busy, onCreate }: { busy: boolean; onCreate: (body: components["schemas"]["AccountCreate"]) => Promise<void> }) {
  const [body, setBody] = useState<components["schemas"]["AccountCreate"]>({ username: "", password: "", role: "user", display_name: "", email: "" });
  return (
    <section aria-label="New account" className="settings-users-new">
      <h3>New account</h3>
      <div className="settings-users-grid">
        <TextField label="User name" autoComplete="off" value={body.username} onChange={({ target }) => setBody({ ...body, username: target.value })} />
        <PasswordField label="Password" autoComplete="new-password" hint="At least 8 characters; the person can change it" value={body.password} onChange={({ target }) => setBody({ ...body, password: target.value })} />
        <TextField label="Display name (optional)" value={body.display_name ?? ""} onChange={({ target }) => setBody({ ...body, display_name: target.value })} />
        <Select label="Role" value={body.role ?? "user"} onChange={({ target }) => setBody({ ...body, role: target.value as "user" | "admin" })}>
          <option value="user">User: own data</option>
          <option value="admin">Administrator: also the server</option>
        </Select>
      </div>
      <div><Button look="main" disabled={busy || !body.username.trim() || body.password.length < 8}
        onClick={() => void onCreate(body).then(() => setBody({ username: "", password: "", role: "user", display_name: "", email: "" }))}>Make the account</Button></div>
    </section>
  );
}

function Invitations() {
  const client = useQueryClient();
  const { data } = useQuery(invitationsQuery);
  const [link, setLink] = useState<string>();
  const [hours, setHours] = useState("72");
  const make = async () => {
    try {
      const made = await take(api.POST("/api/v1/invitations", { body: { role: "user", hours: Number(hours), note: "" } }));
      setLink(`${window.location.origin}/register?invitation=${encodeURIComponent(made.token)}`);
      await client.invalidateQueries({ queryKey: ["settings", "invitations"] });
    } catch (failed) {
      say(messageOf(failed), { bad: true });
    }
  };
  const open = (data ?? []).filter((one: Invitation) => one.state === "open");
  return (
    <section aria-label="Invitations" className="settings-users-new">
      <h3>Invitations</h3>
      <p className="settings-text">A link for one new account (a user, not an administrator), until it is used, expires or is revoked.</p>
      <div className="settings-actions">
        <Select label="Valid for" value={hours} onChange={({ target }) => setHours(target.value)}>
          <option value="24">1 day</option><option value="72">3 days</option><option value="168">1 week</option><option value="720">30 days</option>
        </Select>
        <Button onClick={() => void make()}>Make an invitation</Button>
      </div>
      {link && <TextField label="Invitation link (shown once; send it privately)" readOnly value={link} onFocus={({ target }) => target.select()} />}
      {open.length > 0 && (
        <List label="Open invitations">
          {open.map((one: Invitation) => (
            <Row key={one.id} title={`Invitation ${one.id}`} detail={`until ${dayWords(one.expires_at)}`}
              actions={<Button small look="danger" onClick={() => void take(api.DELETE("/api/v1/invitations/{invitation_id}", { params: { path: { invitation_id: one.id } } }))
                .then(() => client.invalidateQueries({ queryKey: ["settings", "invitations"] }))}>Revoke</Button>} />
          ))}
        </List>
      )}
    </section>
  );
}

function Registration() {
  const client = useQueryClient();
  const { data } = useQuery(registrationQuery);
  if (!data) return null;
  return (
    <Select label="Who may make an account" value={data.registration}
      onChange={({ target }) => void take(api.PATCH("/api/v1/registration", { body: { registration: target.value as "invite" | "open" } }))
        .then(() => client.invalidateQueries({ queryKey: ["settings", "registration"] }), (failed: unknown) => say(messageOf(failed), { bad: true }))}>
      <option value="invite">Administrators and invitations only</option>
      <option value="open">Everybody who reaches this server (as a user)</option>
    </Select>
  );
}
