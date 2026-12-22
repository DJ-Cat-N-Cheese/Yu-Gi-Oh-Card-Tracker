import { useState } from "react";

/**
 * The cards in the order in which this page saw them first, so that one that comes while the list is open stands below
 * the others. The scanner finishes an older card later, and Undo on another device brings one back. `list` names the
 * list, and another one starts anew; undefined while the last one still stands in for it.
 */
export function useKeptOrder<Item extends { id: string }>(items: readonly Item[], list: string | undefined): Item[] {
  const [kept, setKept] = useState<{ list: string | undefined; ids: readonly string[] }>({ list, ids: [] });
  const isOther = list !== undefined && list !== kept.list;
  const before = isOther ? [] : kept.ids;
  const known = new Set(before);
  const ids = [...before, ...items.map(({ id }) => id).filter((id) => !known.has(id))];
  if (isOther || ids.length > before.length) setKept({ list: list ?? kept.list, ids });
  const place = new Map(ids.map((id, at) => [id, at]));
  return items.toSorted((one, other) => place.get(one.id)! - place.get(other.id)!);
}
