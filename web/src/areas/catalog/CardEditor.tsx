import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { type Library, rarityName } from "../../data/library";
import { useFormStart } from "../../data/formStart";
import { filterOptions, LINK_ARROWS } from "../../data/query/filter";
import { refresh } from "../../data/refresh";
import { sayDone } from "../../data/undo";
import { Button, ButtonLink } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, TextArea, TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { RarityStamp } from "../../ui/Rarity";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { AddPicture } from "./AddPicture";
import { changesOf, entryQuery, fieldText, findPrinting, imageOf, imagesOf, mainImage, nameOf, notASetCode, NUMBERS, TEXTS, textsOf, type Card, type CardChanges, type Entry, type FieldName, type Printing, wrongField } from "./data";

const LANGUAGES = new Intl.DisplayNames("en", { type: "language" });
const FRAMES = ["normal", "effect", "ritual", "fusion", "synchro", "xyz", "link", "normal_pendulum", "effect_pendulum", "ritual_pendulum", "fusion_pendulum", "synchro_pendulum", "xyz_pendulum", "spell", "trap", "token", "skill"];

interface Props {
  library: Library;
  id: number;
  /** As in the address. */
  printing: string | undefined;
  to: (open: { card?: number; printing?: string }) => string;
}

/** Everything about one card that can be changed, beginning with the printing that was chosen. */
export function CardEditor({ library, id, printing, to }: Props) {
  const [language, setLanguage] = useState("en");
  const { data: entry, error, refetch } = useQuery(entryQuery(id, language));
  if (!entry) {
    if (!error) return <LoadingRows label="Loading the card" />;
    return error instanceof ApiError && error.status === 404
      ? <Note>This card is not in the card database any more.</Note>
      : <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  }
  const { card } = entry;
  const about = { library, entry, id, language, to };
  const chosen = card && printing !== undefined ? findPrinting(card, printing) : undefined;
  return (
    <>
      <div className="catalog-head">
        {card && <Thumb picture={cardPicture(chosen ? imageOf(card, chosen) : mainImage(card))} />}
        <div>
          <h2>{card?.name ?? "Deleted card"}</h2>
          {chosen && <p>{chosen.set_code}, {chosen.set_rarity}</p>}
          {chosen && <p className="small">{chosen.set_name}</p>}
          <p className="small">Card {id}</p>
          {card && <ButtonLink look="quiet" small to={cardAddress(id)}>Card page<Icon name="forward" /></ButtonLink>}
        </div>
        {entry.languages.length > 1 && (
          <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>
            {entry.languages.map((one) => <option key={one} value={one}>{LANGUAGES.of(one)}</option>)}
          </Select>
        )}
      </div>
      {!card ? <OwnChanges {...about} /> : (
        <>
          {printing !== undefined && !chosen && <Note>This printing is not there any more.</Note>}
          {chosen && <PrintingForm key={`${language}/${chosen.variant_id}`} {...about} card={card} printing={chosen} />}
          <div className="catalog-folds">
            <Fold key={`fields${chosen === undefined}`} open={printing === undefined} title="Name, text and values"><FieldsForm key={language} {...about} card={card} /></Fold>
            <Fold title={`Printings (${card.card_sets.length})`}>
              <List label="Printings of the card">
                {card.card_sets.map((one) => (
                  <Row
                    key={one.variant_id}
                    title={one.set_code}
                    to={to({ card: id, printing: nameOf(card, one) })}
                    before={<Thumb picture={cardPicture(imageOf(card, one))} />}
                    detail={<>{one.set_rarity}<br />{one.set_name}</>}
                    figure={entry.printings[one.variant_id!] && <small>{entry.printings[one.variant_id!] === "add" ? "added" : "changed"}</small>}
                  />
                ))}
              </List>
            </Fold>
            {card.card_sets.length > 1 && <Fold title="One artwork for many printings"><ManyArtworks key={language} {...about} card={card} /></Fold>}
            <OwnChanges {...about} />
          </div>
          <DeleteCard {...about} card={card} />
        </>
      )}
    </>
  );
}

interface About {
  library: Library;
  entry: Entry;
  id: number;
  language: string;
  to: Props["to"];
}

function Artworks({ card, extra, value, onChange, onAdd }: { card: Card; extra: readonly number[]; value: number; onChange: (image: number) => void; onAdd: () => void }) {
  const images = [...new Set([...imagesOf(card), ...extra])];
  return (
    <fieldset className="catalog-artworks">
      <legend>Artwork</legend>
      <div>
        {images.map((image, at) => (
          <button key={image} type="button" aria-pressed={image === value} aria-label={`Artwork ${at + 1}`} onClick={() => onChange(image)}>
            <Thumb picture={cardPicture(image)} />
          </button>
        ))}
        <button type="button" className="catalog-artworks-add" aria-label="Add artwork" onClick={onAdd}><Icon name="plus" /></button>
      </div>
    </fieldset>
  );
}

function RaritySelect({ library, value, onChange, error }: { library: Library; value: string; onChange: (rarity: string) => void; error?: string | undefined }) {
  const known = library.rarities.filter(({ known: isKnown }) => isKnown);
  return (
    <Select label="Rarity" value={value} error={error} onChange={({ target }) => onChange(target.value)}>
      {!known.some(({ label }) => label === value) && <option value={value}>{value || "Choose"}</option>}
      {known.map((rarity) => <option key={rarity.label} value={rarity.label}>{rarityName(rarity)}</option>)}
    </Select>
  );
}

interface PrintingValues {
  set_code: string;
  set_rarity: string;
  image_id: number;
  cardmarket_url: string;
}

function PrintingForm({ library, entry, id, language, to, card, printing }: About & { card: Card; printing: Printing }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  // Only what was typed. Everything else follows the server, also what a second device changes meanwhile.
  const [typed, setTyped] = useState<Partial<PrintingValues>>({});
  const [added, setAdded] = useState<number[]>([]);
  const [adding, setAdding] = useState(false);
  const [asking, setAsking] = useState(false);
  const [checked, setChecked] = useState(false);
  const now: PrintingValues = { set_code: printing.set_code, set_rarity: printing.set_rarity, image_id: imageOf(card, printing), cardmarket_url: printing.cardmarket_url ?? "" };
  const values = { ...now, ...typed };
  const path = { card_id: id, variant_id: printing.variant_id! };
  const form = useFormStart({ cardmarket_url: now.cardmarket_url }, { cardmarket_url: values.cardmarket_url.trim() }, (put) => setTyped((all) => ({ ...all, ...put })));
  const code = values.set_code.trim();
  const link = values.cardmarket_url.trim();
  const wrong = { code: code === "" ? "Enter the set code." : code === now.set_code ? undefined : notASetCode(code), link: link !== "" && !/^https:\/\/\S+$/i.test(link) ? "Enter a link that starts with https://" : undefined };
  const changes: Partial<PrintingValues> = {
    ...(code !== now.set_code && { set_code: code }), ...(values.set_rarity !== now.set_rarity && { set_rarity: values.set_rarity }),
    ...(values.image_id !== now.image_id && { image_id: values.image_id }), ...(link !== now.cardmarket_url && { cardmarket_url: link }),
  };
  const isChanged = Object.keys(changes).length > 0;
  const goTo = (next: Printing | undefined) => void navigate(to(next ? { card: id, printing: nameOf(card, next) } : { card: id }), { replace: true, preventScrollReset: true });

  const save = useChange({
    send: (body: Partial<PrintingValues>, once) => take(api.PATCH("/api/v1/db/cards/{card_id}/variants/{variant_id}", { params: { path, query: { language } }, body, headers: once })),
    refreshes: ["app"],
    apply: (cache, saved) => {
      // Shown at once, so that the old values do not come back for a moment.
      cache.setQueryData(entryQuery(id, language).queryKey, (before) => (before?.card ? { ...before, card: { ...before.card, card_sets: before.card.card_sets.map((one) => (one.variant_id === saved.variant_id ? saved : one)) } } : before));
      void refresh(cache, ["app"]);
    },
    onSaved: (saved) => {
      setTyped({});
      sayDone(client, `${code} saved`, { undo_id: saved?.undo_id ?? null });
      goTo(saved ?? { ...printing, set_code: code, set_rarity: values.set_rarity, card_image_id: values.image_id });
    },
  });
  const add = useChange({
    send: (body: { set_code: string; set_rarity: string; image_id: number }, once) => take(api.POST("/api/v1/db/cards/{card_id}/variants", { params: { path: { card_id: id }, query: { language } }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      setTyped({});
      sayDone(client, `${code} added`, { undo_id: saved?.undo_id ?? null });
      if (saved) goTo(saved);
    },
  });
  const remove = useChange({
    send: (_: null, once) => take(api.DELETE("/api/v1/db/cards/{card_id}/variants/{variant_id}", { params: { path, query: { language } }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      setAsking(false);
      sayDone(client, `${printing.set_code} deleted`, { undo_id: saved?.undo_id ?? null });
      goTo(undefined);
    },
  });
  const busy = save.busy || add.busy || remove.busy;
  const isUsed = entry.in_collections?.includes(printing.variant_id!) ?? true;
  const isGood = () => {
    setChecked(true);
    return !wrong.code && !wrong.link;
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (isGood() && isChanged && form.isClear()) save.run(changes);
  };
  const set = (part: Partial<PrintingValues>) => setTyped({ ...typed, ...part });
  return (
    <form className="catalog-form" onSubmit={submit}>
      <div className="catalog-fields">
        <TextField label="Set code" value={values.set_code} autoCapitalize="characters" autoComplete="off" spellCheck={false} error={checked ? wrong.code : undefined} onChange={({ target }) => set({ set_code: target.value })} />
        <RaritySelect library={library} value={values.set_rarity} onChange={(rarity) => set({ set_rarity: rarity })} />
        <TextField label="Cardmarket link" type="url" inputMode="url" placeholder="Not set" value={values.cardmarket_url} error={checked ? wrong.link : undefined} onChange={({ target }) => set({ cardmarket_url: target.value })} />
      </div>
      <Artworks card={card} extra={added} value={values.image_id} onChange={(image) => set({ image_id: image })} onAdd={() => setAdding(true)} />
      <ChangedMeanwhile form={form} fields={{ cardmarket_url: ["Cardmarket link"] }} />
      {(changes.set_code || changes.set_rarity) && <p className="small">Copies of exactly this printing then show it too.</p>}
      <NotSavedNote change={save} />
      <NotSavedNote change={add} />
      <div className="catalog-actions">
        <Button look="main" type="submit" busy={save.busy} disabled={!isChanged || busy}>Save</Button>
        <Button busy={add.busy} disabled={!(changes.set_code || changes.set_rarity || changes.image_id) || busy} onClick={() => isGood() && add.run({ set_code: code, set_rarity: values.set_rarity, image_id: values.image_id })}>Save as new printing</Button>
        <Button look="danger" disabled={busy} onClick={() => (isUsed ? setAsking(true) : remove.run(null))}>Delete printing</Button>
      </div>
      {!asking && <NotSavedNote change={remove} />}
      <Dialog
        open={asking}
        onClose={() => setAsking(false)}
        title={`Delete ${printing.set_code}?`}
        actions={<><Button onClick={() => setAsking(false)}>Cancel</Button><Button look="confirm" busy={remove.busy} onClick={() => remove.run(null)}>Delete printing</Button></>}
      >
        <NotSavedNote change={remove} />
        <p>{entry.in_collections ? "A collection has copies of it. They stay there." : "A collection may have copies of it. They stay there."}</p>
      </Dialog>
      <AddPicture
        open={adding}
        card={id}
        language={language}
        onClose={() => setAdding(false)}
        onAdded={(image) => {
          setAdded([...added, image]);
          set({ image_id: image });
        }}
      />
    </form>
  );
}

const LABELS: Record<FieldName, [string]> = {
  name: ["Name"], type: ["Card type"], frameType: ["Frame"], desc: ["Card text"], typeline: ["Type line"], race: ["Type"], atk: ["ATK"], def: ["DEF"], level: ["Level or rank"],
  scale: ["Pendulum scale"], linkval: ["Link number"], linkmarkers: ["Link arrows"], attribute: ["Attribute"], archetype: ["Archetype"],
};

function FieldsForm({ library, id, language, card }: About & { card: Card }) {
  const client = useQueryClient();
  const [typed, setTyped] = useState<Partial<Record<FieldName, string>>>({});
  const [checked, setChecked] = useState(false);
  const save = useChange({
    send: (body: CardChanges, once) => take(api.PATCH("/api/v1/db/cards/{card_id}", { params: { path: { card_id: id }, query: { language } }, body, headers: once })),
    refreshes: ["app"],
    apply: (cache, saved) => {
      cache.setQueryData(entryQuery(id, language).queryKey, (before) => before && { ...before, card: saved });
      void refresh(cache, ["app"]);
    },
    onSaved: (saved) => {
      setTyped({});
      sayDone(client, "Card saved", { undo_id: saved?.undo_id ?? null });
    },
  });
  const valueOf = (name: FieldName) => typed[name] ?? fieldText(card, name);
  const set = (name: FieldName) => (value: string) => setTyped({ ...typed, [name]: value });
  const form = useFormStart(textsOf(card), { ...textsOf(card), ...typed }, (put) => setTyped((all) => ({ ...all, ...put })));
  const names: FieldName[] = [...TEXTS, ...NUMBERS];
  const changes = changesOf(card, typed);
  const isChanged = Object.keys(changes).length > 0;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setChecked(true);
    if (names.some((name) => wrongField(name, valueOf(name)))) {
      const { currentTarget } = event;
      requestAnimationFrame(() => currentTarget.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus());
    } else if (isChanged && form.isClear()) save.run({ ...changes, expected: Object.fromEntries(Object.keys(changes).map((name) => [name, card[name as FieldName] ?? null])) });
  };
  const isMonster = /monster|token/i.test(valueOf("type"));
  const isLink = /link/i.test(valueOf("type"));
  const has = (name: FieldName) => fieldText(card, name) !== "";
  const types = [...new Set([valueOf("type"), ...library.cards.type])].filter(Boolean).toSorted();
  const options = filterOptions(library);
  const text = (name: FieldName, label: string, hint?: string) => (
    <TextField key={name} label={label} hint={hint} autoComplete="off" value={valueOf(name)} error={checked ? wrongField(name, valueOf(name)) : undefined} onChange={({ target }) => set(name)(target.value)} />
  );
  const arrows = new Set(valueOf("linkmarkers").split(",").map((one) => one.trim()).filter(Boolean));
  return (
    <form className="catalog-form" onSubmit={submit}>
      <div className="catalog-fields">
        {text("name", "Name")}
        <Select label="Card type" value={valueOf("type")} onChange={({ target }) => set("type")(target.value)}>{types.map((one) => <option key={one} value={one}>{one}</option>)}</Select>
        <Select label="Frame" value={valueOf("frameType")} onChange={({ target }) => set("frameType")(target.value)}>
          {[...new Set([valueOf("frameType"), ...FRAMES])].map((one) => <option key={one} value={one}>{frameWords(one)}</option>)}
        </Select>
        {text("race", isMonster ? "Monster type" : "Spell or trap type")}
        {(isMonster || has("attribute")) && (
          <Select label="Attribute" value={valueOf("attribute")} onChange={({ target }) => set("attribute")(target.value)}>
            <option value="">None</option>
            {options.attributes.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
          </Select>
        )}
        {text("archetype", "Archetype")}
        {(isMonster || has("typeline")) && text("typeline", "Type line", "With commas: Dragon, Effect")}
      </div>
      <div className="catalog-numbers">
        {(isMonster || has("atk")) && text("atk", "ATK")}
        {((isMonster && !isLink) || has("def")) && text("def", "DEF")}
        {((isMonster && !isLink) || has("level")) && text("level", "Level or rank")}
        {(isMonster || has("scale")) && text("scale", "Pendulum scale")}
        {(isLink || has("linkval")) && text("linkval", "Link number")}
      </div>
      {(isLink || has("linkmarkers")) && (
        <fieldset className="catalog-arrows">
          <legend>Link arrows</legend>
          {options.arrows.map(({ value, label }) => (
            <CheckBox key={value} label={label} checked={arrows.has(value)} onChange={({ target }) => set("linkmarkers")(LINK_ARROWS.filter((one) => (one === value ? target.checked : arrows.has(one))).join(", "))} />
          ))}
        </fieldset>
      )}
      <TextArea label="Card text" rows={6} value={valueOf("desc")} onChange={({ target }) => set("desc")(target.value)} />
      <ChangedMeanwhile form={form} fields={LABELS} />
      <NotSavedNote change={save} />
      <div className="catalog-actions"><Button look="main" type="submit" busy={save.busy} disabled={!isChanged}>Save card</Button></div>
    </form>
  );
}

const frameWords = (frame: string): string => {
  const words = frame.replace("xyz", "Xyz").replace("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
};

function ManyArtworks({ library, id, language, card }: About & { card: Card }) {
  const client = useQueryClient();
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [image, setImage] = useState(() => mainImage(card));
  const [added, setAdded] = useState<number[]>([]);
  const [adding, setAdding] = useState(false);
  const change = useChange({
    send: (body: { variant_ids: string[]; image_id: number; as_new: boolean }, once) => take(api.POST("/api/v1/db/cards/{card_id}/artwork", { params: { path: { card_id: id }, query: { language } }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { as_new }) => {
      setPicked(new Set());
      if (!saved) return say("Artwork saved");
      const left = saved.skipped.length > 0 ? `, ${counted(saved.skipped.length, "printing")} had it already` : "";
      sayDone(client, `${counted(saved.changed, "printing")} ${as_new ? "added" : "changed"}${left}`, { undo_id: saved.undo_id ?? null });
    },
  });
  const all = card.card_sets.map((one) => one.variant_id!);
  const ids = all.filter((one) => picked.has(one)); // one that is gone meanwhile does not count
  const send = (as_new: boolean) => change.run({ variant_ids: ids, image_id: image, as_new });
  return (
    <div className="catalog-form">
      <Artworks card={card} extra={added} value={image} onChange={setImage} onAdd={() => setAdding(true)} />
      <Button small look="quiet" onClick={() => setPicked(new Set(ids.length === all.length ? [] : all))}>{ids.length === all.length ? "Select none" : `Select all ${all.length}`}</Button>
      <List label="Printings to change">
        {card.card_sets.map((one) => {
          const rarity = library.rarities.find(({ label }) => label === one.set_rarity);
          return (
            <Row
              key={one.variant_id}
              title={one.set_code}
              before={<Thumb picture={cardPicture(imageOf(card, one))} />}
              detail={<>{rarity ? <RarityStamp rarity={rarity} /> : one.set_rarity} {one.set_name}</>}
              select={{
                name: `${one.set_code}, ${one.set_rarity}`,
                checked: picked.has(one.variant_id!),
                onChange: (isOn) => setPicked(new Set(isOn ? [...picked, one.variant_id!] : [...picked].filter((other) => other !== one.variant_id))),
              }}
            />
          );
        })}
      </List>
      <NotSavedNote change={change} />
      <div className="catalog-actions">
        <Button look="main" busy={change.busy} disabled={ids.length === 0} onClick={() => send(false)}>Change {counted(ids.length, "printing")}</Button>
        <Button disabled={ids.length === 0 || change.busy} onClick={() => send(true)}>Add {ids.length === 1 ? "one" : "them"} with this artwork</Button>
      </div>
      <AddPicture
        open={adding}
        card={id}
        language={language}
        onClose={() => setAdding(false)}
        onAdded={(next) => {
          setAdded([...added, next]);
          setImage(next);
        }}
      />
    </div>
  );
}

/** What is different from the sources, and the way back to them. */
function OwnChanges({ entry, id, language }: About) {
  const client = useQueryClient();
  const forget = useChange({
    send: ({ part, variant_id }: { part: "fields" | "variants" | "all"; variant_id?: string; what?: "add" | "edit" | "delete" }, once) => take(api.DELETE("/api/v1/db/cards/{card_id}/edits", { params: { path: { card_id: id }, query: { language, part, variant_id } }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { what }) => sayDone(client, what ? { add: "Printing removed", edit: "The source's values are back", delete: "Printing is back" }[what] : entry.card ? "The source's values are back" : "Card is back", { undo_id: saved?.undo_id ?? null }),
  });
  const changed = Object.values(entry.printings).some((what) => what !== "delete");
  if (entry.is_own || (entry.card && entry.fields.length === 0 && !changed && entry.removed.length === 0)) return null;
  if (!entry.card) {
    return (
      <>
        <NotSavedNote change={forget} />
        <Button look="main" busy={forget.busy} onClick={() => forget.run({ part: "all" })}><Icon name="undo" />Bring the card back</Button>
      </>
    );
  }
  return (
    <Fold title="My changes">
      <div className="catalog-form">
        <NotSavedNote change={forget} />
        {entry.fields.length > 0 && (
          <div className="catalog-actions">
            <Button small busy={forget.busy} onClick={() => forget.run({ part: "fields" })}><Icon name="undo" />Use the source&apos;s name, text and values</Button>
          </div>
        )}
        {(changed || entry.removed.length > 0) && (
          <List label="Changed printings">
            {Object.entries(entry.printings).map(([variant, what]) => {
              const one = what === "delete" ? entry.removed.find(({ variant_id }) => variant_id === variant) : entry.card!.card_sets.find(({ variant_id }) => variant_id === variant);
              return (
                <Row
                  key={variant}
                  title={one?.set_code ?? "Printing"}
                  detail={`${one?.set_rarity ?? ""}, ${{ add: "added", edit: "changed", delete: "deleted" }[what]}`}
                  actions={<Button small disabled={forget.busy} onClick={() => forget.run({ part: "variants", variant_id: variant, what })}>{{ add: "Remove", edit: "Use the source's", delete: "Bring back" }[what]}</Button>}
                />
              );
            })}
          </List>
        )}
      </div>
    </Fold>
  );
}

function DeleteCard({ entry, id, language, card }: About & { card: Card }) {
  const client = useQueryClient();
  const [asking, setAsking] = useState(false);
  const remove = useChange({
    send: (_: null, once) => take(api.DELETE("/api/v1/db/cards/{card_id}", { params: { path: { card_id: id }, query: { language } }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      setAsking(false);
      sayDone(client, `${card.name} deleted`, { undo_id: saved?.undo_id ?? null });
    },
  });
  const isUsed = entry.in_collections === null || entry.in_collections.length > 0;
  return (
    <div className="catalog-delete">
      <Button look="danger" onClick={() => setAsking(true)}>Delete card</Button>
      <Dialog
        open={asking}
        onClose={() => setAsking(false)}
        title={`Delete ${card.name}?`}
        actions={<><Button onClick={() => setAsking(false)}>Cancel</Button><Button look="confirm" busy={remove.busy} onClick={() => remove.run(null)}>Delete card</Button></>}
      >
        <NotSavedNote change={remove} />
        <p>With {counted(card.card_sets.length, "printing")}. {isUsed && "Copies in your collections stay. "}Updates do not bring it back.</p>
      </Dialog>
    </div>
  );
}
