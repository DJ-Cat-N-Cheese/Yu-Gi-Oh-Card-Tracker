import { useChoice } from "../../data/choice";
import type { Library } from "../../data/library";
import { readSection, readSlot, slotName } from "../../data/positions";
import { COLLECTION_SORTS, type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { Filter } from "../../data/query/filter";
import { useAddressFilter } from "../../data/useAddressFilter";

export type StorageSortKey = SortKey | "position";
export type StorageSort = Omit<Sort, "key"> & { key: StorageSortKey };
export const STORAGE_SORTS: Record<StorageSortKey, string> = { position: "Position", ...SORT_LABELS };
export const STORAGE_SORT_KEYS: StorageSortKey[] = ["position", ...COLLECTION_SORTS];
export const startSort = (key: StorageSortKey): StorageSort => (key === "position" ? { key, descending: false } : sortBy(key));

const ORDERS = STORAGE_SORT_KEYS.filter((key) => key !== "relevance").flatMap((key) => [key, `-${key}`]);

const FIXED: Partial<Filter> = { owned: "owned", storages: [] };

/**
 * Whether a link led to this stack: `at` names its slot, or `card` (a passcode) names it where there is no slot. Without a
 * card a section is marked by its tab alone.
 */
export function isNamed({ cards, printings, stacks }: Library, stack: number, at: string | null, card: string | null): boolean {
  const position = stacks.position[stack] ?? null;
  const [asked, own] = [readSlot(at), readSlot(position)];
  if (asked) return own !== undefined && slotName(asked) === slotName(own);
  if (card !== null) return `${cards.id[printings.card[stacks.printing[stack]!]!]}` === card && (at === null || readSection(at) === readSection(position));
  return false;
}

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
