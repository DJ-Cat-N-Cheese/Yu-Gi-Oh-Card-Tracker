import "./SignInPage.css";

import { type FormEvent, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { ApiError, messageOf } from "../api/errors";
import { useSession, useSignIn } from "../data/session";
import { Button } from "../ui/Button";
import { PasswordField, TextField } from "../ui/TextField";
import { Logo } from "../ui/Logo";
import { Note } from "../ui/Note";
import { focusNextPage } from "../ui/Page";
import { ConnectionLine } from "./ConnectionLine";

/** Shown at whatever address was opened; after signing in, that page appears. */
export function SignInPage() {
  useEffect(focusNextPage, []);
  return (
    <main className="sign-in">
      <title>Sign in - OpenYuGi</title>
      <SignIn />
      <Registration />
    </main>
  );
}

/** WebKit can ignore focus while a lazy style sheet is on its way. Give the field another
 * chance as each sheet settles, unless the person has already gone on to something else. */
function returnTo(field: HTMLElement): void {
  if (!field.isConnected || field === document.body) return;
  field.focus({ preventScroll: true });
  if (document.activeElement !== document.body) return;
  const waiting = [...document.querySelectorAll<HTMLLinkElement>('link[rel="stylesheet"]')].filter((link) => !link.sheet);
  if (!waiting.length) return;
  const controller = new AbortController();
  const cancel = () => controller.abort();
  const options = { signal: controller.signal, capture: true };
  for (const event of ["pointerdown", "keydown", "focusin", "pagehide"]) window.addEventListener(event, cancel, options);
  let left = waiting.length;
  const ready = () => {
    if (field.isConnected && document.activeElement === document.body) field.focus({ preventScroll: true });
    if (--left === 0 || !field.isConnected || document.activeElement !== document.body) cancel();
  };
  for (const link of waiting) {
    link.addEventListener("load", ready, options);
    link.addEventListener("error", ready, options);
  }
}

/** Multi-user: where an administrator opened registration, the way to make an account. */
function Registration() {
  const open = useSession().data?.registration === "open";
  return open ? <p className="sign-in-register"><a href="/register">Make an account</a></p> : null;
}

/**
 * Covers the page when its session has ended. The page and its open windows stay below, untouched and out of
 * reach, so nothing typed is lost; the focus returns to where it was.
 */
export function SignInAgain() {
  const window = useRef<HTMLDialogElement>(null);
  const [before] = useState(() => document.activeElement); // read before the first field takes the focus
  useEffect(() => {
    const element = window.current;
    element?.showModal();
    return () => {
      element?.close();
      if (before instanceof HTMLElement) returnTo(before);
    };
  }, [before]);
  return createPortal(
    // The browser's own window: it is above everything else and makes the rest inert, also windows of the library.
    <dialog
      ref={window}
      className="sign-in sign-in--again"
      aria-label="Sign in again"
      // Esc must not close it: refused as a key, as a request, and, should a browser insist, by opening again.
      onKeyDown={(event) => event.key === "Escape" && event.preventDefault()}
      onCancel={(event) => event.preventDefault()}
      onClose={(event) => event.currentTarget.isConnected && event.currentTarget.showModal()}
    >
      <SignIn again />
      <ConnectionLine />
    </dialog>,
    document.body,
  );
}

function SignIn({ again = false }: { again?: boolean }) {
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
    <>
      <div className="sign-in-art">
        <Logo kind="large" />
      </div>
      <form className="sign-in-form" onSubmit={submit}>
        <Logo kind="name" />
        <h1>Sign in to your collection</h1>
        {again && !signIn.error && <Note>Your session has ended. Sign in again to go on. What you typed is still there.</Note>}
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
    </>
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
