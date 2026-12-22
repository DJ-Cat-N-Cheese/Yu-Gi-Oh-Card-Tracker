import type { useAddressFilter } from "../../data/useAddressFilter";
import { type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { MenuEntry } from "../../ui/Menu";

/** The order in the address: `sort=-price`. Without one, a search shows the best match first. */
export function useSort({ params, put, filter }: ReturnType<typeof useAddressFilter>, start: SortKey): { sort: Sort; entries: MenuEntry[] } {
  const text = params.get("sort") ?? "";
  const key = text.replace(/^-/, "");
  const searches = filter.text.trim() !== "";
  const known = Object.hasOwn(SORT_LABELS, key) && (key !== "relevance" || searches);
  const sort: Sort = known ? { key: key as SortKey, descending: text.startsWith("-") } : sortBy(searches ? "relevance" : start);
  const set = (next: Sort) => put({ sort: `${next.descending ? "-" : ""}${next.key}` });
  return {
    sort,
    entries: [
      ...(Object.keys(SORT_LABELS) as SortKey[]).filter((one) => one !== "relevance" || searches).map((one) => ({ label: SORT_LABELS[one], checked: one === sort.key, onSelect: () => set(sortBy(one)) })),
      "line",
      { label: "Reversed", checked: sort.descending !== sortBy(sort.key).descending, onSelect: () => set({ ...sort, descending: !sort.descending }) },
    ],
  };
}
