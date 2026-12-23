import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import type { Library } from "../data/library";
import { money } from "../data/money";
import { type CardPrinting, cardPrintingsQuery, onePerLine } from "../data/printings";
import { codeForLanguage } from "../data/setCodes";
import { Artworks } from "./Artworks";
import { Button } from "./Button";
import { Combobox } from "./Combobox";
import { Select } from "./Field";

interface PrintingPickerProps<P extends CardPrinting> {
  library: Library | undefined;
  /** What is chosen at first. */
  start?: P | null;
  /** What it could be, for a line that was read: offered before the card is searched for. */
  offered?: readonly P[];
  offersLoading?: boolean;
  /** Of the copy: the codes are shown as they are on a card in it. */
  language?: string | null | undefined;
  /** Another card is chosen elsewhere. */
  onlyThis?: boolean;
  /** `null` while a card without a printing is chosen. */
  onChoose: (printing: CardPrinting | null) => void;
}

const idOf = (one: CardPrinting) => `${one.card_id}/${one.variant_id}`;

/** A card and its exact printing. A printing is never chosen by itself, not even the only one. */
export function PrintingPicker<P extends CardPrinting>({ library, start = null, offered = [], offersLoading = false, language, onlyThis = false, onChoose }: PrintingPickerProps<P>) {
  const own = start?.card_id ?? offered[0]?.card_id ?? null;
  const [card, setCard] = useState<number | null>(own);
  const [searching, setSearching] = useState(own === null);
  const [printing, setPrinting] = useState(start ? idOf(start) : "");
  const [artwork, setArtwork] = useState<number | null>(null);
  const isOffered = card === own && offered.length > 0;

  const cards = useMemo(() => library?.cards.id.map((cardId, at) => ({ value: `${cardId}`, label: library.cards.name[at]! })).toSorted((a, b) => (a.label < b.label ? -1 : 1)) ?? [], [library]);
  const ofCard = useQuery({ ...cardPrintingsQuery(card ?? 0), enabled: card !== null && !isOffered && !(card === own && offersLoading) });
  // A printing the catalog may lack has no id and cannot be recorded.
  const every: readonly CardPrinting[] = isOffered ? offered : (ofCard.data ?? []);
  const codeOn = (one: CardPrinting) => (language && library ? codeForLanguage(one.set_code, language, library.vocabulary.regions) : one.set_code);
  // What the copy is now stands in the catalog too, with its English code.
  const alike = every.filter((one) => start !== null && one.card_id === start.card_id && codeOn(one) === codeOn(start) && one.rarity === start.rarity);
  const isStart = (one: CardPrinting) => alike.includes(one) && (one.image_id === start?.image_id || (alike.length === 1 && (one.image_id ?? start?.image_id ?? null) === (start?.image_id ?? one.image_id ?? null)));
  const all = [...new Map([...(start && card === own ? [start, ...every.filter((one) => !isStart(one))] : every)].filter(({ variant_id: variant }) => variant !== null).map((one) => [idOf(one), one])).values()];
  const several = new Set(all.map(({ card_id: one }) => one)).size > 1;
  const sets = !several && isOffered && new Set(all.map(({ set_name: set }) => set)).size > 1;
  const isValued = all.some(({ value }) => value);
  const images = several ? [] : [...new Set(all.map(({ image_id: image }) => image))].flatMap((image) => image ?? []);
  const chosen = all.find((one) => idOf(one) === printing);
  const shows = chosen?.image_id ?? artwork;
  const wordsOf = (one: CardPrinting) => [several && one.name, codeOn(one), sets && one.set_name, one.rarity, images.length > 1 && shows === null && typeof one.image_id === "number" && `artwork ${images.indexOf(one.image_id) + 1}`, one.value ? money(Number(one.value), "EUR") : isValued && "value unknown"].filter(Boolean).join(", ");
  // The catalog can have a printing with its English and with its German code; on a German copy both read the same.
  const options = onePerLine(all.filter(({ image_id: image }) => images.length < 2 || shows === null || typeof image !== "number" || image === shows), wordsOf, chosen);
  const choose = (one: CardPrinting | undefined) => {
    setPrinting(one ? idOf(one) : "");
    onChoose(one ?? null);
  };
  return (
    <>
      {searching && <Combobox label="Card" options={cards} value={card === null ? null : `${card}`} placeholder="Name of the card" onChange={(value) => { setCard(value === null ? null : Number(value)); setArtwork(null); choose(undefined); }} />}
      <Artworks
        images={images} value={shows}
        onChange={(image) => {
          setArtwork(image);
          choose(all.find((one) => one.image_id === image && one.set_code === chosen?.set_code && one.rarity === chosen.rarity));
        }}
      />
      {card !== null && (
        <Select label="Printing" value={printing} onChange={({ target }) => choose(all.find((one) => idOf(one) === target.value))}>
          {printing === "" && <option value="" disabled>{offersLoading || ofCard.isLoading ? "Loading the printings" : "Choose the printing"}</option>}
          {options.map((one) => (
            <option key={idOf(one)} value={idOf(one)}>{wordsOf(one)}</option>
          ))}
        </Select>
      )}
      {!searching && !onlyThis && <div><Button look="quiet" small onClick={() => setSearching(true)}>It is another card</Button></div>}
    </>
  );
}
