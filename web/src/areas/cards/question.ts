import { useDeferredValue, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { useServerHits } from "../../data/catalog";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { type Question, type Sort, SORT_LABELS, sortBy, type SortKey, type View } from "../../data/query/evaluate";
import { type Filter, filterFromParams, filterToParams } from "../../data/query/filter";

export type CardsView = Exclude<View, "stacks">;
const FIRST_SORT: SortKey = "price";
const ADDRESS_WAIT_MS = 250;

export const sortText = ({ key, descending }: Sort): string => `${descending ? "-" : ""}${key}`;

/** `-price` from an address or from the last choice. Undefined for anything else. */
export function readSort(text: string | null | undefined): Sort | undefined {
  const descending = text?.startsWith("-") ?? false;
  const key = text?.slice(descending ? 1 : 0) ?? "";
  return Object.hasOwn(SORT_LABELS, key) ? { key: key as SortKey, descending } : undefined;
}

export interface CardsQuestion extends Question {
  view: CardsView;
  /** What stands in the search field; `filter.text` follows a moment later. */
  typed: string;
}

/**
 * What the page shows. It is in the address, so reload, back and a shared link show the same. What the address does
 * not say is the last choice, and without one: owned cards, the most valuable first.
 */
export function useCardsQuestion() {
  const [params, setParams] = useSearchParams();
  const choices = usePreferences()?.cards;
  const remember = useRememberChoice();
  const fromAddress = useMemo(() => filterFromParams(params), [params]);
  const [typed, setTyped] = useState(fromAddress.text);
  const [inAddress, setInAddress] = useState(fromAddress.text);
  if (inAddress !== fromAddress.text) {
    // Back, forward or a link changed it, not this field.
    setInAddress(fromAddress.text);
    setTyped(fromAddress.text);
  }

  const put = (change: (next: URLSearchParams) => URLSearchParams | void) =>
    setParams((before) => {
      const next = new URLSearchParams(before);
      return change(next) ?? next;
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
    }, ADDRESS_WAIT_MS);
    return () => clearTimeout(timer);
  }, [typed, inAddress, setParams]);

  const text = useDeferredValue(typed);
  const owned = params.has("owned") ? fromAddress.owned : (choices?.owned ?? true) ? "owned" : "all";
  const filter = useMemo<Filter>(() => ({ ...fromAddress, text, owned }), [fromAddress, text, owned]);
  const sortName = params.get("sort") ?? (text.trim() ? sortText(sortBy("relevance")) : choices?.sort);
  const sort = useMemo(() => readSort(sortName) ?? sortBy(FIRST_SORT), [sortName]);
  const view = params.get("view");
  const question: CardsQuestion = {
    filter,
    typed,
    view: view === "cards" || view === "printings" ? view : (choices?.view ?? "printings"),
    sort,
    serverHits: useServerHits(text),
  };
  return {
    question,
    search: setTyped,
    setFilter: (next: Filter) =>
      put((before) => {
        const address = filterToParams({ ...next, text: typed }, before);
        if (before.has("owned") || next.owned !== owned) address.set("owned", next.owned);
        else address.delete("owned"); // it is the last choice, not one of this address
        if (next.owned !== owned && next.owned !== "missing") remember({ cards: { owned: next.owned === "owned" } });
        return address;
      }),
    setView: (next: CardsView) => {
      put((address) => address.set("view", next));
      remember({ cards: { view: next } });
    },
    setSort: (next: Sort) => {
      put((address) => address.set("sort", sortText(next)));
      if (next.key !== "relevance") remember({ cards: { sort: sortText(next) } });
    },
  };
}
