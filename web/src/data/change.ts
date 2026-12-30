import { type QueryClient, useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { askAgainNow, isServerAway } from "../api/connection";
import { ApiError } from "../api/errors";
import { note } from "../api/report";
import { say } from "../ui/say";
import type { QueryArea } from "./keys";
import { refresh } from "./refresh";
import { stay } from "./whichOpen";
import { type Attempt, hasFile, LEFT, newKey, NO_CONNECTION, NOT_SENT, type NotSaved, Tries } from "./tries";

/** Add to the call of a change: `{ body, headers: once }`. */
export type Once = {
  "Idempotency-Key": string;
};

interface Options<Input, Output> {
  send: (input: Input, once: Once) => Promise<Output>;
  refreshes: readonly QueryArea[];
  /** By this name other places see that it is on its way. */
  key?: readonly unknown[];
  /** Puts the answer into what is loaded, and then nothing has to be loaded again. */
  apply?: (client: QueryClient, output: Output) => void;
  /**
   * The answer is undefined if the change was made on an earlier try and its answer is no longer known, also when
   * somebody looked and said "It is saved". Close or empty the form here in every case.
   */
  onSaved?: (output: Output | undefined, input: Input) => void;
  /** Not saved, or not known. For what the page shows before the answer; the note says it anyway. */
  onNotSaved?: (problem: NotSaved, input: Input) => void;
}

/** Sends a change. Undefined: it was made on an earlier try, and the answer of then is no longer known. */
export async function sendAttempt<Input, Output>(attempt: Attempt<Input, (input: Input, once: Once) => Promise<Output>>): Promise<Output | undefined> {
  stay();
  const send = () => attempt.send(attempt.input, { "Idempotency-Key": attempt.key });
  try {
    return await send();
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    if (error.code === "already_done") return undefined;
    // Another file with the same name, size and time. The server compared the content: this one it never got.
    // Without a file the first request may have been saved, so nothing is sent under a new key.
    if (error.code !== "idempotency_key_reused" || !hasFile(attempt.input)) throw error;
    attempt.key = newKey();
    return send();
  }
}

/**
 * The one way to change something on the server:
 *
 *     const create = useChange({
 *       send: (body: { name: string }, once) => take(api.POST("/api/v1/collections", { body, headers: once })),
 *       refreshes: ["collections"],
 *       onSaved: () => say("Collection created"),
 *     });
 *     <NotSavedNote change={create} />
 *     <Button look="main" busy={create.busy} onClick={() => create.run({ name })}>Create</Button>
 *
 * One change at a time: while one is running, `run` does nothing, however fast somebody presses Enter. As long
 * as a result is unknown, `run` with the same input repeats exactly the first request, so the server does it once;
 * see `Tries`. What the page showed belongs into the input (`expected_quantity`), not into `send`.
 */
export function useChange<Input, Output>(options: Options<Input, Output>) {
  const client = useQueryClient();
  const latest = useRef(options);
  const mounted = useRef(false);
  const running = useRef(false);
  const [tries] = useState(() => new Tries<Input, Options<Input, Output>["send"]>());
  const [last, setLast] = useState<{ input: Input; problem: NotSaved }>();

  useEffect(() => {
    latest.current = options;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (tries.unknown()) say(LEFT, { bad: true });
    };
  }, [tries]);

  const isOpen = tries.unknown() !== undefined; // whatever the note says; every change to `tries` sets the note too
  useEffect(() => {
    if (!isOpen) return;
    // Loading the page anew forgets the key; the browser asks first.
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  const { mutate, isPending } = useMutation({
    ...(options.key && { mutationKey: options.key }),
    mutationFn: (attempt: Attempt<Input, Options<Input, Output>["send"]>) => sendAttempt(attempt),
    onSuccess: (output, { input }) => {
      tries.settle(input);
      setLast(tries.unknown());
      if (output !== undefined && latest.current.apply) latest.current.apply(client, output);
      else void refresh(client, latest.current.refreshes);
      latest.current.onSaved?.(output, input);
    },
    onError: (error, attempt) => {
      const problem = tries.failed(attempt, error);
      if (mounted.current) setLast({ input: attempt.input, problem });
      else say(problem.saved === "unknown" ? LEFT : problem.text, { bad: true }); // the page was left
      latest.current.onNotSaved?.(problem, attempt.input);
      // It may have been saved, or somebody else was faster: show what the server has. Without a connection that happens when it is back.
      if (problem.saved === "unknown" || problem.conflict) void refresh(client, latest.current.refreshes);
    },
    onSettled: () => {
      running.current = false;
    },
  });

  const run = useCallback(
    (input: Input) => {
      if (running.current) return;
      if (isServerAway() && !tries.isOpen(input)) {
        askAgainNow(); // it may be back, and the next press then works
        const open = tries.unknown(); // its note stays, and with it "Try again" for it
        const problem = open ? NOT_SENT : NO_CONNECTION;
        note("change-not-sent");
        if (mounted.current) setLast(open ?? { input, problem });
        if (open || !mounted.current) say(problem.text, { bad: true });
        latest.current.onNotSaved?.(problem, input);
        return;
      }
      running.current = true;
      setLast(tries.unknown());
      mutate(tries.attempt(input, latest.current.send));
    },
    [mutate, tries],
  );
  /** Somebody has looked: it is saved. The form does what it does after every save. */
  const settle = useCallback(() => {
    if (!last) return;
    tries.settle(last.input);
    setLast(tries.unknown());
    latest.current.onSaved?.(undefined, last.input);
    void refresh(client, latest.current.refreshes);
  }, [client, last, tries]);
  return {
    run,
    busy: isPending,
    /** True from the call of `run` on; `busy` follows a moment later. */
    isRunning: useCallback(() => running.current, []),
    problem: last?.problem,
    /** Sends the same again. It is never done twice, unless `problem.look`: then it is a new change. */
    again: useCallback(() => {
      if (!last) return;
      if (last.problem.look) tries.settle(last.input);
      run(last.input);
    }, [last, run, tries]),
    settle,
    /** Takes the note away. Only for a change that was not saved. */
    dismiss: useCallback(() => setLast(tries.unknown()), [tries]),
  };
}

export type Change = Pick<ReturnType<typeof useChange>, "problem" | "again" | "busy" | "settle" | "dismiss">;
