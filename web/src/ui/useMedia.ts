import { useSyncExternalStore } from "react";

/** Whether the window is like that now, e.g. `(max-width: 699px)`. Only where CSS cannot do it: another part, not another look. */
export function useMedia(query: string): boolean {
  return useSyncExternalStore(
    (listener) => {
      const media = window.matchMedia(query);
      media.addEventListener("change", listener);
      return () => media.removeEventListener("change", listener);
    },
    () => window.matchMedia(query).matches,
  );
}
