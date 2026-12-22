import { useCallback, useState } from "react";

/** `stay`: call it with true while something of this row is open, for example a change without an answer. */
export interface RowsInUse<Row> {
  rows: { row: Row; gone: boolean }[];
  stay: (row: Row, inUse: boolean) => void;
}

/**
 * Rows that can be changed stay on the page until their change is finished, also if the collection no longer has them.
 * Otherwise the row of the last copy would go before its answer came, and with it "Try again" and Undo. A row brings
 * all it needs to be drawn, so it holds the library it was made from.
 */
export function useRowsInUse<Row extends { key: string }>(now: readonly Row[]): RowsInUse<Row> {
  const [held, setHeld] = useState<ReadonlyMap<string, { row: Row; at: number }>>(new Map());
  const rows = now.map((row) => ({ row, gone: false }));
  for (const { row, at } of held.values()) if (!now.some(({ key }) => key === row.key)) rows.splice(at, 0, { row, gone: true });
  const stay = useCallback((row: Row, inUse: boolean, at: number) => {
    setHeld((before) => {
      if (inUse === before.has(row.key)) return before;
      const next = new Map(before);
      if (inUse) next.set(row.key, { row, at });
      else next.delete(row.key);
      return next;
    });
  }, []);
  return { rows, stay: (row, inUse) => stay(row, inUse, now.findIndex(({ key }) => key === row.key)) };
}
