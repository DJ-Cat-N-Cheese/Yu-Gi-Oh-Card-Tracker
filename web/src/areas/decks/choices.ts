import { useSyncExternalStore } from "react";

import { useOpenCollection } from "../../data/openCollection";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import type { CountFrom } from "./data";

/** Off: nothing is counted, so nothing is missing. For this visit only. */
let count = true;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** The last choices for decks: the ban list for decks without one of their own, and where owned copies are counted. */
export function useDeckChoices() {
  const counting = useSyncExternalStore(subscribe, () => count);
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const { file } = useOpenCollection();
  const collection = counting ? (file ?? undefined) : undefined;
  const from: CountFrom = { collection, storage: collection ? (preferences?.decks?.storage ?? undefined) : undefined };
  return {
    banlist: preferences?.decks?.banlist ?? undefined,
    from,
    /** Undefined until it is known which collection is open and what was chosen last. */
    ready: file !== undefined && preferences !== undefined,
    chooseList: (banlist: string | null) => remember({ decks: { banlist } }),
    chooseStorage: (storage: string | null) => remember({ decks: { storage } }),
    chooseCounting: (next: boolean) => {
      count = next;
      listeners.forEach((listener) => listener());
    },
  };
}
