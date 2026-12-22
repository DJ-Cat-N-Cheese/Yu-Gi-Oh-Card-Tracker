import { useEffect, useEffectEvent } from "react";

import { useChoice } from "../../data/choice";
import { useOpenCollection } from "../../data/openCollection";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { ALL_COLLECTIONS, type CountFrom, deckId, type Place } from "./data";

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

const LAST = "decks.last";
const LONGEST = 200; // that is kept

/** The one of `decks` that was open last, on any device. */
export function useLastDeck<Item extends Place>(decks: readonly Item[]): Item | undefined {
  const [last] = useChoice(LAST, "", decks.map(deckId));
  return decks.find((deck) => deckId(deck) === last);
}

/** Remembers the deck of an open page. */
export function useOpenedDeck(place: Place): void {
  const remember = useRememberChoice();
  const id = deckId(place);
  const opened = useEffectEvent((deck: string) => deck.length <= LONGEST && remember({ choices: { [LAST]: deck } }));
  useEffect(() => void opened(id), [id]);
}
