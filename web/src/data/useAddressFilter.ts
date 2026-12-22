import { useDeferredValue, useMemo } from "react";
import { useSearchParams } from "react-router";

import { useAddressText } from "../ui/useAddressText";
import { useServerHits } from "./catalog";
import { type Filter, filterFromParams, filterToParams } from "./query/filter";

/**
 * Search and filters of a list of cards, kept in the address, so reload, back and a shared link show the same. The
 * address follows the typing a moment later. `fixed`, a constant: what the page itself decides; it never stands there.
 */
export function useAddressFilter(fixed: Partial<Filter>) {
  const [params, setParams] = useSearchParams();
  // Only what is a filter and not the text: anything else in the address, and the text that follows the typing, would search the whole catalog again.
  const filters = filterToParams({ ...filterFromParams(params), text: "" }).toString();
  const fromAddress = useMemo(() => filterFromParams(new URLSearchParams(filters)), [filters]);
  const [typed, setTyped] = useAddressText();
  const text = useDeferredValue(typed);
  const filter = useMemo<Filter>(() => ({ ...fromAddress, ...fixed, text }), [fromAddress, fixed, text]);

  const put = (values: Record<string, string | undefined>) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    return next;
  }, { replace: true, preventScrollReset: true });
  const setFilter = (next: Filter) =>
    setParams((before) => {
      const address = filterToParams(next, before);
      address.delete("owned");
      for (const key of Object.keys(fixed)) address.delete(key);
      return address;
    }, { replace: true, preventScrollReset: true });
  return {
    params,
    /** Other values of the address. An empty one goes. */
    put,
    /** What stands in the search field; `filter.text` follows a moment later. */
    typed,
    search: setTyped,
    filter,
    setFilter: (next: Filter) => setFilter({ ...next, text: typed }),
    clear: () => {
      setTyped("");
      setFilter(filterFromParams(new URLSearchParams()));
    },
    serverHits: useServerHits(text),
  };
}
