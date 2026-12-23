import { useLayoutEffect, useSyncExternalStore } from "react";

/** The title of the open page, for the bar on a phone. `Page` tells it. */
let shown: string | undefined;
const listeners = new Set<() => void>();
const set = (next: string | undefined): void => {
  shown = next;
  listeners.forEach((listener) => listener());
};
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export function useTellTitle(title: string): void {
  useLayoutEffect(() => {
    set(title);
    return () => set(undefined);
  }, [title]);
}

export const usePageTitle = (): string | undefined => useSyncExternalStore(subscribe, () => shown);
/** Also right in the moment a page changes. */
export const pageTitleNow = (): string | undefined => shown;
