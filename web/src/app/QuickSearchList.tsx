import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router";

import { messageOf } from "../api/errors";
import { useLibrary, useServerHits } from "../data/catalog";
import { deckAddress, deckNamesQuery, deckPlace, findDecks, isNamed } from "../data/deckNames";
import { useOpenCollection } from "../data/openCollection";
import { quickResults } from "../data/query/quick";
import { forgetRecent, recent, rememberSearch } from "../data/recent";
import { cardAddress, cardPicture, setAddress } from "../data/addresses";
import { SearchList, type SearchGroup } from "../ui/SearchList";
import { findPlaces } from "./findPlaces";

const CLEAR = "clear";
const ALL_DECKS = "all-decks";
const MOST_DECKS = 4;

/** The results of the quick search. Loaded ahead when the browser is idle, together with the menus. */
export function QuickSearchList({ label, text, onText, onDone }: { label: string; text: string; onText: (text: string) => void; onDone: () => void }) {
  const navigate = useNavigate();
  const { library, error } = useLibrary(useOpenCollection().file ?? undefined);
  const serverHits = useServerHits(text);
  const decks = useQuery(deckNamesQuery);
  const [last, setLast] = useState(recent);
  const found = useMemo((): SearchGroup[] => {
    const pages = findPlaces(text).slice(0, 4);
    const { cards, sets } = library ? quickResults(library, text, serverHits) : { cards: [], sets: [] };
    const allDecks = findDecks(decks.data ?? [], text);
    const ownDecks = allDecks.slice(0, MOST_DECKS);
    const deckGroup: SearchGroup = { label: "Decks", items: [
      ...ownDecks.map(({ id, name, folder }) => ({ key: `deck-${id}`, label: name, detail: folder, icon: "decks" as const, to: deckAddress(deckPlace(id)) })),
      ...(allDecks.length > MOST_DECKS ? [{ key: ALL_DECKS, label: `All ${allDecks.length} decks`, icon: "decks" as const, to: `/decks?${new URLSearchParams({ q: text.trim() })}` }] : []),
    ] };
    // Whoever types the whole name of a deck wants that deck: Enter opens the first line.
    const isDeck = ownDecks[0] !== undefined && isNamed(ownDecks[0], text);
    return [
      ...(isDeck ? [deckGroup] : []),
      { label: "Cards", items: cards.map(({ card, copies }) => ({
        key: `card-${library!.cards.id[card]}`,
        label: library!.cards.name[card]!,
        detail: copies > 0 ? `${copies} owned` : undefined,
        picture: cardPicture(library!.cards.images[card]![0]!),
        to: cardAddress(library!.cards.id[card]!),
      })) },
      { label: "Sets", items: sets.map((set) => ({ key: `set-${set.id}`, label: set.name, detail: set.code, icon: "sets" as const, to: setAddress(set.id) })) },
      ...(isDeck ? [] : [deckGroup]),
      { label: "Pages", items: pages.map((place) => ({ key: place.to, label: place.label, icon: place.icon, to: place.to })) },
    ].filter((group) => group.items.length > 0);
  }, [library, text, serverHits, decks.data]);

  const before = useMemo((): SearchGroup[] => [
    { label: "Last searches", items: last.searches.map((search) => ({ key: `search-${search}`, label: search, icon: "search" as const })) },
    { label: "Last opened", items: last.cards.flatMap((id) => {
      const card = library?.cardOf.get(id);
      return card === undefined ? [] : [{ key: `card-${id}`, label: library!.cards.name[card]!, picture: cardPicture(library!.cards.images[card]![0]!), to: cardAddress(id) }];
    }) },
    { label: "This list", items: last.searches.length + last.cards.length > 0 ? [{ key: CLEAR, label: "Clear", icon: "close" as const }] : [] },
  ].filter((group) => group.items.length > 0), [library, last]);
  const groups = text.trim() ? found : before;

  const status = error ? messageOf(error) : !text.trim() ? (before.length > 0 ? undefined : "Type a name, a set code or a page.") : !library ? "Loading the card list" : decks.isPending ? "Loading the decks" : decks.isError && !decks.data ? "The decks could not be loaded." : groups.length === 0 ? `Nothing found for "${text.trim()}"` : undefined;
  return (
    <SearchList
      label={label}
      text={text}
      onText={onText}
      groups={groups}
      status={status}
      onChoose={(item) => {
        if (item.key === CLEAR) {
          forgetRecent();
          setLast(recent());
        } else if (item.to === undefined) onText(item.label);
        else {
          rememberSearch(text);
          onDone();
          void navigate(item.to);
        }
      }}
    />
  );
}
