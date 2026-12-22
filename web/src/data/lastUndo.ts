/** What Ctrl+Z takes back: the last change that was saved from this tab. */
let last: (() => void) | undefined;

export function setLastUndo(undo: () => void): void {
  last = undo;
}

export function undoLast(): void {
  const run = last;
  last = undefined;
  run?.();
}
