import { useOpenCollection } from "../../data/openCollection";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { ALL_COLLECTIONS, type CountFrom } from "./data";

/** The last choices for decks: the ban list for decks without one of their own, and where owned copies are counted. */
export function useDeckChoices() {
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const { file, from } = useOpenCollection();
  const collection = from === "none" ? undefined : from === "all" ? ALL_COLLECTIONS : (file ?? undefined);
  // A storage belongs to one collection.
  const counted: CountFrom = { collection, storage: from === "open" && collection ? (preferences?.decks?.storage ?? undefined) : undefined };
  return {
    banlist: preferences?.decks?.banlist ?? undefined,
    from: counted,
    /** Undefined until it is known which collection is open and what was chosen last. */
    ready: file !== undefined && preferences !== undefined,
    chooseList: (banlist: string | null) => remember({ decks: { banlist } }),
    chooseStorage: (storage: string | null) => remember({ decks: { storage } }),
  };
}
