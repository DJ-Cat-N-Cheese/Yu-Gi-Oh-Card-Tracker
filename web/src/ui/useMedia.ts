import { useCallback, useSyncExternalStore } from "react";

/** Whether the window fits: `useMedia("(min-width: 1100px)")`. Only where the page has other parts then; looks belong into the style sheet. */
export function useMedia(query: string): boolean {
  const subscribe = useCallback((listener: () => void) => {
    const media = window.matchMedia(query);
    media.addEventListener("change", listener);
    return () => media.removeEventListener("change", listener);
  }, [query]);
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches);
}
