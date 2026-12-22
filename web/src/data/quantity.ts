import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useRef, useState } from "react";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { takeChange, useCollectionChange } from "./collectionChange";
import { rememberDone, sayDone } from "./undo";

type Schemas = components["schemas"];

/** What somebody wants, and the quantity it started from: if that is no longer true, the server refuses. */
interface Wanted {
  from: number;
  to: number;
}
const WAIT_MS = 350;

/**
 * The quantity of a stack, for a `Stepper`. Shown at once; several presses are saved together as one change. `entry`
 * is the stack as the page has it now, see `entryOf`; `name` is what it is called when the last copy goes. The
 * component needs a key that belongs to this stack.
 */
export function useQuantity(file: string, entry: Schemas["EntryRefModel"], name: string) {
  const client = useQueryClient();
  const shown = entry.expected_quantity!;
  const [wanted, setWanted] = useState<Wanted>();
  const latest = useRef<Wanted>(undefined); // the same, also between two drawings and after the page is left
  const sent = useRef<Wanted>(undefined);
  const left = useRef(false);
  const want = (next: Wanted | undefined) => {
    latest.current = next;
    setWanted(next);
  };

  const change = useCollectionChange<Schemas["EntryEditRequest"]>({
    send: (body, once) =>
      takeChange(take(api.PATCH("/api/v1/collections/{filename}/entries", { params: { path: { filename: file }, query: { response: "summary" } }, body, headers: once }))),
    onSaved: (saved, { changes }) => {
      if (changes.quantity === 0) sayDone(client, `${name} removed`, saved);
      else rememberDone(client, saved);
      const now = latest.current;
      const next = now && now.to !== changes.quantity ? { from: changes.quantity!, to: now.to } : undefined; // pressed again meanwhile
      want(next);
      if (left.current && next) setTimeout(() => save(next));
    },
    onNotSaved: ({ saved }) => {
      if (saved === "no") want(undefined); // until it is known, the page shows what was wanted
    },
  });

  function save(next: Wanted): void {
    sent.current = next;
    change.run({ entry: { ...entry, expected_quantity: next.from }, changes: { quantity: next.to } });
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
    return () => {
      left.current = true;
      const last = latest.current;
      if (last && last !== sent.current) saveNow(last);
    };
  }, []);

  const isOpen = wanted !== undefined;
  useEffect(() => {
    if (!isOpen) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  return {
    quantity: wanted?.to ?? shown,
    set: (to: number) => {
      const from = latest.current?.from ?? shown;
      want(to === from && !change.busy ? undefined : { from, to });
    },
    /** Nothing more can be changed until it is known whether the last change was saved. */
    locked: unknown,
    change,
  };
}
