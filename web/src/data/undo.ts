import type { QueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { ApiError, messageOf } from "../api/errors";
import { closeMessage, isOpen, say, sayInstead } from "../ui/say";
import type { Once } from "./change";
import type { CollectionChange } from "./collectionChange";
import type { QueryArea } from "./keys";
import { forgetUndo, setLastUndo } from "./lastUndo";
import { refresh } from "./refresh";
import { newKey, Tries } from "./tries";

/** For changes that often come one after the other. While the message of the last one is open, they share it and its Undo. */
export interface SameKind {
  /** What is the same: "moved", "added". */
  kind: string;
  /** How many this change was about. */
  count: number;
  /** The message for all of them together. */
  all: (count: number) => string;
}
/** Per kind the message that may still be open, with its changes, the oldest first. */
const shared = new Map<string, { message: number; count: number; changes: string[] }>();

/**
 * Says what was saved and offers to take it back:
 *
 *     sayDone(client, `Moved ${counted(2, "card")} to Blue Binder`, change, { kind: "moved", count: 2, all: (n) => `Moved ${counted(n, "card")}` });
 *
 * This stands in the place of "Are you sure?". Works after the page was left. Without an answer from the server there
 * is nothing to undo.
 */
export function sayDone(client: QueryClient, text: string, change: CollectionChange | undefined, same?: SameKind): void {
  const id = change?.undo_id;
  if (!id) {
    say(text);
    return;
  }
  const before = same && shared.get(same.kind);
  const open = before && isOpen(before.message) ? before : undefined;
  const changes = [...(open?.changes ?? []), id];
  let message: number | undefined;
  const undo = undoOnce(client, changes, () => message !== undefined && closeMessage(message));
  setLastUndo(undo);
  if (!same) {
    message = say(text, { undo });
    return;
  }
  const count = (open?.count ?? 0) + same.count;
  if (open) sayInstead(open.message, same.all(count), undo);
  message = open?.message ?? say(text, { undo });
  shared.set(same.kind, { message, count, changes });
}

/**
 * For changes that need no message, such as a number: only Ctrl+Z and "Undo last" take them back, all of `changes`
 * (their `undo_id`s) in one step. The result is for `forgetUndo`, when they were taken back another way.
 */
export function rememberDone(client: QueryClient, changes: readonly string[]): () => void {
  const undo = undoOnce(client, changes);
  setLastUndo(undo);
  return undo;
}

/** As `sayDone`, for what is not in a collection: `send` takes it back. */
export function sayWithUndo(client: QueryClient, text: string, refreshes: readonly QueryArea[], send: (once: Once) => Promise<unknown>): void {
  const once: Once = { "Idempotency-Key": newKey() }; // the same for every try
  let running = false;
  const undo = () => {
    if (running) return;
    running = true;
    forgetUndo(undo);
    closeMessage(message);
    void send(once)
      .then(
        () => say("Undone", { brief: true }),
        (error: unknown) => {
          const refused = error instanceof ApiError && error.code === "conflict";
          say(refused ? `Cannot be undone: ${messageOf(error)}` : `Not undone. ${messageOf(error)}`, { bad: true, ...(!refused && { action: { label: "Try again", run: undo } }) });
        },
      )
      .finally(() => {
        running = false;
        void refresh(client, refreshes);
      });
  };
  const message = say(text, { undo });
  setLastUndo(undo);
}

/** The name of a change begins with its file. */
const renamed = new Map<string, string>();
export function fileRenamed(from: string, to: string): void {
  renamed.set(from, to);
  renamed.delete(to); // that name is the present one again
}

/** `file#number`, with the name that the file has now. */
export function nameNow(id: string): string {
  const end = id.lastIndexOf("#");
  if (end < 0) return id;
  let file = id.slice(0, end);
  const seen = new Set<string>(); // renamed there and back
  while (renamed.has(file) && !seen.has(file)) {
    seen.add(file);
    file = renamed.get(file)!;
  }
  return file + id.slice(end);
}

const CHANGED_SINCE = "the cards were changed since. See History.";

/** Takes back all of `changes`, the newest first. What is done is not done again after "Try again". `onStart`: also with Ctrl+Z. */
function undoOnce(client: QueryClient, changes: readonly string[], onStart?: () => void): () => void {
  const tries = new Tries<string>();
  const waiting = [...changes];
  let running = false;
  const run = async () => {
    if (running) return;
    running = true;
    forgetUndo(undo);
    onStart?.();
    try {
      while (waiting.length > 0) if (!(await undoOne(waiting.at(-1)!))) return;
      say("Undone", { brief: true });
    } finally {
      running = false;
      void refresh(client, ["collections", "decks"]);
    }
  };
  const undoOne = async (id: string): Promise<boolean> => {
    const attempt = tries.attempt(id, undefined);
    try {
      await take(api.POST("/api/v1/undo", { body: { operation_id: nameNow(id) }, headers: { "Idempotency-Key": attempt.key } }));
    } catch (error) {
      const code = error instanceof ApiError ? error.code : undefined;
      if (code === "conflict") {
        // The number of a change stands behind "#"; anything else is more than cards, and the server says what is in the way.
        const why = id.includes("#") ? CHANGED_SINCE : (error as ApiError).message;
        const done = changes.length - waiting.length;
        say(done > 0 ? `${done} of ${changes.length} changes undone. The rest cannot be undone: ${why}` : id.includes("#") ? `Cannot be undone, ${why}` : `Cannot be undone: ${why}`, { bad: true });
        return false;
      }
      if (code !== "already_done" && code !== "already_undone") {
        const problem = tries.failed(attempt, error);
        const text = problem.saved === "unknown" ? problem.text : problem.text.replace("Not saved", "Not undone");
        say(text, { bad: true, ...(!problem.look && { action: { label: "Try again", run: undo } }) });
        return false;
      }
    }
    waiting.pop();
    return true;
  };
  function undo(): void {
    void run();
  }
  return undo;
}
