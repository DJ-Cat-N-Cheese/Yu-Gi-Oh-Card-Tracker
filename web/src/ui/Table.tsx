import "./Table.css";

import type { ReactNode } from "react";

export interface Column<Item, Key extends string> {
  key: Key;
  label: string;
  cell: (item: Item) => ReactNode;
  number?: boolean;
  /** False: no sorting by this column. */
  sortable?: boolean;
}

export interface Sort<Key extends string> {
  key: Key;
  down: boolean;
}

interface TableProps<Item, Key extends string> {
  label: string;
  columns: readonly Column<Item, Key>[];
  items: readonly Item[];
  keyOf: (item: Item) => string | number;
  sort: Sort<Key>;
  onSort: (sort: Sort<Key>) => void;
}

/**
 * Columns to compare, for windows of 900 px and more. Below that a page shows rows instead; how those rows look
 * is still being designed. Pressing a heading sorts by it, pressing it again turns the order round.
 */
export function Table<Item, Key extends string>({ label, columns, items, keyOf, sort, onSort }: TableProps<Item, Key>) {
  return (
    <table className="table" aria-label={label}>
      <thead>
        <tr>
          {columns.map(({ key, label: heading, number, sortable = true }) => (
            <th key={key} scope="col" className={number ? "num" : undefined} aria-sort={sort.key === key ? (sort.down ? "descending" : "ascending") : undefined}>
              {sortable ? <button type="button" onClick={() => onSort({ key, down: sort.key === key ? !sort.down : (number ?? false) })}>{heading}</button> : heading}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {items.map((item) => (
          <tr key={keyOf(item)}>{columns.map(({ key, number, cell }) => <td key={key} className={number ? "num" : undefined}>{cell(item)}</td>)}</tr>
        ))}
      </tbody>
    </table>
  );
}
