import { useState } from "react";

/** What takes one copy out of a line, by the key of its stack. Each `StackLine` says it itself, as it knows its number. */
export interface Lines {
  add: (key: string, takeOne: () => void) => () => void;
  takeOne: (key: string) => void;
}

function newLines(): Lines {
  const all = new Map<string, () => void>();
  return {
    add: (key, takeOne) => {
      all.set(key, takeOne);
      return () => void all.delete(key);
    },
    takeOne: (key) => all.get(key)?.(),
  };
}

export const useLines = (): Lines => useState(newLines)[0];

/** The key of the line that something belongs to. */
export const lineOf = (target: Element): string | undefined => target.closest("li")?.querySelector<HTMLElement>("[data-line]")?.dataset.line;

/** For `RightClick`: one copy less of the line that was pressed. */
export const takeFrom = (lines: Lines) => (target: Element): boolean => {
  const key = lineOf(target);
  if (key !== undefined) lines.takeOne(key);
  return key !== undefined;
};
