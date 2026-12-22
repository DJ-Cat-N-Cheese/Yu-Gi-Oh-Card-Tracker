import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";

import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Select, Switch, TextField } from "../../ui/Field";
import { fieldsReady, useField } from "../../ui/useField";
import type { Answer, Details, Printing } from "./answer";
import { printingsQuery } from "./data";

interface ByHandProps {
  details: Details;
  library: Library | undefined;
  busy: boolean;
  onChoose: (printing: Printing) => void;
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
  const options = printings.map((one) => ({
    value: one.id, label: `${one.set_code}, ${one.rarity}`,
    detail: [images.length > 1 && one.image_id !== null && `Artwork ${images.indexOf(one.image_id) + 1}`, one.set_name].filter(Boolean).join(", "),
  }));
  const chosen = printings.find(({ id }) => id === printing);
  return (
    <div className="review-hand">
      <Combobox
        label="Card" options={cards} value={card} placeholder="Name of the card"
        onChange={(value) => {
          setCard(value);
          setPrinting(null);
        }}
      />
      {card !== null && !lacks && <Combobox label="Printing" options={options} value={printing} onChange={setPrinting} placeholder="Set code or rarity" />}
      {card !== null && <Switch label="The catalog does not have this printing" checked={lacks} onChange={({ target }) => setLacks(target.checked)} />}
      {card !== null && lacks && <NewPrinting card={Number(card)} details={details} library={library} busy={busy} onSend={onSend} />}
      {!lacks && chosen && <Button look="main" busy={busy} onClick={() => onChoose(chosen)}>It is {chosen.set_code}, {chosen.rarity}</Button>}
    </div>
  );
}

function NewPrinting({ card, details, library, busy, onSend }: Omit<ByHandProps, "onChoose"> & { card: number }) {
  const code = useField(details.read_code ?? "", (text) => (/^[a-z0-9]{2,6}[\s-]?[a-z]{0,2}\d{1,4}[a-z]?$/i.test(text.trim()) ? undefined : "Enter the set code, for example LOB-EN001"));
  const rarity = useField("", (text) => (text ? undefined : "Choose the rarity"));
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!fieldsReady(event.currentTarget, [code, rarity])) return;
    const set_code = code.value.trim().toUpperCase();
    onSend({ card_id: card, set_code, rarity: rarity.value, not_in_catalog: true }, { id: "", card_id: card, name: "", set_code, rarity: rarity.value, image_id: null, variant_id: null, set_name: "", source: "saved" });
  };
  return (
    <form className="review-hand" onSubmit={submit} noValidate>
      <TextField label="Set code" autoComplete="off" autoCapitalize="characters" spellCheck={false} {...code.props} />
      <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={({ target }) => rarity.set(target.value)}>
        <option value="" disabled>Choose the rarity</option>
        {library?.rarities.filter(({ known }) => known).map(({ label }) => <option key={label} value={label}>{label}</option>)}
      </Select>
      <p className="small">Saving the card adds this printing to your catalog, marked as known only from a scan.</p>
      <Button look="main" type="submit" busy={busy}>Use this printing</Button>
    </form>
  );
}
