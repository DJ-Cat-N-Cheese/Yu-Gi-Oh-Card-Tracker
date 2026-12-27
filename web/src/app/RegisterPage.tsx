import { useState } from "react";

import { api, take } from "../api/client";
import { messageOf } from "../api/errors";
import { Button } from "../ui/Button";
import { PasswordField, TextField } from "../ui/Field";
import { Logo } from "../ui/Logo";
import { Note } from "../ui/Note";

/** Making an account with an invitation, or without one where an administrator opened registration (multi-user). */
export function RegisterPage() {
  const [invitation] = useState(() => new URLSearchParams(window.location.search).get("invitation") ?? undefined);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [problem, setProblem] = useState<string>();
  const [busy, setBusy] = useState(false);
  const ready = username.trim() && password.length >= 8 && password === repeat;
  const register = async () => {
    setBusy(true);
    setProblem(undefined);
    try {
      await take(api.POST("/api/v1/session/register", { body: { invitation: invitation ?? null, username, password, display_name: displayName, email: "" } }));
      await take(api.POST("/api/v1/session", { body: { username, password } }));
      window.location.assign("/");
    } catch (failed) {
      setProblem(messageOf(failed));
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="alone">
      <Logo kind="animal" className="alone-mark" />
      <form className="register" aria-label="Make an account" onSubmit={(event) => { event.preventDefault(); if (ready) void register(); }}>
        <h1>Make your account</h1>
        <p>{invitation ? "You were invited to this OpenYuGi server." : "This server lets everybody make an account."} Your collections, decks and storages will be your own; nobody else sees them.</p>
        <TextField label="User name" autoComplete="username" value={username} onChange={({ target }) => setUsername(target.value)} />
        <TextField label="Display name (optional)" value={displayName} onChange={({ target }) => setDisplayName(target.value)} />
        <PasswordField label="Password" hint="At least 8 characters" autoComplete="new-password" value={password} onChange={({ target }) => setPassword(target.value)} />
        <PasswordField label="Password again" autoComplete="new-password" value={repeat} onChange={({ target }) => setRepeat(target.value)}
          error={repeat && repeat !== password ? "The passwords differ" : undefined} />
        {problem && <Note kind="bad">{problem}</Note>}
        <Button look="main" type="submit" busy={busy} disabled={!ready}>Make the account</Button>
        <p className="small"><a href="/">Back to signing in</a></p>
      </form>
    </main>
  );
}
