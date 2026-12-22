import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, useSyncExternalStore } from "react";

import type { Deck, Place } from "./data";
import { DeckSession } from "./deckSession";

/** The cards of a deck while its page is open; see `DeckSession`. */
export function useDeckCards(place: Place, deck: Deck) {
  const client = useQueryClient();
  const [session] = useState(() => new DeckSession(client, place, deck));
  const view = useSyncExternalStore(session.subscribe, session.get);
  useEffect(() => session.attach(), [session]);
  useEffect(() => session.receive(deck), [session, deck]);
  const { unsaved, busy, problem } = view;
  useEffect(() => {
    if (!unsaved) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [unsaved]);
  return { ...view, session, change: { busy, problem, again: session.again, settle: () => session.settle(), dismiss: session.dismiss } };
}
