import { useSyncExternalStore } from "react";

/** What Ctrl+Z and "Undo last" take back, one at a time: the changes that were saved from this tab, the newest last. */
let steps: readonly (() => void)[] = [];
const MOST = 100;
const listeners = new Set<() => void>();

function set(next: typeof steps): void {
  steps = next;
  listeners.forEach((listener) => listener());
}

/** One more change that can be taken back. Those before it can be taken back after it. */
export const addUndo = (undo: () => void): void => set([...steps, undo].slice(-MOST));

/** For a page with steps of its own, such as an open deck: only `undo`, nothing from before. */
export const setLastUndo = (undo: () => void): void => set([undo]);

/** It was undone another way. */
export function forgetUndo(undo: () => void): void {
  if (steps.includes(undo)) set(steps.filter((one) => one !== undo));
}

/** Changes whose answer is not here yet. The newest change may be among them, so undoing waits for them. */
let saving = 0;
let wanted = 0;

export function savingStarted(): void {
  saving++;
}
/** Not saved: then there is nothing to take back, and an older change is not what was meant. */
export function savingEnded(isSaved: boolean): void {
  saving--;
  if (!isSaved) wanted = 0;
  if (saving > 0) return;
  const times = wanted;
  wanted = 0;
  for (let time = 0; time < times; time++) undoLast();
}

export function undoLast(): void {
  if (saving > 0) {
    wanted++;
    return;
  }
  const run = steps.at(-1);
  if (!run) return;
  set(steps.slice(0, -1));
  run();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** "Undo last" for the menu "More" of every page that changes something: `entries={[undoEntry, ...]}`. */
export function useUndoEntry() {
  const possible = useSyncExternalStore(subscribe, () => steps.length > 0);
  return { label: "Undo last", icon: "undo", disabled: !possible, onSelect: undoLast, ...(!possible && { hint: "Older changes are in History" }) } as const;
}
