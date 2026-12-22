import { type FormEvent, useEffect, useRef, useState } from "react";

import { ApiError, messageOf } from "../api/errors";
import { type Session, useSignIn } from "../data/session";
import { Button } from "../ui/Button";
import { PasswordField, TextField } from "../ui/Field";
import { Logo } from "../ui/Logo";
import { Note } from "../ui/Note";

/** Shown at whatever address was opened; after signing in, that page appears. */
export function SignInPage({ ended }: { ended: Session["ended"] }) {
  const signIn = useSignIn();
  const password = useRef<HTMLInputElement>(null);
  const paused = usePause(signIn.error);
  const wrong = signIn.error instanceof ApiError && signIn.error.code === "wrong_credentials";

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (paused) return;
    const form = new FormData(event.currentTarget);
    signIn.mutate(
      { username: String(form.get("username")), password: String(form.get("password")) },
      { onError: () => password.current?.select() },
    );
  };

  return (
    <main className="sign-in">
      <title>Sign in - OpenYuGi</title>
      <div className="sign-in-art">
        <Logo kind="mark" alt="" />
      </div>
      <form className="sign-in-form" onSubmit={submit}>
        <Logo kind="wordmark" />
        <h1>Sign in to your collection</h1>
        {ended === "expired" && !signIn.error && <Note>Your session has ended. Sign in again to go on.</Note>}
        {/* oxlint-disable-next-line jsx-a11y/no-autofocus -- the page has no other purpose */}
        <TextField label="User name" name="username" autoComplete="username" autoCapitalize="none" spellCheck={false} required autoFocus />
        <PasswordField
          ref={password}
          label="Password"
          name="password"
          autoComplete="current-password"
          required
          error={wrong ? "That did not match. Check both fields and try again." : undefined}
        />
        <div role="alert">
          {wrong && <span className="sr">That did not match. Check both fields and try again.</span>}
          {signIn.error && !wrong && (
            <Note kind="bad">{paused ? `Too many wrong tries. You can try again in ${paused}.` : retryText(signIn.error)}</Note>
          )}
        </div>
        <Button look="main" type="submit" wide busy={signIn.isPending} disabled={paused !== undefined}>
          Sign in
        </Button>
        <small>After several wrong tries, sign-in pauses for a while.</small>
      </form>
    </main>
  );
}

function retryText(error: Error): string {
  return error instanceof ApiError && error.status === 429 ? "You can try again now." : messageOf(error);
}

/** How long sign-in is paused after too many wrong tries, in words; undefined when it is not. */
function usePause(error: Error | null): string | undefined {
  const seconds = error instanceof ApiError && error.status === 429 ? (error.retryAfter ?? 60) : undefined;
  const [over, setOver] = useState<Error | null>(null);
  useEffect(() => {
    if (seconds === undefined) return;
    const timer = setTimeout(() => setOver(error), seconds * 1000);
    return () => clearTimeout(timer);
  }, [error, seconds]);
  if (seconds === undefined || over === error) return undefined;
  return seconds < 90 ? `${seconds} seconds` : `${Math.ceil(seconds / 60)} minutes`;
}
