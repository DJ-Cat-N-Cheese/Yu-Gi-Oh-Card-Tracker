import { useSyncExternalStore } from "react";

import { stay } from "./whichOpen";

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
let wanted: (() => void)[] = [];

export function savingStarted(): void {
  stay();
  saving++;
}
/** Not saved: then there is nothing to take back, and an older change is not what was meant. */
export function savingEnded(isSaved: boolean): void {
  saving--;
  if (!isSaved) wanted = [];
  if (saving > 0) return;
  const now = wanted;
  wanted = [];
  for (const undo of now) undo();
}
/** Whoever presses Undo before the answer means this change. */
export async function savingNow<Output>(answer: Promise<Output>): Promise<Output> {
  savingStarted();
  let isSaved = false;
  try {
    const saved = await answer;
    isSaved = true;
    return saved;
  } finally {
    setTimeout(() => savingEnded(isSaved)); // after `onSaved`
  }
}
/** `undo` at once, or after the changes that are being saved; not at all if one of them is not saved. */
export function afterSaving(undo: () => void): void {
  if (saving > 0) wanted.push(undo);
  else undo();
}

export function undoLast(): void {
  if (saving > 0) return afterSaving(undoLast);
  const run = steps.at(-1);
  if (!run) return;
  set(steps.slice(0, -1));
  run();
}

/** Ctrl+Z takes back the last saved change. In a field and in a window it belongs to the text there; a message is no such window. */
function onKey(event: KeyboardEvent): void {
  if (event.key.toLowerCase() !== "z" || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey || event.repeat) return;
  if (event.target instanceof Element && event.target.closest("input:not([type=radio], [type=checkbox]), textarea, select, [contenteditable], [role=dialog]:not(.toast)")) return;
  undoLast();
}
// With this file, so the key works as soon as a page can change something. Unit tests have no window.
if (typeof window !== "undefined") window.addEventListener("keydown", onKey);

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** "Undo last" for the menu "More" of every page that changes something: `entries={[undoEntry, ...]}`. */
export function useUndoEntry() {
  const possible = useSyncExternalStore(subscribe, () => steps.length > 0);
  return { label: "Undo last", icon: "undo", disabled: !possible, onSelect: undoLast, ...(!possible && { hint: "Older changes are in History" }) } as const;
}
