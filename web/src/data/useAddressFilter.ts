import { useDeferredValue, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { useServerHits } from "./catalog";
import { type Filter, filterFromParams, filterToParams } from "./query/filter";

const WAIT_MS = 250;

/**
 * Search and filters of a list of cards, kept in the address, so reload, back and a shared link show the same. The
 * address follows the typing a moment later. `fixed`, a constant: what the page itself decides; it never stands there.
 */
export function useAddressFilter(fixed: Partial<Filter>) {
  const [params, setParams] = useSearchParams();
  const fromAddress = useMemo(() => filterFromParams(params), [params]);
  const [typed, setTyped] = useState(fromAddress.text);
  const [inAddress, setInAddress] = useState(fromAddress.text);
  if (inAddress !== fromAddress.text) {
    // Back, forward or a link changed it, not this field.
    setInAddress(fromAddress.text);
    setTyped(fromAddress.text);
  }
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
      setInAddress("");
      setFilter(filterFromParams(new URLSearchParams()));
    },
    serverHits: useServerHits(text),
  };
}
