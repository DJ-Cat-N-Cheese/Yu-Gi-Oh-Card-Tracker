import { useMemo } from "react";
import { useNavigate } from "react-router";

import { messageOf } from "../api/errors";
import { useLibrary, useServerHits } from "../data/catalog";
import { usePreferences } from "../data/preferences";
import { quickResults } from "../data/query/quick";
import { cardAddress, cardPicture, setAddress } from "../data/addresses";
import { SearchList, type SearchGroup } from "../ui/SearchList";
import { AREAS, PLACES_UNDER_MORE } from "./nav";

const PLACES = [...new Map([...AREAS.flatMap((area) => [...(area.pages.length > 0 ? area.pages : [area])]), ...PLACES_UNDER_MORE].map((place) => [place.to, place])).values()];

/** The results of the quick search. Loaded ahead when the browser is idle, together with the menus. */
export function QuickSearchList({ label, text, onText, onDone }: { label: string; text: string; onText: (text: string) => void; onDone: () => void }) {
  const navigate = useNavigate();
  const { library, error } = useLibrary(usePreferences()?.collection ?? undefined);
  const serverHits = useServerHits(text);
  const groups = useMemo((): SearchGroup[] => {
    const wanted = text.trim().toLowerCase();
    const pages = wanted ? PLACES.filter((place) => place.label.toLowerCase().includes(wanted)).slice(0, 4) : [];
    const { cards, sets } = library ? quickResults(library, text, serverHits) : { cards: [], sets: [] };
    return [
      { label: "Cards", items: cards.map(({ card, copies }) => ({
        key: `card-${library!.cards.id[card]}`,
        label: library!.cards.name[card]!,
        detail: copies > 0 ? `${copies} owned` : undefined,
        picture: cardPicture(library!.cards.images[card]![0]!),
        to: cardAddress(library!.cards.id[card]!),
      })) },
      { label: "Sets", items: sets.map((set) => ({ key: `set-${set.id}`, label: set.name, detail: set.code, icon: "sets" as const, to: setAddress(set.id) })) },
      { label: "Pages", items: pages.map((place) => ({ key: place.to, label: place.label, icon: place.icon, to: place.to })) },
    ].filter((group) => group.items.length > 0);
  }, [library, text, serverHits]);

  const status = error ? messageOf(error) : !text.trim() ? "Type a name, a set code or a page." : !library ? "Loading the card list" : groups.length === 0 ? `Nothing found for "${text.trim()}"` : undefined;
  return (
    <SearchList
      label={label}
      text={text}
      onText={onText}
      groups={groups}
      status={status}
      onChoose={(item) => {
        onDone();
        void navigate(item.to);
      }}
    />
  );
}
