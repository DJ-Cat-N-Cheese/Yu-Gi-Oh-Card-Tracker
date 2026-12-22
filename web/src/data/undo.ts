import type { QueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import { counted } from "../ui/Figures";
import { isOpen, say, sayInstead } from "../ui/say";
import type { Once } from "./change";
import { forgetUndo, setLastUndo } from "./lastUndo";
import { refresh } from "./refresh";
import { Tries } from "./tries";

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
export function sayDone(client: QueryClient, text: string, change: { undo_id?: string | null } | undefined, same?: SameKind): void {
  const id = change?.undo_id;
  if (!id) {
    say(text);
    return;
  }
  const before = same && shared.get(same.kind);
  const open = before && isOpen(before.message) ? before : undefined;
  const changes = [...(open?.changes ?? []), id];
  const undo = undoOnce(client, changes);
  setLastUndo(undo);
  if (!same) {
    say(text, { undo });
    return;
  }
  const count = (open?.count ?? 0) + same.count;
  if (open) sayInstead(open.message, same.all(count), undo);
  shared.set(same.kind, { message: open?.message ?? say(text, { undo }), count, changes });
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

/**
 * What was changed outside the collections, decks and money is taken back at its own address; the name of the change
 * says where. The answer is how many cards stayed as they are, because they were changed since.
 */
async function takeBack(id: string, headers: Once): Promise<number> {
  const [kind, language, merge] = id.split(":");
  if (kind === "merge") {
    const { kept } = (await take(api.POST("/api/v1/db/duplicates/undo", { body: { merge_id: merge!, language: language! }, headers }))) as { kept: unknown[] };
    return kept.length;
  }
  if (id.startsWith("ca-")) return (await take(api.POST("/api/v1/updates/catalog/answers/{answer_id}/undo", { params: { path: { answer_id: id } }, headers }))).kept;
  await take(api.POST("/api/v1/undo", { body: { operation_id: nameNow(id) }, headers }));
  return 0;
}
const isOfCatalog = (id: string): boolean => id.startsWith("ca-") || id.startsWith("merge:");

const CHANGED_SINCE = "the cards were changed since. See History.";

/** Takes back all of `changes`, the newest first. What is done is not done again after "Try again". */
function undoOnce(client: QueryClient, changes: readonly string[]): () => void {
  const tries = new Tries<string>();
  const waiting = [...changes];
  let running = false;
  let kept = 0;
  const run = async () => {
    if (running) return;
    running = true;
    forgetUndo(undo);
    try {
      while (waiting.length > 0) if (!(await undoOne(waiting.at(-1)!))) return;
      if (kept > 0) say(`Undone, except ${counted(kept, "card")} changed since`);
      else say("Undone", { brief: true });
    } finally {
      running = false;
      void refresh(client, changes.some(isOfCatalog) ? ["collections", "decks", "updates", "app"] : ["collections", "decks"]);
    }
  };
  const undoOne = async (id: string): Promise<boolean> => {
    const attempt = tries.attempt(id, undefined);
    try {
      kept += await takeBack(id, { "Idempotency-Key": attempt.key });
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
