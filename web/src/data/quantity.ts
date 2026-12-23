import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useRef, useState } from "react";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { takeChange, useCollectionChange } from "./collectionChange";
import { forgetUndo, savingEnded, savingStarted } from "./lastUndo";
import { rememberDone, sayDone, takeBackNow } from "./undo";

type Schemas = components["schemas"];

/** What somebody wants, and the quantity it started from: if that is no longer true, the server refuses. */
interface Wanted {
  from: number;
  to: number;
  /** It is the small Undo, so there is nothing to undo afterwards. */
  back?: boolean;
}
/** What Undo takes back: from the number after the last press to the one before the first. */
interface Step {
  before: number;
  now: number;
  until: number;
  /** Its time stands still, with this much left. */
  left?: number | undefined;
  /** The next press begins a new step. */
  closed?: boolean;
}
const WAIT_MS = 350;
const UNDO_MS = 8000;

/**
 * The quantity of a stack, for a `Stepper`. Shown at once; several presses are saved together as one change. `entry`
 * is the stack as the page has it now, see `entryOf`; `name` is what it is called when the last copy goes. The
 * component needs a key that belongs to this stack. `onStep`: a change was saved, `id` is its `undo_id`.
 */
export function useQuantity(file: string, entry: Schemas["EntryRefModel"], name: string, onStep?: (step: { id: string; from: number; to: number }) => void) {
  const client = useQueryClient();
  const shown = entry.expected_quantity!;
  const [wanted, setWanted] = useState<Wanted>();
  const latest = useRef<Wanted>(undefined); // the same, also between two drawings and after the page is left
  const sent = useRef<Wanted>(undefined);
  const sending = useRef(false);
  const left = useRef(false);
  const [refused, setRefused] = useState(0);
  /** Everything pressed while Undo shows is one step. */
  const [step, setStep] = useState<Step>();
  const latestStep = useRef<Step>(undefined);
  const savedStep = useRef<Step>(undefined);
  /** The saved changes of the step, for Ctrl+Z, which takes back the same as the small Undo. */
  const stepChanges = useRef<string[]>([]);
  const lastUndo = useRef<() => void>(undefined);
  const go = (to: number, isBack = false) => {
    const from = latest.current?.from ?? shown;
    want(to === from && !change.busy ? undefined : { from, to, back: isBack });
  };
  const show = (next: Step | undefined) => {
    latestStep.current = next;
    setStep(next);
  };
  const want = (next: Wanted | undefined) => {
    latest.current = next;
    setWanted(next);
    if (next) begin();
    else over(false); // taken back before it was sent
  };
  // "Undo last" waits from the press on, not only from the sending: it means this press and not an older change.
  const awaited = useRef(false);
  const begin = () => {
    if (!awaited.current) savingStarted();
    awaited.current = true;
  };
  const over = (isSent: boolean) => {
    if (awaited.current) savingEnded(isSent);
    awaited.current = false;
  };

  const change = useCollectionChange<Schemas["EntryEditRequest"]>({
    send: (body, once) => {
      sending.current = true; // also with "Try again"
      return takeChange(take(api.PATCH("/api/v1/collections/{filename}/entries", { params: { path: { filename: file }, query: { response: "summary" } }, body, headers: once, keepalive: true })));
    },
    onSaved: (saved, { changes }) => {
      sending.current = false;
      remember(saved?.undo_id);
      if (saved?.undo_id && sent.current) onStep?.({ id: saved.undo_id, from: sent.current.from, to: changes.quantity! });
      const wish = latest.current;
      if (changes.quantity === 0 && saved?.undo_id && wish && wish.to > 0) {
        void bringBack(saved.undo_id, wish);
        return;
      }
      if (changes.quantity === 0) sayDone(client, `${name} removed`, saved, { kind: "removed", count: 1, all: (count) => `${count} removed` });
      savedStep.current = latestStep.current && { ...latestStep.current, now: changes.quantity! };
      const now = latest.current;
      over(true); // what is wanted next begins anew
      const next = now && now.to !== changes.quantity ? { from: changes.quantity!, to: now.to } : undefined; // pressed again meanwhile
      want(next);
      if (left.current && next) setTimeout(() => save(next));
    },
    onNotSaved: ({ saved }) => {
      sending.current = false;
      if (saved !== "no") return;
      const before = savedStep.current; // what was saved before can still be undone
      show(before && (before.left !== undefined || before.until > Date.now()) ? { ...before, closed: true } : undefined);
      setRefused((times) => times + 1);
      want(undefined); // until it is known, the page shows what was wanted
    },
  });

  function remember(id: string | null | undefined): void {
    if (lastUndo.current) forgetUndo(lastUndo.current);
    lastUndo.current = undefined;
    // Without its name a change cannot be taken back, and then neither can those before it.
    stepChanges.current = sent.current?.back || !id ? [] : [...stepChanges.current, id];
    if (stepChanges.current.length > 0) lastUndo.current = rememberDone(client, stepChanges.current);
  }

  /** The stack is gone, so its number cannot be set any more: that is taken back first. What is pressed meanwhile counts. */
  async function bringBack(removal: string, wish: Wanted): Promise<void> {
    sending.current = true;
    const isWholeStep = stepChanges.current.length > 0 && (wish.back || wish.to === latestStep.current?.before);
    const undone = isWholeStep ? stepChanges.current : [removal];
    const from = isWholeStep ? wish.to : sent.current!.from;
    want({ ...wish, from });
    const isBack = await takeBackNow(client, undone);
    sending.current = false;
    if (!isBack) {
      want(undefined);
      return;
    }
    if (lastUndo.current) forgetUndo(lastUndo.current);
    stepChanges.current = stepChanges.current.filter((id) => !undone.includes(id));
    lastUndo.current = stepChanges.current.length > 0 ? rememberDone(client, stepChanges.current) : undefined;
    savedStep.current = latestStep.current && { ...latestStep.current, now: from };
    const to = latest.current?.to ?? from;
    const next = to === from ? undefined : { from, to };
    want(next);
    if (next) save(next);
  }

  function save(next: Wanted): void {
    if (sending.current) return; // `onSaved` goes on with it, also when the page was left
    sending.current = true;
    sent.current = next;
    change.run({ entry: { ...entry, expected_quantity: next.from }, changes: { quantity: next.to } });
    // From then on the change itself says it.
    if (awaited.current) setTimeout(() => savingEnded(true));
    awaited.current = false;
  }

  const unknown = change.problem?.saved === "unknown";
  const saveNow = useEffectEvent(save);
  useEffect(() => {
    if (!wanted || wanted === sent.current || change.busy || unknown) return;
    const timer = setTimeout(() => saveNow(wanted), WAIT_MS);
    return () => clearTimeout(timer);
  }, [wanted, change.busy, unknown]);
  useEffect(() => {
    left.current = false;
    const saveLast = () => {
      const last = latest.current;
      if (last && last !== sent.current) saveNow(last);
    };
    window.addEventListener("pagehide", saveLast); // the tab is closed: the browser still sends it (`keepalive`)
    return () => {
      window.removeEventListener("pagehide", saveLast);
      left.current = true;
      saveLast();
    };
  }, []);

  useEffect(() => {
    if (!step || step.left !== undefined) return;
    const timer = setTimeout(() => setStep(undefined), step.until - Date.now());
    return () => clearTimeout(timer);
  }, [step]);

  const isOpen = wanted !== undefined;
  useEffect(() => {
    if (!isOpen) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  const quantity = wanted?.to ?? shown;
  // If another device changed the number since, going back would take away what was done there.
  const back = step && step.now === quantity && step.before !== quantity && !unknown ? step.before : undefined;
  return {
    quantity,
    set: (to: number) => {
      if ((back === undefined || step?.closed) && !latest.current) stepChanges.current = []; // a new step
      show({ before: step?.closed ? quantity : (back ?? quantity), now: to, until: Date.now() + UNDO_MS });
      go(to);
    },
    /** Back to the number before the first press, for 8 seconds; for `UndoPlace`. */
    undo: back === undefined ? undefined : () => {
      show(undefined);
      go(back, true);
    },
    /** The time of `undo` stands still, because somebody is about to use it; for `UndoPlace`. */
    hold: (held: boolean) => {
      if (!step || held === (step.left !== undefined)) return;
      const now = Date.now();
      const time = { left: held ? Math.max(0, step.until - now) : undefined, until: held ? step.until : now + step.left! };
      savedStep.current &&= { ...savedStep.current, ...time };
      show({ ...step, ...time });
    },
    /** How often a change was refused; for `Stepper`. */
    refused,
    /** Nothing more can be changed until it is known whether the last change was saved. */
    locked: unknown,
    /** Something pressed is not saved yet. */
    isSaving: isOpen,
    /** The change is not finished, or its note is still there; for `useRowsInUse`. */
    isOpen: isOpen || change.problem !== undefined,
    change,
  };
}
