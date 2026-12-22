import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { type CollectionChange, takeChange, useCollectionChange } from "../../data/collectionChange";
import { useBatches } from "../../data/batches";
import { savingEnded, savingStarted } from "../../data/lastUndo";
import { usePreferences, useRememberChoice, withStorage } from "../../data/preferences";
import { sayDone } from "../../data/undo";
import { counted } from "../../ui/Figures";
import { rememberAdded } from "./added";
import type { AddOperation } from "./copies";

/** Copies that belong into one step. */
export interface Addition {
  /** Another collection may be open when it is sent. */
  file: string;
  /** Of the printing: under it the page counts what is on its way. */
  key: string;
  operation: AddOperation;
}

const sumOf = (some: readonly Addition[]): number => some.reduce((sum, { operation }) => sum + operation.quantity, 0);

/** Presses on the same card become one operation, as the server keeps them in one stack. */
export function joined(some: readonly Addition[]): AddOperation[] {
  const operations = new Map<string, AddOperation>();
  for (const { operation } of some) {
    const key = JSON.stringify({ ...operation, quantity: 0 });
    operations.set(key, { ...operation, quantity: (operations.get(key)?.quantity ?? 0) + operation.quantity });
  }
  return [...operations.values()];
}

interface Presses {
  file: string;
  additions: Addition[];
  text: string;
}

/**
 * Adds copies as fast as somebody presses: what comes while a change is running waits and goes with the next one, for
 * each collection by itself. `waiting` are the copies that this collection does not have yet, by key; the page shows
 * them at once.
 */
export function useAddCopies(file: string) {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const [open, setOpen] = useState<readonly Addition[]>([]); // on its way or waiting
  const queue = useRef<Addition[]>([]);
  const free = useRef(true);
  const refused = useRef<Addition[]>([]);
  const awaited = useRef(false); // "Undo last" waits for what is in the queue
  const change = useCollectionChange<Presses>({
    send: ({ file: filename, additions, text }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename }, query: { response: "summary" } },
        body: { operations: joined(additions), description: text },
        headers: once,
      }))),
    onSaved: (saved: CollectionChange | undefined, { file: filename, additions, text }) => {
      close(additions);
      refused.current = [];
      if (saved?.complete) rememberAdded(filename, saved.changed, additions.map(({ operation }) => operation));
      const storage = additions[0]?.operation.storage_location;
      if (storage) remember({ recent_storages: withStorage(preferences, storage) });
      const count = sumOf(additions);
      sayDone(client, text, saved, { kind: `added to ${filename}`, count, all: (sum) => `${counted(sum, "copy")} added` });
      goOn();
    },
    onNotSaved: ({ saved }, { additions }) => {
      if (awaited.current) savingEnded(false);
      awaited.current = false;
      if (saved === "unknown") return; // what was pressed since waits until it is known
      // Nor is what was pressed since. "Try again" is about all of it; whoever goes on instead has seen the note.
      const some = [...additions, ...queue.current];
      refused.current.push(...some);
      queue.current = [];
      close(some);
      free.current = true;
    },
  });
  const { run } = change;
  const many = useBatches();

  const close = (additions: readonly Addition[]) => setOpen((before) => before.filter((one) => !additions.includes(one)));
  function goOn(): void {
    free.current = true;
    setTimeout(next); // the change is only finished after this
  }
  function next(): void {
    const [first] = queue.current;
    if (!free.current || !first) return;
    const additions = queue.current.filter((one) => one.file === first.file);
    queue.current = queue.current.filter((one) => one.file !== first.file);
    if (queue.current.length === 0 && awaited.current) {
      awaited.current = false;
      setTimeout(() => savingEnded(true)); // from here on the change itself says it
    }
    free.current = false;
    run({ file: first.file, additions, text: `${counted(sumOf(additions), "copy")} added` });
  }

  const isOpen = open.length > 0;
  useEffect(() => {
    if (!isOpen) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  const waiting = new Map<string, number>();
  for (const { file: of, key, operation } of open) if (of === file) waiting.set(key, (waiting.get(key) ?? 0) + operation.quantity);
  const push = (additions: readonly Addition[]) => {
    setOpen((before) => [...before, ...additions]);
    queue.current.push(...additions);
    if (!free.current && !awaited.current && change.problem?.saved !== "unknown") {
      awaited.current = true;
      savingStarted();
    }
    next();
  };
  return {
    ...change,
    again: () => (change.problem?.saved === "unknown" ? change.again() : push(refused.current.splice(0))),
    /** Somebody has read the note and put it away: what waited goes on. */
    dismiss: () => {
      change.dismiss();
      goOn();
    },
    waiting,
    many,
    /** One more of this printing. */
    addOne: (addition: Addition) => push([addition]),
    /** Many at once, as a step of their own with this text. */
    addAll: (additions: Addition[], text: string) =>
      many.add({
        file, operations: joined(additions), text,
        onPart: (saved) => saved?.complete && rememberAdded(file, saved.changed, additions.map(({ operation }) => operation)),
      }),
  };
}
