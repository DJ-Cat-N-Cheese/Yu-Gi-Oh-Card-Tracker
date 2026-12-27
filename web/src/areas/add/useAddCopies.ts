import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { type CollectionChange, holdingNews, keyOf, takeChange, untilLoaded, useCollectionChange } from "../../data/collectionChange";
import { useBatches } from "../../data/batches";
import { collectionKey } from "../../data/keys";
import { savingEnded, savingStarted } from "../../data/lastUndo";
import { entryOf, type Library } from "../../data/library";
import { usePreferences, useRememberChoice, withStorage } from "../../data/preferences";
import { reload } from "../../data/refresh";
import { fileNow, renamesFromNow } from "../../data/renames";
import type { NotSaved } from "../../data/tries";
import { putBackTap, sayDone, sayWithUndo, takeBackNow } from "../../data/undo";
import { counted } from "../../ui/Figures";
import { closeMessage, say } from "../../ui/say";
import { addedOf, forgetOuts, type Out, rememberAdded, takeLastOut } from "./added";
import type { AddOperation } from "./copies";
import type { Touched } from "./added";
import { type Coming, copiesOfKind, isSame, type Kind, kindOf, kindOfAnswer, notDrawn } from "./stacks";
import type { components } from "../../api/schema";

type Schemas = components["schemas"];
type Operation = Schemas["BatchRequest"]["operations"][number];

/** One that is put back brings along its place in the storage and what was paid. */
type Add = AddOperation & Partial<Pick<Schemas["BatchAdd"], "storage_position" | "purchase_price" | "purchase_date">>;

/** Copies of one kind that come in, or go out. */
export interface Step extends Coming {
  /** Another collection may be open when it is sent. */
  file: string;
  /** Of the printing: under it the page counts what is on its way. */
  key: string;
  /** "undo" takes back the changes that took the copies out. `add`: for those that were taken back before and went another way since; `stack`: the key of the one they come back to, and `had`: how many the page showed there. `isTap`: so many more are wanted, whatever is there now. */
  operation: Add | { op: "remove"; entry: Schemas["EntryRefModel"] } | { op: "undo"; stack: string; had: number; outs: readonly Out[]; add: Add; isTap?: boolean };
  /** The stack that a copy is taken from, as it was. */
  from?: readonly [key: string, was: Touched] | undefined;
  /** In place of a refused Undo or waiting behind one: only into the collection that has this change, whatever its name. */
  instead?: { ofChange: string; nameNow: (file: string) => string };
}

/** With the name that the collection got while an Undo was on its way. */
const renamedSince = (some: readonly Step[]): readonly Step[] => {
  const at = some.find(({ instead }) => instead);
  const [was, now] = [at?.file, at?.instead?.nameNow(at.file)];
  return !now || now === was ? some : some.map((one) => (one.file === was ? { ...one, file: now } : one));
};

/** "2 copies added, 1 removed" */
export function stepWords(added: number, removed: number): string {
  if (removed === 0) return `${counted(added, "copy")} added`;
  return added === 0 ? `${counted(removed, "copy")} removed` : `${counted(added, "copy")} added, ${removed.toLocaleString("en-US")} removed`;
}

export const addStep = (file: string, key: string, operation: AddOperation): Step => ({ file, key, kind: kindOf(operation), copies: operation.quantity, operation });

/** How many copies come and go in the end. */
const sumsOf = (some: readonly Step[]) => {
  const sum = (op: "add" | "remove") => joined(some).reduce((all, one) => all + (one.op === op ? one.quantity ?? 0 : 0), 0);
  return { came: sum("add"), went: sum("remove") };
};

/** One less of this kind. `stack`: where it lies, unless its first copy is still on its way. */
export function takeStep(library: Library, file: string, key: string, kind: Kind, stack: number | undefined): Step {
  const { collection } = library;
  const { expected_quantity: _, ...entry } = stack === undefined ? { ...kind, expected_quantity: 0 } : entryOf(library, stack);
  const paid = stack === undefined ? null : library.stacks.paidCents[stack] ?? null;
  return {
    file, key, kind, copies: -1, operation: { op: "remove", entry },
    from: stack === undefined ? undefined : [keyOf(collection!, stack), { before: library.stacks.quantity[stack]!, kind, paid: paid === null ? null : paid / 100, bought: library.stacks.bought[stack] ?? null }],
  };
}

/** Presses on the same card become one operation, as the server keeps them in one stack. A copy that came and went meanwhile is none. */
export function joined(some: readonly Step[]): Operation[] {
  const adds = new Map<string, { kind: Kind; copies: number; operation: Step["operation"] }>();
  const removes: { kind: Kind; copies: number; operation: Step["operation"] }[] = [];
  for (const { kind, copies, operation } of some) {
    if (operation.op !== "add") continue;
    const key = JSON.stringify({ ...operation, quantity: 0 });
    adds.set(key, { kind, copies: (adds.get(key)?.copies ?? 0) + copies, operation });
  }
  for (const { kind, copies, operation } of some) {
    if (operation.op !== "remove") continue;
    let left = -copies;
    for (const add of adds.values()) {
      if (!isSame(add.kind, kind)) continue;
      const both = Math.min(left, add.copies);
      add.copies -= both;
      left -= both;
    }
    const known = removes.find((one) => isSame(one.kind, kind));
    if (known) known.copies += left;
    else removes.push({ kind, copies: left, operation });
  }
  return [...adds.values(), ...removes].filter(({ copies }) => copies > 0).map(({ operation, copies }) => ({ ...operation, quantity: copies }) as Operation);
}

type Collection = Schemas["CompactCollection"];
const copiesIn = (collection: Collection | undefined, stack: string): number => collection?.entries.quantity.reduce((sum, copies, one) => (keyOf(collection, one) === stack ? sum + copies : sum), 0) ?? 0;

/**
 * Copies that are to be added, but were taken out here just before: the last change that took some out is undone, so they come back
 * with their price and scan. What the page shows may be old, so the server decides whether that is still possible; if not, they are
 * added. The other steps stay as they are.
 */
export function comingBack(some: readonly Step[], copiesNow: (stack: string) => number): Step[] | undefined {
  for (const { file, key, kind, operation } of some) {
    if (operation.op !== "add") continue;
    const same = some.filter((one) => isSame(one.kind, kind));
    const copies = same.reduce((sum, one) => sum + one.copies, 0);
    for (const [stack, was] of addedOf(file)) {
      const out = copies > 0 && isSame(was.kind, kind) ? takeLastOut(file, stack, copies) : undefined;
      if (!out) continue;
      const back = out.from - out.to;
      const first: Step = { file, key, kind, copies: back, operation: { op: "undo", stack, had: copiesNow(stack), outs: [out], add: { ...operation, quantity: back }, isTap: true } };
      const rest: Step[] = copies > back ? [{ file, key, kind, copies: copies - back, operation: { ...operation, quantity: copies - back } }] : [];
      return [first, ...rest, ...some.filter((one) => !same.includes(one))];
    }
  }
  return undefined;
}

/** So many copies there are, whatever is loaded: as the last answer said, until it is loaded; and as it was before a change that is on its way, as a load can have that change before its answer is here. */
interface Certain extends Coming {
  file: string;
  /** Of the printing. */
  key: string;
  /** Undefined: all of this kind. */
  stack?: string;
}
const loadedOf = (collection: Collection, { stack, kind }: Certain): number => (stack === undefined ? copiesOfKind(collection, kind) : copiesIn(collection, stack));

interface Presses {
  file: string;
  additions: Step[];
  text: string;
}

/**
 * Adds copies and takes them out as fast as somebody presses: what comes while a change is running waits and goes with the next one, for
 * each collection by itself. `coming` is what this collection does not have yet, or still has; the page shows
 * it at once.
 */
export function useAddCopies(file: string) {
  const client = useQueryClient();
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const [open, setOpen] = useState<readonly Step[]>([]); // on its way or waiting
  const queue = useRef<Step[]>([]);
  const free = useRef(true);
  const refused = useRef<Step[]>([]);
  const [refusal, setRefusal] = useState<NotSaved>();
  const said = useRef<number>(undefined);
  const awaited = useRef(false); // "Undo last" waits for what is in the queue
  const change = useCollectionChange<Presses>({
    countsOnTop: true,
    send: ({ file: filename, additions, text }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename }, query: { response: "summary" } },
        body: { operations: joined(additions), description: text, of_change: additions.find(({ instead }) => instead)?.instead?.ofChange ?? null },
        headers: once,
      }))),
    onSaved: (saved: CollectionChange | undefined, { file: filename, additions, text }) => {
      close(additions);
      forgetCertain(filename, (one) => one.stack === undefined);
      if (saved?.complete) {
        rememberAdded(filename, saved, additions, new Map(additions.flatMap(({ from }) => (from ? [from] : []))));
        noteAnswer(filename, saved, additions);
      }
      const storage = additions.find(({ copies }) => copies > 0)?.kind.storage_location;
      if (storage) remember({ recent_storages: withStorage(preferences, storage) });
      const { came, went } = sumsOf(additions);
      const same = went === 0 ? { kind: `added to ${filename}`, count: came, all: (sum: number) => stepWords(sum, 0) } : { kind: `taken from ${filename}`, count: went, all: (sum: number) => stepWords(0, sum) };
      sayDone(client, text, saved, came > 0 && went > 0 ? undefined : same);
      goOn();
    },
    onNotSaved: (problem, { file: filename, additions }) => {
      if (awaited.current) savingEnded(false);
      awaited.current = false;
      if (problem.saved === "unknown") return; // what was pressed since waits until it is known
      // A later successful press says nothing about these. Keep their note until retry or dismissal.
      const some = [...additions, ...queue.current];
      if (!problem.conflict) {
        refused.current.push(...some);
        setRefusal(problem);
      }
      queue.current = [];
      close(some);
      forgetCertain(filename);
      free.current = true;
      void reload(client, { queryKey: collectionKey(filename) }); // what is shown may be old: another device took the copy
    },
  });
  const { run } = change;
  const many = useBatches();

  const pressed = useRef<readonly Step[]>([]);
  const [certain, setCertain] = useState<readonly Certain[]>([]);
  const certainNow = useRef(certain);
  const putCertain = (all: readonly Certain[]) => {
    certainNow.current = all;
    setCertain(all);
  };
  const forgetCertain = (of: string, which: (one: Certain) => boolean = () => true) => putCertain(certainNow.current.filter((one) => one.file !== of || !which(one)));
  const put = (steps: readonly Step[]) => {
    pressed.current = steps;
    setOpen(steps);
  };
  const close = (additions: readonly Step[]) => put(pressed.current.filter((one) => !additions.includes(one)));
  function goOn(): void {
    free.current = true;
    setTimeout(next); // the change is only finished after this
  }
  const loaded = (of: string) => client.getQueryData<Collection>(collectionKey(of));
  /** The steps of this answer are over, and what is loaded may not have it for as long as a load takes. */
  function noteAnswer(at: string, { changed, removed }: CollectionChange, additions: readonly Step[]): void {
    const until = untilLoaded(client, at);
    if (!until) return forgetCertain(at);
    const stacks = [...changed.map((one) => ({ stack: one.key, kind: kindOfAnswer(one), copies: one.quantity })), ...removed.flatMap((stack) => {
      const kind = addedOf(at).get(stack)?.kind;
      return kind ? [{ stack, kind, copies: 0 }] : [];
    })];
    const fresh = stacks.flatMap((one): Certain[] => {
      const key = additions.find(({ kind }) => isSame(kind, one.kind))?.key;
      return key === undefined ? [] : [{ ...one, file: at, key }];
    });
    putCertain([...certainNow.current.filter((one) => one.file !== at || !fresh.some(({ stack }) => stack === one.stack)), ...fresh]);
    void until.then(() => putCertain(certainNow.current.filter((one) => !fresh.includes(one))));
  }
  function noteSent(at: string, additions: readonly Step[]): void {
    const collection = loaded(at);
    if (!collection) return;
    const before = additions.filter(({ kind }, index) => additions.findIndex((one) => isSame(one.kind, kind)) === index).map(({ key, kind }): Certain => {
      const known = certainNow.current.filter((one) => one.file === at && isSame(one.kind, kind));
      return { file: at, key, kind, copies: known.reduce((sum, one) => sum + one.copies - loadedOf(collection, one), copiesOfKind(collection, kind)) };
    });
    putCertain([...certainNow.current.filter((one) => one.file !== at || !before.some(({ kind }) => isSame(kind, one.kind))), ...before]);
  }
  const copiesNow = (at: string, stack: string): number => certainNow.current.find((one) => one.file === at && one.stack === stack)?.copies ?? copiesIn(loaded(at), stack);
  /** Only now it is known what became of the copies that went before. */
  function bringBack(): void {
    const at = queue.current[0]!.file;
    const ofFile = queue.current.filter((one) => one.file === at);
    const steps = ofFile.some(({ operation }) => operation.op === "undo") ? undefined : comingBack(ofFile, (stack) => copiesNow(at, stack));
    if (!steps) return;
    queue.current = [...steps, ...queue.current.filter((one) => !ofFile.includes(one))];
    put([...steps, ...pressed.current.filter((one) => !ofFile.includes(one))]);
  }
  /** Ctrl+Z takes this tap back, not what was done before it: the copies go again. */
  function sayBack({ file: filename, kind, copies }: Step): void {
    if (said.current !== undefined) closeMessage(said.current);
    said.current = sayWithUndo(client, `${counted(copies, "copy")} put back`, ["collections"], async (once) => {
      const now = fileNow(filename);
      const saved = await takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: now }, query: { response: "summary" } }, body: { operations: [{ op: "remove", entry: kind, quantity: copies }], description: stepWords(0, copies) }, headers: once,
      })));
      if (saved.complete) rememberAdded(now, saved, [{ kind, copies: -copies }]);
    });
  }
  function next(): void {
    if (!free.current || !queue.current[0]) return;
    bringBack();
    const first = queue.current[0];
    const { operation } = first;
    const ofFile = queue.current.filter((one) => one.file === first.file);
    const undoAt = ofFile.findIndex((one) => one.operation.op === "undo");
    const additions = undoAt < 0 ? ofFile : ofFile.slice(0, Math.max(1, undoAt)); // an Undo goes by itself
    queue.current = queue.current.filter((one) => !additions.includes(one));
    if (queue.current.length === 0 && awaited.current) {
      awaited.current = false;
      setTimeout(() => savingEnded(true)); // from here on the change itself says it
    }
    if (operation.op === "undo" && operation.isTap) {
      free.current = false;
      const { outs, stack, add } = operation;
      let isRefused = false;
      const refuse = () => { isRefused = true; };
      savingStarted();
      const instead = { ofChange: outs.at(-1)!.id, nameNow: renamesFromNow() };
      void putBackTap(client, instead.ofChange, refuse).then((isBack) => {
        // Refused, or taken back before: nothing came of it. After a lost answer nobody knows that, and "Try again" goes on with the Undo.
        const rest: Step[] = isRefused ? [{ ...first, operation: add, instead }] : [];
        if (isBack) forgetCertain(first.file); // it was loaded
        if (isRefused) forgetOuts(first.file, stack);
        else if (isBack) sayBack(first);
        const others = pressed.current.filter((one) => one !== first && !queue.current.includes(one));
        // Also after a successful Undo, the old name may belong to another collection now.
        const waiting = queue.current.map((one) => one.file === first.file && !one.instead ? { ...one, instead } : one);
        queue.current = [...renamedSince([...rest, ...waiting])];
        put([...queue.current, ...others]);
        goOn();
        setTimeout(() => savingEnded(isRefused || isBack)); // after the next one has begun
      });
      return;
    }
    if (operation.op === "undo") {
      free.current = false;
      let missing = 0;
      const { outs, stack, had, add } = operation;
      const noteStale = (id: string) => { missing += outs.filter((one) => one.id === id).reduce((sum, { from, to }) => sum + from - to, 0); };
      void holdingNews(takeBackNow(client, outs.map(({ id }) => id), noteStale)).then((isBack) => {
        if (isBack) forgetCertain(first.file);
        // Ctrl+Z may have brought them back a moment before.
        const now = loaded(first.file);
        if (now && missing > 0) missing = Math.max(0, had + first.copies - copiesIn(now, stack));
        const rest: Step[] = isBack && missing > 0 ? [{ ...first, copies: missing, operation: { ...add, quantity: missing } }] : [];
        queue.current.unshift(...rest);
        put([...rest, ...pressed.current.filter((one) => one !== first)]);
        if (isBack && missing < first.copies) say(`${counted(first.copies - missing, "copy")} put back`, { brief: true });
        goOn();
      });
      return;
    }
    // One that came and went before it was sent changes nothing.
    const { came, went } = sumsOf(additions);
    if (came + went === 0) {
      close(additions);
      setTimeout(next);
      return;
    }
    free.current = false;
    noteSent(first.file, additions);
    run({ file: first.file, additions, text: stepWords(came, went) });
  }

  const isOpen = open.length > 0;
  useEffect(() => {
    if (!isOpen) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [isOpen]);

  /** What is not in the loaded collection: what is on its way or waits, and what was answered since. What an Undo brought back is loaded a moment before the Undo is over, and must not count twice. */
  const notLoaded = (steps: readonly Step[], saved: readonly Certain[]): (Coming & { key: string })[] => {
    const ofFile = saved.filter((one) => one.file === file);
    const collection = loaded(file);
    const inStack = (stack: string) => ofFile.find((one) => one.stack === stack)?.copies ?? copiesIn(collection, stack);
    return [
      ...ofFile.map((one) => ({ key: one.key, kind: one.kind, copies: collection ? one.copies - loadedOf(collection, one) : 0 })),
      ...steps.filter((one) => one.file === file).map(({ key, kind, copies, operation }) => ({ key, kind, copies: operation.op === "undo" && collection ? Math.min(copies, Math.max(0, operation.had + copies - inStack(operation.stack))) : copies })),
    ];
  };
  const coming = new Map<string, Coming[]>();
  for (const one of notLoaded(open, certain)) coming.set(one.key, [...(coming.get(one.key) ?? []), one]);
  /** What a press now has to count on top of `drawn`, the collection that the page shows: also what was pressed or answered since. `keyOfKind`: the printing. */
  const latest = (key: string, drawn: Collection | undefined, keyOfKind: (kind: Kind) => string): readonly Coming[] =>
    [...notDrawn(drawn, loaded(file)).filter(({ kind }) => keyOfKind(kind) === key), ...notLoaded(pressed.current, certainNow.current).filter((one) => one.key === key)];
  const push = (additions: readonly Step[]) => {
    put([...pressed.current, ...additions]);
    queue.current.push(...additions);
    if (!free.current && !awaited.current && change.problem?.saved !== "unknown") {
      awaited.current = true;
      savingStarted();
    }
    next();
  };
  return {
    ...change,
    problem: change.problem ?? refusal,
    again: () => {
      if (change.problem?.saved === "unknown") return change.again();
      setRefusal(undefined);
      change.dismiss();
      push(renamedSince(refused.current.splice(0)));
    },
    dismiss: () => {
      if (!change.problem?.conflict) {
        refused.current = [];
        setRefusal(undefined);
      }
      change.dismiss();
    },
    /** What is on its way or waits, by the key of the printing. */
    coming,
    latest,
    many,
    /** One more, or one less. */
    step: (one: Step) => push([one]),
    /** Many at once, as a step of their own with this text. */
    addAll: (additions: Step[], text: string) =>
      many.add({
        file, operations: joined(additions), text,
        onPart: (saved) => saved?.complete && rememberAdded(file, saved, additions),
      }),
  };
}
