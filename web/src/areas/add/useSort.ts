import { useChoice } from "../../data/choice";
import type { useAddressFilter } from "../../data/useAddressFilter";
import { type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { MenuEntry } from "../../ui/Menu";

const KEYS = Object.keys(SORT_LABELS) as SortKey[];
const ORDERS = KEYS.filter((key) => key !== "relevance").flatMap((key) => [key, `-${key}`]);

/**
 * The order: the one in the address, `sort=-price`, else the one chosen last on this page, which `name` remembers.
 * Without a choice, or with the one a page starts with, a search shows the best match first.
 */
export function useSort({ params, put, filter }: ReturnType<typeof useAddressFilter>, start: SortKey, name: `${string}.${string}`): { sort: Sort; entries: MenuEntry[] } {
  const [last, setLast] = useChoice(name, start, ORDERS);
  const text = params.get("sort") ?? (last === start ? "" : last);
  const key = text.replace(/^-/, "");
  const searches = filter.text.trim() !== "";
  const known = Object.hasOwn(SORT_LABELS, key) && (key !== "relevance" || searches);
  const sort: Sort = known ? { key: key as SortKey, descending: text.startsWith("-") } : sortBy(searches ? "relevance" : start);
  const set = (next: Sort) => {
    const order = `${next.descending ? "-" : ""}${next.key}`;
    put({ sort: order });
    if (next.key !== "relevance") setLast(order);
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
