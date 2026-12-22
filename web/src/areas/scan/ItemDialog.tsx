import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { useChoice } from "../../data/choice";
import type { Library } from "../../data/library";
import { cardsOf, type Item, mine, sayStep, sessionQuery } from "../../data/scan";
import { codeOnCard, knownCodes, onCard } from "../../data/setCodes";
import { Button, ButtonLink } from "../../ui/Button";
import { cardPicture } from "../../data/addresses";
import { Artworks } from "../../ui/Artworks";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, SetCodeField, TextField } from "../../ui/Field";
import { Chip, Chips } from "../../ui/Chip";
import { Icon } from "../../ui/Icon";
import { LanguageStays } from "../../ui/LanguageStays";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useWithoutLetters } from "../../ui/useWithoutLetters";
import { useSetCode } from "../../ui/useReadField";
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

const OTHER = "other";
const NONE: readonly string[] = [];

function OneForm({ id, item, library, onBusy, onDone }: FormProps & { item: Item }) {
  const client = useQueryClient();
  const clear = item.state === "ready" || item.filed; // otherwise what it is belongs to its question in Review
  const { data: listed = [] } = useQuery({ ...printingsQuery(item.card_id ?? 0), enabled: clear && item.card_id !== null });
  const [language, setLanguage] = useState(item.language ?? "");
  const regions = library?.vocabulary.regions ?? {};
  // The catalog names most printings in English. The card keeps its language, so the codes are shown as they are on it.
  const printings = onCard(listed, language, regions);
  const now = onCard(listed, item.language, regions).find((one) => one.code === item.set_code && one.rarity === item.rarity && (one.image_id === null || one.image_id === item.image_id));
  /** The same printing in the chosen language; it may be another row of the catalog there. */
  const inLanguage = (wanted: string | undefined) => {
    const row = listed.find((one) => one.id === wanted);
    return row && (printings.find((one) => one.id === wanted) ?? printings.find((one) => one.code === codeOnCard(row.set_code, language, regions) && one.rarity === row.rarity && one.image_id === row.image_id));
  };
  const current = inLanguage(now?.id);
  const [picked, setPicked] = useState<string>();
  const [artwork, setArtwork] = useState(item.image_id);
  const chosen = inLanguage(picked) ?? current;
  const isOther = picked === OTHER;
  const known = useMemo(() => knownCodes(library?.printings.code ?? NONE, library?.vocabulary.regions ?? {}), [library]);
  const code = useSetCode({ known, mayLack: true, start: item.set_code ?? "" });
  const without = useWithoutLetters(code.value, language, listed, library);
  const rarity = useField(item.rarity ?? "", (text) => (text ? undefined : "Choose the rarity"));
  const [lacks, setLacks] = useState(false);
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
  // Only when the server says so: nobody has to know beforehand what the catalog has.
  const unknown = change.problem?.error instanceof ApiError && change.problem.error.code === "printing_unknown";
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isOther && !fieldsReady(event.currentTarget, [code, rarity])) return;
    const body: Schemas["ScanItemChange"] = {
      revision: item.revision, more_copies: more, not_in_catalog: isOther && (lacks || (without.on && !item.filed)),
      ...(condition !== item.condition && { condition: condition as Condition }),
      ...(storage !== (item.storage ?? "") && { storage: storage || null }),
      ...(position.trim() !== (item.position ?? "") && { position: position.trim() || null }),
      ...(clear && language !== item.language && { language }),
      ...(clear && (edition === "first") !== item.first_edition && { first_edition: edition === "first" }),
      ...(isOther && code.value !== null && { set_code: lacks ? without.meant! : code.value, rarity: rarity.value, ...(artwork !== null && { image_id: artwork }) }),
      ...(clear && !isOther && chosen && (chosen !== current || artwork !== item.image_id || language !== item.language) && {
        printing_id: chosen.id, ...(chosen.image_id === null && artwork !== null && { image_id: artwork }),
      }),
    };
    if (Object.keys(body).length === 3 && more === 0) return onDone();
    onBusy(true);
    change.run(body);
  };
  // Where the catalog names no artwork for a printing, the card may show any of them.
  const at = item.card_id === null ? undefined : library?.cardOf.get(item.card_id);
  const images = ((at === undefined ? undefined : library?.cards.images[at]) ?? []).filter((image) => printings.some(({ image_id: own }) => own === null || own === image));
  const options = printings.filter(({ image_id: own }) => own === null || artwork === null || own === artwork);
  const show = (image: number) => {
    setArtwork(image);
    if (isOther) return;
    const fits = printings.filter(({ image_id: own }) => own === null || own === image);
    const same = fits.find((one) => one.code === chosen?.code && one.rarity === chosen.rarity);
    setPicked((same ?? fits[0])?.id);
  };
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      <Compare item={item} artwork={artwork} />
      {clear ? (
        <>
          <Artworks images={images} value={artwork} onChange={show} />
          <Select label="Printing" value={isOther ? OTHER : (chosen?.id ?? "")} onChange={({ target }) => setPicked(target.value)}>
            {!chosen && <option value="">{[item.set_code, item.rarity].filter(Boolean).join(", ")}</option>}
            {options.map((one) => <option key={one.id} value={one.id}>{[one.code, one.rarity].filter(Boolean).join(", ")}</option>)}
            {item.card_id !== null && <option value={OTHER}>Another set code or rarity</option>}
          </Select>
          {isOther && (
            <div className="scan-pair">
              <SetCodeField label="Set code" {...code.props} />
              <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={({ target }) => rarity.set(target.value)}>
                <option value="" disabled>Choose</option>
                {rarity.value && !library?.rarities.some(({ label }) => label === rarity.value) && <option value={rarity.value}>{rarity.value}</option>}
                {library?.rarities.filter((one) => one.known).map(({ label }) => <option key={label} value={label}>{label}</option>)}
              </Select>
            </div>
          )}
          {isOther && <LanguageStays code={without} library={library} onChange={setLanguage} mayLack={!item.filed} />}
          {isOther && !item.filed && (unknown || lacks) && <CheckBox label="It exists, add it to the catalog" checked={lacks} onChange={({ target }) => setLacks(target.checked)} />}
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
const PARTS = ["language", "condition", "storage"] as const;
const PART_WORDS = { language: "Language", condition: "Condition", storage: "Storage" } as const;

function SeveralForm({ id, items, library, onBusy, onDone }: FormProps & { items: readonly Item[] }) {
  // What these cards take from "New cards", the same as last time; every field can still say something else.
  const { data: session } = useQuery(sessionQuery);
  const { defaults, same_for_all: same } = session?.settings ?? {};
  const now = { language: same?.language ?? defaults?.language ?? KEEP, condition: defaults?.condition ?? KEEP, storage: defaults ? (defaults.storage ?? "") : KEEP };
  const [taken, setTaken] = useChoice("scan.update", [], PARTS);
  const [typed, setTyped] = useState<Partial<Record<(typeof PARTS)[number], string | undefined>>>({});
  const valueOf = (part: (typeof PARTS)[number]) => typed[part] ?? (taken.includes(part) ? now[part] : KEEP);
  const setPart = (part: (typeof PARTS)[number], value: string) => setTyped({ ...typed, [part]: value });
  const [edition, setEdition] = useState(KEEP);
  const open = items.filter(({ state }) => state !== "ready").length;
  const condition = valueOf("condition");
  const storage = valueOf("storage");
  const language = open === 0 ? valueOf("language") : KEEP;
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
      <div className="scan-part">
        <span>As for new cards</span>
        <Chips label="As for new cards">
          {PARTS.filter((part) => part !== "language" || open === 0).map((part) => (
            <Chip
              key={part} on={taken.includes(part)}
              onChange={(on) => {
                setTyped({ ...typed, [part]: undefined });
                setTaken(on ? [...taken, part] : taken.filter((one) => one !== part));
              }}
            >
              {PART_WORDS[part]}
            </Chip>
          ))}
        </Chips>
      </div>
      <Select label="Condition" value={condition} onChange={({ target }) => setPart("condition", target.value)}>{keep}<Conditions library={library} /></Select>
      <Select label="Storage" value={storage} onChange={({ target }) => setPart("storage", target.value)}>{keep}<option value="">No storage</option><Storages library={library} /></Select>
      {open === 0 ? (
        <>
          <Select label="Language" value={language} onChange={({ target }) => setPart("language", target.value)}>{keep}<Languages library={library} /></Select>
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
