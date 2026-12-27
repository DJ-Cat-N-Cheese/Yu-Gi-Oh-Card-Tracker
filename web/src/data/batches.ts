import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { say } from "../ui/say";
import { type CollectionChange, takeChange, useCollectionChange } from "./collectionChange";
import { savingEnded, savingStarted } from "./lastUndo";
import { contentOf, NO_CONNECTION, type NotSaved } from "./tries";
import { type SameKind, sayDone } from "./undo";

type Request = components["schemas"]["BatchRequest"];
/** The server takes this many in one request. A change of more is sent in parts, and is one change with one Undo all the same. */
export const MOST_AT_ONCE = 10_000;

/** One change of any size. It says itself which collection it belongs to: another one may be open when it is sent. */
export interface Batch {
  file: string;
  operations: Request["operations"];
  /** The message when it is saved, and its line in History. */
  text: string;
  same?: SameKind;
  /** The cards it is about, for the message that it was not saved. */
  cards?: string;
  newStorage?: NonNullable<Request["new_storage"]>;
  /** After each part. */
  onPart?: (saved: CollectionChange | undefined) => void;
  onDone?: () => void;
  /** True when no part was saved. False before retrying that refusal. A lost reply alone says neither. */
  onRefusal?: (refused: boolean) => void;
}
/** The server names the card itself where it can. */
const about = (cards: string | undefined, { text, saved }: NotSaved): string => (cards && saved === "no" && !text.includes(cards) ? `${cards}: ${text}` : text);
/** Pressed twice: the second one finds out what became of the first. */
const isSame = (one: Batch, other: Batch): boolean => one.file === other.file && contentOf(one.operations) === contentOf(other.operations);
interface Job {
  batch: Batch;
  /** So many operations are saved. */
  done: number;
  undoIds: (string | undefined)[];
  /** "Undo last" waits for it. */
  awaited: boolean;
}
type Part = Pick<Batch, "file" | "operations" | "text" | "newStorage">;

/** What a page shows before the answer has to go away before the answer is put in, and comes back for what still waits. */
interface Shown {
  answered: (file: string) => void;
  /** `left`: what is still to be saved, the oldest first, with the number of operations that are done. */
  settled: (left: readonly Pick<Job, "batch" | "done">[], part: Part, isSaved: boolean) => void;
}

/**
 * Changes that are sent one after the other, in the order they were made. None is dropped: each is saved, or it is said
 * that it was not. If one is refused, the next ones are still sent, and the server decides about each.
 */
export function useBatches(shown?: Shown) {
  const client = useQueryClient();
  const queue = useRef<Job[]>([]);
  const jobOf = useRef(new WeakMap<Part, Job>());
  const sent = useRef<Job>(undefined);
  /** The last one that was not saved, as long as only the note says so. */
  const inNote = useRef<{ batch: Batch; text: string; done: number }>(undefined);
  const again = useRef(false); // an earlier one, whose result was not known
  const [progress, setProgress] = useState<{ done: number; total: number }>();
  const [waiting, setWaiting] = useState(0);
  const [refused, setRefused] = useState<string>();

  const end = (job: Job, isSaved: boolean) => {
    if (job.awaited) savingEnded(isSaved);
    job.awaited = false;
  };
  /** Takes the job of this part out of the queue. */
  const settle = (part: Part): Job => {
    const job = jobOf.current.get(part)!;
    // The same change made again while the result of the first was unknown: it was only sent once.
    if (sent.current && sent.current !== job) end(sent.current, true);
    queue.current = queue.current.filter((one) => one !== job && one !== sent.current);
    sent.current = undefined;
    again.current = false;
    return job;
  };
  const show = () => {
    const [first] = queue.current;
    setWaiting(queue.current.length);
    setProgress(first && first.batch.operations.length > MOST_AT_ONCE ? { done: first.done, total: first.batch.operations.length } : undefined);
  };
  const goOn = (part: Part, isSaved: boolean) => {
    show();
    shown?.settled(queue.current, part, isSaved);
    setTimeout(next); // the change is only finished after this
  };
  const idsOf = ({ undoIds }: Job) => undoIds.filter((id) => id !== undefined);
  const change = useCollectionChange<Part>({
    send: async ({ file, operations, text, newStorage }, once) => {
      const saved = await takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file }, query: { response: "summary" } },
        body: { operations, description: text, ...(newStorage && { new_storage: newStorage }) },
        headers: once,
      })));
      shown?.answered(file);
      return saved;
    },
    onSaved: (saved, part) => {
      const job = settle(part);
      const { batch } = job;
      job.done += part.operations.length;
      job.undoIds.push(saved?.undo_id ?? undefined);
      batch.onPart?.(saved);
      if (job.done < batch.operations.length) queue.current.unshift(job);
      else {
        // Without the name of one part, Undo could only bring back the others.
        const isWhole = idsOf(job).length === job.undoIds.length;
        sayDone(client, batch.text, isWhole ? { undo_ids: idsOf(job) } : undefined, batch.same);
        end(job, true);
        batch.onDone?.();
      }
      goOn(part, true);
    },
    onNotSaved: (problem, part) => {
      const job = settle(part);
      end(job, false);
      const { batch, done } = job;
      const text = about(batch.cards, problem);
      if (problem.saved === "no" && done === 0) batch.onRefusal?.(true);
      setRefused(batch.cards);
      if (problem.saved === "no" && done > 0) {
        const lines = batch.operations.length.toLocaleString("en-US");
        sayDone(client, `Only ${done.toLocaleString("en-US")} of ${lines} lines saved`, { undo_ids: idsOf(job) });
      }
      const others = queue.current.length;
      if (problem === NO_CONNECTION && others > 0) {
        queue.current.forEach((one) => {
          end(one, false);
          if (one.done === 0) one.batch.onRefusal?.(true);
        });
        queue.current = [];
        say(`${problem.text} These were ${others + 1} changes.`, { bad: true });
      } else if (others > 0 && !isSame(batch, queue.current[0]!.batch)) say(text, { bad: true }); // the note goes when the next one is sent
      else if (problem.saved === "no") inNote.current = { batch, text, done };
      goOn(part, false);
    },
  });
  const { run } = change;
  const problem = useMemo(() => change.problem && { ...change.problem, text: about(refused, change.problem) }, [change.problem, refused]);

  function next(): void {
    const [job] = queue.current;
    if (sent.current || again.current || !job) return;
    const { batch: { file, text, newStorage, operations }, done } = job;
    const part: Part = { file, text, operations: operations.slice(done, done + MOST_AT_ONCE), ...(newStorage && done === 0 && { newStorage }) };
    jobOf.current.set(part, job);
    sent.current = job;
    run(part);
  }

  const isOpen = waiting > 0;
  useEffect(() => {
    if (!isOpen) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  return {
    ...change,
    problem,
    again: () => {
      if (sent.current || again.current || !change.problem) return;
      again.current = true;
      if (inNote.current?.done === 0) inNote.current.batch.onRefusal?.(false);
      inNote.current = undefined;
      change.again();
    },
    dismiss: () => {
      inNote.current = undefined;
      change.dismiss();
    },
    /** While a change is sent in parts. */
    progress,
    waiting,
    add: (batch: Batch) => {
      if (batch.operations.length === 0) return;
      // The note goes with the next change, perhaps before anybody has seen it.
      if (inNote.current && !isSame(inNote.current.batch, batch)) say(inNote.current.text, { bad: true });
      inNote.current = undefined;
      queue.current.push({ batch, done: 0, undoIds: [], awaited: true });
      savingStarted();
      show();
      next();
    },
  };
}
