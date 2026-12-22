import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { type CollectionChange, takeChange, useCollectionChange } from "../../data/collectionChange";
import { usePreferences, useRememberChoice, withStorage } from "../../data/preferences";
import { sayDone } from "../../data/undo";
import { counted } from "../../ui/Figures";
import { say } from "../../ui/say";
import { rememberAdded } from "./added";
import type { AddOperation } from "./copies";

/** Copies that belong into one step. */
export interface Addition {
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

/**
 * Adds copies as fast as somebody presses: what comes while a change is running waits and goes with the next one.
 * `waiting` are the copies that the collection does not have yet, by key; the page shows them at once.
 */
export function useAddCopies(file: string) {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const [open, setOpen] = useState<readonly Addition[]>([]); // on its way or waiting
  const queue = useRef<Addition[]>([]);
  const free = useRef(true);
  const change = useCollectionChange<{ additions: Addition[]; text: string }>({
    send: ({ additions, text }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file }, query: { response: "summary" } },
        body: { operations: joined(additions), description: text },
        headers: once,
      }))),
    onSaved: (saved: CollectionChange | undefined, { additions, text }) => {
      setOpen((before) => before.filter((one) => !additions.includes(one)));
      if (saved?.complete) rememberAdded(file, saved.changed, additions.map(({ operation }) => operation));
      const storage = additions[0]?.operation.storage_location;
      if (storage) remember({ recent_storages: withStorage(preferences, storage) });
      const count = sumOf(additions);
      sayDone(client, text, saved, { kind: "added", count, all: (sum) => `${counted(sum, "copy")} added` });
      free.current = true;
      setTimeout(next); // the change is only finished after this
    },
    onNotSaved: ({ saved, text }, { additions }) => {
      if (saved === "no") setOpen((before) => before.filter((one) => !additions.includes(one)));
      say(text, { bad: true }); // the note may be far above
    },
  });
  const { run } = change;

  function next(): void {
    if (!free.current || queue.current.length === 0) return;
    const additions = queue.current;
    queue.current = [];
    send(additions, `${counted(sumOf(additions), "copy")} added`);
  }
  function send(additions: Addition[], text: string): void {
    free.current = false;
    run({ additions, text });
  }

  const isOpen = open.length > 0;
  useEffect(() => {
    if (!isOpen) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  const waiting = new Map<string, number>();
  for (const { key, operation } of open) waiting.set(key, (waiting.get(key) ?? 0) + operation.quantity);
  return {
    ...change,
    /** Somebody has read the note and put it away: what waited goes on. */
    dismiss: () => {
      change.dismiss();
      free.current = true;
      next();
    },
    waiting,
    /** One more of this printing. */
    addOne: (addition: Addition) => {
      setOpen((before) => [...before, addition]);
      queue.current.push(addition);
      next();
    },
    /** Many at once, as a step of their own with this text. False if another change is not finished. */
    addAll: (additions: Addition[], text: string): boolean => {
      if (!free.current || queue.current.length > 0) return false;
      setOpen((before) => [...before, ...additions]);
      send(additions, text);
      return true;
    },
  };
}
