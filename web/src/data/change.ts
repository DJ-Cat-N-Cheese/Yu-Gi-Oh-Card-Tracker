import { type QueryClient, useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, ConnectionError, messageOf } from "../api/errors";

/** The first part of every query key. A change names the ones it touches; see docs/Architecture.md. */
export type QueryArea = "app" | "collections" | "decks" | "purchases" | "sealed" | "scan" | "review" | "imports" | "jobs" | "keys" | "settings" | "updates" | "images" | "preferences";

/** Add to the call of a change: `{ body, headers: once }`. */
export type Once = {
  "Idempotency-Key": string;
};

export interface NotSaved {
  /** no: nothing was changed. unknown: the answer was lost, or the server failed on the way. */
  saved: "no" | "unknown";
  text: string;
  error: unknown;
}

const LOST = "The connection broke off before the answer came. Trying again is safe: nothing is done twice.";
const UNCLEAR = "It is not certain whether this was saved. Look before you try again.";

export function explain(error: unknown): NotSaved {
  if (error instanceof ConnectionError) return { saved: "unknown", text: LOST, error };
  if (error instanceof ApiError) {
    if (error.status === 401) return { saved: "no", text: "Not saved, because your session had ended.", error };
    if (error.status < 500 && error.code !== "outcome_unknown") return { saved: "no", text: `Not saved. ${error.message}`, error };
  }
  return { saved: "unknown", text: error instanceof ApiError ? UNCLEAR : `${UNCLEAR} (${messageOf(error)})`, error };
}

/** The server knows the change by this. Not `randomUUID`: browsers have it only with https. */
export function newKey(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** The history shows every change, so it always belongs to it. */
export function refresh(client: QueryClient, areas: readonly QueryArea[]): Promise<unknown> {
  return Promise.all([...areas, "history"].map((area) => client.invalidateQueries({ queryKey: [area] })));
}

let unseen: ((problem: NotSaved) => void) | undefined;

/** The frame shows failures whose page has been left. */
export function onUnseenFailure(show: (problem: NotSaved) => void): void {
  unseen = show;
}

interface Options<Input, Output> {
  send: (input: Input, once: Once) => Promise<Output>;
  refreshes: readonly QueryArea[];
  /** The answer is undefined if the change was made on an earlier try and its answer is no longer known. */
  onSaved?: (output: Output | undefined, input: Input) => void;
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
 * One change at a time: while one is running, `run` does nothing, however fast somebody presses Enter. After a lost
 * connection, the same input is sent with the same key, so the server does it once.
 */
export function useChange<Input, Output>(options: Options<Input, Output>) {
  const client = useQueryClient();
  const latest = useRef(options);
  const mounted = useRef(false);
  const running = useRef(false);
  /** The try whose answer was lost. */
  const open = useRef<{ content: string; key: string } | undefined>(undefined);
  const [last, setLast] = useState<{ input: Input; problem: NotSaved }>();

  useEffect(() => {
    latest.current = options;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const { mutate, isPending } = useMutation({
    mutationFn: async ({ input, key }: { input: Input; key: string }): Promise<Output | undefined> => {
      try {
        return await latest.current.send(input, { "Idempotency-Key": key });
      } catch (error) {
        if (error instanceof ApiError && error.code === "already_done") return undefined;
        throw error;
      }
    },
    onSuccess: (output, { input }) => {
      open.current = undefined;
      latest.current.onSaved?.(output, input);
      void refresh(client, latest.current.refreshes);
    },
    onError: (error, { input, key }) => {
      const problem = explain(error);
      open.current = error instanceof ConnectionError ? { content: JSON.stringify(input), key } : undefined;
      if (mounted.current) setLast({ input, problem });
      else unseen?.(problem);
      // It may have been saved: show what the server has. Without a connection that happens when it is back.
      if (problem.saved === "unknown") void refresh(client, latest.current.refreshes);
    },
    onSettled: () => {
      running.current = false;
    },
  });

  const run = useCallback(
    (input: Input) => {
      if (running.current) return;
      running.current = true;
      setLast(undefined);
      const again = open.current?.content === JSON.stringify(input) ? open.current.key : undefined;
      mutate({ input, key: again ?? newKey() });
    },
    [mutate],
  );
  return {
    run,
    busy: isPending,
    problem: last?.problem,
    /** Sends the same again. */
    again: useCallback(() => last && run(last.input), [last, run]),
    dismiss: useCallback(() => setLast(undefined), []),
  };
}

export type Change = Pick<ReturnType<typeof useChange>, "problem" | "again" | "busy">;
