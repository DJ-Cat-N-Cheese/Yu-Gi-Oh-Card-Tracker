import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";

import { cardPicture } from "../../data/addresses";
import type { Library } from "../../data/library";
import { Button } from "../Button";
import { Combobox } from "../Combobox";
import { knownCodes, onCard } from "../../data/setCodes";
import { Artworks } from "../Artworks";
import { LanguageStays } from "../LanguageStays";
import { Select, SetCodeField, Switch } from "../Field";
import { fieldsReady, useField } from "../useField";
import { useWithoutLetters } from "../useWithoutLetters";
import { useSetCode } from "../useReadField";
import type { Answer, Details, Printing } from "./answer";
import { printingsQuery } from "./data";

interface ByHandProps {
  details: Details;
  /** The one of the card, if it is known. Codes are shown as they are on a card in it. */
  language: string | null | undefined;
  onLanguage: (language: string) => void;
  library: Library | undefined;
  busy: boolean;
  onChoose: (printing: Printing, image?: number) => void;
  onSend: (answer: Answer, printing: Printing) => void;
  /** The picture of what is chosen here, to compare with. */
  onLook?: ((image: number | undefined) => void) | undefined;
}

/** Any card and any printing of the catalog, or one the catalog lacks. Choosing here only fills the form; the button answers. */
export function ByHand({ details, language, onLanguage, library, busy, onChoose, onSend, onLook }: ByHandProps) {
  const [card, setCard] = useState(details.card_id === null ? null : `${details.card_id}`);
  const [printing, setPrinting] = useState<string | null>(null);
  const [lacks, setLacks] = useState(false);
  const cards = useMemo(() => library?.cards.id.map((id, at) => ({ value: `${id}`, label: library.cards.name[at]!, picture: pictureOf(library.cards.images[at]?.[0]) })).toSorted((a, b) => (a.label < b.label ? -1 : 1)) ?? [], [library]);
  const { data } = useQuery({ ...printingsQuery(Number(card)), enabled: card !== null });
  const listed = data ?? NOTHING;
  const printings = onCard(listed, language, library?.vocabulary.regions ?? {});
  const images = [...new Set(printings.map(({ image_id }) => image_id))].filter((image) => image !== null);
  const [artwork, setArtwork] = useState<number | null>(null);
  const fits = printings.filter(({ image_id: own }) => artwork === null || own === null || own === artwork);
  const options = fits.map((one) => ({ value: one.id, label: `${one.code}, ${one.rarity}`, detail: one.set_name }));
  const chosen = fits.find(({ id }) => id === printing);
  return (
    <div className="review-hand">
      <Combobox
        label="Card" options={cards} value={card} placeholder="Name of the card"
        onChange={(value) => {
          setCard(value);
          setPrinting(null);
          setArtwork(null);
          onLook?.(library?.cards.images[library.cardOf.get(Number(value)) ?? -1]?.[0]);
        }}
      />
      {card !== null && !lacks && <Artworks images={images} value={chosen?.image_id ?? artwork} onChange={(image) => { setArtwork(image === artwork ? null : image); onLook?.(image); }} />}
      {card !== null && !lacks && <Combobox label="Printing" options={options} value={printing} onChange={(value) => { setPrinting(value); onLook?.(fits.find(({ id }) => id === value)?.image_id ?? artwork ?? images[0]); }} placeholder="Set code or rarity" />}
      {card !== null && <Switch label="The catalog does not have this printing" checked={lacks} onChange={({ target }) => setLacks(target.checked)} />}
      {card !== null && lacks && <NewPrinting card={Number(card)} listed={data} details={details} language={language} onLanguage={onLanguage} library={library} busy={busy} onSend={onSend} />}
      {!lacks && chosen && <Button data-saves look="main" busy={busy} onClick={() => onChoose(chosen, artwork ?? undefined)}>It is {chosen.code}, {chosen.rarity}</Button>}
    </div>
  );
}

const pictureOf = (image: number | undefined) => (image === undefined ? undefined : cardPicture(image));
const NONE: readonly string[] = [];
const NOTHING: readonly Printing[] = [];

function NewPrinting({ card, listed = NOTHING, details, language, onLanguage, library, busy, onSend }: Omit<ByHandProps, "onChoose" | "onLook"> & { card: number; /** Undefined: not there yet. */ listed: readonly Printing[] | undefined }) {
  const known = knownCodes(library?.printings.code ?? NONE, library?.vocabulary.regions ?? {});
  const code = useSetCode({ known, mayLack: true, start: details.read_code ?? "" });
  const without = useWithoutLetters(code.value, language, listed, library);
  const rarity = useField("", (text) => (text ? undefined : "Choose the rarity"));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [code, rarity]) || code.value === null) return;
    // Without letters it means another printing. Which one is said here, or by the server, which asks for a language that is not known.
    const asks = listed === NOTHING || (without.isOther && !without.on && !language);
    const set_code = asks ? code.value : without.meant!;
    onSend({ card_id: card, set_code, rarity: rarity.value, not_in_catalog: !asks }, { id: "", card_id: card, name: "", set_code, rarity: rarity.value, image_id: null, variant_id: null, set_name: "", source: "saved" });
  };
  return (
    <form className="review-hand" onSubmit={submit} noValidate>
      <SetCodeField label="Set code" {...code.props} />
      <LanguageStays code={without} library={library} onChange={onLanguage} />
      <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={({ target }) => rarity.set(target.value)}>
        <option value="" disabled>Choose the rarity</option>
        {library?.rarities.filter((one) => one.known).map(({ label }) => <option key={label} value={label}>{label}</option>)}
      </Select>
      {(!without.isOther || without.on) && <p className="small">It is added to your catalog too.</p>}
      <Button look="main" type="submit" busy={busy}>Use this printing</Button>
    </form>
  );
}
