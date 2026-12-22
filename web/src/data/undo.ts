import type { QueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import { say } from "../ui/say";
import type { CollectionChange } from "./collectionChange";
import { refresh } from "./refresh";
import { Tries } from "./tries";

/** The last change with an Undo, for Ctrl+Z. */
let last: (() => void) | undefined;
export function undoLast(): void {
  const run = last;
  last = undefined;
  run?.();
}

/**
 * Says what was saved and offers to take it back: `sayDone(client, "2 copies added", change)`. This stands in the
 * place of "Are you sure?". Works after the page was left. Without an answer from the server there is nothing to undo.
 */
export function sayDone(client: QueryClient, text: string, change: CollectionChange | undefined): void {
  const id = change?.undo_id;
  if (!id) {
    say(text);
    return;
  }
  const undo = undoOnce(client, id);
  last = undo;
  say(text, { undo });
}

/** For a change that needs no message, such as a number: only Ctrl+Z takes it back. */
export function rememberDone(client: QueryClient, change: CollectionChange | undefined): void {
  if (change?.undo_id) last = undoOnce(client, change.undo_id);
}

function undoOnce(client: QueryClient, id: string): () => void {
  const tries = new Tries<string>();
  let running = false;
  const run = async () => {
    if (running) return;
    running = true;
    const attempt = tries.attempt(id, undefined);
    try {
      await take(api.POST("/api/v1/undo", { body: { operation_id: id }, headers: { "Idempotency-Key": attempt.key } }));
      say("Undone");
    } catch (error) {
      if (error instanceof ApiError && error.code === "already_done") say("Undone");
      else if (error instanceof ApiError && error.code === "undo_refused") say("Cannot be undone, the cards were changed since. See History.", { bad: true });
      else {
        const problem = tries.failed(attempt, error);
        if (problem.look) say(problem.text, { bad: true });
        else say(problem.saved === "unknown" ? problem.text : problem.text.replace("Not saved", "Not undone"), { bad: true, action: { label: "Try again", run: () => void run() } });
      }
    } finally {
      running = false;
      void refresh(client, ["collections", "decks"]);
    }
  };
  return () => void run();
}
