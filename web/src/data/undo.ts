import type { QueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { ApiError, messageOf } from "../api/errors";
import { counted } from "../ui/Figures";
import { closeMessage, isOpen, messageStore, say, sayInstead } from "../ui/say";
import type { Once } from "./change";
import { holdingNews } from "./collectionChange";
import type { QueryArea } from "./keys";
import { addUndo, forgetUndo } from "./lastUndo";
import { collectionName, collectionsQuery, openNow } from "./openCollection";
import { preferencesQuery } from "./preferences";
import { refresh } from "./refresh";
import { nameNow } from "./renames";
import { failedText, newKey, Tries } from "./tries";

/** For changes that often come one after the other. While the message of the last one is open, they share it and its Undo. */
export interface SameKind {
  /** What is the same: "moved", "added". */
  kind: string;
  /** How many this change was about. */
  count: number;
  /** The message for all of them together. */
  all: (count: number) => string;
}
/** One of the changes that a message is about. */
interface Part {
  ids: readonly string[];
  count: number;
  /** What Ctrl+Z has for it. */
  step: () => void;
}
/** A message that may still be open, and the changes that it is about, the oldest first. */
interface Said {
  message: number;
  parts: Part[];
  all?: ((count: number) => string) | undefined;
  /** Takes back all of them. */
  undo: () => void;
}
const shared = new Map<string, Said>(); // by kind

const countOf = ({ parts }: Said): number => parts.reduce((sum, { count }) => sum + count, 0);
const together = (client: QueryClient, said: Said, text: string): (() => void) => undoOnce(client, said.parts.flatMap(({ ids }) => ids), text, () => {
  said.parts.forEach(({ step }) => forgetUndo(step));
  closeMessage(said.message);
});

/** The changes that a step of Ctrl+Z is about. */
const changesOf = new Map<() => void, readonly string[]>();
function addStep(step: () => void, changes: readonly string[]): void {
  changesOf.set(step, changes);
  addUndo(step);
}
/** Taken back as a part of something else, so there is nothing left for Ctrl+Z, and the shared message leaves it out. */
function forgetSteps(client: QueryClient, done: readonly string[]): void {
  for (const [step, changes] of changesOf) {
    if (!changes.every((id) => done.includes(id))) continue;
    changesOf.delete(step);
    forgetUndo(step);
  }
  for (const said of shared.values()) {
    const left = said.parts.filter(({ ids }) => !ids.every((id) => done.includes(id)));
    if (left.length === said.parts.length) continue;
    said.parts = left;
    if (!isOpen(said.message)) continue;
    if (left.length === 0) {
      closeMessage(said.message);
      continue;
    }
    const text = said.all!(countOf(said));
    said.undo = together(client, said, text);
    sayInstead(said.message, text, said.undo);
  }
}

/** `undo_ids`: for one that took several requests; the oldest first. */
type Done = { undo_id?: string | null; undo_ids?: readonly string[] };

/**
 * Says what was saved and offers to take it back:
 *
 *     sayDone(client, `Moved ${counted(2, "card")} to Blue Binder`, change, { kind: "moved", count: 2, all: (n) => `Moved ${counted(n, "card")}` });
 *
 * This stands in the place of "Are you sure?". Works after the page was left. Without an answer from the server there
 * is nothing to undo. Ctrl+Z does what the button of the open message does; once the message is closed it takes back
 * one change at a time, and says which. What was done to decks can be done again after its Undo ("Redo").
 */
export function sayDone(client: QueryClient, text: string, change: Done | undefined, same?: SameKind): void {
  const ids = change?.undo_ids ?? (change?.undo_id ? [change.undo_id] : []);
  if (ids.length === 0) {
    say(text);
    return;
  }
  const before = same && shared.get(same.kind);
  const open = before && isOpen(before.message) ? before : undefined;
  const said: Said = open ?? { message: 0, parts: [], undo: () => {} };
  const alone = undoOnce(client, ids, text);
  const step = () => (isOpen(said.message) ? said.undo() : alone());
  said.parts = [...said.parts, { ids, count: same?.count ?? 0, step }];
  said.all = same?.all;
  const textOfAll = open && same ? same.all(countOf(said)) : text;
  said.undo = together(client, said, textOfAll);
  if (open) sayInstead(open.message, textOfAll, said.undo);
  else said.message = say(text, { undo: said.undo });
  addStep(step, ids);
  if (same) shared.set(same.kind, said);
}

/**
 * For changes that need no message, such as a number: only Ctrl+Z and "Undo last" take them back, all of `changes`
 * (their `undo_id`s) in one step. The result is for `forgetUndo`, when they were taken back another way.
 */
export function rememberDone(client: QueryClient, changes: readonly string[], text?: string): () => void {
  const undo = undoOnce(client, changes, text, () => forgetUndo(undo));
  addStep(undo, changes);
  return undo;
}

/** Names what was taken back: "Undone: 5 copies added". */
const sayUndone = (text?: string, where = "") => say(`Undone${where}${text ? `: ${text}` : ""}`, { brief: true });

/** " in Beta", if the page shows another collection than the one of these changes, or all of them. */
function whereOf(client: QueryClient, changes: readonly string[]): string {
  const files = client.getQueryData(collectionsQuery.queryKey);
  const chosen = client.getQueryData(preferencesQuery.queryKey);
  const id = nameNow(changes.at(-1) ?? "");
  const file = id.slice(0, Math.max(0, id.lastIndexOf("#")));
  if (!file || !files || files.length < 2 || !files.includes(file)) return "";
  return chosen?.owned_from === "all" || openNow(client) !== file ? ` in ${collectionName(file)}` : "";
}

/** As `sayDone`, for what is not in a collection: `send` takes it back. With an `offer` the message stays until
 * somebody decides. `undone`: what to say afterwards, if `text` is long or no longer true then. */
export function sayWithUndo(client: QueryClient, text: string, refreshes: readonly QueryArea[], send: (once: Once) => Promise<unknown>, offer?: { label: string; run: () => void }, undone: string | (() => string) = text): number {
  const once: Once = { "Idempotency-Key": newKey() }; // the same for every try
  let running = false;
  const undo = () => {
    if (running) return;
    running = true;
    forgetUndo(undo);
    closeMessage(message);
    void send(once)
      .then(
        () => sayUndone(typeof undone === "string" ? undone : undone()),
        (error: unknown) => {
          const refused = error instanceof ApiError && error.code === "conflict";
          // What stands in the way can be put right, and then the same Undo works.
          say(refused ? `Cannot be undone: ${messageOf(error)}` : failedText(error, "Not undone"), { bad: true, stays: refused, action: { label: "Try again", run: undo } });
        },
      )
      .finally(() => {
        running = false;
        void refresh(client, refreshes);
      });
  };
  const message = say(text, { undo, ...(offer && { stays: true, action: offer, also: { label: "Undo", run: undo } }) });
  addUndo(undo);
  return message;
}

/** As `say` with an "Undo" of its own that "Undo last" and Ctrl+Z know too: without that they take back an older change. */
export function sayUndoable(text: string, run: () => void): void {
  let isDone = false;
  const undo = () => {
    if (isDone) return;
    isDone = true;
    forgetUndo(undo);
    closeMessage(message);
    run();
  };
  const message = say(text, { undo });
  addUndo(undo);
}

/**
 * What was changed outside the collections, decks and money is taken back at its own address; the name of the change
 * says where. `kept`: how many cards stayed as they are, because they were
 * changed since. `back`: what the server calls the Undo, if it can be undone itself.
 */
async function takeBack(id: string, headers: Once): Promise<{ kept: number; back?: string | undefined }> {
  const [kind, language, merge] = id.split(":");
  if (kind === "merge") {
    return { kept: (await take(api.POST("/api/v1/db/duplicates/undo", { body: { merge_id: merge!, language: language! }, headers }))).kept.length };
  }
  if (id.startsWith("ca-")) return { kept: (await take(api.POST("/api/v1/updates/catalog/answers/{answer_id}/undo", { params: { path: { answer_id: id } }, headers }))).kept };
  if (id.startsWith("ce-")) {
    await take(api.POST("/api/v1/db/edits/{edit_id}/undo", { params: { path: { edit_id: id } }, headers }));
    return { kept: 0 };
  }
  const done = await take(api.POST("/api/v1/undo", { body: { operation_id: nameNow(id) }, headers }));
  done?.warnings?.forEach((warning) => say(warning, { stays: true })); // what did not come back with it
  return { kept: 0, back: done?.operation_id ?? undefined };
}
const isOfCatalog = (id: string): boolean => /^(ca-|ce-|merge:)/.test(id);

const SLOW_MS = 1000;
/** Says what is going on if it takes a while, until the function it returns is called. */
export function sayIfSlow(text: string): () => void {
  let message: number | undefined;
  const timer = setTimeout(() => { message = say(`${text} …`, { stays: true }); }, SLOW_MS);
  return () => {
    clearTimeout(timer);
    if (message !== undefined) closeMessage(message);
  };
}

const CHANGED_SINCE = "the cards were changed since. See History.";

/** Only of these the server can undo the Undo as well. */
export const isOfDecks = (id: string): boolean => id.startsWith("deck-");

/**
 * Says what was taken back and offers to do it again. `back` is what the server calls the Undo, `onAgain` tells the
 * person that it is done again, with its own Undo.
 */
export function sayTakenBack(client: QueryClient, text: string, back: string | undefined, onAgain: () => void): void {
  const said = `Undone: ${text}`;
  if (!back) return void say(said);
  const tries = new Tries<string>();
  let running = false;
  const again = async () => {
    if (running) return;
    running = true;
    const attempt = tries.attempt(back, undefined);
    try {
      await take(api.POST("/api/v1/undo", { body: { operation_id: back }, headers: { "Idempotency-Key": attempt.key } }));
      onAgain();
    } catch (error) {
      const code = error instanceof ApiError ? error.code : undefined;
      if (code === "already_done" || code === "already_undone") onAgain();
      else if (code === "conflict") say(`Cannot be done again: ${(error as ApiError).message}`, { bad: true });
      else {
        const problem = tries.failed(attempt, error);
        say(problem.saved === "unknown" ? problem.text : problem.text.replace("Not saved", "Not done again"), { bad: true, ...(!problem.look && { action: { label: "Try again", run: () => void again() } }) });
      }
    } finally {
      running = false;
      void refresh(client, ["decks"]);
    }
  };
  say(said, { action: { label: "Redo", run: () => void again() } });
}

/** Undoing goes on in the order in which it was asked for: an older change may only be free after a newer one. */
let line: Promise<unknown> = Promise.resolve();

/** Takes back all of `changes`, the newest first. What is done is not done again after "Try again". `onStart`: also with Ctrl+Z. */
function undoOnce(client: QueryClient, changes: readonly string[], text?: string, onStart?: () => void): () => void {
  const run = undoing(client, changes, text, onStart);
  return () => void run();
}

/** Takes back `changes` as a part of something else, so without a word unless it fails. True once the page shows it. `onStale`: this one had been taken back before, so nothing came of it now. */
export const takeBackNow = (client: QueryClient, changes: readonly string[], onStale?: (id: string) => void): Promise<boolean> => undoing(client, changes, undefined, undefined, true, onStale)();

/** A tap puts a copy back. Later presses wait for the answer, even when it takes another try.
 * Release the live news and the Undo queue between attempts. Dismissing the message releases the presses. */
export async function putBackTap(client: QueryClient, id: string, refused: () => void): Promise<boolean> {
  let decision: Promise<boolean> | undefined;
  const ask = (text: string) => {
    decision = new Promise((resolve) => {
      const note = say(text, { bad: true, action: { label: "Try again", run: () => resolve(true) } });
      const stop = messageStore.subscribe(() => {
        if (isOpen(note)) return;
        stop();
        resolve(false);
      });
    });
  };
  const run = undoing(client, [id], undefined, undefined, true, refused, { refused, ask });
  do {
    decision = undefined;
    if (await holdingNews(run())) return true;
  } while (await decision);
  return false;
}

function undoing(client: QueryClient, changes: readonly string[], text?: string, onStart?: () => void, isPart = false, onStale?: (id: string) => void, tap?: { refused: () => void; ask: (text: string) => void }): () => Promise<boolean> {
  const tries = new Tries<string>();
  const waiting = [...changes];
  let running = false;
  let kept = 0;
  let isLost = false; // whoever waited for the first answer has gone on
  let back: string | undefined;
  const run = async (): Promise<boolean> => {
    if (running) return false;
    running = true;
    onStart?.();
    const before = line;
    let free!: () => void;
    line = new Promise<void>((resolve) => { free = resolve; });
    const stopSaying = sayIfSlow(`Undoing${text ? `: ${text}` : ""}`);
    try {
      await before;
      while (waiting.length > 0) if (!(await undoOne(waiting.at(-1)!))) return false;
      const [only] = changes;
      if (kept > 0) say(`Undone, except ${counted(kept, "card")} changed since`);
      else if (text && changes.length === 1 && isOfDecks(only!)) sayTakenBack(client, text, back, () => sayDone(client, text, { undo_id: only! }));
      else if (!isPart) sayUndone(text, whereOf(client, changes));
      if (isPart) {
        forgetSteps(client, changes);
        await refresh(client, ["collections"]);
      }
      return true;
    } finally {
      stopSaying();
      free();
      running = false;
      void refresh(client, changes.some(isOfCatalog) ? ["collections", "decks", "purchases", "updates", "app"] : ["collections", "decks", "purchases", "sealed"]);
    }
  };
  const undoOne = async (id: string): Promise<boolean> => {
    const attempt = tries.attempt(id, undefined);
    try {
      const done = await takeBack(id, { "Idempotency-Key": attempt.key });
      kept += done.kept;
      back = done.back;
    } catch (error) {
      const code = error instanceof ApiError ? error.code : undefined;
      if (tap && (!isLost || (error instanceof ApiError && error.answersKey)) && (code === "conflict" || code === "not_found")) {
        tap.refused();
        return false;
      }
      if (!tap && code === "conflict") {
        // The number of a change stands behind "#"; anything else is more than cards, and the server says what is in the way.
        const why = id.includes("#") ? CHANGED_SINCE : (error as ApiError).message;
        const done = changes.length - waiting.length;
        say(done > 0 ? `${done} of ${changes.length} changes undone. The rest cannot be undone: ${why}` : id.includes("#") ? `Cannot be undone, ${why}` : `Cannot be undone: ${why}`, { bad: true });
        return false;
      }
      if (code !== "already_done" && code !== "already_undone") {
        const problem = tries.failed(attempt, error);
        isLost = true;
        const reason = problem.saved === "unknown" ? problem.text : problem.text.replace("Not saved", "Not undone");
        if (tap && !problem.look) tap.ask(reason);
        else say(reason, { bad: true, ...(!problem.look && { action: { label: "Try again", run: undo } }) });
        return false;
      }
      if (code === "already_undone" && !(tap && isLost)) onStale?.(id);
    }
    waiting.pop();
    return true;
  };
  const undo = () => void run();
  return run;
}
