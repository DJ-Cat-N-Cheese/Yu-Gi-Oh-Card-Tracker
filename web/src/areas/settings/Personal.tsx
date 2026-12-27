import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { messageOf } from "../../api/errors";
import { useSession } from "../../data/session";
import { Button } from "../../ui/Button";
import { TextField } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { say } from "../../ui/say";

type Plan = components["schemas"]["BackupPlan"];

/** Display name and email of the own account. */
export function Profile() {
  const client = useQueryClient();
  const session = useSession().data;
  const [name, setName] = useState(session?.display_name ?? "");
  const [email, setEmail] = useState(session?.email ?? "");
  const save = () => take(api.PATCH("/api/v1/session/profile", { body: { display_name: name, email } }))
    .then(() => { say("Saved"); return client.invalidateQueries({ queryKey: ["session"] }); }, (failed: unknown) => say(messageOf(failed), { bad: true }));
  return (
    <section aria-label="Profile" className="settings-users-new">
      <h3>Profile</h3>
      <div className="settings-users-grid">
        <TextField label="Display name" value={name} onChange={({ target }) => setName(target.value)} />
        <TextField label="Email (optional)" type="email" value={email} onChange={({ target }) => setEmail(target.value)} />
      </div>
      <div><Button onClick={() => void save()}>Update the profile</Button></div>
    </section>
  );
}

/** The own data as one file: collections, storages and their pictures, decks, purchases, preferences, values, scans. */
export function PersonalBackup() {
  const client = useQueryClient();
  const [file, setFile] = useState<File>();
  const [plan, setPlan] = useState<Plan>();
  const [problem, setProblem] = useState<string>();
  const [busy, setBusy] = useState(false);
  const send = async (path: "/api/v1/session/backup/check" | "/api/v1/session/backup/restore") => {
    if (!file) return;
    setBusy(true);
    setProblem(undefined);
    try {
      const answer = await fetch(path, { method: "POST", body: file, headers: { "Content-Type": "application/zip", "X-OpenYuGi-Client": "web" }, credentials: "same-origin" });
      const body = await answer.json() as Plan & { detail?: string };
      if (!answer.ok) throw new Error(body.detail ?? `HTTP ${answer.status}`);
      setPlan(body);
      if (path.endsWith("restore")) {
        say("Restored; the state before is kept in your folder");
        setFile(undefined);
        await client.invalidateQueries();
      }
    } catch (failed) {
      setProblem(messageOf(failed));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section aria-label="Your data" className="settings-users-new">
      <h3>Your data</h3>
      <p className="settings-text">Your collections, storages and their pictures, decks, purchases, preferences, values and card scans, as one file. No card data, no pictures of cards, no passwords, no history.</p>
      <div><a className="btn" href="/api/v1/session/backup" download>Download your data</a></div>
      <label className="settings-users-file">
        <span>Restore from a file</span>
        <input type="file" accept=".zip,application/zip" onChange={({ target }) => { setFile(target.files?.[0]); setPlan(undefined); }} />
      </label>
      {file && !plan && <div><Button disabled={busy} onClick={() => void send("/api/v1/session/backup/check")}>Check the file</Button></div>}
      {plan && file && (
        <Note kind="warn" action={<Button small look="danger" disabled={busy} onClick={() => void send("/api/v1/session/backup/restore")}>Replace my data with it</Button>}>
          {plan.files} files of {plan.username ?? "an account"} from {plan.created_at ?? "?"}: {plan.collections.length} collection(s), {plan.decks} deck(s). Your current data is replaced and kept as a backup in your folder first.
        </Note>
      )}
      {problem && <Note kind="bad">{problem}</Note>}
    </section>
  );
}
