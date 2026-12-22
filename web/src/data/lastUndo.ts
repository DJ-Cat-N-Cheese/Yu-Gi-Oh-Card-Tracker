import { useSyncExternalStore } from "react";

/** What Ctrl+Z and "Undo last" take back: the last change that was saved from this tab. */
let last: (() => void) | undefined;
const listeners = new Set<() => void>();

function set(next: typeof last): void {
  last = next;
  listeners.forEach((listener) => listener());
}

export const setLastUndo = (undo: () => void): void => set(undo);

/** It was undone another way. */
export function forgetUndo(undo: () => void): void {
  if (last === undo) set(undefined);
}

export function undoLast(): void {
  const run = last;
  set(undefined);
  run?.();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** "Undo last" for the menu "More" of every page that changes something: `entries={[undoEntry, ...]}`. */
export function useUndoEntry() {
  const possible = useSyncExternalStore(subscribe, () => last !== undefined);
  return { label: "Undo last", icon: "undo", disabled: !possible, onSelect: undoLast, ...(!possible && { hint: "Older changes are in History" }) } as const;
}
