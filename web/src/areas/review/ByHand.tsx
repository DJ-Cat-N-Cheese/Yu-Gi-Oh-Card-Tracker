import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";

import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { anySetCodeIn, knownCodes } from "../../data/setCodes";
import { Artworks } from "../../ui/Artworks";
import { Select, SetCodeField, Switch } from "../../ui/Field";
import { fieldsReady, useField } from "../../ui/useField";
import type { Answer, Details, Printing } from "./answer";
import { printingsQuery } from "./data";

interface ByHandProps {
  details: Details;
  library: Library | undefined;
  busy: boolean;
  onChoose: (printing: Printing, image?: number) => void;
  onSend: (answer: Answer, printing: Printing) => void;
}

/** Any card and any printing of the catalog, or one the catalog lacks. Choosing here only fills the form; the button answers. */
export function ByHand({ details, library, busy, onChoose, onSend }: ByHandProps) {
  const [card, setCard] = useState(details.card_id === null ? null : `${details.card_id}`);
  const [printing, setPrinting] = useState<string | null>(null);
  const [lacks, setLacks] = useState(false);
  const cards = useMemo(() => library?.cards.id.map((id, at) => ({ value: `${id}`, label: library.cards.name[at]! })).toSorted((a, b) => (a.label < b.label ? -1 : 1)) ?? [], [library]);
  const { data: printings = [] } = useQuery({ ...printingsQuery(Number(card)), enabled: card !== null });
  const images = [...new Set(printings.map(({ image_id }) => image_id))].filter((image) => image !== null);
  const [artwork, setArtwork] = useState<number | null>(null);
  const fits = printings.filter(({ image_id: own }) => artwork === null || own === null || own === artwork);
  const options = fits.map((one) => ({ value: one.id, label: `${one.set_code}, ${one.rarity}`, detail: one.set_name }));
  const chosen = fits.find(({ id }) => id === printing);
  return (
    <div className="review-hand">
      <Combobox
        label="Card" options={cards} value={card} placeholder="Name of the card"
        onChange={(value) => {
          setCard(value);
          setPrinting(null);
          setArtwork(null);
        }}
      />
      {card !== null && !lacks && <Artworks images={images} value={chosen?.image_id ?? artwork} onChange={(image) => setArtwork(image === artwork ? null : image)} />}
      {card !== null && !lacks && <Combobox label="Printing" options={options} value={printing} onChange={setPrinting} placeholder="Set code or rarity" />}
      {card !== null && <Switch label="The catalog does not have this printing" checked={lacks} onChange={({ target }) => setLacks(target.checked)} />}
      {card !== null && lacks && <NewPrinting card={Number(card)} details={details} library={library} busy={busy} onSend={onSend} />}
      {!lacks && chosen && <Button look="main" busy={busy} onClick={() => onChoose(chosen, artwork ?? undefined)}>It is {chosen.set_code}, {chosen.rarity}</Button>}
    </div>
  );
}

const NONE: readonly string[] = [];

function NewPrinting({ card, details, library, busy, onSend }: Omit<ByHandProps, "onChoose"> & { card: number }) {
  const known = knownCodes(library?.printings.code ?? NONE, library?.vocabulary.regions ?? {});
  const read = (text: string) => anySetCodeIn(text, known);
  const code = useField(details.read_code ?? "", (text) => (read(text).is === "read" ? undefined : "Enter the set code, for example LOB-EN001"));
  const rarity = useField("", (text) => (text ? undefined : "Choose the rarity"));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [code, rarity])) return;
    const typed = read(code.value);
    if (typed.is !== "read") return;
    const set_code = typed.value;
    onSend({ card_id: card, set_code, rarity: rarity.value, not_in_catalog: true }, { id: "", card_id: card, name: "", set_code, rarity: rarity.value, image_id: null, variant_id: null, set_name: "", source: "saved" });
  };
  return (
    <form className="review-hand" onSubmit={submit} noValidate>
      <SetCodeField label="Set code" known={known} mayLack {...code.props} />
      <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={({ target }) => rarity.set(target.value)}>
        <option value="" disabled>Choose the rarity</option>
        {library?.rarities.filter((one) => one.known).map(({ label }) => <option key={label} value={label}>{label}</option>)}
      </Select>
      <p className="small">It is added to your catalog too.</p>
      <Button look="main" type="submit" busy={busy}>Use this printing</Button>
    </form>
  );
}
