import { type MouseEvent, useState } from "react";

import { storageAddress } from "../data/addresses";
import { type Library, traitsOf } from "../data/library";
import { positionWords } from "../data/positions";
import { counted } from "./Figures";
import { Icon } from "./Icon";
import { Link } from "./Link";
import { MenuAt } from "./Menu";

interface Place {
  storage: string;
  position: string | undefined;
  copies: number;
  to: string;
}

function placesOf(library: Library, stacks: readonly number[]): Place[] {
  const places = new Map<string, Place>();
  for (const stack of stacks) {
    const copies = library.stacks.quantity[stack]!;
    const { storage, position } = traitsOf(library, stack);
    if (copies <= 0 || !storage) continue;
    const to = storageAddress(storage, position, library.cards.id[library.printings.card[library.stacks.printing[stack]!]!]);
    const same = places.get(to);
    if (same) same.copies += copies;
    else places.set(to, { storage, position: position ?? undefined, copies, to });
  }
  return [...places.values()];
}

const wordsOf = ({ storage, position }: Place) => (position ? `${storage}, ${positionWords(position)}` : storage);

/** Leads to where these copies of one card are; with several places it asks which. Nothing if they are in no storage. `small`: only the icon, for a tile. */
export function PlacesOf({ library, stacks, name, small = false }: { library: Library; stacks: readonly number[]; name: string; small?: boolean }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const places = placesOf(library, stacks);
  const [first] = places;
  if (!first) return null;
  const several = `${places.length} places`;
  const look = <><Icon name="storage" />{!small && (places.length === 1 ? <span><b>{first.storage}</b>{first.position && ` ${positionWords(first.position)}`}</span> : several)}</>;
  const words = `Where ${name} is: ${places.length === 1 ? wordsOf(first) : several}`;
  const common = { className: small ? "places-of places-of--small" : "places-of", ...(small && { "aria-label": words, "data-tip": places.length === 1 ? wordsOf(first) : several }) };
  if (places.length === 1) return <Link {...common} to={first.to}>{look}</Link>;
  return (
    <>
      <button type="button" {...common} aria-haspopup="menu" aria-expanded={anchor !== null} onClick={(event: MouseEvent<HTMLElement>) => setAnchor(anchor ? null : event.currentTarget)}>{look}</button>
      <MenuAt anchor={anchor} label={`Where ${name} is`} onClose={() => setAnchor(null)} entries={places.map((place) => ({ label: place.storage, hint: [place.position && positionWords(place.position), counted(place.copies, "copy")].filter(Boolean).join(", "), icon: "storage", to: place.to }))} />
    </>
  );
}
