import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { cardsOf, type Item, mine, sayStep } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { cardPicture } from "../../data/addresses";
import { Artworks } from "../../ui/Artworks";
import { Dialog } from "../../ui/Dialog";
import { Select, TextField } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { printingsQuery, seen, useItemsChange } from "./data";

type Schemas = components["schemas"];
type Condition = Schemas["ScanItemsBatch"]["condition"];

/** What is to be changed: one card, or several at once. */
export function ChangeDialog({ items, library, onClose, onDone }: { items: readonly Item[] | undefined; library: Library | undefined; onClose: () => void; onDone?: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  const only = items?.length === 1 ? items[0] : undefined;
  const done = () => {
    setBusy(false);
    onDone?.();
    onClose();
  };
  const props = { id: form, library, onBusy: setBusy, onDone: done };
  return (
    <Dialog
      open={items !== undefined} onClose={onClose} title={only ? (only.name ?? "Card") : `Change ${cardsOf(items?.length ?? 0)}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={busy}>Change</Button></>}
    >
      {only ? <OneForm {...props} item={only} /> : items && <SeveralForm {...props} items={items} />}
    </Dialog>
  );
}

interface FormProps {
  id: string;
  library: Library | undefined;
  onBusy: (busy: boolean) => void;
  onDone: () => void;
}

const Languages = ({ library }: { library: Library | undefined }) => library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>);
const Conditions = ({ library }: { library: Library | undefined }) => library?.vocabulary.conditions.map(({ id, label }) => <option key={id} value={id}>{label}</option>);
const Storages = ({ library }: { library: Library | undefined }) => library?.storages.map(({ name }) => <option key={name} value={name}>{name}</option>);

function OneForm({ id, item, library, onBusy, onDone }: FormProps & { item: Item }) {
  const client = useQueryClient();
  const clear = item.state === "ready" || item.filed; // otherwise what it is belongs to its question in Review
  const { data: printings = [] } = useQuery({ ...printingsQuery(item.card_id ?? 0), enabled: clear && item.card_id !== null });
  const current = printings.find((one) => one.set_code === item.set_code && one.rarity === item.rarity && (one.image_id === null || one.image_id === item.image_id));
  const [picked, setPicked] = useState<string>();
  const [artwork, setArtwork] = useState(item.image_id);
  const chosen = printings.find(({ id: one }) => one === picked) ?? current;
  const [language, setLanguage] = useState(item.language ?? "");
  const [edition, setEdition] = useState(item.first_edition ? "first" : "unlimited");
  const [condition, setCondition] = useState(item.condition);
  const [storage, setStorage] = useState(item.storage ?? "");
  const [position, setPosition] = useState(item.position ?? "");
  const [more, setMore] = useState(0);
  const change = useChange({
    send: (body: Schemas["ScanItemChange"], once) => take(api.PATCH("/api/v1/scan/items/{item_id}", { params: { path: { item_id: item.id } }, body, headers: mine(once) })),
    refreshes: ["scan", "review"],
    onSaved: (saved) => {
      sayStep(client, more > 0 ? `${more} more ${item.name ?? "copies"}` : `${item.name ?? "Card"} changed`, saved?.undo_id);
      onBusy(false);
      onDone();
    },
    onNotSaved: () => onBusy(false),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body: Schemas["ScanItemChange"] = {
      revision: item.revision, more_copies: more,
      ...(condition !== item.condition && { condition: condition as Condition }),
      ...(storage !== (item.storage ?? "") && { storage: storage || null }),
      ...(position.trim() !== (item.position ?? "") && { position: position.trim() || null }),
      ...(clear && language !== item.language && { language }),
      ...(clear && (edition === "first") !== item.first_edition && { first_edition: edition === "first" }),
      ...(clear && chosen && (chosen !== current || artwork !== item.image_id) && {
        printing_id: chosen.id, ...(chosen.image_id === null && artwork !== null && { image_id: artwork }),
      }),
    };
    if (Object.keys(body).length === 2 && more === 0) return onDone();
    onBusy(true);
    change.run(body);
  };
  // Where the catalog names no artwork for a printing, the card may show any of them.
  const at = item.card_id === null ? undefined : library?.cardOf.get(item.card_id);
  const images = ((at === undefined ? undefined : library?.cards.images[at]) ?? []).filter((image) => printings.some(({ image_id: own }) => own === null || own === image));
  const options = printings.filter(({ image_id: own }) => own === null || artwork === null || own === artwork);
  const show = (image: number) => {
    setArtwork(image);
    const fits = printings.filter(({ image_id: own }) => own === null || own === image);
    const same = fits.find(({ set_code: code, rarity }) => code === chosen?.set_code && rarity === chosen.rarity);
    setPicked((same ?? fits[0])?.id);
  };
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      <Compare item={item} artwork={artwork} />
      {clear ? (
        <>
          <Artworks images={images} value={artwork} onChange={show} />
          <Select label="Printing" value={chosen?.id ?? ""} onChange={({ target }) => setPicked(target.value)}>
            {!chosen && <option value="">{[item.set_code, item.rarity].filter(Boolean).join(", ")}</option>}
            {options.map((one) => <option key={one.id} value={one.id}>{[one.set_code, one.rarity].filter(Boolean).join(", ")}</option>)}
          </Select>
          <div className="scan-pair">
            <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}><Languages library={library} /></Select>
            <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
              <option value="unlimited">Unlimited</option>
              <option value="first">1st Edition</option>
            </Select>
          </div>
        </>
      ) : <ButtonLink to={`/review?card=${item.id}`}>Answer in Review</ButtonLink>}
      <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}><Conditions library={library} /></Select>
      {!item.filed && <div className="scan-pair">
        <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}><option value="">No storage</option>{item.storage && library && !library.storages.some(({ name }) => name === item.storage) && <option value={item.storage}>{item.storage}, not in this collection</option>}<Storages library={library} /></Select>
        <TextField label="Position" value={position} autoComplete="off" onChange={({ target }) => setPosition(target.value)} />
      </div>}
      {clear && !item.filed && <div className="scan-more"><span>More copies of it</span><Stepper label="More copies of it" min={0} max={99} value={more} onChange={setMore} /></div>}
      <NotSavedNote change={change} />
    </form>
  );
}

/** The card that was scanned beside the one of the catalog: a look tells whether they are the same. */
function Compare({ item, artwork }: { item: Item; artwork: number | null }) {
  const [large, setLarge] = useState(false);
  const own = item.card_url ?? item.frame_url;
  return (
    <div className="scan-compare">
      <figure>
        {own ? <button type="button" aria-label="Your card, large" aria-haspopup="dialog" onClick={() => setLarge(true)}><img src={own} alt="Your card, as it was scanned" /></button> : <span className="scan-no-picture"><Icon name="camera" /></span>}
        <figcaption>Your card</figcaption>
      </figure>
      <figure>
        {artwork === null ? <span className="scan-no-picture"><Icon name="cards" /></span> : <img src={cardPicture(artwork)} alt="The card in the catalog" />}
        <figcaption>Catalog</figcaption>
      </figure>
      {own && <Dialog open={large} onClose={() => setLarge(false)} title={item.name ?? "Your card"} wide><img className="scan-large" src={own} alt="Your card, as it was scanned" /></Dialog>}
    </div>
  );
}

const KEEP = "keep";

function SeveralForm({ id, items, library, onBusy, onDone }: FormProps & { items: readonly Item[] }) {
  const [condition, setCondition] = useState(KEEP);
  const [storage, setStorage] = useState(KEEP);
  const [language, setLanguage] = useState(KEEP);
  const [edition, setEdition] = useState(KEEP);
  const open = items.filter(({ state }) => state !== "ready").length;
  const change = useItemsChange(onDone, () => onBusy(false));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const what = {
      ...(condition !== KEEP && { condition: condition as Condition }),
      ...(storage !== KEEP && { storage: storage || null }),
      ...(language !== KEEP && { language }),
      ...(edition !== KEEP && { first_edition: edition === "first" }),
    };
    if (Object.keys(what).length === 0) return onDone();
    onBusy(true);
    change.run({ action: "change", items: seen(items), ...what });
  };
  const keep = <option value={KEEP}>Leave as it is</option>;
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}>{keep}<Conditions library={library} /></Select>
      <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}>{keep}<option value="">No storage</option><Storages library={library} /></Select>
      {open === 0 ? (
        <>
          <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>{keep}<Languages library={library} /></Select>
          <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
            {keep}
            <option value="unlimited">Unlimited</option>
            <option value="first">1st Edition</option>
          </Select>
        </>
      ) : <p className="small">{cardsOf(open)} still have an open question. Language and edition can be changed after that.</p>}
      <NotSavedNote change={change} />
    </form>
  );
}
