import { useDeferredValue, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { useServerHits } from "../../data/catalog";
import { type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import { type Filter, filterFromParams, filterToParams } from "../../data/query/filter";

const WAIT_MS = 250;
export type StorageSortKey = SortKey | "position";
export type StorageSort = Omit<Sort, "key"> & { key: StorageSortKey };
export const STORAGE_SORTS: Record<StorageSortKey, string> = { position: "Position", ...SORT_LABELS };
export const startSort = (key: StorageSortKey): StorageSort => (key === "position" ? { key, descending: false } : sortBy(key));

/** What the page of a storage shows. It is in the address, so reload, back and a shared link show the same. */
export function useStorageQuestion() {
  const [params, setParams] = useSearchParams();
  const fromAddress = useMemo(() => filterFromParams(params), [params]);
  const [typed, setTyped] = useState(fromAddress.text);
  const [inAddress, setInAddress] = useState(fromAddress.text);
  if (inAddress !== fromAddress.text) {
    // Back, forward or a link changed it, not this field.
    setInAddress(fromAddress.text);
    setTyped(fromAddress.text);
  }
  const put = (values: Record<string, string | undefined>) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    return next;
  }, { replace: true, preventScrollReset: true });
  useEffect(() => {
    if (typed === inAddress) return;
    const timer = setTimeout(() => {
      setInAddress(typed);
      setParams((before) => {
        const next = new URLSearchParams(before);
        if (typed.trim()) next.set("q", typed);
        else next.delete("q");
        return next;
      }, { replace: true, preventScrollReset: true });
    }, WAIT_MS);
    return () => clearTimeout(timer);
  }, [typed, inAddress, setParams]);

  const text = useDeferredValue(typed);
  const filter = useMemo<Filter>(() => ({ ...fromAddress, text, owned: "owned", storages: [] }), [fromAddress, text]);
  const sortText = params.get("sort") ?? "";
  const key = sortText.replace(/^-/, "");
  return {
    params,
    put,
    typed,
    search: setTyped,
    filter,
    setFilter: (next: Filter) => setParams((before) => filterToParams({ ...next, text: typed, owned: "all", storages: [] }, before), { replace: true, preventScrollReset: true }),
    clear: () => {
      setTyped("");
      setInAddress("");
      setParams((before) => filterToParams({ ...filterFromParams(new URLSearchParams()), owned: "all" }, before), { replace: true, preventScrollReset: true });
    },
    sort: Object.hasOwn(STORAGE_SORTS, key) ? { key: key as StorageSortKey, descending: sortText.startsWith("-") } : undefined,
    setSort: (next: StorageSort) => put({ sort: `${next.descending ? "-" : ""}${next.key}` }),
    serverHits: useServerHits(text),
  };
}
