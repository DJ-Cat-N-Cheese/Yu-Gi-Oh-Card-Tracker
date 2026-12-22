import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useLocation } from "react-router";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import { useChange } from "../data/change";
import { setSession, useSession } from "../data/session";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { PasswordField } from "../ui/Field";
import { Note } from "../ui/Note";
import { NotSavedNote } from "../ui/NotSavedNote";
import { say } from "../ui/say";

const SHORTEST = 8;

/** Asks for an own password as long as it is the one of a new installation: after signing in, and on Home. */
export default function DefaultPassword() {
  const { data: session } = useSession();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(session?.fresh === true);
  const close = () => setOpen(false);
  return (
    <>
      {session?.default_password && pathname === "/" && (
        <div className="shell-note">
          <Note kind="warn" action={<Button small onClick={() => setOpen(true)}>Choose a password</Button>}>
            Everybody in your network who knows OpenYuGi can sign in, because the password is still the first one.
          </Note>
        </div>
      )}
      <Dialog open={open} onClose={close} title="Choose your own password">
        <PasswordForm username={session?.username ?? ""} onDone={close} />
      </Dialog>
    </>
  );
}

function PasswordForm({ username, onDone }: { username: string; onDone: () => void }) {
  const client = useQueryClient();
  const [problem, setProblem] = useState<{ first?: string; second?: string }>({});
  const change = useChange({
    send: (password: string) =>
      take(api.PUT("/api/v1/session/account", { body: { username, current_password: "admin", new_password: password } })),
    refreshes: [],
    onSaved: (session) => {
      if (session) setSession(client, session);
      say("Password changed. Other devices have to sign in again.");
      onDone();
    },
  });
  const refused = change.problem?.error instanceof ApiError && change.problem.error.field === "new_password";

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const [first, second] = [String(form.get("first")), String(form.get("second"))];
    const found = {
      ...(first.length < SHORTEST && { first: `Use at least ${SHORTEST} characters.` }),
      ...(first !== second && { second: "The two passwords differ." }),
    };
    setProblem(found);
    if (Object.keys(found).length === 0) change.run(first);
  };

  return (
    <form onSubmit={submit}>
      <p>OpenYuGi still uses the password of a new installation. Anybody in your network could sign in with it.</p>
      <input type="text" name="username" autoComplete="username" value={username} readOnly hidden />
      <PasswordField
        label="New password"
        name="first"
        autoComplete="new-password"
        hint={`At least ${SHORTEST} characters`}
        error={problem.first ?? (refused ? change.problem?.text : undefined)}
      />
      <PasswordField label="The same again" name="second" autoComplete="new-password" error={problem.second} />
      {!refused && <NotSavedNote change={change} />}
      <div className="actions">
        <Button onClick={onDone}>Later</Button>
        <Button look="main" type="submit" busy={change.busy}>
          Save password
        </Button>
      </div>
    </form>
  );
}
