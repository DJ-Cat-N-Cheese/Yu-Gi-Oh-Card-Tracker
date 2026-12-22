import { useChoice } from "../../data/choice";
import { type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { Filter } from "../../data/query/filter";
import { useAddressFilter } from "../../data/useAddressFilter";

export type StorageSortKey = SortKey | "position";
export type StorageSort = Omit<Sort, "key"> & { key: StorageSortKey };
export const STORAGE_SORTS: Record<StorageSortKey, string> = { position: "Position", ...SORT_LABELS };
export const startSort = (key: StorageSortKey): StorageSort => (key === "position" ? { key, descending: false } : sortBy(key));

const ORDERS = (Object.keys(STORAGE_SORTS) as StorageSortKey[]).filter((key) => key !== "relevance").flatMap((key) => [key, `-${key}`]);

const FIXED: Partial<Filter> = { owned: "owned", storages: [] };

/** What the page of a storage shows. The order is the one in the address, else the one chosen last in any storage. */
export function useStorageQuestion() {
  const question = useAddressFilter(FIXED);
  const [last, setLast] = useChoice("storage.sort", "", ORDERS);
  const sortText = question.params.get("sort") ?? last;
  const key = sortText.replace(/^-/, "");
  return {
    ...question,
    sort: Object.hasOwn(STORAGE_SORTS, key) ? { key: key as StorageSortKey, descending: sortText.startsWith("-") } : undefined,
    setSort: (next: StorageSort) => {
      const order = `${next.descending ? "-" : ""}${next.key}`;
      question.put({ sort: order });
      setLast(order);
    },
  };
}
