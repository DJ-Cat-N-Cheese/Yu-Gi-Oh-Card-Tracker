import { useEffect, useEffectEvent, useMemo, useRef } from "react";

import { useChoice } from "../../data/choice";
import type { useAddressFilter } from "../../data/useAddressFilter";
import { type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { MenuEntry } from "../../ui/Menu";

const KEYS = Object.keys(SORT_LABELS) as SortKey[];
const ORDERS = KEYS.filter((key) => key !== "relevance").flatMap((key) => [key, `-${key}`]);

/**
 * The order: the one in the address, `sort=-price`, else the one chosen last on this page, which `name` remembers.
 * A search begins with the best match, whatever is remembered; an order chosen there holds until that search ends.
 */
export function useSort({ params, put, filter }: ReturnType<typeof useAddressFilter>, start: SortKey, name: `${string}.${string}`): { sort: Sort; entries: MenuEntry[] } {
  const [last, setLast] = useChoice(name, start, ORDERS);
  const searches = filter.text.trim() !== "";
  const inAddress = params.has("q");
  const wasSearch = useRef(inAddress);
  const forget = useEffectEvent(() => params.has("sort") && put({ sort: undefined }));
  useEffect(() => {
    if (wasSearch.current !== inAddress) forget();
    wasSearch.current = inAddress;
  }, [inAddress]);
  // The address follows the typing a moment later; until then its order belongs to what was there before.
  const text = (searches === inAddress ? params.get("sort") : null) ?? (searches ? "" : last);
  const key = text.replace(/^-/, "");
  const known = Object.hasOwn(SORT_LABELS, key) && (key !== "relevance" || searches);
  const { key: by, descending }: Sort = known ? { key: key as SortKey, descending: text.startsWith("-") } : sortBy(searches ? "relevance" : start);
  // The same object while the order is the same: with a new one the whole catalog is sorted again.
  const sort = useMemo((): Sort => ({ key: by, descending }), [by, descending]);
  const set = (next: Sort) => {
    const order = `${next.descending ? "-" : ""}${next.key}`;
    put({ sort: searches ? order : undefined });
    if (!searches) setLast(order);
  };
  return {
    sort,
    entries: [
      ...KEYS.filter((one) => one !== "relevance" || searches).map((one) => ({ label: SORT_LABELS[one], checked: one === sort.key, onSelect: () => set(sortBy(one)) })),
      "line",
      { label: "Reversed", checked: sort.descending !== sortBy(sort.key).descending, onSelect: () => set({ ...sort, descending: !sort.descending }) },
    ],
  };
}
