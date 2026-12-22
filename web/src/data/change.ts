import { type QueryClient, useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "../api/errors";
import type { QueryArea } from "./keys";
import { LEFT, newKey, type NotSaved, Tries } from "./tries";

/** Add to the call of a change: `{ body, headers: once }`. */
export type Once = {
  "Idempotency-Key": string;
};

/** The history shows every change, so it always belongs to it. */
export function refresh(client: QueryClient, areas: readonly QueryArea[]): Promise<unknown> {
  return Promise.all(([...areas, "history"] as const).map((area) => client.invalidateQueries({ queryKey: [area] })));
}

let unseen: ((text: string) => void) | undefined;

/** The frame shows failures whose page has been left. */
export function onUnseenFailure(show: (text: string) => void): void {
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
 * One change at a time: while one is running, `run` does nothing, however fast somebody presses Enter. As long
 * as a result is unknown, the same input is sent with the same key, so the server does it once; see `Tries`.
 */
export function useChange<Input, Output>(options: Options<Input, Output>) {
  const client = useQueryClient();
  const latest = useRef(options);
  const mounted = useRef(false);
  const running = useRef(false);
  const [tries] = useState(() => new Tries<Input>());
  const [last, setLast] = useState<{ input: Input; problem: NotSaved }>();

  useEffect(() => {
    latest.current = options;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const left = tries.unknown();
      if (left) unseen?.(LEFT);
    };
  }, [tries]);

  const { mutate, isPending } = useMutation({
    mutationFn: async (attempt: { input: Input; key: string }): Promise<Output | undefined> => {
      const send = () => latest.current.send(attempt.input, { "Idempotency-Key": attempt.key });
      try {
        return await send();
      } catch (error) {
        if (!(error instanceof ApiError)) throw error;
        if (error.code === "already_done") return undefined;
        // Another file with the same name, size and time. The server compared the content: this one it never got.
        if (error.code !== "idempotency_key_reused") throw error;
        attempt.key = newKey();
        return send();
      }
    },
    onSuccess: (output, { input }) => {
      tries.settle(input);
      setLast(tries.unknown());
      latest.current.onSaved?.(output, input);
      void refresh(client, latest.current.refreshes);
    },
    onError: (error, { input, key }) => {
      const problem = tries.failed(input, key, error);
      if (mounted.current) setLast({ input, problem });
      else unseen?.(problem.saved === "unknown" ? LEFT : problem.text);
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
      setLast(tries.unknown());
      mutate({ input, key: tries.keyFor(input) });
    },
    [mutate, tries],
  );
  /** Somebody has looked: this change is done with. */
  const settle = useCallback(() => {
    if (last) tries.settle(last.input);
    setLast(tries.unknown());
  }, [last, tries]);
  return {
    run,
    busy: isPending,
    problem: last?.problem,
    /** Sends the same again. It is never done twice, unless `problem.look`: then it is a new change. */
    again: useCallback(() => {
      if (!last) return;
      if (last.problem.look) tries.settle(last.input);
      run(last.input);
    }, [last, run, tries]),
    settle,
  };
}

export type Change = Pick<ReturnType<typeof useChange>, "problem" | "again" | "busy" | "settle">;
